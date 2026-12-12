from __future__ import annotations

# Для предварительного просмотра Excel файл сначала считывается в память.
# Это исключает повторное обращение к исчезнувшему временному или сетевому пути.

from io import BytesIO
from itertools import islice
from pathlib import Path
from typing import Any


def read_excel_bytes(path: str | Path) -> bytes:
    source = Path(path)
    try:
        with source.open("rb") as handle:
            return handle.read()
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"Excel-Quelldatei ist nicht mehr verfügbar: {source}"
        ) from exc


def excel_engine_for_name(name: str | Path) -> str:
    suffix = Path(str(name)).suffix.lower()
    if suffix == ".xls":
        return "xlrd"
    if suffix == ".xlsx":
        return "openpyxl"
    raise ValueError(f"Nicht unterstützte Excel-Dateiendung: {suffix or '(keine)'}")


def read_excel_snapshot(path: str | Path, **kwargs: Any):
    import pandas as pd

    data = read_excel_bytes(path)
    return pd.read_excel(
        BytesIO(data),
        engine=excel_engine_for_name(path),
        **kwargs,
    )


def open_excel_snapshot(path: str | Path):
    import pandas as pd

    data = read_excel_bytes(path)
    return pd.ExcelFile(
        BytesIO(data),
        engine=excel_engine_for_name(path),
    )


def read_excel_source_frame(
    snapshot: Any, *, sheet_name: str | int = 0, header: int | None = 0,
    names: list[str] | None = None, nrows: int | None = None,
):
    """Read source-preview values without pandas replacing Excel errors with NaN.

    The supplied ExcelFile already owns an immutable in-memory snapshot. Native
    cell values match the import runtime, including error literals, booleans and
    datetimes; source_frame_as_text applies the shared text contract afterwards.
    """
    import pandas as pd

    if header not in {0, None}:
        raise ValueError("Die Quellvorschau unterstützt nur die erste Zeile oder keine Kopfzeile")
    selected = snapshot.sheet_names[sheet_name] if isinstance(sheet_name, int) else str(sheet_name)
    if snapshot.engine == "openpyxl":
        rows = iter(snapshot.book[selected].iter_rows(values_only=True))
    elif snapshot.engine == "xlrd":
        from .tasks.excel_input_runtime import _read_xls_row_values

        sheet = snapshot.book.sheet_by_name(selected)
        rows = (_read_xls_row_values(sheet, index, snapshot.book) for index in range(sheet.nrows))
    else:
        raise ValueError(f"Nicht unterstützter Excel-Leser: {snapshot.engine}")
    columns = list(next(rows, ())) if header == 0 else list(names or [])
    values = [list(row) for row in (rows if nrows is None else islice(rows, max(0, int(nrows))))]
    # Formatting alone may extend the worksheet far past its last data row.
    # Match the existing preview boundary without removing internal blank rows
    # or reading past the requested physical-row sample.
    while values and all(value is None or value == "" for value in values[-1]):
        values.pop()
    if names is not None:
        columns = list(names)
    width = max([len(columns), *(len(row) for row in values)], default=0)
    if header is None and names is None:
        columns = list(range(width))
    else:
        columns.extend([None] * (width - len(columns)))
    for row in values:
        row.extend([None] * (width - len(row)))
    return pd.DataFrame(values, columns=columns, dtype=object)


def read_excel_source_snapshot(path: str | Path, **kwargs: Any):
    with open_excel_snapshot(path) as snapshot:
        return read_excel_source_frame(snapshot, **kwargs)


def is_transient_excel_path(value: str | Path) -> bool:
    name = Path(str(value)).name
    lower = name.casefold()
    if lower.startswith("~$"):
        return True
    if lower.startswith(".~lock.") and lower.endswith("#"):
        return True
    if lower.startswith(".") and lower.endswith(".tmp.xlsx"):
        middle = lower[:-len(".tmp.xlsx")].rsplit(".", 1)[-1]
        if len(middle) >= 16 and all(char in "0123456789abcdef" for char in middle):
            return True
    return False
