from __future__ import annotations

from typing import Any

from ..core.execution import StepOutcome
from ..core.task_diagnostics import (
    diagnostic_value, describe_rows, require_visible_columns,
    require_consistent_consolidation_values,
)
from ..core.consolidation_settings import (
    key_transformations, unified_key_output_columns, validate_unified_key_roles,
    source_named_output_columns,
    validate_legacy_duplicate_rule,
)
from ..consolidation_value_types import resolve_output_types
from ..excel_outputs import excel_passthrough_specs
from ..disk_table import DiskTableRef, quote_identifier
from ..provenance import is_internal_provenance_column, provenance_columns, visible_columns
from ..system_columns import service_column_aliases, service_column_name
from ..texts_de import MSG_CONSOLIDATE_KEYS_REQUIRED, MSG_CONSOLIDATE_SOURCES_REQUIRED
from .join_runtime import _join_key_type


class ConsolidateTaskRuntimeMixin:
    def _multi_source_consolidate(self, step: dict[str, Any]) -> StepOutcome:
        stage_names: list[str] = []
        try:
            return self._multi_source_consolidate_impl(step, stage_names)
        finally:
            for table_name in reversed(stage_names):
                try:
                    self._store().drop(table_name)
                except Exception as exc:
                    self._log(f"Temporäre Konsolidierungstabelle konnte nicht entfernt werden: {table_name} ({exc})")

    def _multi_source_consolidate_impl(self, step: dict[str, Any], stage_names: list[str]) -> StepOutcome:
        inputs = step.get("inputs", {}) or {}
        source_items = [(str(name), str(reference)) for name, reference in inputs.items() if str(reference).strip()]
        distinct_references = list(dict.fromkeys(reference for _name, reference in source_items))
        if len(source_items) < 2 or len(distinct_references) != len(source_items):
            raise ValueError(MSG_CONSOLIDATE_SOURCES_REQUIRED)

        sources: list[tuple[str, DiskTableRef]] = []
        for input_name, _reference in source_items:
            sources.append((input_name, self._table_ref(step, input_name)))

        settings = step.get("settings", {}) or {}
        input_names = [input_name for input_name, _reference in source_items]
        key_mappings: list[dict[str, str]] = []
        for item in settings.get("keys", []) or []:
            if not isinstance(item, dict):
                continue
            mapping = {
                input_name: str(item.get(input_name, "") or "").strip()
                for input_name in input_names
            }
            if any(mapping.values()):
                key_mappings.append(mapping)

        if not key_mappings or any(
            not all(str(mapping.get(input_name, "")).strip() for input_name in input_names)
            for mapping in key_mappings
        ):
            raise ValueError(MSG_CONSOLIDATE_KEYS_REQUIRED)
        for input_name, source in sources:
            require_visible_columns(
                self, source, [mapping[input_name] for mapping in key_mappings],
                f"Konsolidierung mehrerer Tabellen über Schlüssel, Datenquelle {input_name}",
            )

        merge_key_columns = bool(settings.get("merge_key_columns", False))
        prefix_source_columns = bool(settings.get("prefix_source_columns", False))
        unified_key_names, _ = (
            unified_key_output_columns(key_mappings, input_names)
            if merge_key_columns else ([], set())
        )
        if merge_key_columns and not prefix_source_columns:
            validate_unified_key_roles(
                key_mappings, input_names,
                {name: visible_columns(source.columns) for name, source in sources},
            )
        key_data_columns = {
            column
            for mapping in key_mappings
            for column in mapping.values()
            if column
        }

        visible_union_columns: list[str] = []
        hidden_union_columns: list[str] = []
        named_fields: list[tuple[str, str, str]] = []
        if prefix_source_columns:
            _unified, named_fields = source_named_output_columns(
                settings,
                {name: visible_columns(source.columns) for name, source in sources},
                key_mappings,
            )
            visible_union_columns = [output for _name, _column, output in named_fields]
        else:
            for _input_name, source in sources:
                for column in visible_columns(source.columns):
                    text = str(column)
                    if text not in visible_union_columns:
                        visible_union_columns.append(text)
        for _input_name, source in sources:
            for column in provenance_columns(source.columns):
                text = str(column)
                if text not in hidden_union_columns:
                    hidden_union_columns.append(text)

        data_columns = [*visible_union_columns, *hidden_union_columns]
        used_names = {
            str(column).casefold()
            for _input_name, source in sources
            for column in [*source.columns, *source.physical_columns]
        }
        used_names.update(column.casefold() for column in [*data_columns, *unified_key_names])

        def internal_name(base: str) -> str:
            candidate = base
            suffix = 2
            while candidate.casefold() in used_names:
                candidate = f"{base}_{suffix}"
                suffix += 1
            used_names.add(candidate.casefold())
            return candidate

        source_order_column = internal_name("__reportflow_consolidate_source_order")
        row_order_column = internal_name("__reportflow_consolidate_row_order")
        source_label_column = internal_name("__reportflow_consolidate_source_label")
        missing_key_column = internal_name("__reportflow_consolidate_missing_key")
        key_aliases = [
            internal_name(f"__reportflow_consolidate_key_{index}")
            for index, _mapping in enumerate(key_mappings)
        ]
        key_type_aliases = [
            internal_name(f"__reportflow_consolidate_key_type_{index}")
            for index, _mapping in enumerate(key_mappings)
        ]
        data_type_aliases = {
            column: internal_name(f"__reportflow_consolidate_value_type_{index}")
            for index, column in enumerate(data_columns)
        }
        # Keep source key columns in the staging table for auditing and input
        # matching. Only the final output can collapse their different names.
        unified_aliases = (
            [internal_name(f"__reportflow_consolidate_raw_key_{index}")
             for index, _mapping in enumerate(key_mappings)]
            if merge_key_columns else []
        )
        unified_type_aliases = {
            alias: internal_name(f"__reportflow_consolidate_raw_key_type_{index}")
            for index, alias in enumerate(unified_aliases)
        }
        unified_key_by_name = dict(zip(unified_key_names, unified_aliases))
        if prefix_source_columns:
            # Each source owns its named fields. Internal provenance is carried
            # as before, and common mapped keys are emitted only once.
            output_columns = [*unified_key_names, *visible_union_columns, *hidden_union_columns]
        else:
            output_columns = (
                [column for column in data_columns
                 if column not in key_data_columns or column in unified_key_by_name]
                if merge_key_columns else list(data_columns)
            )
        named_fields_by_output = {
            output: (input_name, original)
            for input_name, original, output in named_fields
        }

        validate_legacy_duplicate_rule(settings)
        transformations = key_transformations(settings)
        key_scope = str(settings.get("key_scope", "all") or "all").lower()
        if key_scope not in {"all", "common"}:
            raise ValueError("Ungültiger Ergebnisumfang für die Konsolidierung")
        add_source_proof = bool(settings.get("add_source_proof_column", False))
        stage_name = self._store().new_name("consolidate_stage")
        stage_names.append(stage_name)
        stage_columns = [
            *data_columns, source_order_column, row_order_column, source_label_column,
            *key_aliases, *key_type_aliases, missing_key_column, *unified_aliases,
            *data_type_aliases.values(), *unified_type_aliases.values(),
        ]

        with self._store().connect() as connection:
            for source_index, (input_name, source) in enumerate(sources):
                data_select: list[str] = []
                value_type_select: list[str] = []
                for column in data_columns:
                    if column in named_fields_by_output:
                        owner, original_column = named_fields_by_output[column]
                        source_column = original_column if owner == input_name else ""
                    else:
                        source_column = column if column in source.columns else ""
                    raw_value = self._quoted_ref_column(source, source_column, "src") if source_column else "NULL"
                    data_select.append(f"+({raw_value}) AS {quote_identifier(column)}")
                    scalar_type = _join_key_type(source, source_column, raw_value, []) if source_column else "NULL"
                    value_type_select.append(
                        f"CASE WHEN VALUE_NON_EMPTY({raw_value}) THEN {scalar_type} END "
                        f"AS {quote_identifier(data_type_aliases[column])}"
                    )
                key_expressions = [
                    self._sql_key_expression(source, "src", mapping[input_name], transformations, exact_text=True)
                    for mapping in key_mappings
                ]
                key_type_expressions = [
                    _join_key_type(source, mapping[input_name], expression, transformations)
                    for mapping, expression in zip(key_mappings, key_expressions)
                ]
                key_select = [
                    f"+({expression}) AS {quote_identifier(alias)}"
                    for expression, alias in zip(key_expressions, key_aliases)
                ]
                key_type_select = [
                    f"{expression} AS {quote_identifier(alias)}"
                    for expression, alias in zip(key_type_expressions, key_type_aliases)
                ]
                missing_predicate = " OR ".join(
                    f"COALESCE(TRIM(CAST(({expression}) AS TEXT)), '') = ''"
                    for expression in key_expressions
                ) or "0"
                unified_select: list[str] = []
                unified_type_select: list[str] = []
                for mapping, alias in zip(key_mappings, unified_aliases):
                    raw_value = self._quoted_ref_column(source, mapping[input_name], "src")
                    scalar_type = _join_key_type(source, mapping[input_name], raw_value, [])
                    unified_select.append(f"+({raw_value}) AS {quote_identifier(alias)}")
                    unified_type_select.append(
                        f"CASE WHEN VALUE_NON_EMPTY({raw_value}) THEN {scalar_type} END "
                        f"AS {quote_identifier(unified_type_aliases[alias])}"
                    )
                missing_select = (
                    f"CASE WHEN {missing_predicate} "
                    f"THEN printf('{source_index}:%lld', src.rowid) ELSE '' END "
                    f"AS {quote_identifier(missing_key_column)}"
                )
                duplicate_group_clause = ", ".join([
                    *key_type_expressions, *(f"+({expression})" for expression in key_expressions),
                ])
                valid_key_predicate = " AND ".join(
                    f"COALESCE(TRIM(CAST(({expression}) AS TEXT)), '') <> ''"
                    for expression in key_expressions
                ) or "1=1"
                if duplicate_group_clause:
                    duplicate_query = (
                        f"SELECT COUNT(*) FROM (SELECT 1 FROM {quote_identifier(source.table_name)} AS src "
                        f"WHERE {valid_key_predicate} "
                        f"GROUP BY {duplicate_group_clause} HAVING COUNT(*) > 1)"
                    )
                    duplicate_row = connection.execute(duplicate_query).fetchone()
                    duplicate_groups = int(duplicate_row[0] if duplicate_row else 0)
                    if duplicate_groups:
                        key_parts = [*key_type_expressions, *key_expressions]
                        duplicate = connection.execute(
                            f"SELECT {', '.join(key_parts)} FROM {quote_identifier(source.table_name)} AS src "
                            f"WHERE {valid_key_predicate} GROUP BY {duplicate_group_clause} "
                            "HAVING COUNT(*) > 1 LIMIT 1"
                        ).fetchone()
                        predicate = " AND ".join(f"({part}) IS ?" for part in key_parts)
                        sample = describe_rows(
                            self, source, [mapping[input_name] for mapping in key_mappings],
                            predicate, tuple(duplicate), alias="src", rowid_expression="src.rowid", limit=2,
                        )
                        raise ValueError(
                            f"Doppelte Schlüssel in Datenquelle {source_index + 1}: {duplicate_groups} Gruppen. "
                            f"Beispiele: {sample}. "
                            "Bitte vor der Konsolidierung die Aufgabe 'Entfernung von Duplikaten' verwenden"
                        )
                source_label = self._source_display_sql(source, source_items[source_index][1], "src")
                select_sql = (
                    "SELECT "
                    + ", ".join([
                        *data_select,
                        f"{source_index} AS {quote_identifier(source_order_column)}",
                        f"src.rowid AS {quote_identifier(row_order_column)}",
                        f"{source_label} AS {quote_identifier(source_label_column)}",
                        *key_select,
                        *key_type_select,
                        missing_select,
                        *unified_select,
                        *value_type_select,
                        *unified_type_select,
                    ])
                    + f" FROM {quote_identifier(source.table_name)} AS src"
                )
                if source_index == 0:
                    connection.execute(f"CREATE TABLE {quote_identifier(stage_name)} AS {select_sql}")
                    physical_stage_columns = [
                        str(row[1])
                        for row in connection.execute(
                            f"PRAGMA table_info({quote_identifier(stage_name)})"
                        ).fetchall()
                    ]
                    self._store()._set_column_aliases(connection, stage_name, physical_stage_columns, stage_columns)
                else:
                    connection.execute(
                        f"INSERT INTO {quote_identifier(stage_name)} {select_sql}"
                    )

        stage = self._store().ref(stage_name)
        self._store().create_index(stage, [*key_type_aliases, *key_aliases, missing_key_column], "consolidate_keys")
        with self._store().connect() as connection:
            missing_row = connection.execute(
                f"SELECT COUNT(*) FROM {quote_identifier(stage.table_name)} "
                f"WHERE {self._quoted_ref_column(stage, missing_key_column)} <> ''"
            ).fetchone()
        missing_key_rows = int(missing_row[0] if missing_row else 0)
        if missing_key_rows:
            # In "all" mode incomplete keys stay as individual rows. In
            # "common" mode they cannot occur in every source and are excluded.
            missing_key_result = (
                "betroffene Datensätze wurden einzeln übernommen"
                if key_scope == "all"
                else "betroffene Datensätze wurden nach Regeln ausgeschlossen"
            )
            details = self._incomplete_key_details(
                stage, source_items, key_mappings, key_aliases,
                source_order_column, row_order_column, source_label_column,
                missing_key_column,
            )
            self._warn(
                f"Unvollständiger Konsolidierungsschlüssel in {missing_key_rows} Zeile(n) | "
                f"{details} | {missing_key_result}"
            )

        conflict_mode = str(settings.get("value_conflict", "first") or "first").strip().lower()
        if conflict_mode not in {"first", "last", "join_unique", "error"}:
            raise ValueError(
                "Gespeicherte Regel für Mehrfachwerte ist ungültig. Konsolidierungsaufgabe erneut konfigurieren"
            )
        non_key_columns = [
            column for column in data_columns
            if column not in key_data_columns and not is_internal_provenance_column(column)
        ]
        group_columns = [*key_type_aliases, *key_aliases, missing_key_column]
        group_clause = ", ".join(self._quoted_ref_column(stage, column) for column in group_columns)
        source_q = self._quoted_ref_column(stage, source_order_column)
        row_q = self._quoted_ref_column(stage, row_order_column)
        having_clause = f" HAVING COUNT(DISTINCT {source_q}) = {len(sources)}" if key_scope == "common" else ""

        if conflict_mode == "error" and non_key_columns and not prefix_source_columns:
            require_consistent_consolidation_values(
                self, stage, non_key_columns, data_type_aliases, group_columns,
                [mapping[input_names[0]] for mapping in key_mappings],
                group_clause=group_clause, rowid_expression=row_q,
                conflict_scope=(
                    f"COUNT(DISTINCT {source_q}) = {len(sources)} AND "
                    if key_scope == "common" else ""
                ),
            )

        separator_mode = str(settings.get("separator_mode", "linebreak") or "linebreak")
        separator = {
            "linebreak": "\n",
            "semicolon": "; ",
            "comma": ", ",
            "pipe": " | ",
            "custom": str(settings.get("custom_separator", "") or ""),
        }.get(separator_mode, "\n")
        separator_sql = separator.replace("'", "''")
        select_expressions: list[str] = []
        type_select_expressions: list[str] = []
        output_type_aliases: dict[str, str] = {}
        text_output_columns: set[str] = set()
        for column in output_columns:
            # In source-named mode a unified key is computed from raw key
            # aliases and has no physical staging column of its own.
            column_q = (
                quote_identifier(column)
                if prefix_source_columns and column in unified_key_by_name
                else self._quoted_ref_column(stage, column)
            )
            if column in named_fields_by_output:
                # Source-specific output columns never compete with other
                # sources, even when the original names are identical.
                expression = f"FIRST_NON_EMPTY({column_q}, {source_q}, {row_q})"
                winner_type = self._quoted_ref_column(stage, data_type_aliases[column])
                type_expression = f"FIRST_NON_EMPTY({winner_type}, {source_q}, {row_q})"
            elif column in unified_key_by_name:
                # Use the original value from the earliest matching source,
                # not the normalized comparison key (which may differ).
                raw_column = self._quoted_ref_column(stage, unified_key_by_name[column])
                expression = f"FIRST_NON_EMPTY({raw_column}, {source_q}, {row_q})"
                winner_type = self._quoted_ref_column(stage, unified_type_aliases[unified_key_by_name[column]])
                type_expression = f"FIRST_NON_EMPTY({winner_type}, {source_q}, {row_q})"
            elif (
                is_internal_provenance_column(column)
                or column in key_data_columns
                or conflict_mode in {"first", "error"}
            ):
                expression = f"FIRST_NON_EMPTY({column_q}, {source_q}, {row_q})"
                winner_type = self._quoted_ref_column(stage, data_type_aliases[column])
                type_expression = f"FIRST_NON_EMPTY({winner_type}, {source_q}, {row_q})"
            elif conflict_mode == "last":
                expression = f"LAST_NON_EMPTY({column_q}, {source_q}, {row_q})"
                winner_type = self._quoted_ref_column(stage, data_type_aliases[column])
                type_expression = f"LAST_NON_EMPTY({winner_type}, {source_q}, {row_q})"
            else:
                winner_type = self._quoted_ref_column(stage, data_type_aliases[column])
                expression = (
                    f"JOIN_UNIQUE_TYPED_ORDERED({column_q}, {winner_type}, {source_q}, {row_q}, '{separator_sql}')"
                )
                type_expression = "'text'"
                text_output_columns.add(column)
            select_expressions.append(f"{expression} AS {column_q}")
            type_alias = internal_name(f"__reportflow_consolidate_output_type_{len(output_type_aliases)}")
            output_type_aliases[column] = type_alias
            type_select_expressions.append(f"{type_expression} AS {quote_identifier(type_alias)}")
        if add_source_proof:
            proof_base = service_column_name("Datenquellen")
            proof_name = service_column_aliases(output_columns, [proof_base])[proof_base]
            proof_expr = f"JOIN_UNIQUE_ORDERED({self._quoted_ref_column(stage, source_label_column)}, {source_q}, {row_q}, '; ')"
            select_expressions.append(f"{proof_expr} AS {quote_identifier(proof_name)}")

        consolidate_columns = list(output_columns)
        sources_by_name = dict(sources)
        # A result column must never be coerced according to its first source.
        # Inspect the types of the actual chosen winners, not all candidates:
        # first/last may legitimately discard differently typed competing data.
        summaries = ", ".join(
            f"GROUP_CONCAT(DISTINCT {quote_identifier(alias)})"
            for alias in output_type_aliases.values()
        )
        with self._store().connect() as connection:
            actual_type_row = connection.execute(
                f"SELECT {summaries} FROM ("
                f"SELECT {', '.join(type_select_expressions)} "
                f"FROM {quote_identifier(stage.table_name)} "
                f"GROUP BY {group_clause}{having_clause})"
            ).fetchone()
        fallback_types: dict[str, list[str | None]] = {}
        for column in output_columns:
            if column in named_fields_by_output:
                origin_name, origin_column = named_fields_by_output[column]
                type_sources = (sources_by_name[origin_name].logical_types.get(origin_column),)
            elif column in unified_key_by_name:
                mapping = key_mappings[unified_key_names.index(column)]
                type_sources = (
                    source.logical_types.get(mapping[input_name])
                    for input_name, source in sources
                )
            else:
                type_sources = (
                    source.logical_types.get(column)
                    for _input_name, source in sources
                    if column in source.columns
                )
            fallback_types[column] = ["text"] if column in text_output_columns else list(type_sources)
        consolidate_logical_types = resolve_output_types(output_columns, actual_type_row, fallback_types)
        if add_source_proof:
            consolidate_columns.append(proof_name)
            consolidate_logical_types[proof_name] = "text"
        consolidate_display_formats: dict[str, str] = {}
        for column in output_columns:
            if column in text_output_columns:
                continue
            if column in named_fields_by_output:
                origin_name, origin_column = named_fields_by_output[column]
                fmt = sources_by_name[origin_name].display_formats.get(origin_column, "")
                formats = {fmt} if fmt else set()
            elif column in unified_key_by_name:
                mapping = key_mappings[unified_key_names.index(column)]
                formats = {
                    source.display_formats.get(mapping[input_name], "")
                    for input_name, source in sources
                    if source.display_formats.get(mapping[input_name], "")
                }
            else:
                formats = {
                    source.display_formats.get(column, "")
                    for _input_name, source in sources
                    if column in source.columns and source.display_formats.get(column, "")
                }
            if len(formats) == 1:
                consolidate_display_formats[column] = next(iter(formats))
        result = self._store().create_as_select(
            str(step.get("output") or "consolidated"),
            f"SELECT {', '.join(select_expressions)} "
            f"FROM {quote_identifier(stage.table_name)} "
            f"GROUP BY {group_clause}{having_clause} "
            f"ORDER BY MIN({source_q}), MIN({row_q})",
            logical_types=consolidate_logical_types,
            logical_columns=consolidate_columns,
            display_formats=consolidate_display_formats,
        )
        if not self.preview_mode and hasattr(self, '_balance_tables') and not self._balance_error:
            try:
                self._balance_consolidate_links(
                    result, stage, group_columns, source_order_column, row_order_column,
                    key_scope, len(sources), step, sources,
                )
            except Exception as audit_exc:
                self._balance_error = f'Konsolidierungsbilanz: {audit_exc}'
        source_rows = sum(source.row_count for _input_name, source in sources)
        included_rows = source_rows
        if key_scope == "common":
            # Only groups present in every input count towards merging. The
            # remaining source rows were excluded by the configured scope.
            with self._store().connect() as connection:
                row = connection.execute(
                    f"SELECT COALESCE(SUM(group_size), 0) FROM ("
                    f"SELECT COUNT(*) AS group_size FROM {quote_identifier(stage.table_name)} "
                    f"GROUP BY {group_clause} "
                    f"HAVING COUNT(DISTINCT {source_q}) = {len(sources)})"
                ).fetchone()
            included_rows = int(row[0] if row else 0)
        excluded_rows = source_rows - included_rows
        merged_rows = included_rows - result.row_count
        if merged_rows < 0 or excluded_rows < 0:
            raise ValueError("Konsolidierung: Inkonsistente Anzahl von Eingabe- und Ergebniszeilen")
        return StepOutcome(
            result,
            message=(
                f"Datenquellen: {len(sources)}; Eingabezeilen: {source_rows}; "
                f"zusammengeführt: {merged_rows}; "
                f"Nach Regeln ausgeschlossene Datensätze: {excluded_rows}; "
                f"Ergebniszeilen: {result.row_count}"
            ),
        )

    def _incomplete_key_details(
        self, stage: DiskTableRef, source_items: list[tuple[str, str]],
        key_mappings: list[dict[str, str]], key_aliases: list[str],
        source_order_column: str, row_order_column: str,
        source_label_column: str, missing_key_column: str,
    ) -> str:
        """Identify incomplete keys by input, sheet/name, column and input row.

        Row numbers refer to the current input table, not necessarily to a
        source document's original rows after filtering or other transforms.
        Only the first five affected row numbers per source are displayed.
        """
        q = lambda column: self._quoted_ref_column(stage, column)
        source_q, row_q = q(source_order_column), q(row_order_column)
        label_q, missing_q = q(source_label_column), q(missing_key_column)
        empty_key_sql = [
            f"SUM(CASE WHEN COALESCE(TRIM(CAST({q(alias)} AS TEXT)), '') = '' "
            "THEN 1 ELSE 0 END)" for alias in key_aliases
        ]
        with self._store().connect() as connection:
            groups = connection.execute(
                f"SELECT {source_q}, {label_q}, COUNT(*), {', '.join(empty_key_sql)} "
                f"FROM {quote_identifier(stage.table_name)} WHERE {missing_q} <> '' "
                f"GROUP BY {source_q}, {label_q} ORDER BY {source_q}, {label_q}"
            ).fetchall()
            # Number *all* rows first, not only rows with missing keys. Thus
            # the positions are always relative to the current input table.
            examples = connection.execute(
                f"WITH numbered AS ("
                f"SELECT {source_q} AS input_index, {label_q} AS source_label, "
                f"{missing_q} AS missing_key, "
                f"ROW_NUMBER() OVER (PARTITION BY {source_q} ORDER BY {row_q}) AS position "
                f"FROM {quote_identifier(stage.table_name)}), "
                f"affected AS ("
                f"SELECT input_index, source_label, position, "
                f"ROW_NUMBER() OVER (PARTITION BY input_index, source_label "
                f"ORDER BY position) AS example_index "
                f"FROM numbered WHERE missing_key <> '') "
                f"SELECT input_index, source_label, position FROM affected "
                f"WHERE example_index <= 5 ORDER BY input_index, source_label, position"
            ).fetchall()
        sample_rows: dict[tuple[int, str], list[int]] = {}
        for source_index, label, position in examples:
            sample_rows.setdefault((int(source_index), str(label)), []).append(int(position))
        # Excel export outputs are named after the saved worksheet, not the
        # internal result reference (e.g. "result__sheet_2").
        excel_sheet_labels = {
            str(spec["output"]): str(spec["sheet_name"])
            for producer in self.scenario.get("steps", []) or []
            if str(producer.get("type", "")) == "excel_export"
            for spec in excel_passthrough_specs(producer)
        }
        fragments: list[str] = []
        for group in groups:
            source_index, label, count, *missing_counts = group
            source_index = int(source_index)
            reference = source_items[source_index][1]
            fallback, _type = self._source_display_label(reference)
            # A real per-row source sheet takes precedence over fallback names.
            display_label = (
                excel_sheet_labels[reference]
                if reference in excel_sheet_labels and str(label) in {reference, fallback}
                else label
            )
            name = " ".join(str(display_label or reference).split())
            input_role = source_items[source_index][0]
            missing_columns = [
                f"{' '.join(key_mappings[index][input_role].split())} ({int(amount)})"
                for index, amount in enumerate(missing_counts) if amount
            ]
            positions = sample_rows.get((source_index, str(label)), [])
            row_text = ", ".join(str(position) for position in positions)
            if int(count) > len(positions):
                row_text += ", ..."
            fragments.append(
                f"Datenquelle {source_index + 1} ({name}): {count} Zeile(n), "
                f"Schlüsselspalte(n): {', '.join(missing_columns)}, "
                f"Zeile(n) der Eingabetabelle: {row_text}"
            )
        return " | ".join(fragments)
