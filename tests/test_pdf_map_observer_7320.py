"""PDF status observes actual scheduler events without reordering saved data."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, Thread, get_ident

import pytest

from app.core import adaptive_workers, run_context
from app.core.adaptive_workers import AdaptiveWorkers
from app.core.execution import ScenarioCancelled
from app.core.run_context import RunContextMixin


class _ImmediateExecutor:
    def __init__(self, *, fail_submit=None):
        self.fail_submit = fail_submit
        self.closed = False

    def submit(self, function, item):
        if item == self.fail_submit:
            raise RuntimeError("submit failed")
        future = Future()
        try:
            future.set_result(function(item))
        except BaseException as error:
            future.set_exception(error)
        return future

    def shutdown(self, *, wait, cancel_futures):
        assert wait and cancel_futures
        self.closed = True


def _controller(factory, *, check=lambda: None):
    return AdaptiveWorkers(
        maximum=3, executor_factory=factory,
        memory_probe=lambda: None, cpu_probe=lambda: None,
        log=lambda _message: None, check_cancelled=check,
    )


def test_slow_first_file_does_not_hide_later_completion_observations():
    release_first = Event()
    seventh_completed = Event()
    events = []
    output = []
    failures = []
    scheduler_thread = []
    pools = []

    def factory():
        pool = ThreadPoolExecutor(max_workers=3)
        pools.append(pool)
        return pool

    controller = _controller(factory)

    def worker(number):
        if number == 1 and not release_first.wait(10):
            raise RuntimeError("test did not release first file")
        return number * 10

    def observer(event, index, value):
        assert get_ident() == scheduler_thread[0]
        events.append((event, index, value))
        if event == "completed" and index == 7:
            seventh_completed.set()

    def collect():
        scheduler_thread.append(get_ident())
        try:
            output.extend(controller.map(worker, range(1, 8), observer=observer))
        except BaseException as error:
            failures.append(error)

    thread = Thread(target=collect, daemon=True)
    thread.start()
    try:
        assert seventh_completed.wait(6), "later completions were hidden by first file"
        assert output == [], "ordered output must still wait for first file"
        assert not any(event == "completed" and index == 1 for event, index, _ in events)
        assert thread.is_alive()
    finally:
        release_first.set()
        thread.join(12)
    assert not thread.is_alive()
    assert not failures
    assert output == [number * 10 for number in range(1, 8)]
    assert sorted(index for event, index, _ in events if event == "submitted") == list(range(1, 8))
    assert sorted(index for event, index, _ in events if event == "completed") == list(range(1, 8))
    assert all(value == index * 10 for event, index, value in events if event == "completed")
    assert controller.tiers == {}
    assert all(pool._shutdown for pool in pools)


def test_waiting_is_observed_even_when_no_future_has_completed(monkeypatch):
    pool = _ImmediateExecutor()
    controller = _controller(lambda: pool)
    events = []
    calls = []
    real_wait = adaptive_workers.wait

    def wait(futures, **options):
        calls.append(options)
        if len(calls) == 1:
            return set(), set(futures)
        return real_wait(futures, **options)

    monkeypatch.setattr(adaptive_workers, "wait", wait)
    assert list(controller.map(lambda number: number + 1, [7],
                               observer=lambda *event: events.append(event))) == [8]
    assert events == [("submitted", 1, 7), ("waiting", 0, None),
                      ("waiting", 0, None), ("completed", 1, 8)]
    assert all(call["timeout"] == adaptive_workers.WAIT_SECONDS for call in calls)
    assert pool.closed and controller.tiers == {}


@pytest.mark.parametrize("completed_first", [False, True])
def test_observer_preserves_normal_and_indexed_output(completed_first):
    pool = _ImmediateExecutor()
    controller = _controller(lambda: pool)
    events = []
    output = list(controller.map(lambda value: value.upper(), ["a", "b"],
                                 completed_first=completed_first,
                                 observer=lambda *event: events.append(event)))
    assert output == ([(1, "A"), (2, "B")] if completed_first else ["A", "B"])
    assert [event for event in events if event[0] == "submitted"] == [
        ("submitted", 1, "a"), ("submitted", 2, "b")]
    assert [event for event in events if event[0] == "completed"] == [
        ("completed", 1, "A"), ("completed", 2, "B")]
    assert pool.closed


def test_worker_error_is_propagated_without_false_completion():
    pool = _ImmediateExecutor()
    controller = _controller(lambda: pool)
    events = []

    def broken(_value):
        raise ValueError("PDF read failed")

    with pytest.raises(ValueError, match="PDF read failed"):
        list(controller.map(broken, ["source.pdf"],
                            observer=lambda *event: events.append(event)))
    assert not any(event[0] == "completed" for event in events)
    assert pool.closed and controller.tiers == {}


def test_failed_submit_is_not_announced_and_existing_pool_is_closed():
    pool = _ImmediateExecutor(fail_submit="bad.pdf")
    controller = _controller(lambda: pool)
    events = []
    with pytest.raises(RuntimeError, match="submit failed"):
        list(controller.map(str.upper, ["good.pdf", "bad.pdf"],
                            observer=lambda *event: events.append(event)))
    assert events == [("submitted", 1, "good.pdf")]
    assert pool.closed and controller.tiers == {}


def test_cancel_during_wait_stops_all_observer_callbacks(monkeypatch):
    cancelled = False
    events = []
    pool = _ImmediateExecutor()

    def check():
        if cancelled:
            raise ScenarioCancelled("cancelled")

    def wait(futures, **_options):
        nonlocal cancelled
        cancelled = True
        return set(futures), set()

    monkeypatch.setattr(adaptive_workers, "wait", wait)
    controller = _controller(lambda: pool, check=check)
    with pytest.raises(ScenarioCancelled):
        list(controller.map(str.upper, ["file.pdf"],
                            observer=lambda *event: events.append(event)))
    assert events == [("submitted", 1, "file.pdf")]
    assert pool.closed and controller.tiers == {}


@pytest.mark.parametrize("event_to_fail", ["submitted", "waiting", "completed"])
def test_observer_failure_always_shuts_down_owned_pools(event_to_fail):
    pool = _ImmediateExecutor()
    controller = _controller(lambda: pool)

    def observer(event, _index, _value):
        if event == event_to_fail:
            raise ScenarioCancelled("observer cancellation")

    with pytest.raises(ScenarioCancelled, match="observer cancellation"):
        list(controller.map(str.upper, ["file.pdf"], observer=observer))
    assert pool.closed and controller.tiers == {}


def test_closing_result_iterator_stops_observer_and_closes_pool():
    pool = _ImmediateExecutor()
    controller = _controller(lambda: pool)
    events = []
    results = controller.map(str.upper, ["a", "b", "c"],
                             observer=lambda *event: events.append(event))
    assert next(results) == "A"
    before_close = list(events)
    results.close()
    assert events == before_close
    assert pool.closed and controller.tiers == {}


class _Context(RunContextMixin):
    def __init__(self, *, workers=1, preview=False):
        self.parallel_workers = workers
        self.preview_mode = preview
        self.cancelled = False

    def _check_cancelled(self):
        if self.cancelled:
            raise ScenarioCancelled("context cancelled")

    def _log(self, _message):
        pass


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("processes", [False, True])
def test_sequential_or_preview_announces_before_work_and_completes_after(preview, processes):
    context = _Context(workers=9 if preview else 1, preview=preview)
    events = []

    def worker(value):
        assert events[-1] == ("submitted", value, value)
        assert not any(event == "completed" and index == value for event, index, _ in events)
        return value + 10

    mapper = context._parallel_process_map if processes else context._parallel_map
    assert list(mapper(worker, [1, 2], observer=lambda *event: events.append(event))) == [11, 12]
    assert events == [("submitted", 1, 1), ("completed", 1, 11),
                      ("submitted", 2, 2), ("completed", 2, 12)]


def test_sequential_worker_cancellation_prevents_completion_event():
    context = _Context()
    events = []

    def worker(_value):
        context.cancelled = True
        return "discarded"

    with pytest.raises(ScenarioCancelled):
        list(context._parallel_map(worker, ["file.pdf"],
                                   observer=lambda *event: events.append(event)))
    assert events == [("submitted", 1, "file.pdf")]


@pytest.mark.parametrize("processes", [False, True])
def test_default_call_keeps_legacy_controller_signature(monkeypatch, processes):
    context = _Context(workers=3)
    calls = []

    class LegacyController:
        def __init__(self, **_kwargs):
            pass

        def map(self, function, items, *, completed_first=False):
            calls.append(completed_first)
            for index, item in enumerate(items, 1):
                value = function(item)
                yield (index, value) if completed_first else value

    monkeypatch.setattr(run_context, "AdaptiveWorkers", LegacyController)
    mapper = context._parallel_process_map if processes else context._parallel_map
    assert list(mapper(str.upper, ["a", "b"])) == ["A", "B"]
    assert calls == [False]


@pytest.mark.parametrize("processes", [False, True])
def test_wrappers_forward_explicit_observer_to_adaptive_controller(monkeypatch, processes):
    context = _Context(workers=3)
    events = []
    observed = []

    def observer(*event):
        events.append(event)

    class ObservedController:
        def __init__(self, **_kwargs):
            pass

        def map(self, function, items, *, completed_first=False, observer=None):
            observed.append(observer)
            for index, item in enumerate(items, 1):
                observer("submitted", index, item)
                value = function(item)
                observer("completed", index, value)
                yield (index, value) if completed_first else value

    monkeypatch.setattr(run_context, "AdaptiveWorkers", ObservedController)
    mapper = context._parallel_process_map if processes else context._parallel_map
    assert list(mapper(str.upper, ["a"], observer=observer)) == ["A"]
    assert observed == [observer]
    assert events == [("submitted", 1, "a"), ("completed", 1, "A")]
