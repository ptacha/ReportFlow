from __future__ import annotations

from collections.abc import Mapping


BARCODE_TYPE_KEYS = ("barcode_code39", "barcode_code128", "barcode_qr", "barcode_damaged_code128")
DAMAGED_BARCODE_LABEL = "Code 128 (beschädigt)"
BARCODE_PAGE_BYTES_PER_KB = 1024
BARCODE_PAGE_LIMIT_DEFAULT_KB = 300
BARCODE_PAGE_LIMIT_MAX_KB = 2_000_000_000


def barcode_page_limit_kb(settings: Mapping[str, object]) -> int | None:
    if not settings.get("pdf_limit_page_size", False):
        return None

    value = settings.get("pdf_max_page_kb", BARCODE_PAGE_LIMIT_DEFAULT_KB)
    message = "Die maximale Seitengröße muss als positive ganze Zahl in KB angegeben werden"
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(message)
    try:
        limit = int(value)
    except ValueError:
        raise ValueError(message) from None
    if not 1 <= limit <= BARCODE_PAGE_LIMIT_MAX_KB:
        raise ValueError(message)
    return limit
