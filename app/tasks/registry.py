from __future__ import annotations

from .append_tasks import HANDLERS as APPEND_HANDLERS
from .calculation_tasks import HANDLERS as CALCULATION_HANDLERS
from .column_concat_tasks import HANDLERS as COLUMN_CONCAT_HANDLERS
from .text_extraction_tasks import HANDLERS as TEXT_EXTRACTION_HANDLERS
from .consolidate_tasks import HANDLERS as CONSOLIDATE_HANDLERS
from .csv_tasks import HANDLERS as CSV_HANDLERS
from .csv_row_export_tasks import HANDLERS as CSV_ROW_EXPORT_HANDLERS
from .excel_input_tasks import HANDLERS as EXCEL_INPUT_HANDLERS
from .excel_tasks import HANDLERS as EXCEL_HANDLERS
from .file_tasks import HANDLERS as FILE_HANDLERS
from .join_tasks import HANDLERS as JOIN_HANDLERS
from .mdb_tasks import HANDLERS as MDB_HANDLERS
from .pdf_tasks import HANDLERS as PDF_HANDLERS
from .replacement_tasks import HANDLERS as REPLACEMENT_HANDLERS
from .row_transform_tasks import HANDLERS as ROW_TRANSFORM_HANDLERS
from .data_audit_tasks import HANDLERS as DATA_AUDIT_HANDLERS
from .type_conversion_tasks import HANDLERS as TYPE_CONVERSION_HANDLERS
from .xml_tasks import HANDLERS as XML_HANDLERS

TASK_GROUPS = {
    "file": FILE_HANDLERS,
    "pdf": PDF_HANDLERS,
    "ocr": {"ocr_text_search": "_ocr_text_search"},
    "xml": XML_HANDLERS,
    "mdb": MDB_HANDLERS,
    "csv": CSV_HANDLERS,
    "csv_row_output": CSV_ROW_EXPORT_HANDLERS,
    "excel_input": EXCEL_INPUT_HANDLERS,
    "calculation": CALCULATION_HANDLERS,
    "column_concat": COLUMN_CONCAT_HANDLERS,
    "text_extraction": TEXT_EXTRACTION_HANDLERS,
    "type_conversion": TYPE_CONVERSION_HANDLERS,
    "replacement": REPLACEMENT_HANDLERS,
    "row_transform": ROW_TRANSFORM_HANDLERS,
    "data_audit": DATA_AUDIT_HANDLERS,
    "join": JOIN_HANDLERS,
    "append": APPEND_HANDLERS,
    "consolidate": CONSOLIDATE_HANDLERS,
    "excel_output": EXCEL_HANDLERS,
    "table_processing": {"table_group": "_table_group", "csv_table_export": "_csv_table_export"},
}

TASK_HANDLER_NAMES: dict[str, str] = {}
for _group_name, _handlers in TASK_GROUPS.items():
    overlap = set(TASK_HANDLER_NAMES) & set(_handlers)
    if overlap:
        raise RuntimeError(f"Doppelte Task-Registrierung: {sorted(overlap)}")
    TASK_HANDLER_NAMES.update(_handlers)


def handler_name_for(step_type: str) -> str:
    try:
        return TASK_HANDLER_NAMES[str(step_type)]
    except KeyError as exc:
        raise KeyError(f"Unbekannter Aufgabentyp: {step_type}") from exc
