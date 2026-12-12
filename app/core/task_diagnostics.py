
"""Bounded, public source coordinates for task configuration and data errors."""
from __future__ import annotations

import json
from typing import Any

from ..disk_table import quote_identifier
from ..provenance import (
    PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW, PROVENANCE_SOURCE_SHEET,
    provenance_columns, visible_columns,
)
from .types import is_missing_scalar


def diagnostic_value(value: Any) -> str:
    text = "" if is_missing_scalar(value) else str(value)
    if len(text) > 120:
        text = text[:117] + "..."
    return json.dumps(text, ensure_ascii=False)


def format_row_context(record: dict[str, Any], input_row: int | None = None) -> str:
    parts = []
    if input_row is not None:
        parts.append(f"Eingabezeile {input_row}")
    filename = record.get(PROVENANCE_SOURCE_FILE)
    if not is_missing_scalar(filename) and str(filename).strip():
        parts.append(f"Quelldatei {diagnostic_value(filename)}")
    row = record.get(PROVENANCE_SOURCE_ROW)
    if not is_missing_scalar(row):
        parts.append(f"Quellzeile {int(row)}")
    sheet = record.get(PROVENANCE_SOURCE_SHEET)
    if not is_missing_scalar(sheet) and str(sheet).strip():
        parts.append(f"Tabellenblatt {diagnostic_value(sheet)}")
    return ", ".join(parts)


def require_visible_columns(runner: Any, ref: Any, columns: list[str], context: str) -> None:
    missing = [str(column) for column in columns if str(column) not in ref.columns]
    if not missing:
        return
    frame = ref.head(1)
    location = format_row_context(
        {column: frame[column].iloc[0] for column in frame.columns} if len(frame) else {}
    )
    available = ", ".join(visible_columns(ref.columns)) or "(keine Spalten)"
    detail = f" ({location})" if location else ""
    raise ValueError(
        f"{context}{detail}: Fehlende Spalten: {', '.join(missing)}. "
        f"Verfügbar: {available}. Spaltenauswahl oder Quelldatei prüfen"
    )


def describe_rows(
    runner: Any, ref: Any, columns: list[str], where: str, params: tuple = (),
    *, alias: str = "", rowid_expression: str = "rowid", limit: int = 3,
    group_by: list[str] | None = None, type_column: str = "",
) -> str:
    selected = list(dict.fromkeys([*columns, *provenance_columns(ref.columns), *([type_column] if type_column else [])]))
    expressions = [runner._quoted_ref_column(ref, column, alias) for column in selected]
    sql = (
        f"SELECT {rowid_expression}, {', '.join(expressions)} "
        f"FROM {quote_identifier(ref.table_name)}"
        + (f" AS {alias}" if alias else "")
        + f" WHERE {where}"
        + (" GROUP BY " + ", ".join(runner._quoted_ref_column(ref, column, alias) for column in group_by) if group_by else "")
        + f" ORDER BY {rowid_expression} LIMIT {int(limit)}"
    )
    with runner._store().connect() as connection:
        rows = connection.execute(sql, params).fetchall()
    examples = []
    for input_row, *values in rows:
        record = dict(zip(selected, values))
        fields = ", ".join(
            f"{diagnostic_value(column)}={diagnostic_value(record[column])}" for column in columns
        )
        if type_column:
            fields += f", Datentyp {diagnostic_value(record[type_column])}"
        examples.append(f"[{fields}] ({format_row_context(record, int(input_row))})")
    return "; ".join(examples)


def require_consistent_consolidation_values(
    runner: Any, stage: Any, columns: list[str], data_type_aliases: dict[str, str],
    group_columns: list[str], key_names: list[str], *,
    group_clause: str, conflict_scope: str, rowid_expression: str,
) -> None:
    """Reject conflicting values with bounded examples from the staged sources."""
    conflict_checks = " OR ".join(
        f"DISTINCT_NON_EMPTY_TYPED_COUNT({runner._quoted_ref_column(stage, column)}, "
        f"{runner._quoted_ref_column(stage, data_type_aliases[column])}) > 1"
        for column in columns
    )
    with runner._store().connect() as connection:
        conflict_row = connection.execute(
            f"SELECT COUNT(*) FROM ("
            f"SELECT 1 FROM {quote_identifier(stage.table_name)} "
            f"GROUP BY {group_clause} HAVING {conflict_scope}({conflict_checks})"
            f")"
        ).fetchone()
    conflicting_groups = int(conflict_row[0] if conflict_row else 0)
    if conflicting_groups:
        examples = []
        for column in columns:
            check = (
                f"DISTINCT_NON_EMPTY_TYPED_COUNT({runner._quoted_ref_column(stage, column)}, "
                f"{runner._quoted_ref_column(stage, data_type_aliases[column])}) > 1"
            )
            with runner._store().connect() as connection:
                group = connection.execute(
                    f"SELECT {group_clause} FROM {quote_identifier(stage.table_name)} "
                    f"GROUP BY {group_clause} HAVING {conflict_scope}({check}) LIMIT 1"
                ).fetchone()
            if group is None:
                continue
            predicate = " AND ".join(
                f"{runner._quoted_ref_column(stage, name)} IS ?" for name in group_columns
            )
            predicate += f" AND VALUE_NON_EMPTY({runner._quoted_ref_column(stage, column)})"
            key_text = ", ".join(
                f"{diagnostic_value(name)}={diagnostic_value(value)}"
                for name, value in zip(key_names, group[len(key_names):])
            )
            sample = describe_rows(
                runner, stage, [column], predicate, tuple(group),
                rowid_expression=rowid_expression, limit=3,
                group_by=[column, data_type_aliases[column]], type_column=data_type_aliases[column],
            )
            examples.append(
                f"Spalte {diagnostic_value(column)}, Schlüssel [{key_text}]: {sample}"
            )
            if len(examples) >= 3:
                break
        raise ValueError(
            f"Unterschiedliche nicht leere Werte in {conflicting_groups} Schlüsselgruppen gefunden. "
            + " | ".join(examples)
            + ". Regel für Mehrfachwerte ändern oder Quelldaten prüfen"
        )
