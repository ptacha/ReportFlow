from __future__ import annotations

from copy import copy
from datetime import date, datetime
from typing import Any

import pandas as pd


def make_excel_cell_writer(worksheet, WriteOnlyCell, integer_styles, date_styles,
                           wrap_style, center_style, center_alignment, duplicate_fill):
    """Build a per-worksheet cell writer, preserving type formats and row shading."""
    def excel_cell(value: Any, column_index: int | None = None, *, highlighted: bool = False, row_fill: Any = None) -> Any:
        if column_index is not None and column_index in integer_styles:
            cell = WriteOnlyCell(worksheet, value=value)
            cell._style = copy(integer_styles[column_index]) if (highlighted or row_fill is not None) else integer_styles[column_index]
        elif column_index is not None and column_index in date_styles and isinstance(value, (date, datetime, pd.Timestamp)):
            cell_value = value.to_pydatetime() if isinstance(value, pd.Timestamp) else value
            cell = WriteOnlyCell(worksheet, value=cell_value)
            cell._style = copy(date_styles[column_index]) if (highlighted or row_fill is not None) else date_styles[column_index]
        elif isinstance(value, str):
            cell = WriteOnlyCell(worksheet, value=value)
            # Eingabedaten vom Typ Text bleiben Text. openpyxl interpretiert
            # Zeichenketten mit führendem "=" sonst als Excel-Formeln.
            cell.data_type = "s"
            cell._style = copy(wrap_style) if (highlighted or row_fill is not None) else wrap_style
        else:
            cell = WriteOnlyCell(worksheet, value=value)
            if cell.has_style:
                # Native Datums-/Zeitformate ohne explizites Anzeigeformat
                # beibehalten und nur die vertikale Ausrichtung ergänzen.
                cell.alignment = center_alignment
            else:
                cell._style = copy(center_style) if (highlighted or row_fill is not None) else center_style
        if row_fill is not None:
            cell.fill = row_fill
        elif highlighted and duplicate_fill is not None:
            cell.fill = duplicate_fill
        return cell
    return excel_cell
