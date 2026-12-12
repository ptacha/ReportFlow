from __future__ import annotations
from typing import Any, Iterable
from uuid import uuid4
from ..core.record_balance import BALANCE_LINK_PREFIX
from ..columns import unique_join_right_names
from ..core.execution import StepOutcome
from ..core.types import normalize_logical_type
from ..core.task_diagnostics import diagnostic_value, describe_rows, require_visible_columns
from ..disk_table import DiskTableRef, quote_identifier
from ..provenance import is_internal_provenance_column, provenance_columns, visible_columns
from ..texts_de import MSG_JOIN_KEYS_REQUIRED

def _join_private_column(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate.casefold() in used:
        candidate = f'{base}_{suffix}'
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def _join_key_type(ref: DiskTableRef, column: str, expression: str, transformations: Iterable[str]) -> str:
    # Every supported key transformation produces text. Without one, dates and
    # booleans keep their semantic types even though SQLite stores text/integers.
    if any(str(operation).strip() for operation in transformations):
        return "'text'"
    kind = normalize_logical_type(ref.logical_types.get(column))
    if kind in {'boolean', 'date', 'datetime'}:
        return f"'{kind}'"
    return f'TYPEOF({expression})'


def _require_sqlite_outer_join_support(join_type, version_info=None, version_text=None):
    kind = str(join_type or '').strip().upper().replace(' OUTER', '')
    if kind not in {'RIGHT', 'FULL'}:
        return
    import sqlite3
    version = tuple(version_info if version_info is not None else sqlite3.sqlite_version_info)
    if version < (3, 39, 0):
        shown = version_text or '.'.join((str(part) for part in version))
        raise RuntimeError(f'{kind} JOIN benötigt SQLite 3.39.0 oder neuer; installiert ist {shown}. Bitte Python/SQLite aktualisieren oder LEFT JOIN verwenden')

class JoinTaskRuntimeMixin:

    def _sql_key_expression(self, ref: DiskTableRef, alias: str, column: str, transformations: Iterable[str], *, exact_text: bool = False, trim_strings: bool = False) -> str:
        expression = self._quoted_ref_column(ref, column, alias)
        if trim_strings:
            raw_key_type = _join_key_type(ref, column, expression, [])
            expression = f"CASE WHEN ({raw_key_type}) = 'text' THEN TRIM({expression}) ELSE {expression} END"
        def as_text(value: str) -> str:
            return f'JOIN_KEY_TEXT({value})' if exact_text else f'CAST({value} AS TEXT)'

        for transformation in transformations:
            operation = str(transformation).strip().lower()
            if operation == 'to_string':
                expression = as_text(expression)
            elif operation == 'trim':
                expression = f"TRIM(COALESCE({as_text(expression)}, ''))"
            elif operation == 'uppercase':
                expression = f"UPPER_UNICODE(COALESCE({as_text(expression)}, ''))"
            elif operation == 'lowercase':
                expression = f'CASEFOLD({expression})'
            elif operation == 'remove_leading_zeros':
                expression = f"STRIP_LEADING_ZEROS(COALESCE({as_text(expression)}, ''))"
            elif operation == 'digits_only':
                expression = f'DIGITS_ONLY({expression})'
            elif operation:
                raise ValueError('Gespeicherte Vereinheitlichung der Schlüsselwerte ist ungültig. Aufgabe erneut konfigurieren')
        return expression

    def _data_join(self, step: dict[str, Any]) -> StepOutcome:
        stage_names: list[str] = []
        try:
            return self._data_join_impl(step, stage_names)
        finally:
            for table_name in reversed(stage_names):
                try:
                    self._store().drop(table_name)
                except Exception as exc:
                    self._log(f"Temporäre JOIN-Tabelle konnte nicht entfernt werden: {table_name} ({exc})")

    def _data_join_impl(self, step: dict[str, Any], stage_names: list[str]) -> StepOutcome:
        left = self._table_ref(step, 'left')
        right = self._table_ref(step, 'right')
        settings = step.get('settings', {})
        keys = settings.get('keys', [])
        if not keys:
            raise ValueError(MSG_JOIN_KEYS_REQUIRED)
        multiple = str(settings.get('multiple_matches', 'expand'))
        if multiple not in {'expand', 'first', 'last', 'error'}:
            raise ValueError('Gespeicherte Einstellung für mehrere Treffer ist ungültig. Auswahl erneut festlegen')
        used_names = {
            str(column).casefold()
            for ref in (left, right)
            for column in [*ref.columns, *ref.physical_columns]
        }
        left_key_aliases: list[str] = []
        right_key_aliases: list[str] = []
        left_type_aliases: list[str] = []
        right_type_aliases: list[str] = []
        left_key_exprs: list[str] = []
        right_key_exprs: list[str] = []
        for index, key in enumerate(keys):
            left_column = str(key.get('left_column', ''))
            right_column = str(key.get('right_column', ''))
            require_visible_columns(self, left, [left_column], 'Verknüpfung der Haupttabelle')
            require_visible_columns(self, right, [right_column], 'Verknüpfung der Hilfstabelle')
            left_alias = _join_private_column(f'__reportflow_join_left_{index}', used_names)
            right_alias = _join_private_column(f'__reportflow_join_right_{index}', used_names)
            left_type = _join_private_column(f'__reportflow_join_left_type_{index}', used_names)
            right_type = _join_private_column(f'__reportflow_join_right_type_{index}', used_names)
            left_key_aliases.append(left_alias)
            right_key_aliases.append(right_alias)
            left_type_aliases.append(left_type)
            right_type_aliases.append(right_type)
            for ref, column, operations, value_alias, type_alias, expressions in (
                (left, left_column, key.get('left_transformations', []), left_alias, left_type, left_key_exprs),
                (right, right_column, key.get('right_transformations', []), right_alias, right_type, right_key_exprs),
            ):
                operations = list(operations)
                expression = self._sql_key_expression(
                    ref, 'src', column, operations, exact_text=True,
                    trim_strings=bool(settings.get('trim_strings', False)),
                )
                # Unary plus is a SQLite no-op which removes declared affinity.
                # Materialize it here so indexed JOIN and GROUP BY compare the
                # same unchanged values without coercing text such as '00123'.
                expressions.append(f'+({expression}) AS {quote_identifier(value_alias)}')
                expressions.append(f'{_join_key_type(ref, column, expression, operations)} AS {quote_identifier(type_alias)}')
        audit_links = not self.preview_mode and hasattr(self, '_balance_tables') and not self._balance_error
        audit_left = _join_private_column(f'{BALANCE_LINK_PREFIX}L_{uuid4().hex[:12]}', used_names)
        audit_right = _join_private_column(f'{BALANCE_LINK_PREFIX}R_{uuid4().hex[:12]}', used_names)
        right_order = _join_private_column('__reportflow_join_order', used_names)
        rank_column = _join_private_column('__reportflow_join_rank', used_names)
        left_audit_select = f', src.rowid AS {quote_identifier(audit_left)}' if audit_links else ''
        right_audit_select = f', src.rowid AS {quote_identifier(audit_right)}' if audit_links else ''
        left_stage = self._store().create_as_select('join_left_stage', f"SELECT src.*{left_audit_select}, {', '.join(left_key_exprs)} FROM {quote_identifier(left.table_name)} AS src", logical_types=left.logical_types, logical_columns=[*left.columns, *([audit_left] if audit_links else []), *[column for pair in zip(left_key_aliases, left_type_aliases) for column in pair]], display_formats=left.display_formats)
        stage_names.append(left_stage.table_name)
        right_stage = self._store().create_as_select('join_right_stage', f"SELECT src.*{right_audit_select}, ROW_NUMBER() OVER () AS {quote_identifier(right_order)}, {', '.join(right_key_exprs)} FROM {quote_identifier(right.table_name)} AS src", logical_types=right.logical_types, logical_columns=[*right.columns, *([audit_right] if audit_links else []), right_order, *[column for pair in zip(right_key_aliases, right_type_aliases) for column in pair]], display_formats=right.display_formats)
        stage_names.append(right_stage.table_name)
        # Die normalisierten JOIN-Schlüssel werden einmal materialisiert und indiziert.
        # Dadurch bleiben JOIN und EXISTS-Prüfungen auch bei großen Tabellen annähernd linear.
        self._store().create_index(left_stage, [*left_type_aliases, *left_key_aliases], 'join_left_keys')
        self._store().create_index(right_stage, [*right_type_aliases, *right_key_aliases], 'join_right_keys')
        left_valid_parts = [f"COALESCE(TRIM(CAST(l.{quote_identifier(alias)} AS TEXT)), '') <> ''" for alias in left_key_aliases]
        right_valid_parts = [f"COALESCE(TRIM(CAST(r.{quote_identifier(alias)} AS TEXT)), '') <> ''" for alias in right_key_aliases]
        left_valid = ' AND '.join(left_valid_parts) or '1=1'
        right_valid = ' AND '.join(right_valid_parts) or '1=1'
        key_equal = ' AND '.join(('l' + '.' + quote_identifier(lk) + ' IS r' + '.' + quote_identifier(rk) for lk, rk in zip([*left_type_aliases, *left_key_aliases], [*right_type_aliases, *right_key_aliases])))
        left_condition = f'({left_valid}) AND ({right_valid}) AND ({key_equal})'
        if multiple != 'expand':
            group_cols = ', '.join((quote_identifier(column) for column in [*right_type_aliases, *right_key_aliases]))
            right_valid_stage = ' AND '.join((f"COALESCE(TRIM(CAST({quote_identifier(alias)} AS TEXT)), '') <> ''" for alias in right_key_aliases)) or '1=1'
            with self._store().connect() as connection:
                duplicate_row = connection.execute(f'SELECT COALESCE(SUM(cnt), 0) FROM (SELECT COUNT(*) AS cnt FROM {quote_identifier(right_stage.table_name)} WHERE {right_valid_stage} GROUP BY {group_cols} HAVING COUNT(*) > 1)').fetchone()
            duplicate_count = int(duplicate_row[0] if duplicate_row else 0)
            if duplicate_count:
                if multiple == 'error':
                    group_fields = [*right_type_aliases, *right_key_aliases]
                    with self._store().connect() as connection:
                        groups = connection.execute(
                            f"SELECT {group_cols} FROM {quote_identifier(right_stage.table_name)} "
                            f"WHERE {right_valid_stage} GROUP BY {group_cols} HAVING COUNT(*) > 1 LIMIT 3"
                        ).fetchall()
                    samples = []
                    original_keys = list(dict.fromkeys(str(key["right_column"]) for key in keys))
                    for group in groups:
                        predicate = " AND ".join(
                            f"{self._quoted_ref_column(right_stage, column)} IS ?" for column in group_fields
                        )
                        compared = ", ".join(
                            f"{diagnostic_value(key['right_column'])}={diagnostic_value(value)}"
                            for key, value in zip(keys, group[len(right_type_aliases):])
                        )
                        sample = describe_rows(
                            self, right_stage, original_keys, predicate, tuple(group),
                            rowid_expression=self._quoted_ref_column(right_stage, right_order), limit=2,
                        )
                        samples.append(f"Vergleichsschlüssel [{compared}]: {sample}")
                    raise ValueError(
                        f"Doppelte Schlüssel in der Hilfstabelle gefunden: {duplicate_count}. "
                        + " | ".join(samples)
                        + ". Schlüsselwerte korrigieren oder die Regel für mehrere Treffer "
                        "auf \"Erster Treffer\", \"Letzter Treffer\" oder \"Alle Treffer\" umstellen"
                    )
                if multiple not in {'first', 'last'}:
                    raise ValueError('Gespeicherte Einstellung für mehrere Treffer ist ungültig. Auswahl erneut festlegen')
                direction = 'ASC' if multiple == 'first' else 'DESC'
                all_right = ', '.join((self._quoted_ref_column(right_stage, column) for column in right_stage.columns))
                right_stage = self._store().create_as_select('join_right_unique', f'SELECT {all_right} FROM (SELECT {all_right}, CASE WHEN {right_valid_stage} THEN ROW_NUMBER() OVER (PARTITION BY {group_cols} ORDER BY {quote_identifier(right_order)} {direction}) ELSE 1 END AS {quote_identifier(rank_column)} FROM {quote_identifier(right_stage.table_name)}) WHERE {quote_identifier(rank_column)} = 1', logical_types=right_stage.logical_types, logical_columns=list(right_stage.columns), display_formats=right_stage.display_formats)
                stage_names.append(right_stage.table_name)
                self._store().create_index(right_stage, [*right_type_aliases, *right_key_aliases], 'join_right_unique_keys')
        left_mode = str(settings.get('left_columns_mode') or ('selected' if settings.get('left_columns') else 'all'))
        left_columns = [
            str(value) for value in settings.get('left_columns', [])
            if str(value) and not is_internal_provenance_column(value)
        ]
        if left_mode == 'all':
            selected_left = visible_columns(left.columns)
        elif left_mode == 'selected':
            if not left_columns:
                raise ValueError('Für die Haupttabelle mindestens eine Ausgabespalte auswählen')
            self._require_ref_columns(left, left_columns, 'Auswahl der Spalten aus der Haupttabelle')
            selected_left = list(dict.fromkeys(left_columns))
        else:
            raise ValueError('Ungültige Spaltenauswahl für die Haupttabelle')
        selected_left.extend(
            column for column in provenance_columns(left.columns)
            if column not in selected_left
        )
        right_mode = str(settings.get('right_columns_mode') or ('selected' if settings.get('right_columns') else 'all'))
        right_columns = [
            str(value) for value in settings.get('right_columns', [])
            if str(value) and not is_internal_provenance_column(value)
        ]
        if right_mode == 'all':
            selected_right = visible_columns(right.columns)
        elif right_mode == 'selected':
            if not right_columns:
                raise ValueError('Für die Hilfstabelle mindestens eine Ausgabespalte auswählen')
            self._require_ref_columns(right, right_columns, 'Auswahl der Spalten aus der Hilfstabelle')
            selected_right = list(dict.fromkeys(right_columns))
        else:
            raise ValueError('Ungültige Spaltenauswahl für die Hilfstabelle')
        selected_right.extend(
            column for column in provenance_columns(right.columns)
            if column not in selected_right
        )
        suffix = str(settings.get('right_suffix', '') or '_right')
        conflict_action = str(settings.get('name_conflict_action', 'suffix') or 'suffix')
        conflicts = [
            column for column in selected_right
            if column in selected_left and not is_internal_provenance_column(column)
        ]
        if conflicts and conflict_action == 'error':
            raise ValueError('Gleiche Spaltennamen in Haupt- und Hilfstabelle: ' + ', '.join(conflicts))
        if conflict_action not in {'suffix', 'error'}:
            raise ValueError('Ungültige Einstellung für gleiche Spaltennamen')
        right_name_map = unique_join_right_names(selected_left, selected_right, suffix)
        left_select = [self._quoted_ref_column(left_stage, column, 'l') + ' AS ' + quote_identifier(column) for column in selected_left]
        right_select = [self._quoted_ref_column(right_stage, column, 'r') + ' AS ' + quote_identifier(right_name_map.get(column, column)) for column in selected_right]
        join_type = str(settings.get('join_type', 'left'))
        _require_sqlite_outer_join_support(join_type)
        join_sql = {'left': 'LEFT JOIN', 'inner': 'INNER JOIN', 'right': 'RIGHT JOIN', 'outer': 'FULL OUTER JOIN'}.get(join_type)
        if not join_sql:
            raise ValueError('Gespeicherter Verknüpfungstyp ist ungültig. Verknüpfungstyp erneut auswählen')
        join_logical_types = {column: left.logical_types[column] for column in selected_left if column in left.logical_types}
        for source_column in selected_right:
            logical_type = right.logical_types.get(source_column)
            if logical_type:
                join_logical_types[right_name_map.get(source_column, source_column)] = logical_type
        join_display_formats = {column: left.display_formats[column] for column in selected_left if column in left.display_formats}
        for source_column in selected_right:
            display_format = right.display_formats.get(source_column)
            if display_format:
                join_display_formats[right_name_map.get(source_column, source_column)] = display_format
        audit_select = (
            [f'l.{quote_identifier(audit_left)} AS {quote_identifier(audit_left)}',
             f'r.{quote_identifier(audit_right)} AS {quote_identifier(audit_right)}']
            if audit_links else []
        )
        result = self._store().create_as_select(str(step.get('output') or 'joined'), f"SELECT {', '.join([*left_select, *right_select, *audit_select])} FROM {quote_identifier(left_stage.table_name)} AS l {join_sql} {quote_identifier(right_stage.table_name)} AS r ON {left_condition}", logical_types=join_logical_types, logical_columns=[*selected_left, *[right_name_map.get(column, column) for column in selected_right], *([audit_left, audit_right] if audit_links else [])], display_formats=join_display_formats)
        if audit_links:
            try:
                allowed = self._balance_join_allowed(
                    left, right, left_stage, right_stage, audit_left,
                    audit_right, left_condition, join_type, multiple,
                )
                self._balance_pending_links[result.table_name] = {
                    'type': 'join', 'columns': [audit_left, audit_right],
                    'allowed': allowed,
                }
            except Exception as audit_exc:
                self._balance_error = f'JOIN-Bilanz: {audit_exc}'
        with self._store().connect() as connection:
            matched_row = connection.execute(f'SELECT COUNT(*) FROM {quote_identifier(left_stage.table_name)} AS l WHERE EXISTS (SELECT 1 FROM {quote_identifier(right_stage.table_name)} AS r WHERE {left_condition})').fetchone()
        matched_count = int(matched_row[0] if matched_row else 0)
        match_percent = 100.0 if left.row_count == 0 else matched_count / left.row_count * 100.0
        unmatched_count = left.row_count - matched_count
        if unmatched_count:
            self._warn(f'Keine Übereinstimmung gefunden für {unmatched_count} Zeilen; Übereinstimmung {match_percent:.2f}%')
        extras: dict[str, Any] = {}
        unmatched_output = str(settings.get('unmatched_output', '')).strip()
        if unmatched_output:
            left_cols = ', '.join((self._quoted_ref_column(left_stage, column, 'l') for column in left.columns))
            extras[unmatched_output] = self._store().create_as_select(unmatched_output, f'SELECT {left_cols} FROM {quote_identifier(left_stage.table_name)} AS l WHERE NOT EXISTS (SELECT 1 FROM {quote_identifier(right_stage.table_name)} AS r WHERE {left_condition})', logical_types=left.logical_types, logical_columns=list(left.columns), display_formats=left.display_formats)
        right_unmatched_output = str(settings.get('right_unmatched_output', '')).strip()
        if right_unmatched_output:
            reverse_condition = left_condition
            right_cols = ', '.join((self._quoted_ref_column(right_stage, column, 'r') for column in right.columns))
            extras[right_unmatched_output] = self._store().create_as_select(right_unmatched_output, f'SELECT {right_cols} FROM {quote_identifier(right_stage.table_name)} AS r WHERE NOT EXISTS (SELECT 1 FROM {quote_identifier(left_stage.table_name)} AS l WHERE {reverse_condition})', logical_types=right.logical_types, logical_columns=list(right.columns), display_formats=right.display_formats)
        return StepOutcome(result, extras, f'Übereinstimmung: {match_percent:.2f}%')
