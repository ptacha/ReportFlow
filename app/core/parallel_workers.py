from __future__ import annotations

# Scenario-wide choices for independent I/O and CPU-intensive operations.
WORKER_OPTIONS = (3, 6, 9)


def normalise_parallel_workers(value: object) -> int:
    """Map saved worker counts to the next supported mode without rewriting JSON.

    Legacy x1/x2/x3 become x3; x4/x5/x6 become x6.  Unknown values
    are bounded to x3..x9, preserving the user's earlier x3 choice.
    """
    try:
        requested = int(value or 3)
    except (TypeError, ValueError, OverflowError):
        requested = 3
    for count in WORKER_OPTIONS:
        if requested <= count:
            return count
    return WORKER_OPTIONS[-1]
