"""Adaptive 3/6/9 execution, preserving task results and bounding RAM.

A tier consists of three actual worker processes (or threads).  Extra tiers
start only on demand.  If resources become scarce, upper tiers stop receiving
new work; their current work finishes before those processes are retired.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

from .memory_guard import GIB, WORKER_BUDGET_BYTES, RESERVED_RAM_BYTES


TIER_SIZE = 3
WAIT_SECONDS = 1.0


def worker_target(maximum: int, free_bytes: int | None, cpu: float | None,
                  running_capacity: int, previous_cpu_ceiling: int) -> tuple[int, int]:
    """Return target and hysteretic CPU ceiling without double-counting RAM.

    Running processes consume RAM themselves.  Their estimated 512 MiB each
    is included in the memory budget before sizing the next tier.  Emergency
    pressure stops submissions independently of the minimum x3 mode.
    """
    maximum = max(TIER_SIZE, min(9, int(maximum)))
    memory_target = maximum
    if free_bytes is not None:
        if free_bytes <= RESERVED_RAM_BYTES + WORKER_BUDGET_BYTES:
            # Unconditionally retire spare tiers in an emergency; the scheduler
            # also pauses refills while a higher tier's work is draining.
            memory_target = TIER_SIZE
        else:
            effective = int(free_bytes) + max(0, int(running_capacity)) * WORKER_BUDGET_BYTES
            budget = max(0, effective - RESERVED_RAM_BYTES) // WORKER_BUDGET_BYTES
            memory_target = max(TIER_SIZE, min(maximum, (int(budget) // TIER_SIZE) * TIER_SIZE))
    cpu_limit = min(maximum, max(TIER_SIZE, int(previous_cpu_ceiling)))
    if cpu is not None:
        if cpu >= 93.0:
            cpu_limit = TIER_SIZE
        elif cpu >= 82.0:
            cpu_limit = min(maximum, 6)
        elif cpu < 70.0:
            cpu_limit = maximum
        elif cpu < 76.0 and cpu_limit < 6:
            cpu_limit = min(maximum, 6)
    return min(maximum, memory_target, cpu_limit), cpu_limit


@dataclass
class _Tier:
    executor: Any
    outstanding: int = 0


class AdaptiveWorkers:
    def __init__(self, *, maximum: int, executor_factory: Callable[[], Any],
                 memory_probe: Callable[[], int | None], cpu_probe: Callable[[], float | None],
                 log: Callable[[str], None], check_cancelled: Callable[[], None]):
        self.maximum = max(TIER_SIZE, min(9, int(maximum)))
        self.executor_factory = executor_factory
        self.memory_probe = memory_probe
        self.cpu_probe = cpu_probe
        self.log = log
        self.check_cancelled = check_cancelled
        self.tiers: dict[int, _Tier] = {}
        self.cpu_ceiling = self.maximum
        self.last_target: int | None = None

    def _target(self) -> int:
        ram = self.memory_probe()
        cpu = self.cpu_probe()
        target, self.cpu_ceiling = worker_target(
            self.maximum, ram, cpu, len(self.tiers) * TIER_SIZE, self.cpu_ceiling,
        )
        if target != self.last_target:
            label = (
                f"Dynamische Worker: {target}/{self.maximum} | "
                f"RAM frei: {ram / GIB:.1f} GiB" if ram is not None
                else f"Dynamische Worker: {target}/{self.maximum} | RAM: nicht verfügbar"
            )
            label += f" | CPU: {cpu:.0f}%" if cpu is not None else " | CPU: nicht verfügbar"
            self.log(label)
            self.last_target = target
        return target

    def _retire_idle(self, target: int) -> None:
        for tier_index in sorted(self.tiers, reverse=True):
            if (tier_index + 1) * TIER_SIZE <= target:
                continue
            tier = self.tiers[tier_index]
            if not tier.outstanding:
                tier.executor.shutdown(wait=True, cancel_futures=True)
                del self.tiers[tier_index]

    def _available_tier(self, target: int) -> tuple[int, _Tier] | None:
        for tier_index in range(target // TIER_SIZE):
            tier = self.tiers.get(tier_index)
            if tier is None:
                tier = _Tier(self.executor_factory())
                self.tiers[tier_index] = tier
            if tier.outstanding < TIER_SIZE:
                return tier_index, tier
        return None

    def map(self, function: Callable[[Any], Any], items: Iterable[Any], *,
            completed_first: bool = False,
            observer: Callable[[str, int, Any], None] | None = None,
            buffer_limit: int | None = None) -> Iterator[Any]:
        """Observe scheduler events without changing the result delivery order.

        All observer calls run in the consuming scheduler thread. Submitted
        means accepted by the executor, not that the worker has opened a file.
        Completion is observed before any ordered-result buffering.

        A buffer limit caps the combined in-flight and out-of-order results.
        """
        if buffer_limit is not None and buffer_limit < 1:
            raise ValueError("buffer_limit must be positive")
        iterator = iter(items)
        pending: dict[Future, tuple[int, int]] = {}
        finished: dict[int, Any] = {}
        exhausted = False
        next_index = 1
        next_to_yield = 1
        try:
            while pending or not exhausted:
                self.check_cancelled()
                target = self._target()
                self._retire_idle(target)
                # Do not exceed the *current* limit, including workers from
                # retiring groups whose in-flight PDFs must not be interrupted.
                while (not exhausted and len(pending) < target
                       and (buffer_limit is None or len(pending) + len(finished) < buffer_limit)):
                    free = self.memory_probe()
                    if pending and free is not None and free < RESERVED_RAM_BYTES + WORKER_BUDGET_BYTES:
                        break
                    slot = self._available_tier(target)
                    if slot is None:
                        break
                    try:
                        item = next(iterator)
                    except StopIteration:
                        exhausted = True
                        break
                    tier_id, tier = slot
                    future = tier.executor.submit(function, item)
                    tier.outstanding += 1
                    pending[future] = (next_index, tier_id)
                    if observer is not None:
                        self.check_cancelled()
                        observer("submitted", next_index, item)
                    next_index += 1
                if not pending:
                    # No pending jobs but source not yet exhausted: a new
                    # minimum tier can run one job even during RAM pressure.
                    continue
                done, _ = wait(tuple(pending), timeout=WAIT_SECONDS, return_when=FIRST_COMPLETED)
                if observer is not None:
                    self.check_cancelled()
                    observer("waiting", 0, None)
                for future in sorted(done, key=lambda future: pending[future][0]):
                    index, tier_id = pending.pop(future)
                    self.tiers[tier_id].outstanding -= 1
                    value = future.result()
                    if observer is not None:
                        self.check_cancelled()
                        observer("completed", index, value)
                    if completed_first:
                        yield index, value
                    else:
                        finished[index] = value
                        while next_to_yield in finished:
                            yield finished.pop(next_to_yield)
                            next_to_yield += 1
        finally:
            for tier in list(self.tiers.values()):
                tier.executor.shutdown(wait=True, cancel_futures=True)
            self.tiers.clear()
