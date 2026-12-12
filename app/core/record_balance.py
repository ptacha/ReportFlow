"""Datensatzbilanz je Excel- und CSV-Kontrollpunkt (lokaler SQLite-Speicher).

Die Bilanz ist unabhaengig von der fachlichen Ausgabe.  Jedes gespeicherte
Tabellenergebnis erhaelt eine verborgene, lauflokale Zeilenkennung.  Die
Beziehungen zu den urspruenglichen Zeilen liegen in separaten SQLite-Tabellen.
Eine Verringerung wird nur bei explizit reduzierenden Aufgabentypen akzeptiert.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from ..disk_table import DiskTableRef, quote_identifier
from ..provenance import (
    PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_PATH, PROVENANCE_SOURCE_ROW,
    PROVENANCE_SOURCE_SHEET,
)

# The marker never belongs to a user's data and must not become a diagnostic column.
BALANCE_ROW = "__ReportFlow_Herkunft_BilanzZeile"
BALANCE_LINK_PREFIX = "__ReportFlow_Herkunft_BilanzLink_"
SOURCE_TASKS = {
    "file_list", "zip_content", "csv_load", "excel_load", "mdb_load", "csv_merge",
    "xml_read", "pdf_page_count", "pdf_barcode_scan", "ocr_text_search",
}
REDUCING_TASKS = {"filter_rows", "deduplicate"}


def _q(value: str) -> str:
    return quote_identifier(value)


def _file_hash(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class BalanceContext:
    trace: str
    excluded: str
    unexplained: str
    prior: str
    issues: list[dict[str, Any]] = field(default_factory=list)
    # The physical input rows of the current processing stage.  A re-import of
    # a workbook written in this run starts a new stage, but not a new origin.
    stage_inputs: dict[str, int] = field(default_factory=dict)
    stage_sources: dict[str, str] = field(default_factory=dict)
    # (checkpoint, sheet) pairs consumed by later exports.  The terminal
    # checkpoint sheets are used for the scenario-wide, non-duplicated balance.
    upstream_sheets: set[tuple[int, str]] = field(default_factory=set)


class RecordBalanceMixin:
    def _balance_init(self) -> None:
        self._balance_tables: dict[str, BalanceContext] = {}
        self._balance_exports: list[dict[str, Any]] = []
        self._balance_known_files: dict[str, dict[str, Any]] = {}
        self._balance_pending_links: dict[str, Any] = {}
        self._balance_pending_export: dict[str, Any] = {}
        self._balance_expectations: dict[str, str] = {}
        self._balance_error: str = ""
        with self._store().connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS __rf_balance_origins ("
                       "id INTEGER PRIMARY KEY, source_table TEXT NOT NULL, source_row INTEGER NOT NULL, "
                       "file TEXT, path TEXT, sheet TEXT, physical_row INTEGER, "
                       "UNIQUE(source_table, source_row))")

    def _balance_capture_export(self, step: dict[str, Any], saved_sheets: list[Any],
                                sheet_refs: list[Any], materialized: list[Any]) -> None:
        if self.preview_mode or not hasattr(self, '_balance_tables'):
            return
        self._balance_pending_export[str(step.get('id', ''))] = {
            'sheets': [
                {'sheet': saved[0], 'source': configured[2], 'output': materialized_ref}
                for saved, configured, materialized_ref
                in zip(saved_sheets, sheet_refs, materialized)
            ]
        }

    def _balance_new_context(self, ref: DiskTableRef) -> BalanceContext:
        store = self._store()
        trace = store.new_name("balance_trace")
        excluded = store.new_name("balance_excluded")
        unexplained = store.new_name("balance_unexplained")
        prior = store.new_name("balance_prior")
        with store.connect() as db:
            db.execute(f"CREATE TABLE {_q(trace)} (row_id INTEGER NOT NULL, "
                       "origin_id INTEGER NOT NULL, PRIMARY KEY (row_id, origin_id)) WITHOUT ROWID")
            db.execute(f"CREATE INDEX {_q(trace + '_origin')} ON {_q(trace)} (origin_id)")
            db.execute(f"CREATE TABLE {_q(excluded)} (origin_id INTEGER PRIMARY KEY, "
                       "reason TEXT NOT NULL, step_no INTEGER NOT NULL, "
                       "step_name TEXT NOT NULL, detail TEXT NOT NULL)")
            db.execute(f"CREATE TABLE {_q(unexplained)} (origin_id INTEGER PRIMARY KEY)")
            db.execute(f"CREATE TABLE {_q(prior)} (origin_id INTEGER PRIMARY KEY)")
        context = BalanceContext(trace, excluded, unexplained, prior)
        self._balance_tables[ref.table_name] = context
        return context

    def _balance_marker(self, ref: DiskTableRef) -> DiskTableRef:
        with self._store().connect() as db:
            if BALANCE_ROW not in ref.columns:
                db.execute(f"ALTER TABLE {_q(ref.table_name)} ADD COLUMN {_q(BALANCE_ROW)} INTEGER")
            db.execute(f"UPDATE {_q(ref.table_name)} SET {_q(BALANCE_ROW)} = rowid")
        return self._store().ref(ref.table_name)

    def _balance_coordinate_sql(self, ref: DiskTableRef, name: str, fallback: str) -> str:
        if name in ref.columns:
            return f"src.{_q(ref.physical_column(name))}"
        return fallback

    def _balance_source(self, ref: DiskTableRef, *, known_excel: dict[str, Any] | None = None,
                        issue: str = "") -> DiskTableRef:
        context = self._balance_new_context(ref)
        task = self.scenario['steps'][self.current_step_index]
        raw_file = str((task.get('settings') or {}).get('file', '') or
                       (task.get('settings') or {}).get('source_directory', '') or '').strip()
        context.stage_inputs[ref.table_name] = ref.row_count
        context.stage_sources[ref.table_name] = str(self._resolve(raw_file)) if raw_file else str(task.get('name', 'Quelle'))
        path_col = self._balance_coordinate_sql(ref, PROVENANCE_SOURCE_PATH, "''")
        file_col = self._balance_coordinate_sql(ref, PROVENANCE_SOURCE_FILE, "''")
        sheet_col = self._balance_coordinate_sql(ref, PROVENANCE_SOURCE_SHEET, "''")
        row_col = self._balance_coordinate_sql(ref, PROVENANCE_SOURCE_ROW, "src.rowid")
        with self._store().connect() as db:
            if known_excel is not None:
                link = known_excel["sheet_map"]
                # Re-reading a workbook produced in this run is a continuation,
                # not the appearance of new original records.
                db.execute(f"INSERT OR IGNORE INTO {_q(context.trace)} (row_id, origin_id) "
                           f"SELECT src.rowid, e.origin_id FROM {_q(ref.table_name)} src "
                           f"JOIN {_q(link)} e ON e.sheet = {sheet_col} "
                           f"AND e.excel_row = CAST({row_col} AS INTEGER) - 1 "
                           f"WHERE {path_col} = ?", (known_excel["path"],))
            # Unexpected rows have their own origin and are explicitly reported.
            db.execute("INSERT OR IGNORE INTO __rf_balance_origins "
                       "(source_table,source_row,file,path,sheet,physical_row) "
                       f"SELECT ?,src.rowid,{file_col},{path_col},{sheet_col},{row_col} "
                       f"FROM {_q(ref.table_name)} src "
                       f"WHERE NOT EXISTS (SELECT 1 FROM {_q(context.trace)} t WHERE t.row_id = src.rowid)",
                       (ref.table_name,))
            db.execute(f"INSERT OR IGNORE INTO {_q(context.trace)} (row_id,origin_id) "
                       "SELECT src.rowid, o.id "
                       f"FROM {_q(ref.table_name)} src JOIN __rf_balance_origins o "
                       "ON o.source_table = ? AND o.source_row = src.rowid",
                       (ref.table_name,))
        if issue:
            context.issues.append({"step": self.current_step_index + 1, "reason": issue, "count": 0, "examples": []})
        if known_excel is not None:
            with self._store().connect() as db:
                sheet_col = ref.physical_column(PROVENANCE_SOURCE_SHEET) if PROVENANCE_SOURCE_SHEET in ref.columns else None
                names = ([str(row[0]) for row in db.execute(
                    f"SELECT DISTINCT {_q(sheet_col)} FROM {_q(ref.table_name)}")]
                    if sheet_col else list(known_excel['sheet_contexts']))
            inherited = [known_excel['sheet_contexts'][name] for name in names
                         if name in known_excel['sheet_contexts']]
            self._balance_union_exclusions(context, inherited)
            context.upstream_sheets.update((known_excel['checkpoint_id'], name)
                                           for name in names if name in known_excel['sheet_contexts'])
            # Source rows are the *current stage's* input, not the records
            # imported in previous stages of the same scenario.
            context.stage_inputs = {ref.table_name: ref.row_count}
            context.stage_sources = {ref.table_name: str(known_excel['path'])}
            self._balance_check_reimport(ref, context, known_excel)
        return self._balance_marker(ref)

    def _balance_check_reimport(self, ref: DiskTableRef, context: BalanceContext, known: dict[str, Any]) -> None:
        with self._store().connect() as db:
            # Map records by the *physical* Excel line, not by their contents:
            # equal data rows are still distinct originals.
            actual = int(db.execute(f"SELECT COUNT(*) FROM {_q(context.trace)}").fetchone()[0])
            expected = int(db.execute(f"SELECT COUNT(*) FROM {_q(known['sheet_map'])} "
                                      "WHERE sheet IN (SELECT DISTINCT "
                                      f"{_q(ref.physical_column(PROVENANCE_SOURCE_SHEET))} "
                                      f"FROM {_q(ref.table_name)})").fetchone()[0]) if PROVENANCE_SOURCE_SHEET in ref.columns else actual
            unlinked = int(db.execute(f"SELECT COUNT(*) FROM {_q(context.trace)} t "
                                      "JOIN __rf_balance_origins o ON o.id = t.origin_id "
                                      "WHERE o.source_table = ?", (ref.table_name,)).fetchone()[0])
        if unlinked or expected != actual:
            context.issues.append({
                "step": self.current_step_index + 1,
                "reason": "Excel-Zwischenstand: Zeilen konnten nicht eindeutig zugeordnet werden",
                "count": abs(expected - actual) + unlinked,
                "examples": [],
            })

    def _balance_union_exclusions(self, target: BalanceContext, sources: list[BalanceContext]) -> None:
        with self._store().connect() as db:
            for source in sources:
                db.execute(f"INSERT OR IGNORE INTO {_q(target.excluded)} SELECT * FROM {_q(source.excluded)}")
                db.execute(f"INSERT OR IGNORE INTO {_q(target.unexplained)} SELECT * FROM {_q(source.unexplained)}")
                db.execute(f"INSERT OR IGNORE INTO {_q(target.prior)} SELECT * FROM {_q(source.prior)}")
        for source in sources:
            target.issues.extend(source.issues)
            target.stage_inputs.update(source.stage_inputs)
            target.stage_sources.update(source.stage_sources)
            target.upstream_sheets.update(source.upstream_sheets)
        # Each upstream incident is reported once per checkpoint.
        target.issues = list({(item['step'], item['reason'], item['count']): item
                              for item in target.issues}.values())

    def _balance_examples(self, db: Any, sql: str, params: tuple[Any, ...] = (), limit: int = 10) -> list[str]:
        rows = db.execute(sql + f" LIMIT {int(limit)}", params).fetchall()
        # Use the full original file path when it is available. Names alone
        # would be ambiguous for two input folders containing the same filename.
        return [str(row[1] or row[0] or 'Tabelle')
                + (f" / Blatt {row[2]}" if row[2] else "")
                + f" / Zeile {row[3] if row[3] is not None else row[4]}"
                for row in rows]

    @staticmethod
    def _balance_exclusion_detail(step: dict[str, Any], source_index: int) -> str:
        """Human-readable *configuration*, never the contents of removed rows."""
        kind = str(step.get('type', ''))
        settings = step.get('settings') or {}
        if kind == 'filter_rows':
            operators = {
                'equals': '=', 'not_equals': '!=', 'contains': 'enthält',
                'not_contains': 'enthält nicht', 'starts_with': 'beginnt mit',
                'ends_with': 'endet mit', 'empty': 'ist leer',
                'not_empty': 'ist nicht leer', 'length_equals': 'Zeichenzahl =',
                'length_not_equals': 'Zeichenzahl !=', 'length_greater': 'Zeichenzahl >',
                'length_greater_equal': 'Zeichenzahl >=', 'length_less': 'Zeichenzahl <',
                'length_less_equal': 'Zeichenzahl <=', 'length_between': 'Zeichenzahl zwischen',
            }
            terms = []
            for condition in settings.get('conditions', []) or []:
                operation = str(condition.get('operator', 'equals'))
                column = str(condition.get('column', '?'))
                operator = operators.get(operation, operation)
                term = f'{column} {operator}'
                if operation not in ('empty', 'not_empty'):
                    term += f' "{str(condition.get("value", ""))}"'
                    if operation == 'length_between':
                        term += f' und "{str(condition.get("value2", ""))}"'
                terms.append(term)
            joiner = ' UND ' if str(settings.get('logic', 'and')).lower() == 'and' else ' ODER '
            choice = 'Treffer behalten' if settings.get('keep_matches', True) else 'Treffer ausschließen'
            return f'Bedingung: {joiner.join(terms) or "-"}; Auswahl: {choice}'[:500]
        if kind == 'deduplicate':
            config = settings.get('deduplication') or {}
            keys = 'Alle fachlichen Spalten' if config.get('columns_mode') == 'all' else ', '.join(
                str(column) for column in config.get('columns', []) or []) or '-'
            action = {
                'first': 'Ersten Datensatz behalten', 'last': 'Letzten Datensatz behalten',
                'none': 'Alle Duplikate entfernen', 'remove_all': 'Alle Duplikate entfernen',
                'all_duplicates': 'Alle Duplikate entfernen',
            }.get(str(config.get('keep', 'first')), 'Gespeicherte Duplikatregel')
            return f'Schlüssel: {keys}; Regel: {action}'[:500]
        if kind == 'data_join':
            kinds = {'inner': 'Nur Übereinstimmungen', 'left': 'Alle aus Haupttabelle',
                     'right': 'Alle aus Hilfstabelle', 'outer': 'Alle aus beiden Tabellen'}
            return (f'Verknüpfung: {kinds.get(str(settings.get("join_type", "left")), "- ")}; '
                    f'Seite: {"Haupttabelle" if source_index == 0 else "Hilfstabelle"}; '
                    f'Mehrfachtreffer: {settings.get("multiple_matches", "expand")}')[:500]
        if kind == 'multi_source_consolidate':
            columns = []
            for pair in settings.get('keys', []) or []:
                columns.extend(str(value) for value in pair.values() if value)
            scope = ('Schlüssel in jeder Datenquelle vorhanden'
                     if str(settings.get('key_scope', 'all')) == 'common'
                     else 'Schlüssel in mindestens einer Datenquelle vorhanden')
            return (f'Schlüssel: {", ".join(dict.fromkeys(columns)) or "-"}; '
                    f'Ergebnisumfang: {scope}')[:500]
        if kind == 'convert_data_type':
            return 'Fehlerhafte Werte wurden nach Einstellung der Typkonvertierung ausgesondert'
        return 'Ausschluss gemäß den Einstellungen der Aufgabe'

    def _balance_issue_for_missing(self, db: Any, source_ref: DiskTableRef,
                                   source: BalanceContext, target: BalanceContext,
                                   step: dict[str, Any], *, allow: bool, reason: str,
                                   expected_kept: str | None = None,
                                   allowed_missing: str | None = None,
                                   source_index: int = 0) -> None:
        # Check each input row, even where two rows represent the same origin.
        missing_query = (f"SELECT src.rowid AS src_rowid, t.origin_id FROM {_q(source_ref.table_name)} src "
                         f"JOIN {_q(source.trace)} t ON t.row_id = src.rowid "
                         f"WHERE NOT EXISTS (SELECT 1 FROM {_q(target.trace)} out "
                         f"WHERE out.origin_id = t.origin_id)")
        missing_count = int(db.execute(f"SELECT COUNT(DISTINCT origin_id) FROM ({missing_query})").fetchone()[0])
        if not missing_count:
            return
        # An allowed disappearance must have a matching rule proof. A lost
        # row must never be relabelled "filtered" merely because its task was
        # configured as a filter or a join.
        predicate = "1=0"
        if allow:
            if expected_kept is not None:
                predicate = (f"NOT EXISTS (SELECT 1 FROM {_q(expected_kept)} k "
                             "WHERE k.row_id = src_rowid)")
            elif allowed_missing is not None:
                predicate = (f"EXISTS (SELECT 1 FROM {_q(allowed_missing)} a "
                             "WHERE a.src_index = ? AND a.src_row = src_rowid)")
        scoped = f"SELECT src_rowid, origin_id FROM ({missing_query}) missing"
        # Missing source row identities were already selected in missing_query.
        if predicate != "1=0":
            actual = scoped + f" WHERE {predicate}"
            params = (source_index,) if allowed_missing is not None else ()
            db.execute(f"INSERT OR IGNORE INTO {_q(target.excluded)} "
                       "(origin_id,reason,step_no,step_name,detail) "
                       f"SELECT DISTINCT origin_id, ?, ?, ?, ? FROM ({actual})",
                       (reason, self.current_step_index + 1, str(step.get('name', 'Aufgabe')),
                        self._balance_exclusion_detail(step, source_index), *params))
        else:
            actual = scoped + " WHERE 1=0"
        abnormal = f"{scoped} WHERE NOT ({predicate})"
        params = (source_index,) if allowed_missing is not None else ()
        wrong_count = int(db.execute(f"SELECT COUNT(DISTINCT origin_id) FROM ({abnormal})", params).fetchone()[0])
        if wrong_count:
            db.execute(f"INSERT OR IGNORE INTO {_q(target.unexplained)} (origin_id) "
                       f"SELECT DISTINCT origin_id FROM ({abnormal})", params)
            examples = self._balance_examples(
                db, f"SELECT o.file,o.path,o.sheet,o.physical_row,o.source_row "
                    f"FROM ({abnormal}) missing JOIN __rf_balance_origins o ON o.id = missing.origin_id",
                params)
            target.issues.append({"step": self.current_step_index + 1,
                                  "name": str(step.get('name', 'Aufgabe')),
                                  "reason": "Datensaetze ohne nachgewiesenen Verbleib",
                                  "count": wrong_count, "examples": examples})

    def _balance_lineage_from_marker(self, ref: DiskTableRef, source: DiskTableRef,
                                     source_context: BalanceContext, target: BalanceContext) -> None:
        if BALANCE_ROW not in ref.columns:
            target.issues.append({"step": self.current_step_index + 1,
                                  "reason": "Interne Zeilenkennung fehlt im Aufgabenergebnis",
                                  "count": ref.row_count, "examples": []})
            return
        out_col = _q(ref.physical_column(BALANCE_ROW))
        with self._store().connect() as db:
            db.execute(f"INSERT OR IGNORE INTO {_q(target.trace)} (row_id,origin_id) "
                       f"SELECT dest.rowid, src.origin_id FROM {_q(ref.table_name)} dest "
                       f"JOIN {_q(source_context.trace)} src ON src.row_id = dest.{out_col}")
            untracked = int(db.execute(f"SELECT COUNT(*) FROM {_q(ref.table_name)} dest "
                                       f"WHERE NOT EXISTS (SELECT 1 FROM {_q(target.trace)} t "
                                       "WHERE t.row_id = dest.rowid)").fetchone()[0])
        if untracked:
            target.issues.append({"step": self.current_step_index + 1,
                                  "reason": "Ergebniszeilen ohne gueltige Herkunft",
                                  "count": untracked, "examples": []})

    def _balance_expected_kept(self, step: dict[str, Any], source: DiskTableRef,
                               output: DiskTableRef) -> str | None:
        kind = str(step.get('type', ''))
        if kind == 'deduplicate' or (kind == 'convert_data_type' and
                  str((step.get('settings') or {}).get('conversion_error_mode')) == 'separate'):
            return self._balance_expectations.pop(output.table_name, None)
        if kind != 'filter_rows':
            return None
        settings = step.get('settings', {}) or {}
        conditions = settings.get('conditions', []) or []
        expected = self._store().new_name('balance_filter_expected')
        with self._store().connect() as db:
            db.execute(f'CREATE TABLE {_q(expected)} (row_id INTEGER PRIMARY KEY)')
            for chunk in self._store().iter_chunks(source, chunk_size=self.chunk_size):
                self._check_cancelled()
                masks = [self._condition_mask(chunk, item, bool(settings.get('case_sensitive', False)), source.logical_types, source.display_formats)
                         .fillna(False).astype(bool) for item in conditions]
                if masks:
                    mask = masks[0]
                    for item in masks[1:]:
                        mask = mask & item if str(settings.get('logic', 'and')).lower() == 'and' else mask | item
                    if not settings.get('keep_matches', True):
                        mask = ~mask
                    keys = chunk.loc[mask, BALANCE_ROW]
                else:
                    keys = chunk[BALANCE_ROW]
                db.executemany(f'INSERT OR IGNORE INTO {_q(expected)} VALUES (?)',
                               ((int(value),) for value in keys))
        return expected

    def _balance_verify_linear(self, source: DiskTableRef, output: DiskTableRef,
                               target: BalanceContext, expected: str | None) -> str:
        # Sorting, conversion, etc. require a 1:1 relation; filter/dedup must
        # match the configured predicate / deduplication key selection exactly.
        dest_marker = _q(output.physical_column(BALANCE_ROW))
        with self._store().connect() as db:
            # Correlated row-identity checks must stay indexed for large scenarios.
            db.execute(f'CREATE INDEX IF NOT EXISTS {_q(output.table_name + "_balance_marker")} '
                       f'ON {_q(output.table_name)} ({dest_marker})')
            if expected is None:
                # Identity transformation: all input row IDs must be preserved.
                expected = self._store().new_name('balance_expected_identity')
                db.execute(f'CREATE TABLE {_q(expected)} AS '
                           f'SELECT rowid AS row_id FROM {_q(source.table_name)}')
                db.execute(f'CREATE UNIQUE INDEX {_q(expected + "_id")} ON {_q(expected)} (row_id)')
            missing_sql = (f'SELECT ex.row_id FROM {_q(expected)} ex '
                           f'WHERE NOT EXISTS (SELECT 1 FROM {_q(output.table_name)} dest '
                           f'WHERE dest.{dest_marker} = ex.row_id)')
            extra_sql = (f'SELECT dest.rowid FROM {_q(output.table_name)} dest '
                         f'WHERE NOT EXISTS (SELECT 1 FROM {_q(expected)} ex '
                         f'WHERE ex.row_id = dest.{dest_marker})')
            missing_count = int(db.execute(f'SELECT COUNT(*) FROM ({missing_sql})').fetchone()[0])
            extra_count = int(db.execute(f'SELECT COUNT(*) FROM ({extra_sql})').fetchone()[0])
            duplicate_count = int(db.execute(f'SELECT COALESCE(SUM(cnt-1),0) FROM ('
                                             f'SELECT COUNT(*) cnt FROM {_q(output.table_name)} '
                                             f'GROUP BY {dest_marker} HAVING COUNT(*) > 1)').fetchone()[0])
            if missing_count:
                source_trace = self._balance_tables[source.table_name]
                examples = self._balance_examples(db,
                    'SELECT o.file,o.path,o.sheet,o.physical_row,o.source_row '
                    f'FROM ({missing_sql}) missing JOIN {_q(source_trace.trace)} t '
                    'ON t.row_id = missing.row_id JOIN __rf_balance_origins o '
                    'ON o.id = t.origin_id')
                target.issues.append({'step': self.current_step_index + 1,
                    'reason': 'Nach Regel erwartete Zeilen fehlen', 'count': missing_count,
                    'examples': examples})
                db.execute(f'INSERT OR IGNORE INTO {_q(target.unexplained)} '
                           f'SELECT t.origin_id FROM ({missing_sql}) missing '
                           f'JOIN {_q(source_trace.trace)} t ON t.row_id = missing.row_id')
            if extra_count or duplicate_count:
                target.issues.append({'step': self.current_step_index + 1,
                    'reason': 'Nicht erwartete oder doppelt erzeugte Zeilen',
                    'count': extra_count + duplicate_count, 'examples': []})
        return expected

    def _balance_append(self, ref: DiskTableRef, pairs: list[tuple[str, DiskTableRef]],
                        target: BalanceContext) -> None:
        offset = 0
        with self._store().connect() as db:
            for _name, source_ref in pairs:
                source = self._balance_tables[source_ref.table_name]
                db.execute(f"INSERT OR IGNORE INTO {_q(target.trace)} (row_id,origin_id) "
                           f"SELECT t.row_id + ?, t.origin_id FROM {_q(source.trace)} t", (offset,))
                offset += source_ref.row_count
        if offset != ref.row_count:
            target.issues.append({"step": self.current_step_index + 1,
                                  "reason": "Zeilenanzahl bei Tabellenzusammenfuehrung abweichend",
                                  "count": abs(ref.row_count - offset), "examples": []})

    def _balance_from_links(self, ref: DiskTableRef, links: Any,
                            source_refs: list[DiskTableRef], target: BalanceContext) -> None:
        # JOIN results already contain exactly the input row IDs chosen by the
        # SQL engine.  Consolidation records the rows of each key group before
        # the temporary grouping table is deleted.
        with self._store().connect() as db:
            if links["type"] == "join":
                for side, source_ref in enumerate(source_refs):
                    source = self._balance_tables[source_ref.table_name]
                    key = links["columns"][side]
                    db.execute(f"INSERT OR IGNORE INTO {_q(target.trace)} (row_id,origin_id) "
                               f"SELECT dest.rowid, t.origin_id FROM {_q(ref.table_name)} dest "
                               f"JOIN {_q(source.trace)} t ON t.row_id = dest.{_q(ref.physical_column(key))}")
            else:
                for index, source_ref in enumerate(source_refs):
                    source = self._balance_tables[source_ref.table_name]
                    db.execute(f"INSERT OR IGNORE INTO {_q(target.trace)} (row_id,origin_id) "
                               f"SELECT link.out_row, t.origin_id FROM {_q(links['table'])} link "
                               f"JOIN {_q(source.trace)} t ON t.row_id = link.src_row "
                               "WHERE link.src_index = ?", (index,))
                db.execute(f"DROP TABLE IF EXISTS {_q(links['table'])}")
            untracked = int(db.execute(f"SELECT COUNT(*) FROM {_q(ref.table_name)} dest "
                                       f"WHERE NOT EXISTS (SELECT 1 FROM {_q(target.trace)} t "
                                       "WHERE t.row_id = dest.rowid)").fetchone()[0])
        if untracked and not links.get("allow_empty_summary"):
            target.issues.append({"step": self.current_step_index + 1,
                                  "reason": "Verknuepfte Ergebniszeilen ohne Herkunft",
                                  "count": untracked, "examples": []})

    def _balance_output(self, step: dict[str, Any], ref: DiskTableRef,
                        sources: list[DiskTableRef], *, main: bool = True) -> DiskTableRef:
        step_type = str(step.get('type', ''))
        source_contexts = [self._balance_tables[s.table_name] for s in sources]
        result = self._balance_new_context(ref)
        self._balance_union_exclusions(result, source_contexts)
        links = self._balance_pending_links.get(ref.table_name) if main else None
        expected_kept = None
        if main and len(sources) == 1 and (step_type in {'filter_rows', 'deduplicate'} or
                                             (step_type == 'convert_data_type' and
                                              str((step.get('settings') or {}).get('conversion_error_mode')) == 'separate')):
            expected_kept = self._balance_expected_kept(step, sources[0], ref)
        if step_type == "append_tables" and main:
            self._balance_append(ref, list(zip(list(step.get('inputs', {})), sources)), result)
        elif links is not None:
            self._balance_from_links(ref, links, sources, result)
        elif len(sources) == 1:
            self._balance_lineage_from_marker(ref, sources[0], source_contexts[0], result)
        else:
            result.issues.append({"step": self.current_step_index + 1,
                                  "reason": "Herkunft der Ausgabetabelle nicht vollstaendig pruefbar",
                                  "count": ref.row_count, "examples": []})
        if main and len(sources) == 1 and step_type not in {'data_join', 'multi_source_consolidate'}:
            if BALANCE_ROW in ref.columns:
                expected_kept = self._balance_verify_linear(sources[0], ref, result, expected_kept)
        with self._store().connect() as db:
            if main:
                for source_index, (source_ref, source) in enumerate(zip(sources, source_contexts)):
                    allowable = step_type in REDUCING_TASKS or (step_type == 'convert_data_type'
                                   and str(step.get('settings', {}).get('conversion_error_mode')) == 'separate')
                    if step_type in {'data_join', 'multi_source_consolidate'}:
                        allowable = bool(links and links.get('allowed'))
                    reason = {
                        'filter_rows': 'Filterung', 'deduplicate': 'Duplikate',
                        'convert_data_type': 'Fehlerhafte Typkonvertierung',
                        'data_join': 'Verknuepfungsregel',
                        'multi_source_consolidate': 'Konsolidierungsschluessel',
                    }.get(step_type, 'Nicht vorgesehen')
                    self._balance_issue_for_missing(
                        db, source_ref, source, result, step,
                        allow=allowable, reason=reason,
                        expected_kept=expected_kept if allowable else None,
                        allowed_missing=links.get('allowed') if links else None,
                        source_index=source_index,
                    )
            if expected_kept:
                db.execute(f'DROP TABLE IF EXISTS {_q(expected_kept)}')
            if links and links.get('allowed'):
                db.execute(f"DROP TABLE IF EXISTS {_q(links['allowed'])}")
            # A row with no trace must never be silently labelled as verified.
        for incident in result.issues:
            if incident.get('step') == self.current_step_index + 1:
                incident.setdefault('name', str(step.get('name', 'Aufgabe')))
        return self._balance_marker(ref)

    def _balance_make_export_sheet(self, result_ref: DiskTableRef, source_ref: DiskTableRef,
                                   *, sheet: str, sheet_map: str, checkpoint_id: int,
                                   workbook: str) -> DiskTableRef:
        source = self._balance_tables[source_ref.table_name]
        context = self._balance_new_context(result_ref)
        self._balance_union_exclusions(context, [source])
        # The saved Excel is a boundary.  Everything excluded before it remains
        # part of the lineage, but is *not* counted again as a new exclusion.
        with self._store().connect() as db:
            db.execute(f"INSERT OR IGNORE INTO {_q(context.prior)} SELECT origin_id FROM {_q(context.excluded)}")
        context.stage_inputs = {result_ref.table_name: result_ref.row_count}
        context.stage_sources = {result_ref.table_name: workbook}
        context.upstream_sheets.add((checkpoint_id, sheet))
        with self._store().connect() as db:
            db.execute(f"INSERT OR IGNORE INTO {_q(context.trace)} (row_id,origin_id) "
                       f"SELECT t.row_id, t.origin_id FROM {_q(source.trace)} t "
                       "WHERE t.row_id <= ?", (result_ref.row_count,))
            db.execute(f"INSERT OR IGNORE INTO {_q(sheet_map)} (sheet,excel_row,origin_id) "
                       f"SELECT ?, t.row_id, t.origin_id FROM {_q(context.trace)} t", (sheet,))
        if result_ref.row_count != source_ref.row_count:
            context.issues.append({"step": self.current_step_index + 1,
                                   "reason": "Exportierte und gespeicherte Excel-Zeilen weichen ab",
                                   "count": abs(result_ref.row_count - source_ref.row_count), "examples": []})
        return self._balance_marker(result_ref)

    def _balance_excel_export(self, step: dict[str, Any], outcome: Any) -> Any:
        pending = self._balance_pending_export.pop(str(step.get('id', '')), None)
        if not pending:
            raise ValueError("Excel-Quelltabellen fuer Datensatzbilanz nicht erfasst")
        path = Path(outcome.result_file).resolve()
        sheet_map = self._store().new_name("balance_excel_sheet")
        with self._store().connect() as db:
            db.execute(f"CREATE TABLE {_q(sheet_map)} (sheet TEXT NOT NULL, "
                       "excel_row INTEGER NOT NULL, origin_id INTEGER NOT NULL, "
                       "PRIMARY KEY (sheet,excel_row,origin_id)) WITHOUT ROWID")
        checkpoint_id = len(self._balance_exports) + 1
        rewritten: dict[str, DiskTableRef] = {}
        sheet_contexts: dict[str, BalanceContext] = {}
        for item in pending['sheets']:
            source = self._balance_tables[item['source'].table_name]
            exported = self._balance_make_export_sheet(
                item['output'], item['source'], sheet=item['sheet'], sheet_map=sheet_map,
                checkpoint_id=checkpoint_id, workbook=str(path))
            rewritten[item['output'].table_name] = exported
            sheet_contexts[item['sheet']] = self._balance_tables[exported.table_name]
        if isinstance(outcome.value, DiskTableRef):
            outcome.value = rewritten.get(outcome.value.table_name, outcome.value)
        outcome.extras = {key: rewritten.get(value.table_name, value) if isinstance(value, DiskTableRef) else value
                          for key, value in outcome.extras.items()}
        self._balance_known_files[str(path)] = {
            "path": str(path), "sheet_map": sheet_map, "digest": _file_hash(path),
            "sheet_contexts": sheet_contexts, "checkpoint_id": checkpoint_id,
        }
        self._balance_exports.append({
            "checkpoint_id": checkpoint_id,
            "step": self.current_step_index + 1,
            "name": str(step.get('name', 'Excel-Export')),
            "file": str(path), "sheets": [item['sheet'] for item in pending['sheets']],
            "inputs": [item['source'].table_name for item in pending['sheets']],
            "outputs": [item['output'].table_name for item in pending['sheets']],
            "rows": sum(item['output'].row_count for item in pending['sheets']),
        })
        return outcome

    def _balance_csv_export(self, step: dict[str, Any], outcome: Any) -> Any:
        """Record ONLY physically published CSV files and their source lineage.

        In the `overwrite` duplicate-name mode, several input records can be
        processed while only the last record under each filename survives.
        Keep this checkpoint separate from the input table so later exports
        of that same table do not inherit CSV-specific exclusions.
        """
        pending = self._balance_pending_export.pop(str(step.get('id', '')), None)
        if not pending or not isinstance(outcome.value, DiskTableRef) or outcome.result_file is None:
            raise ValueError('CSV-Kontrollpunkt: veröffentlichte Dateien nicht erfasst')
        source_ref = outcome.value
        if pending['csv_source'] != source_ref.table_name or source_ref.table_name not in self._balance_tables:
            raise ValueError('CSV-Kontrollpunkt: Quelltabelle nicht zugeordnet')
        if BALANCE_ROW not in source_ref.columns:
            raise ValueError('CSV-Kontrollpunkt: Zeilenkennungen fehlen')
        processed = int(pending['csv_processed_rows'])
        published = int(pending['csv_files'])
        retained = tuple(int(value) for value in pending['csv_retained_rows'])
        if published != len(retained) or not (0 <= published <= processed):
            raise ValueError('CSV-Kontrollpunkt: Ergebnisanzahl stimmt nicht mit CSV-Dateien überein')
        if processed != source_ref.row_count:
            raise ValueError('CSV-Kontrollpunkt: Nicht alle Eingabezeilen wurden verarbeitet')
        store = self._store()
        # Store just the retained row identities, not another copy of all data.
        kept_table = store.new_name('balance_csv_kept')
        with store.connect() as db:
            db.execute(f'CREATE TABLE {_q(kept_table)} (source_row INTEGER PRIMARY KEY)')
            db.executemany(f'INSERT INTO {_q(kept_table)} (source_row) VALUES (?)',
                           ((value,) for value in retained))
        marker = _q(source_ref.physical_column(BALANCE_ROW))
        output_ref = store.create_as_select(
            'balance_csv_output',
            f'SELECT src.{marker} AS source_row FROM {_q(source_ref.table_name)} src '
            f'JOIN {_q(kept_table)} kept ON kept.source_row = src.{marker}',
        )
        if output_ref.row_count != published:
            raise ValueError('CSV-Kontrollpunkt: Nicht alle geschriebenen Zeilen sind zugeordnet')
        source_context = self._balance_tables[source_ref.table_name]
        output_context = self._balance_new_context(output_ref)
        self._balance_union_exclusions(output_context, [source_context])
        with store.connect() as db:
            db.execute(f'INSERT OR IGNORE INTO {_q(output_context.trace)} (row_id, origin_id) '
                       f'SELECT dest.rowid, t.origin_id FROM {_q(output_ref.table_name)} dest '
                       f'JOIN {_q(source_context.trace)} t ON t.row_id = dest.source_row')
            # Overwritten records are consciously removed by the configured
            # naming rule.  Do not mask upstream exclusions or drop origins
            # that are still included by another published CSV.
            if processed > published:
                db.execute(f'INSERT OR IGNORE INTO {_q(output_context.excluded)} '
                           '(origin_id,reason,step_no,step_name,detail) '
                           'SELECT DISTINCT t.origin_id, ?, ?, ?, ? '
                           f'FROM {_q(source_context.trace)} t WHERE NOT EXISTS ('
                           f'SELECT 1 FROM {_q(output_context.trace)} kept '
                           'WHERE kept.origin_id=t.origin_id)',
                           ('Doppelte CSV-Dateinamen überschrieben',
                            self.current_step_index + 1,
                            str(step.get('name', 'CSV-Export')),
                            'Bei gleichen Dateinamen bleibt der letzte Datensatz erhalten'))
            db.execute(f'DROP TABLE IF EXISTS {_q(kept_table)}')
        checkpoint_id = len(self._balance_exports) + 1
        self._balance_exports.append({
            'checkpoint_id': checkpoint_id,
            'format': 'csv',
            'step': self.current_step_index + 1,
            'name': str(step.get('name', 'CSV-Export')),
            'file': str(Path(outcome.result_file).resolve()),
            'sheets': ['CSV-Dateien'],
            'inputs': [source_ref.table_name],
            'outputs': [output_ref.table_name],
            'rows': published,
            'processed_rows': processed,
            'created_files': published,
            'overwritten_rows': processed - published,
        })
        # The actual task output remains the complete input table, as before;
        # this checkpoint is solely internal to the balance calculation.
        return outcome

    def _balance_step(self, step: dict[str, Any], outcome: Any) -> Any:
        if self.preview_mode:
            return outcome
        kind = str(step.get('type', ''))
        if kind == 'excel_export':
            return self._balance_excel_export(step, outcome)
        if kind == 'csv_row_export':
            return self._balance_csv_export(step, outcome)
        if kind == 'csv_table_export':
            ref = outcome.value
            if not isinstance(ref, DiskTableRef) or ref.table_name not in self._balance_tables or outcome.result_file is None:
                raise ValueError('CSV-Tabellenexport: Quelltabelle oder veröffentlichte Datei nicht erfasst')
            self._balance_exports.append({
                'checkpoint_id': len(self._balance_exports) + 1,
                'format': 'csv',
                'step': self.current_step_index + 1,
                'name': str(step.get('name', 'CSV-Tabellenexport')),
                'file': str(Path(outcome.result_file).resolve()),
                'sheets': ['CSV-Tabelle'],
                'inputs': [ref.table_name],
                'outputs': [ref.table_name],
                'rows': ref.row_count,
                'processed_rows': ref.row_count,
                'created_files': 1,
                'overwritten_rows': 0,
            })
            return outcome
        sources = []
        if kind == 'data_join':
            for name in ('left', 'right'):
                value = self._input(step, name)
                if isinstance(value, DiskTableRef):
                    sources.append(value)
        elif kind not in SOURCE_TASKS:
            for name in (step.get('inputs', {}) or {}):
                value = self._input(step, name)
                if isinstance(value, DiskTableRef) and value.table_name not in [v.table_name for v in sources]:
                    sources.append(value)
        if isinstance(outcome.value, DiskTableRef):
            if kind in SOURCE_TASKS or not sources:
                known = None
                issue = ''
                if kind == 'excel_load':
                    file_path = str((step.get('settings', {}) or {}).get('file', '') or '')
                    try:
                        resolved = str(self._resolve(file_path).resolve())
                    except (OSError, ValueError):
                        resolved = ''
                    candidate = self._balance_known_files.get(resolved)
                    if candidate:
                        if _file_hash(Path(resolved)) == candidate['digest']:
                            known = candidate
                        else:
                            issue = 'Zwischen-Excel seit dem Export geaendert; neue Herkunft angelegt'
                outcome.value = self._balance_source(outcome.value, known_excel=known, issue=issue)
            else:
                outcome.value = self._balance_output(step, outcome.value, sources)
        extras: dict[str, Any] = {}
        for key, value in outcome.extras.items():
            if isinstance(value, DiskTableRef):
                extra_sources = sources
                if kind == 'data_join':
                    settings = step.get('settings', {}) or {}
                    if key == str(settings.get('unmatched_output', '')) and sources:
                        extra_sources = sources[:1]
                    elif key == str(settings.get('right_unmatched_output', '')) and len(sources) > 1:
                        extra_sources = sources[1:2]
                extras[key] = (self._balance_output(step, value, extra_sources, main=False)
                               if extra_sources else self._balance_source(value))
            else:
                extras[key] = value
        outcome.extras = extras
        self._balance_pending_links.pop(outcome.value.table_name if isinstance(outcome.value, DiskTableRef) else '', None)
        return outcome

    def _balance_join_allowed(self, left: DiskTableRef, right: DiskTableRef,
                              left_stage: DiskTableRef, right_stage: DiskTableRef,
                              left_marker: str, right_marker: str,
                              condition: str, mode: str, multiple: str) -> str:
        allowed = self._store().new_name('balance_join_allowed')
        with self._store().connect() as db:
            db.execute(f'CREATE TABLE {_q(allowed)} (src_index INTEGER,src_row INTEGER,'
                       'PRIMARY KEY(src_index,src_row)) WITHOUT ROWID')
            if mode in {'inner', 'right'}:
                db.execute(f'INSERT OR IGNORE INTO {_q(allowed)} '
                           f'SELECT 0,l.{_q(left_marker)} FROM {_q(left_stage.table_name)} l '
                           f'WHERE NOT EXISTS (SELECT 1 FROM {_q(right_stage.table_name)} r '
                           f'WHERE {condition})')
            if mode in {'inner', 'left'}:
                db.execute(f'INSERT OR IGNORE INTO {_q(allowed)} '
                           f'SELECT 1,r.{_q(right_marker)} FROM {_q(right_stage.table_name)} r '
                           f'WHERE NOT EXISTS (SELECT 1 FROM {_q(left_stage.table_name)} l '
                           f'WHERE {condition})')
            if multiple in {'first', 'last'}:
                # The right-hand unique-key policy deliberately discards the
                # other matching right-side rows (even with a RIGHT/FULL JOIN).
                db.execute(f'INSERT OR IGNORE INTO {_q(allowed)} '
                           f'SELECT 1,src.rowid FROM {_q(right.table_name)} src '
                           f'WHERE NOT EXISTS (SELECT 1 FROM {_q(right_stage.table_name)} r '
                           f'WHERE r.{_q(right_marker)} = src.rowid)')
        return allowed

    def _balance_consolidate_links(self, result: DiskTableRef, stage: DiskTableRef,
                                   group_columns: list[str], source_col: str, row_col: str,
                                   key_scope: str, source_count: int,
                                   step: dict[str, Any], sources: list[tuple[str, DiskTableRef]]) -> None:
        if self.preview_mode:
            return
        link_table = self._store().new_name("balance_consolidate_links")
        groups = [self._quoted_ref_column(stage, column) for column in group_columns]
        cols = ", ".join(groups)
        on = ' AND '.join(f"g.{_q(stage.physical_column(col))} IS s.{_q(stage.physical_column(col))}"
                          for col in group_columns)
        having = f"HAVING COUNT(DISTINCT {self._quoted_ref_column(stage, source_col)}) = {source_count}" if key_scope == 'common' else ''
        select = (f"WITH grp AS (SELECT {cols}, "
                  f"ROW_NUMBER() OVER (ORDER BY MIN({self._quoted_ref_column(stage, source_col)}), "
                  f"MIN({self._quoted_ref_column(stage, row_col)})) AS out_row "
                  f"FROM {_q(stage.table_name)} GROUP BY {cols} {having}) "
                  f"SELECT g.out_row, s.{_q(stage.physical_column(source_col))} AS src_index, "
                  f"s.{_q(stage.physical_column(row_col))} AS src_row "
                  f"FROM grp g JOIN {_q(stage.table_name)} s ON {on}")
        with self._store().connect() as db:
            db.execute(f"CREATE TABLE {_q(link_table)} AS {select}")
            distinct = int(db.execute(f"SELECT COUNT(DISTINCT out_row) FROM {_q(link_table)}").fetchone()[0])
        if distinct != result.row_count:
            raise ValueError("Datensatzbilanz: Konsolidierungsgruppen stimmen nicht mit Ergebniszeilen ueberein")
        allowed = self._store().new_name('balance_consolidate_allowed')
        with self._store().connect() as db:
            db.execute(f'CREATE TABLE {_q(allowed)} (src_index INTEGER,src_row INTEGER,'
                       'PRIMARY KEY(src_index,src_row)) WITHOUT ROWID')
            if key_scope == 'common':
                db.execute(f'INSERT OR IGNORE INTO {_q(allowed)} '
                           f'SELECT s.{_q(stage.physical_column(source_col))},'
                           f's.{_q(stage.physical_column(row_col))} '
                           f'FROM {_q(stage.table_name)} s '
                           f'WHERE NOT EXISTS (SELECT 1 FROM {_q(link_table)} link '
                           f'WHERE link.src_index=s.{_q(stage.physical_column(source_col))} '
                           f'AND link.src_row=s.{_q(stage.physical_column(row_col))})')
        self._balance_pending_links[result.table_name] = {
            "type": "consolidate", "table": link_table, "allowed": allowed,
        }

    @staticmethod
    def _balance_source_labels(values: Any) -> list[str]:
        paths = list(dict.fromkeys(str(value) for value in values))
        names = [Path(value).name for value in paths]
        labels = [name if names.count(name) == 1 else str(Path(value).parent / name)
                  for value, name in zip(paths, names)]
        return labels

    @staticmethod
    def _balance_number(value: int) -> str:
        return f'{value:,}'.replace(',', '.')

    @classmethod
    def _balance_metric(cls, label: str, value: int, *, indent: int = 2) -> str:
        """A fixed right-hand number column for the text-only terminal and details."""
        title = ' ' * indent + label + ':'
        return f'{title:<45}{cls._balance_number(value):>14}'

    def _balance_summary(self, export: dict[str, Any]) -> dict[str, Any]:
        # SQLite handles the sets even for large scenarios.  "source_rows" is
        # cumulative, "stage_input_rows" counts only the latest input stage.
        sources = [self._balance_tables[name] for name in export['inputs']]
        sheets = [self._balance_tables[name] for name in export.get('outputs', [])]
        stage_roots: dict[str, int] = {}
        stage_sources: dict[str, str] = {}
        upstream: set[tuple[int, str]] = set()
        for context in sources:
            stage_roots.update(context.stage_inputs)
            stage_sources.update(context.stage_sources)
            upstream.update(context.upstream_sheets)
        with self._store().connect() as db:
            db.execute('CREATE TEMP TABLE balance_input_ids (origin_id INTEGER PRIMARY KEY)')
            db.execute('CREATE TEMP TABLE balance_included_ids (origin_id INTEGER PRIMARY KEY)')
            db.execute('CREATE TEMP TABLE balance_prior_ids (origin_id INTEGER PRIMARY KEY)')
            db.execute('CREATE TEMP TABLE balance_excluded_ids (origin_id INTEGER PRIMARY KEY, '
                       'reason TEXT, step_no INTEGER, step_name TEXT, detail TEXT)')
            for context in sources:
                for table in (context.trace, context.excluded, context.unexplained):
                    db.execute('INSERT OR IGNORE INTO balance_input_ids (origin_id) '
                               f'SELECT DISTINCT origin_id FROM {_q(table)}')
                db.execute('INSERT OR IGNORE INTO balance_excluded_ids '
                           f'SELECT * FROM {_q(context.excluded)}')
                db.execute('INSERT OR IGNORE INTO balance_prior_ids '
                           f'SELECT origin_id FROM {_q(context.prior)}')
            for context in sheets:
                db.execute('INSERT OR IGNORE INTO balance_included_ids (origin_id) '
                           f'SELECT DISTINCT origin_id FROM {_q(context.trace)}')
                # CSV duplicate-name overwrite is an explicit export-stage
                # exclusion; it must not change the upstream input context.
                db.execute('INSERT OR IGNORE INTO balance_excluded_ids '
                           f'SELECT * FROM {_q(context.excluded)}')
            incoming = int(db.execute('SELECT COUNT(*) FROM balance_input_ids').fetchone()[0])
            included = int(db.execute('SELECT COUNT(*) FROM balance_included_ids').fetchone()[0])
            active_exclusions = ("FROM balance_excluded_ids e JOIN balance_input_ids i ON i.origin_id=e.origin_id "
                                 "WHERE NOT EXISTS (SELECT 1 FROM balance_included_ids v "
                                 "WHERE v.origin_id=e.origin_id)")
            excluded_total = int(db.execute('SELECT COUNT(*) ' + active_exclusions).fetchone()[0])
            stage_filter = (" AND NOT EXISTS (SELECT 1 FROM balance_prior_ids p "
                            "WHERE p.origin_id=e.origin_id)")
            excluded = int(db.execute('SELECT COUNT(*) ' + active_exclusions + stage_filter).fetchone()[0])
            reasons = dict(db.execute('SELECT e.reason,COUNT(*) ' + active_exclusions +
                                      stage_filter + ' GROUP BY e.reason'))
            step_exclusions = [
                {'step': int(number), 'name': name, 'reason': reason, 'detail': detail, 'count': int(count)}
                for number, name, reason, detail, count in db.execute(
                    'SELECT e.step_no,e.step_name,e.reason,e.detail,COUNT(*) ' +
                    active_exclusions + stage_filter +
                    ' GROUP BY e.step_no,e.step_name,e.reason,e.detail ORDER BY e.step_no,e.reason')
            ]
            unexplained = int(db.execute('SELECT COUNT(*) FROM balance_input_ids i '
                                         'WHERE NOT EXISTS (SELECT 1 FROM balance_included_ids v '
                                         'WHERE v.origin_id=i.origin_id) '
                                         'AND NOT EXISTS (SELECT 1 FROM balance_excluded_ids e '
                                         'WHERE e.origin_id=i.origin_id)').fetchone()[0])
            unexpected = int(db.execute('SELECT COUNT(*) FROM balance_included_ids v '
                                        'WHERE NOT EXISTS (SELECT 1 FROM balance_input_ids i '
                                        'WHERE i.origin_id=v.origin_id)').fetchone()[0])
            details = self._balance_examples(db,
                'SELECT o.file,o.path,o.sheet,o.physical_row,o.source_row '
                'FROM balance_input_ids i JOIN __rf_balance_origins o ON o.id=i.origin_id '
                'WHERE NOT EXISTS (SELECT 1 FROM balance_included_ids v '
                'WHERE v.origin_id=i.origin_id) AND NOT EXISTS '
                '(SELECT 1 FROM balance_excluded_ids e WHERE e.origin_id=i.origin_id) '
                'ORDER BY o.id') if unexplained else []
        issues = list({(issue['step'], issue['reason'], issue['count']): issue
                       for context in [*sources, *sheets] for issue in context.issues}.values())
        if unexplained and not any(item['count'] and item.get('examples') for item in issues):
            issues.append({'step': export['step'], 'reason': 'Ungeklärter Verbleib von Ursprungsdatensätzen',
                           'count': unexplained, 'examples': details})
        if unexpected:
            issues.append({'step': export['step'], 'reason': 'Nicht zugeordnete Ursprünge im Ergebnis',
                           'count': unexpected, 'examples': []})
        return {
            **export, 'source_rows': incoming, 'stage_input_rows': sum(stage_roots.values()),
            'source_labels': self._balance_source_labels(stage_sources.values()),
            'upstream_sheets': [{'checkpoint': i, 'sheet': name} for i, name in sorted(upstream)],
            'included': included, 'excluded': excluded,
            'excluded_prior': excluded_total - excluded, 'excluded_total': excluded_total,
            'excluded_reasons': reasons, 'step_exclusions': step_exclusions,
            'unexplained': unexplained, 'issues': issues,
            'status': 'FEHLER' if unexplained or unexpected or any(issue['count'] for issue in issues)
                      else 'UNVOLLSTAENDIG' if issues else 'OK',
        }

    def _balance_grand_summary(self, reports: list[dict[str, Any]]) -> dict[str, int]:
        """Only terminal *sheets* count as final outputs, not intermediate exports.

        For a workbook with sheets A and B, if only B is re-imported, A remains
        a final report. Origins shared by multiple final sheets count once.
        """
        real_exports = [export for export in self._balance_exports if export.get('outputs')]
        consumed = {(dependency['checkpoint'], dependency['sheet'])
                    for report in reports for dependency in report.get('upstream_sheets', [])}
        output_tables = [name for export in real_exports
                         for sheet, name in zip(export['sheets'], export['outputs'])
                         if (export['checkpoint_id'], sheet) not in consumed]
        with self._store().connect() as db:
            db.execute('CREATE TEMP TABLE balance_total_input (origin_id INTEGER PRIMARY KEY)')
            db.execute('CREATE TEMP TABLE balance_total_result (origin_id INTEGER PRIMARY KEY)')
            db.execute('CREATE TEMP TABLE balance_total_excluded (origin_id INTEGER PRIMARY KEY)')
            for export in real_exports:
                for name in export['inputs']:
                    context = self._balance_tables[name]
                    for table in (context.trace, context.excluded, context.unexplained):
                        db.execute('INSERT OR IGNORE INTO balance_total_input '
                                   f'SELECT DISTINCT origin_id FROM {_q(table)}')
                for name in [*export['inputs'], *export.get('outputs', [])]:
                    context = self._balance_tables[name]
                    db.execute('INSERT OR IGNORE INTO balance_total_excluded '
                               f'SELECT origin_id FROM {_q(context.excluded)}')
            for name in output_tables:
                context = self._balance_tables[name]
                db.execute('INSERT OR IGNORE INTO balance_total_result '
                           f'SELECT DISTINCT origin_id FROM {_q(context.trace)}')
            origins = int(db.execute('SELECT COUNT(*) FROM balance_total_input').fetchone()[0])
            included = int(db.execute('SELECT COUNT(*) FROM balance_total_result').fetchone()[0])
            excluded = int(db.execute('SELECT COUNT(*) FROM balance_total_excluded e '
                                      'JOIN balance_total_input i ON i.origin_id=e.origin_id '
                                      'WHERE NOT EXISTS (SELECT 1 FROM balance_total_result o '
                                      'WHERE o.origin_id=e.origin_id)').fetchone()[0])
            unexplained = int(db.execute('SELECT COUNT(*) FROM balance_total_input i '
                                         'WHERE NOT EXISTS (SELECT 1 FROM balance_total_result o '
                                         'WHERE o.origin_id=i.origin_id) '
                                         'AND NOT EXISTS (SELECT 1 FROM balance_total_excluded e '
                                         'WHERE e.origin_id=i.origin_id)').fetchone()[0])
            unexpected = int(db.execute('SELECT COUNT(*) FROM balance_total_result o '
                                        'WHERE NOT EXISTS (SELECT 1 FROM balance_total_input i '
                                        'WHERE i.origin_id=o.origin_id)').fetchone()[0])
        return {'source_rows': origins, 'included': included, 'excluded': excluded,
                'unexplained': unexplained, 'unexpected': unexpected}

    def _balance_finish(self, run: dict[str, Any]) -> None:
        if not hasattr(self, '_balance_exports'):
            return
        reports = [self._balance_summary(export) for export in self._balance_exports]
        total = self._balance_grand_summary(reports) if self._balance_exports else None
        if self._balance_error:
            reports.append({'name': 'Technische Bilanzprüfung', 'status': 'UNVOLLSTAENDIG',
                            'issues': [{'step': 0, 'reason': self._balance_error, 'count': 0, 'examples': []}]})
        if run['status'] in {'cancelled', 'error'} and not self._balance_error:
            reports.append({'name': 'Szenario', 'status': 'UNVOLLSTAENDIG',
                            'issues': [{'step': 0, 'reason': 'Szenario nicht vollständig beendet',
                                        'count': 0, 'examples': []}]})
        overall = ('FEHLER' if any(r['status'] == 'FEHLER' for r in reports) or
                   (total and (total['unexplained'] or total['unexpected'])) else
                   'UNVOLLSTAENDIG' if any(r['status'] == 'UNVOLLSTAENDIG' for r in reports) else 'OK')
        detail_lines: list[str] = ['DATENSATZBILANZ - DETAILS']
        self._log('DATENSATZBILANZ')
        explanations = [
            'Ursprung: ursprüngliche Zeilen; Eingabe: Zeilen der aktuellen Stufe',
            'Export: geschriebene Zeilen; Herkunft wird nicht doppelt gezählt',
            'Die Bilanz prüft den Zeilenverbleib, nicht die fachliche Richtigkeit',
        ]
        for line in explanations:
            self._log(line)
        detail_lines.extend(explanations)
        if not reports:
            self._log('Keine Excel- oder CSV-Kontrollpunkte vorhanden.')
            detail_lines.append('Keine Excel- oder CSV-Kontrollpunkte vorhanden.')
        for index, report in enumerate(reports, start=1):
            title = Path(report['file']).name if report.get('file') else report['name']
            self._log(f'{index:02d} - {title}')
            detail_lines.append(f'{index:02d} - {title}')
            if 'source_rows' in report:
                origins = self._balance_number(report['source_rows'])
                stage_input = self._balance_number(report['stage_input_rows'])
                excluded = self._balance_number(report['excluded'])
                included = self._balance_number(report['included'])
                metrics = [
                    self._balance_metric('Ursprungsdatensätze', report['source_rows']),
                    self._balance_metric('Eingabedatensätze', report['stage_input_rows']),
                    self._balance_metric('Nach Regeln ausgeschlossene Datensätze', report['excluded']),
                ]
                if report['excluded_prior']:
                    metrics.append(self._balance_metric('Bereits in Vorstufen ausgeschlossen', report['excluded_prior']))
                if report.get('format') == 'csv':
                    metrics.append(self._balance_metric('Für CSV-Export verarbeitet', report['processed_rows']))
                metrics.append(self._balance_metric('Exportierte Datensätze', report['rows']))
                if report.get('format') == 'csv':
                    metrics.append(self._balance_metric('Erstellte CSV-Dateien', report['created_files']))
                    if report['overwritten_rows']:
                        metrics.append(self._balance_metric('Durch Dateinamen ersetzt', report['overwritten_rows']))
                if report['included'] != report['rows']:
                    metrics.append(self._balance_metric('Im Export berücksichtigt (Herkunft)', report['included']))
                metrics.append(self._balance_metric('Ungeklärte Datensätze', report['unexplained']))
                for line in metrics:
                    self._log(line)
                sources = ', '.join(report['source_labels']) or '-'
                detail_lines += [
                    f'  Quelle: {sources}',
                    self._balance_metric('Ursprungsdatensätze', report['source_rows']),
                    self._balance_metric('Eingabedatensätze', report['stage_input_rows']),
                    self._balance_metric('Nach Regeln ausgeschlossene Datensätze', report['excluded']),
                ]
                if report['excluded_prior']:
                    detail_lines.append(self._balance_metric('Bereits in Vorstufen ausgeschlossen',
                                                             report['excluded_prior']))
                for group in report['step_exclusions']:
                    detail_lines.append(f'    Aufgabe {group["step"]:02d} - {group["name"]}')
                    detail_lines.append(self._balance_metric('Ausgeschlossen', group['count'], indent=6))
                    if group['detail']:
                        detail_lines.append(f'      {group["detail"]}')
                detail_lines.append(self._balance_metric('Im Export berücksichtigt (Herkunft)', report['included']))
                if report.get('format') == 'csv':
                    detail_lines.append(self._balance_metric('Für CSV-Export verarbeitet', report['processed_rows']))
                detail_lines.append(self._balance_metric('Exportierte Datensätze', report['rows']))
                if report.get('format') == 'csv':
                    detail_lines.append(self._balance_metric('Erstellte CSV-Dateien', report['created_files']))
                    if report['overwritten_rows']:
                        detail_lines.append(self._balance_metric('Durch Dateinamen ersetzt', report['overwritten_rows']))
                detail_lines.append(self._balance_metric('Ungeklärte Datensätze', report['unexplained']))
            for issue in report.get('issues', [])[:10]:
                step_label = f'Aufgabe {issue["step"]}' if issue["step"] else 'Szenario'
                if issue.get('name'):
                    step_label += f' - {issue["name"]}'
                suffix = f' ({self._balance_number(issue["count"])})' if issue.get('count') else ''
                line = f'  {step_label}: {issue["reason"]}{suffix}'
                self._log(line, level='ERROR' if report['status'] == 'FEHLER' else 'WARN')
                detail_lines.append(line)
                for example in issue.get('examples', [])[:10]:
                    detail_lines.append(f'    {example}')
                if issue.get('examples') and issue['count'] > len(issue['examples']):
                    detail_lines.append('    Weitere betroffene Datensätze: '
                                        + self._balance_number(issue['count'] - len(issue['examples'])))
            if len(report.get('issues', [])) > 10:
                detail_lines.append('  Weitere Bilanzhinweise: '
                                    + self._balance_number(len(report['issues']) - 10))
            self._log(f'  Bilanz: {report["status"]}',
                      level='ERROR' if report['status'] == 'FEHLER' else 'WARN' if report['status'] == 'UNVOLLSTAENDIG' else 'INFO')
            detail_lines.append(f'  Bilanz: {report["status"]}')
            detail_lines.append('')
        consumed = {(item['checkpoint'], item['sheet']) for report in reports
                    for item in report.get('upstream_sheets', [])}
        final_outputs = [{'file': export['file'], 'sheet': sheet}
                         for export in self._balance_exports
                         for sheet in export['sheets']
                         if (export['checkpoint_id'], sheet) not in consumed]
        if total:
            summary_lines = [
                'GESAMTBILANZ',
                self._balance_metric('Ursprungsdatensätze', total['source_rows']),
                self._balance_metric('Nach Regeln ausgeschlossene Datensätze', total['excluded']),
                self._balance_metric('Im bisherigen Export berücksichtigt' if run['status'] in {'cancelled', 'error'}
                                     else 'Im Endergebnis berücksichtigt', total['included']),
                self._balance_metric('Ungeklärte Datensätze', total['unexplained']),
            ]
            for line in summary_lines:
                self._log(line)
            detail_lines.extend(summary_lines)
            output_lines = ['Berücksichtigte Dateien/Blätter:']
            output_lines.extend(f'  {Path(item["file"]).name} / {item["sheet"]}' for item in final_outputs)
            for line in output_lines:
                self._log(line)
            detail_lines.extend(output_lines)
        self._log(f'Gesamtbilanz: {overall}',
                  level='ERROR' if overall == 'FEHLER' else 'WARN' if overall == 'UNVOLLSTAENDIG' else 'INFO')
        detail_lines.append(f'Gesamtbilanz: {overall}')
        run['datensatzbilanz'] = {'status': overall, 'exports': reports,
                                  'total': total, 'details': detail_lines, 'final_outputs': final_outputs}
