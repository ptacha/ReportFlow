from __future__ import annotations

DEFAULT_LIMIT = 100

def normalise_preview_row_limit(value, default=None, minimum=1, maximum=10000):
    if default is None:
        default = DEFAULT_LIMIT
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(int(minimum), min(int(maximum), number))
