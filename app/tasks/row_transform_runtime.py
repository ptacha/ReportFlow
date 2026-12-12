from __future__ import annotations
from typing import Any
import pandas as pd
from ..core.execution import StepOutcome
from ..disk_table import DiskTableRef, quote_identifier
from ..core.types import coerce_series_to_logical_type, logical_type_for_conversion, normalize_logical_type, value_compatible_with_type
from ..core.numeric_comparison import exact_numeric, numeric_filter_mask
from ..core.filter_comparison import LENGTH_OPERATORS, boolean_filter_values, date_filter_mask, is_date_filter, length_filter_bounds, numeric_filter_values, validate_filter_condition
from ..date_formatting import format_datetime_value
from ..provenance import visible_columns
from ..texts_de import MSG_SORT_COLUMN_REQUIRED, TYPE_LABELS

class RowTransformTaskRuntimeMixin:

    def _apply_value_rules(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get('settings', {}) or {}
        rules = list(settings.get('rules', []))
        source = self._table_ref(step)
        for rule in rules:
            self._require_ref_columns(source, [str(rule.get('column', ''))], 'Wertbereinigung')
        logical_types = dict(source.logical_types)
        text_operations = {'to_string', 'trim', 'collapse_spaces', 'uppercase', 'lowercase', 'remove_leading_zeros', 'digits_only', 'remove_line_breaks'}
        for rule in rules:
            column = str(rule.get('column', ''))
            kind = normalize_logical_type(logical_types.get(column, ''))
            for operation in rule.get('operations', []):
                op = str(operation).lower()
                converted_kind = logical_type_for_conversion(op)
                if converted_kind:
                    kind = converted_kind
                elif op in text_operations:
                    kind = 'text'
            replacements = rule.get('replace', {}) or {}
            replacement_values = list(replacements.values()) if isinstance(replacements, dict) else []
            if 'fill_empty' in rule:
                replacement_values.append(rule.get('fill_empty'))
            if kind and any((not value_compatible_with_type(value, kind) for value in replacement_values)):
                kind = 'text'
            if kind:
                logical_types[column] = kind

        def transform(frame: pd.DataFrame, _offset: int) -> pd.DataFrame:
            frame = frame.copy()
            for rule in rules:
                column = str(rule.get('column', ''))
                series = frame[column]
                for operation in rule.get('operations', []):
                    op = str(operation).lower()
                    if op == 'to_string':
                        series = coerce_series_to_logical_type(series, 'text')
                    elif op == 'trim':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.strip()
                    elif op == 'collapse_spaces':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.replace('\\s+', ' ', regex=True).str.strip()
                    elif op == 'uppercase':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.upper()
                    elif op == 'lowercase':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.lower()
                    elif op == 'remove_leading_zeros':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.lstrip('0')
                    elif op == 'digits_only':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.replace('\\D+', '', regex=True)
                    elif op == 'remove_line_breaks':
                        series = coerce_series_to_logical_type(series, 'text').fillna('').str.replace('[\\r\\n]+', ' ', regex=True)
                    elif op in {'to_integer', 'to_float', 'to_date', 'to_datetime', 'to_boolean'}:
                        target_kind = logical_type_for_conversion(op)
                        date_format = str(settings.get('source_date_format', settings.get('date_format_mode', '%d.%m.%Y')) or '%d.%m.%Y')
                        if op == 'to_datetime':
                            source_time_format = str(settings.get('source_time_format', settings.get('time_format', '%H:%M:%S')) or '%H:%M:%S')
                            date_format = f'{date_format} {source_time_format}'
                        series = coerce_series_to_logical_type(series, target_kind, decimal_separator=str(settings.get('decimal_separator', ',') or ','), thousands_separator=str(settings.get('thousands_separator', '') or ''), date_format=date_format if op in {'to_date', 'to_datetime'} else '', integer_decimal_action=str(settings.get('integer_decimal_action', 'error') or 'error'), errors='raise' if str(settings.get('conversion_error_mode', 'error')) == 'error' else 'coerce')
                    elif op:
                        raise ValueError('Gespeicherte Textoperation ist ungültig. Aufgabe erneut konfigurieren')
                replacements = rule.get('replace', {})
                final_kind = normalize_logical_type(logical_types.get(column, ''))
                if final_kind == 'text' and str(series.dtype) != 'string':
                    series = series.astype(object)
                if replacements:
                    series = series.replace(replacements)
                if 'fill_empty' in rule:
                    empty = series.isna() | series.astype(str).str.strip().eq('')
                    series = series.where(~empty, rule.get('fill_empty'))
                if final_kind == 'text':
                    series = coerce_series_to_logical_type(series, 'text')
                frame[column] = series
            return frame
        return self._transform_table_chunks(step, transform, label='values', logical_types=logical_types)

    def _filter_rows(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get('settings', {})
        conditions = settings.get('conditions', [])
        if not conditions:
            return self._store().copy(self._table_ref(step), str(step.get('output') or 'filtered'))
        source = self._table_ref(step)
        for condition in conditions:
            self._require_ref_columns(source, [str(condition.get('column', ''))], 'Filterung')
            logical_type = source.logical_types.get(str(condition.get('column', '')), '')
            validate_filter_condition(condition, logical_type)
        before = source.row_count

        def transform(frame: pd.DataFrame, _offset: int) -> pd.DataFrame:
            default_case_sensitive = bool(settings.get('case_sensitive', False))
            masks = [self._condition_mask(frame, condition, default_case_sensitive, source.logical_types, source.display_formats).fillna(False).astype(bool) for condition in conditions]
            logic = str(settings.get('logic', 'and')).lower()
            combined = masks[0]
            for mask in masks[1:]:
                combined = combined & mask if logic == 'and' else combined | mask
            if not settings.get('keep_matches', True):
                combined = ~combined
            return frame.loc[combined].copy().reset_index(drop=True)
        result = self._transform_table_chunks(step, transform, label='filter')
        self._log(f'Filterung: vorherige Zeilen {before}, verbleibend {result.row_count}')
        return result

    def _condition_mask(self, frame: pd.DataFrame, condition: dict[str, Any], default_case_sensitive: bool=False,
                        logical_types: dict[str, str] | None = None, display_formats: dict[str, str] | None = None) -> pd.Series:
        column = str(condition.get('column', ''))
        self._require_columns(frame, [column], 'Filterung')
        operator = str(condition.get('operator', 'equals')).lower()
        value = condition.get('value')
        value2 = condition.get('value2')
        series = frame[column]
        logical_type = (logical_types or {}).get(column, '')
        if not logical_type and pd.api.types.is_datetime64_any_dtype(series.dtype):
            logical_type = 'datetime'
        validate_filter_condition(condition, logical_type)
        if is_date_filter(operator, logical_type):
            return date_filter_mask(series, operator, value, value2, logical_type=logical_type)
        kind = normalize_logical_type(logical_type)
        if operator in {'equals', 'not_equals', 'in'} and kind in {'integer', 'float', 'boolean'}:
            expected = (boolean_filter_values(operator, value, column=column) if kind == 'boolean'
                        else numeric_filter_values(operator, value, column=column))
            def matches(raw: Any) -> bool:
                if pd.isna(raw):
                    return None in expected
                actual = bool(raw) if kind == 'boolean' else exact_numeric(raw)
                return actual is not None and actual in expected
            mask = pd.Series([matches(raw) for raw in series.array], index=series.index, dtype=bool)
            return ~mask if operator == 'not_equals' else mask

        display_format = str((display_formats or {}).get(column, '') or '') if kind in {'date', 'datetime'} else ''
        if not display_format.strip():
            display_format = ''
        def as_filter_text(raw: Any) -> str:
            try:
                if raw is pd.NA or pd.isna(raw):
                    return ''
            except (TypeError, ValueError):
                pass
            if display_format and hasattr(raw, 'strftime'):
                try:
                    return format_datetime_value(raw, display_format)
                except (AttributeError, OSError, OverflowError, TypeError, ValueError):
                    pass
            return str(raw)
        text = pd.Series([as_filter_text(raw) for raw in series.array], index=series.index, dtype='string')
        case_sensitive = bool(condition.get('case_sensitive', default_case_sensitive))
        compare_text = text if case_sensitive else text.str.casefold()
        compare_value = str(value) if case_sensitive else str(value).casefold()
        if operator == 'equals':
            return compare_text.eq(compare_value)
        if operator == 'not_equals':
            return ~compare_text.eq(compare_value)
        if operator == 'contains':
            return compare_text.str.contains(compare_value, case=True, na=False, regex=False)
        if operator == 'not_contains':
            return ~compare_text.str.contains(compare_value, case=True, na=False, regex=False)
        if operator == 'starts_with':
            return compare_text.str.startswith(compare_value, na=False)
        if operator == 'ends_with':
            return compare_text.str.endswith(compare_value, na=False)
        if operator == 'empty':
            return series.isna() | text.str.strip().eq('')
        if operator == 'not_empty':
            return ~(series.isna() | text.str.strip().eq(''))
        if operator in LENGTH_OPERATORS:
            bounds = length_filter_bounds(operator, value, value2, column=column)
            lengths = text.str.len()
            first = bounds[0]
            if operator == 'length_equals':
                return lengths.eq(first)
            if operator == 'length_not_equals':
                return ~lengths.eq(first)
            if operator == 'length_greater':
                return lengths.gt(first)
            if operator == 'length_greater_equal':
                return lengths.ge(first)
            if operator == 'length_less':
                return lengths.lt(first)
            if operator == 'length_less_equal':
                return lengths.le(first)
            second = bounds[1]
            lower, upper = sorted((first, second))
            return lengths.between(lower, upper, inclusive='both')
        if operator == 'in':
            values = value if isinstance(value, list) else [item.strip() for item in str(value).split(',')]
            compare_values = [str(item) if case_sensitive else str(item).casefold() for item in values]
            return compare_text.isin(compare_values)
        if operator == 'regex':
            return text.str.contains(str(value), regex=True, na=False)
        if operator in {'greater', 'greater_equal', 'less', 'less_equal', 'between'}:
            return numeric_filter_mask(series, operator, value, value2)
        raise ValueError('Gespeicherte Filterbedingung ist ungültig. Aufgabe erneut konfigurieren')

    def _sort_rows(self, step: dict[str, Any]) -> DiskTableRef:
        source = self._table_ref(step)
        definitions = step.get('settings', {}).get('columns', [])
        columns = [str(item.get('column', '')) for item in definitions]
        self._require_ref_columns(source, columns, 'Sortierung')
        na_position = str(step.get('settings', {}).get('na_position', 'last')).lower()
        clauses: list[str] = []
        case_sensitive = bool(step.get('settings', {}).get('case_sensitive', False))
        for item in definitions:
            column = str(item.get('column', ''))
            direction = 'ASC' if bool(item.get('ascending', True)) else 'DESC'
            quoted_column = self._quoted_ref_column(source, column)
            empty_rank = '0' if na_position == 'first' else '1'
            filled_rank = '1' if na_position == 'first' else '0'
            is_blank = f"({quoted_column} IS NULL OR TRIM(CAST({quoted_column} AS TEXT)) = '')"
            clauses.append(f'CASE WHEN {is_blank} THEN {empty_rank} ELSE {filled_rank} END ASC')
            logical_kind = normalize_logical_type(source.logical_types.get(column, ''))
            if not case_sensitive and logical_kind == 'text':
                value_expr = f'CASE WHEN {is_blank} THEN NULL ELSE CASEFOLD(CAST({quoted_column} AS TEXT)) END'
            else:
                value_expr = f'CASE WHEN {is_blank} THEN NULL ELSE {quoted_column} END'
                if not case_sensitive and (not logical_kind):
                    value_expr += ' COLLATE NOCASE'
            clauses.append(f'{value_expr} {direction}')
        if not clauses:
            raise ValueError(MSG_SORT_COLUMN_REQUIRED)
        # A stable final key lets the row markers follow the exact same order,
        # including rows whose configured sort keys are identical.
        order_by = ', '.join([*clauses, 'rowid ASC'])
        result = self._store().create_as_select(str(step.get('output') or 'sorted'), f"SELECT * FROM {quote_identifier(source.table_name)} ORDER BY {order_by}", logical_types=source.logical_types, logical_columns=list(source.columns), display_formats=source.display_formats)
        source_markers = str(getattr(self, '_excel_row_highlights', {}).get(source.table_name, '') or '')
        if source_markers:
            marker_table = self._store().new_name('sorted_duplicate_highlights')
            with self._store().connect() as connection:
                connection.execute(
                    f'CREATE TABLE {quote_identifier(marker_table)} AS '
                    f'WITH sorted_rows AS (SELECT rowid AS source_row, '
                    f'ROW_NUMBER() OVER (ORDER BY {order_by}) AS result_row '
                    f'FROM {quote_identifier(source.table_name)}) '
                    f'SELECT sorted_rows.result_row AS row_id FROM sorted_rows '
                    f'JOIN {quote_identifier(source_markers)} AS marks ON marks.row_id = sorted_rows.source_row'
                )
                connection.execute(
                    f'CREATE INDEX {quote_identifier(marker_table + "_idx")} '
                    f'ON {quote_identifier(marker_table)} (row_id)'
                )
            self._excel_row_highlights[result.table_name] = marker_table
        return result

    def _deduplicate(self, step: dict[str, Any]) -> StepOutcome:
        source = self._table_ref(step)
        config = step.get('settings', {}).get('deduplication', {}) or {}
        columns_mode = str(config.get('columns_mode', 'selected') or 'selected')
        raw_columns = config.get('columns', [])
        selected_columns = [str(raw_columns)] if isinstance(raw_columns, str) else [str(value) for value in raw_columns or [] if str(value).strip()]
        if columns_mode == 'all':
            # Herkunftsspalten begleiten die Zeile nur diagnostisch. Sie dürfen
            # zwei fachlich identische Zeilen nicht künstlich verschieden machen.
            columns = visible_columns(source.columns)
            if not columns:
                raise ValueError('Die Eingabetabelle enthält keine fachlichen Spalten für die Duplikatentfernung')
        elif columns_mode == 'selected':
            if not selected_columns:
                raise ValueError('Für die Duplikatentfernung mindestens eine Schlüsselspalte auswählen')
            columns = selected_columns
        else:
            raise ValueError('Ungültige Einstellung für die Spaltenauswahl der Duplikatentfernung')
        self._require_ref_columns(source, columns, 'Duplikatentfernung')
        from .join_runtime import _join_key_type

        used_names = {str(column).casefold() for column in [*source.columns, *source.physical_columns]}

        def private_column(base: str) -> str:
            candidate = base
            suffix = 2
            while candidate.casefold() in used_names:
                candidate = f'{base}_{suffix}'
                suffix += 1
            used_names.add(candidate.casefold())
            return quote_identifier(candidate)

        source_row = private_column('__reportflow_dedup_source_rowid')
        rank_column = private_column('__reportflow_dedup_rank')
        count_column = private_column('__reportflow_dedup_count')
        result_row = private_column('__reportflow_dedup_result_rowid')
        key_exprs: list[str] = []
        for column in columns:
            raw_expr = self._quoted_ref_column(source, column, 'src')
            key_type = _join_key_type(source, column, raw_expr, [])
            expr = raw_expr
            if config.get('trim_strings', False):
                expr = f"CASE WHEN ({key_type}) = 'text' THEN TRIM({expr}) ELSE {expr} END"
            if not config.get('case_sensitive', True):
                expr = f"CASE WHEN ({key_type}) = 'text' THEN CASEFOLD({expr}) ELSE {expr} END"
            empty = f"({raw_expr} IS NULL OR (TYPEOF({raw_expr}) = 'text' AND TRIM({raw_expr}) = ''))"
            # Blank keys have their own partition tag, never a fabricated text
            # value which could collide with a literal business key. The row
            # identity makes every incomplete key distinct when configured.
            key_exprs.extend([
                f"CASE WHEN {empty} THEN 'empty' ELSE {key_type} END",
                f"CASE WHEN {empty} THEN NULL ELSE {expr} END",
            ])
            if not config.get('empty_values_as_duplicates', True):
                key_exprs.append(f'CASE WHEN {empty} THEN src.rowid ELSE NULL END')
        partition = ', '.join(key_exprs)
        keep_setting = str(config.get('keep', 'first')).lower()
        if keep_setting not in {'first', 'last', 'none', 'remove_all', 'all_duplicates'}:
            raise ValueError('Gespeicherte Einstellung für Duplikate ist ungültig. Auswahl erneut festlegen')
        order = 'src.rowid ASC' if keep_setting == 'first' else 'src.rowid DESC'
        all_cols = ', '.join((self._quoted_ref_column(source, c) for c in source.columns))
        source_cols = ', '.join((self._quoted_ref_column(source, c, 'src') for c in source.columns))
        ranked = f'SELECT {source_cols}, src.rowid AS {source_row}, ROW_NUMBER() OVER (PARTITION BY {partition} ORDER BY {order}) AS {rank_column}, COUNT(*) OVER (PARTITION BY {partition}) AS {count_column} FROM {quote_identifier(source.table_name)} AS src'
        keep_where = f'{rank_column} = 1' if keep_setting in {'first', 'last'} else f'{count_column} = 1'
        remove_where = f'{rank_column} > 1' if keep_setting in {'first', 'last'} else f'{count_column} > 1'
        result = self._store().create_as_select(str(step.get('output') or 'deduplicated'), f'SELECT {all_cols} FROM ({ranked}) WHERE {keep_where} ORDER BY {source_row} ASC', logical_types=source.logical_types, logical_columns=list(source.columns), display_formats=source.display_formats)
        if not self.preview_mode and hasattr(self, '_balance_tables') and not self._balance_error:
            try:
                expected_table = self._store().new_name('balance_dedup_expected')
                with self._store().connect() as connection:
                    connection.execute(
                        f'CREATE TABLE {quote_identifier(expected_table)} AS '
                        f'SELECT {source_row} AS row_id FROM ({ranked}) WHERE {keep_where}'
                    )
                    connection.execute(
                        f'CREATE UNIQUE INDEX {quote_identifier(expected_table + "_row")} '
                        f'ON {quote_identifier(expected_table)} (row_id)'
                    )
                self._balance_expectations[result.table_name] = expected_table
            except Exception as audit_exc:
                self._balance_error = f'Duplikatbilanz nicht abgeschlossen: {audit_exc}'
        if bool(config.get('highlight_duplicates_in_cleaned', False)) and keep_setting in {'first', 'last'}:
            marker_table = self._store().new_name('duplicate_highlights')
            with self._store().connect() as connection:
                connection.execute(f'CREATE TABLE {quote_identifier(marker_table)} AS WITH kept AS (SELECT {source_row}, {count_column}, ROW_NUMBER() OVER (ORDER BY {source_row} ASC) AS {result_row} FROM ({ranked}) WHERE {keep_where}) SELECT {result_row} AS row_id FROM kept WHERE {count_column} > 1')
                connection.execute(f"CREATE INDEX IF NOT EXISTS {quote_identifier(marker_table + '_idx')} ON {quote_identifier(marker_table)} (row_id)")
            self._excel_row_highlights[result.table_name] = marker_table
        extras: dict[str, Any] = {}
        removed_output = str(config.get('removed_output', '')).strip()
        removed_count = source.row_count - result.row_count
        if removed_output:
            extras[removed_output] = self._store().create_as_select(removed_output, f'SELECT {all_cols} FROM ({ranked}) WHERE {remove_where} ORDER BY {source_row} ASC', logical_types=source.logical_types, logical_columns=list(source.columns), display_formats=source.display_formats)
        self._log(f"{step.get('name', TYPE_LABELS['deduplicate'])}: Entfernte Duplikate {removed_count}; verbleibende Zeilen {result.row_count}")
        return StepOutcome(result, extras)
