from __future__ import annotations

from typing import Any

import pandas as pd

from ..core.data_audit import audit_frame, audit_text, normalize_audit_rule, validate_audit_settings
from ..core.execution import StepOutcome
from ..disk_table import quote_identifier


class DataAuditTaskRuntimeMixin:
    def _data_audit(self, step: dict[str, Any]) -> StepOutcome:
        settings = step.get("settings", {}) or {}
        errors = validate_audit_settings(settings)
        if errors:
            raise ValueError("Datenaudit: " + "; ".join(errors))
        source = self._table_ref(step)
        rules = [normalize_audit_rule(rule) for rule in settings["rules"]]
        result_column = str(settings["result_column"]).strip()
        if result_column.casefold() in {str(col).casefold() for col in source.columns}:
            raise ValueError(f"Datenaudit: Ergebnisspalte '{result_column}' ist bereits vorhanden")
        for rule in rules:
            self._require_ref_columns(source, [str(rule["column"])], "Datenaudit")

        # Frequency maps live on disk, even for millions of distinct values.
        # Every duplicate is flagged, including the very first occurrence.
        duplicate_columns = list(dict.fromkeys(
            str(rule["column"]) for rule in rules if rule["condition"] == "duplicate"
        ))
        count_tables: dict[str, str] = {}
        try:
            for column in duplicate_columns:
                counts = self._store().new_name("audit_duplicate_counts")
                count_tables[column] = counts
                with self._store().connect() as db:
                    db.execute(
                        f"CREATE TABLE {quote_identifier(counts)} "
                        "(value TEXT PRIMARY KEY, amount INTEGER NOT NULL) WITHOUT ROWID"
                    )
                for chunk in self._store().iter_chunks(source, columns=[column], chunk_size=self.chunk_size):
                    self._check_cancelled()
                    keys = [(text,) for text in (audit_text(item) for item in chunk[column]) if text.strip()]
                    if keys:
                        with self._store().connect() as db:
                            db.executemany(
                                f"INSERT INTO {quote_identifier(counts)} (value, amount) VALUES (?, 1) "
                                "ON CONFLICT(value) DO UPDATE SET amount = amount + 1",
                                keys,
                            )

            faulty = 0
            clean = 0

            def evaluate(chunk: pd.DataFrame, _offset: int) -> pd.DataFrame:
                nonlocal faulty, clean
                duplicates: dict[str, set[str]] = {}
                if count_tables:
                    with self._store().connect() as db:
                        for column, counts in count_tables.items():
                            keys = list({audit_text(item) for item in chunk[column] if audit_text(item).strip()})
                            found: set[str] = set()
                            for start in range(0, len(keys), 700):
                                group = keys[start:start + 700]
                                params = ", ".join("?" for _value in group)
                                found.update(str(row[0]) for row in db.execute(
                                    f"SELECT value FROM {quote_identifier(counts)} "
                                    f"WHERE amount > 1 AND value IN ({params})", group
                                ))
                            duplicates[column] = found
                audited = audit_frame(
                    chunk, rules, result_column, duplicates,
                    display_formats=source.display_formats,
                )
                failures = int(audited[result_column].str.len().gt(0).sum())
                faulty += failures
                clean += len(audited) - failures
                return audited

            logical_types = dict(source.logical_types)
            logical_types[result_column] = "text"
            result = self._transform_table_chunks(
                step, evaluate, label="audit", logical_types=logical_types,
                output_columns=[*source.columns, result_column],
            )
        finally:
            for table in count_tables.values():
                self._store().drop(table)

        if bool(settings.get("highlight_success", False)) or bool(settings.get("highlight_errors", True)):
            self._audit_highlight_columns[result.table_name] = (
                result_column,
                bool(settings.get("highlight_success", False)),
                bool(settings.get("highlight_errors", True)),
            )
        message = (
            f"Datenaudit: Geprüfte Zeilen: {source.row_count}; "
            f"Fehlerhafte Zeilen: {faulty}; Fehlerfreie Zeilen: {clean}"
        )
        self._log(message)
        return StepOutcome(result, message=message)
