"""Dynamic CPU/RAM-controlled three-worker groups, including retirement and recovery."""
from __future__ import annotations

import ctypes
from concurrent.futures import Future

import pytest

from app.core.adaptive_workers import AdaptiveWorkers, worker_target
from app.core.cpu_guard import CpuLoadMonitor, _FileTime
from app.core.memory_guard import GIB, MIB


@pytest.mark.parametrize("limit,free,active,cpu,previous,target,new_cpu_cap", [
    (9, None, 0, None, 9, 9, 9),
    (9, 3 * GIB, 0, None, 9, 3, 9),
    (9, 5 * GIB, 0, None, 9, 6, 9),
    (9, 7 * GIB, 0, None, 9, 9, 9),
    (9, 2 * GIB, 9, None, 9, 3, 9),
    (9, 4 * GIB, 9, 94, 9, 3, 3),
    (9, 9 * GIB, 3, 85, 9, 6, 6),
    (9, 9 * GIB, 6, 72, 3, 6, 6),
    (9, 9 * GIB, 6, 60, 6, 9, 9),
    (6, 10 * GIB, 0, 22, 6, 6, 6),
    (3, 10 * GIB, 0, 22, 3, 3, 3),
    (9, 7 * GIB, 0, 70, 3, 6, 6),
])
def test_cpu_and_ram_tier_policy(limit, free, active, cpu, previous, target, new_cpu_cap):
    assert worker_target(limit, free, cpu, active, previous) == (target, new_cpu_cap)


class _InstantPool:
    pools = []

    def __init__(self):
        self.closed = False
        self.queued = 0
        self.peak = 0
        self.submissions = []
        self.__class__.pools.append(self)

    def submit(self, function, item):
        assert not self.closed
        self.queued += 1
        self.peak = max(self.peak, self.queued)
        self.submissions.append(item)
        pool = self

        class _Completed(Future):
            def result(self, timeout=None):
                pool.queued -= 1
                return super().result(timeout=timeout)

        future = _Completed()
        future.set_result(function(item))
        return future

    def shutdown(self, wait=True, cancel_futures=False):
        assert wait
        self.closed = True


@pytest.fixture(autouse=True)
def _fresh_pool_list():
    _InstantPool.pools.clear()


def test_cpu_load_can_reduce_actual_pool_then_scale_back_to_nine():
    readings = iter([25, 97, 97, 74, 60] + [50] * 30)
    records = []
    controller = AdaptiveWorkers(
        maximum=9, executor_factory=_InstantPool,
        memory_probe=lambda: 12 * GIB, cpu_probe=lambda: next(readings, 40),
        log=records.append, check_cancelled=lambda: None,
    )
    assert list(controller.map(lambda number: number * 2, range(39))) == list(range(0, 78, 2))
    labels = [int(line.split("Dynamische Worker: ")[1].split("/")[0]) for line in records]
    assert labels[:4] == [9, 3, 6, 9]
    assert len(_InstantPool.pools) >= 5  # retiring tiers are recreated as needed
    assert all(pool.closed and pool.peak <= 3 for pool in _InstantPool.pools)
    assert sorted(number for pool in _InstantPool.pools for number in pool.submissions) == list(range(39))


def test_ram_recovers_in_middle_of_run_and_pools_are_released():
    free_ram = [10 * GIB]
    records = []
    controller = AdaptiveWorkers(
        maximum=9, executor_factory=_InstantPool,
        memory_probe=lambda: free_ram[0], cpu_probe=lambda: None,
        log=records.append, check_cancelled=lambda: None,
    )
    seen = []
    for index, value in controller.map(lambda value: value + 1, range(45), completed_first=True):
        seen.append((index, value))
        if len(seen) == 9:
            free_ram[0] = 2 * GIB
        if len(seen) == 12:
            free_ram[0] = 10 * GIB
    assert seen == [(index, index) for index in range(1, 46)]
    assert any("Dynamische Worker: 3/9" in line for line in records)
    assert records[0].startswith("Dynamische Worker: 9/9")
    assert records[-1].startswith("Dynamische Worker: 9/9")
    assert all(pool.closed for pool in _InstantPool.pools)
    assert len(_InstantPool.pools) >= 5


def test_new_jobs_are_not_submitted_when_free_memory_is_under_reserve():
    free_ram = [12 * GIB]
    controller = AdaptiveWorkers(
        maximum=9, executor_factory=_InstantPool,
        memory_probe=lambda: free_ram[0], cpu_probe=lambda: None,
        log=lambda line: None, check_cancelled=lambda: None,
    )
    received = []
    for index, value in controller.map(lambda number: number, range(30), completed_first=True):
        received.append((index, value))
        if len(received) == 9:
            free_ram[0] = GIB
    assert received == [(number + 1, number) for number in range(30)]
    assert all(pool.closed for pool in _InstantPool.pools)


def test_cpu_sampler_non_windows_does_not_guess_usage(monkeypatch):
    from app.core import cpu_guard
    monkeypatch.setattr(cpu_guard.sys, "platform", "linux")
    assert CpuLoadMonitor().sample() is None


def test_cpu_sampler_uses_true_elapsed_system_times(monkeypatch):
    from app.core import cpu_guard
    monkeypatch.setattr(cpu_guard.sys, "platform", "win32")
    moments = iter([0.0, 2.0, 4.0])
    monkeypatch.setattr(cpu_guard.time, "monotonic", lambda: next(moments))
    samples = iter([(0, 0, 0), (100, 200, 100), (180, 350, 150)])

    class FakeKernel:
        @staticmethod
        def GetSystemTimes(idle, kernel, user):
            values = next(samples)
            for address, value in zip((idle, kernel, user), values):
                item = ctypes.cast(address, ctypes.POINTER(_FileTime)).contents
                item.dwLowDateTime = value
                item.dwHighDateTime = 0
            return True

    monkeypatch.setattr(cpu_guard.ctypes, "windll", type("Windll", (), {"kernel32": FakeKernel()})(), raising=False)
    monitor = CpuLoadMonitor()
    assert monitor.sample() is None
    assert monitor.sample() == pytest.approx(200 / 300 * 100)
    assert monitor.sample() == pytest.approx(120 / 200 * 100)
