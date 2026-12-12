"""Lazy, Qt-free dispatcher for the five import structure readers."""
from __future__ import annotations

from typing import Any, Callable


def discover_structure(
    snapshot: dict[str, Any], report_progress: Callable[[dict[str, Any]], None] | None = None,
    *, report_partial: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run only the requested format adapter inside its supervised child.

    The dispatcher performs no path probes or imports of other format readers.
    Each adapter owns its established parsing and sampling contract.
    """
    step_type = str(snapshot.get("step_type", ""))
    if step_type in {"csv_load", "csv_merge"}:
        from app.core.csv_structure_discovery import discover_csv_structure
        return discover_csv_structure(snapshot, report_progress)
    if step_type == "excel_load":
        from app.core.tabular_structure_discovery import discover_excel_structure
        return discover_excel_structure(snapshot, report_progress)
    if step_type == "mdb_load":
        from app.core.tabular_structure_discovery import discover_mdb_structure
        return discover_mdb_structure(snapshot, report_progress)
    if step_type == "xml_read":
        from app.core.xml_structure_discovery import discover_xml_structure
        if report_partial is not None:
            return discover_xml_structure(snapshot, report_progress, report_partial=report_partial)
        return discover_xml_structure(snapshot, report_progress)
    raise ValueError("Strukturerkennung unterstützt diesen Aufgabentyp nicht: " + (step_type or "<leer>"))
