from __future__ import annotations

from pathlib import Path
from typing import Any

from ..system_columns import (
    ANZAHL_BARCODES, BARCODE_NR, BARCODE_TYP, BARCODE_VORHANDEN, BARCODE_WERT,
    DATEINAME, DATEINAME_OHNE_ENDUNG, FEHLERMELDUNG, LESESTATUS,
    SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD,
)
from ..zip_pdf_source import PdfSource


def barcode_result_row(
    path: PdfSource,
    *,
    page_count: int,
    page: int | None,
    present: bool,
    count: int,
    number: int | None,
    barcode_type: str = "",
    barcode_value: str = "",
    status: str,
    message: str = "",
    page_dimensions: dict[str, str | int] | None = None,
) -> dict[str, Any]:
    return {
        DATEINAME: path.name,
        DATEINAME_OHNE_ENDUNG: Path(path.name).stem,
        VOLLSTAENDIGER_PFAD: path.path,
        SEITENANZAHL: page_count,
        SEITE: page,
        BARCODE_VORHANDEN: present,
        ANZAHL_BARCODES: count,
        BARCODE_NR: number,
        BARCODE_TYP: barcode_type,
        BARCODE_WERT: barcode_value,
        LESESTATUS: status,
        FEHLERMELDUNG: message,
        **(page_dimensions or {}),
    }
