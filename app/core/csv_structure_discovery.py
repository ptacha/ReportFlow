"""Qt-free, bounded CSV structure discovery for a supervised worker process.

Settings and results contain only data.  No caller needs to probe a source path
before handing its snapshot to this module.
"""
from __future__ import annotations

import codecs
import copy
import csv
import io
import os
import stat
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterator

import pandas as pd

from app.checkpoint_sources import iter_checkpoint_file_references
from app.columns import normalize_column_names, protect_source_column_names
from app.core.csv_header_modes import normalize_csv_header_mode
from app.csv_auto_format import CSV_AUTO_SAMPLE_BYTES, detect_auto_csv_format
from app.csv_schema import detect_csv_columns, prepare_csv_text
from app.csv_structure_candidates import iter_csv_structure_paths
from app.source_exclusions import SourceExclusionMatcher, reconcile_exclusion_types
from app.task_catalog import DEFAULT_PREVIEW_FILES as CSV_STRUCTURE_SAMPLE_FILES, CSV_STRUCTURE_SAMPLE_ROWS
from app.text_encoding import decode_text_bytes, decode_text_bytes_strict

Progress = Callable[[dict[str, Any]], None]


def source_reference_label(source: Path | dict[str, str]) -> str:
    if isinstance(source, dict):
        if source.get("kind") == "zip":
            from app.zip_member_identity import zip_member_name
            member = str(source.get("member_path", ""))
            display = zip_member_name(member)
            if display != member:
                display += " [ZIP-Eintrag]"
            return f"{source.get('archive_path', '')}::{display}"
        return str(source.get("path", ""))
    return str(source)


def decode_csv_preview(
    source: Path | dict[str, str], settings: dict[str, Any],
    source_row_limit: int | None = None,
) -> tuple[str, str, Any]:
    """Decode the same finite byte sample used by the settings preview."""
    normalize_csv_header_mode(settings.get("header_mode", "first_row"))
    mode = settings.get("csv_format_mode")
    preview_limit = CSV_AUTO_SAMPLE_BYTES if mode == "automatic" else 2 * 1024 * 1024
    report = settings.get("_report_progress")
    label = source_reference_label(source)

    def notify(phase: str, **counts: Any) -> None:
        if callable(report):
            report({"phase": phase, "path": label, **counts})

    if isinstance(source, dict) and source.get("kind") == "zip":
        from app.zip_member_identity import select_zip_member
        notify("archive_open")
        with zipfile.ZipFile(Path(str(source.get("archive_path", ""))), "r") as archive:
            notify("member_open")
            with archive.open(select_zip_member(archive, str(source.get("member_path", ""))), "r") as handle:
                notify("read_bytes")
                raw = handle.read(preview_limit + 1)
    else:
        path = Path(str(source.get("path", ""))) if isinstance(source, dict) else Path(source)
        notify("file_open")
        with path.open("rb") as handle:
            notify("read_bytes")
            raw = handle.read(preview_limit + 1)
    notify("decode", bytes_read=len(raw))
    truncated = len(raw) > preview_limit
    raw = raw[:preview_limit]
    requested = str(settings.get("encoding", "utf-8-sig") or "utf-8-sig")
    if mode == "automatic":
        detected = detect_auto_csv_format(
            raw[:CSV_AUTO_SAMPLE_BYTES], label,
            truncated=truncated or len(raw) > CSV_AUTO_SAMPLE_BYTES,
            max_records=source_row_limit,
        )
        decoder = codecs.getincrementaldecoder(detected.encoding)(errors="strict")
        text = decoder.decode(raw[:CSV_AUTO_SAMPLE_BYTES], final=not truncated and len(raw) <= CSV_AUTO_SAMPLE_BYTES)
        return text, detected.encoding, detected
    if mode == "manual":
        text, encoding = decode_text_bytes_strict(raw, requested, label, allow_incomplete_tail=truncated)
    else:
        # Stored settings predating the explicit mode keep their legacy decoder.
        text, encoding = decode_text_bytes(raw, requested, label, allow_incomplete_tail=truncated)
    return text, encoding, None


def _compare_column_names(columns: list[str], common: list[str] | None,
                          label: str, settings: dict[str, Any]) -> list[str]:
    if str(settings.get("column_name_comparison", "exact")) == "exact":
        return list(columns)
    seen: dict[str, str] = {}
    conflicts = []
    for column in columns:
        previous = seen.get(str(column).casefold())
        if previous is not None and previous != column:
            conflicts.append((previous, column))
        else:
            seen[str(column).casefold()] = column
    if conflicts:
        pairs = ", ".join(f'"{left}" / "{right}"' for left, right in conflicts[:6])
        raise ValueError(
            f"{label}: Spaltennamen unterscheiden sich nur durch Groß-/Kleinschreibung: {pairs}. "
            'Für getrennte Spalten die Option "Exakter Vergleich mit Groß-/Kleinschreibung" verwenden'
        )
    if common:
        canonical = {str(value).casefold(): str(value) for value in common}
        return [canonical.get(str(column).casefold(), str(column)) for column in columns]
    return list(columns)


def read_csv_preview_columns(
    source: Path | dict[str, str], settings: dict[str, Any], file_index: int = 0,
    common_columns: list[str] | None = None, source_row_limit: int = 51,
) -> tuple[list[str], str, str, pd.DataFrame]:
    """Read admitted logical records; pandas never sees the unadmitted tail."""
    settings = dict(settings)
    header_mode = normalize_csv_header_mode(settings.get("header_mode", "first_row"))
    label = source_reference_label(source)
    try:
        limit = source_row_limit if settings.get("_step_type", "csv_merge") == "csv_merge" else None
        text, encoding, automatic = decode_csv_preview(source, settings, limit)
    except Exception as exc:
        exc.source_records_read = max(1, source_row_limit) if settings.get("csv_format_mode") == "automatic" else 0
        raise
    configured_delimiter = settings.get("delimiter", ";")
    quote = str(settings.get("quote_character", '"'))
    custom = list(settings.get("custom_columns", []) or [])
    manual = settings.get("csv_format_mode") == "manual"
    if automatic is not None:
        delimiter, quote = automatic.delimiter, automatic.quote_character
        header_mode = normalize_csv_header_mode(automatic.header_mode)
        custom = []
    elif manual:
        delimiter = "\t" if str(configured_delimiter) == "\\t" else str(configured_delimiter or ";")
    else:
        _columns, delimiter = detect_csv_columns(
            text, configured_delimiter=str(configured_delimiter or ";"),
            header_mode=header_mode, quote_character=quote, custom_columns=custom,
            max_rows=max(1, source_row_limit),
        )
    prepared, effective = prepare_csv_text(text, delimiter)
    if manual:
        effective = delimiter
    kwargs: dict[str, Any] = {"delimiter": effective}
    if quote:
        kwargs["quotechar"] = quote
    else:
        kwargs["quoting"] = csv.QUOTE_NONE
    rows: list[list[str]] = []
    records = 0
    stream = io.StringIO(prepared, newline="")
    try:
        reader = csv.reader(stream, **kwargs)
        while records < max(1, source_row_limit):
            try:
                row = next(reader)
            except StopIteration:
                break
            records += 1
            if row:
                rows.append(list(row))
    except csv.Error as exc:
        error = ValueError(f"{label}: Zeile {getattr(reader, 'line_num', '?')}: {exc}")
        error.source_records_read = min(max(1, source_row_limit), records + 1)
        raise error from exc
    prepared = prepared[:stream.tell()]
    if str(settings.get("column_structure_mode", "flexible")) == "flexible":
        has_header = header_mode == "each_file"
        if has_header and rows:
            raw_columns, data = list(rows[0]), rows[1:]
        else:
            raw_columns = list(custom)
            data = rows
        width = max([len(raw_columns), *(len(row) for row in data)], default=len(raw_columns))
        raw_columns.extend([""] * max(0, width - len(raw_columns)))
        columns = normalize_column_names(raw_columns[:width])
        normalized = [(list(row[:width]) + [""] * max(0, width - len(row))) for row in data[:50]]
        frame = pd.DataFrame(normalized, columns=columns)
    else:
        no_header = header_mode == "no_header"
        names = (custom or None) if no_header else None
        parser: dict[str, Any] = {
            "sep": effective, "header": None if no_header else 0, "names": names,
            "dtype": object, "keep_default_na": False,
            "nrows": max(0, source_row_limit - (0 if no_header else 1)),
        }
        if quote:
            parser["quotechar"] = quote
        else:
            parser["quoting"] = csv.QUOTE_NONE
        try:
            frame = pd.read_csv(io.StringIO(prepared), **parser)
        except pd.errors.EmptyDataError as exc:
            exc.source_records_read = records
            raise
        except pd.errors.ParserError as exc:
            error = ValueError(f"{label}: {exc}")
            error.source_records_read = records
            raise error from exc
        frame.columns = normalize_column_names([""] * len(frame.columns) if no_header and names is None else frame.columns)
        columns = [str(column) for column in frame.columns]
    try:
        columns = _compare_column_names(columns, common_columns, label, settings)
    except Exception as exc:
        exc.source_records_read = records
        raise
    if list(frame.columns) != columns:
        frame = frame.copy()
        frame.columns = columns
    frame.attrs["source_raw_columns"] = list(columns)
    frame.attrs["source_records_read"] = records
    protected = protect_source_column_names(columns)
    frame.columns = protected
    return protected, encoding, effective, frame


class _Reporter:
    def __init__(self, callback: Progress | None) -> None:
        self.callback = callback
        self.state: dict[str, Any] = {"phase": "start", "path": "", "folders": 0, "files": 0, "records": 0}

    def emit(self, phase: str, path: Any = "", **counts: Any) -> None:
        self.state.update(counts)
        self.state.update(phase=phase, path=str(path))
        if self.callback is not None:
            self.callback(dict(self.state))

    def receive(self, event: dict[str, Any]) -> None:
        event = dict(event)
        self.emit(str(event.pop("phase", "scan")), event.pop("path", ""), **event)


def _resolve(value: Any, base: Path) -> Path:
    path = Path(str(value))
    return path if path.is_absolute() else base / path


def _reconcile_exclusions(settings: dict[str, Any], base: Path, reporter: _Reporter) -> tuple[list[Any], list]:
    rules = settings.get("excluded_paths", []) or []
    corrected, changes = [], []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            # Invalid entries remain the ordinary settings validator's concern.
            corrected.append(copy.deepcopy(rule))
            continue
        reporter.emit("exclusion", rule.get("path", ""))
        updated, single_changes = reconcile_exclusion_types([rule], lambda raw: _resolve(raw, base))
        corrected.extend(updated)
        changes.extend((index, old, new, raw) for _row, old, new, raw in single_changes)
    return corrected, changes


def _hidden(path: Path, reporter: _Reporter) -> bool:
    if path.name.startswith("."):
        return True
    reporter.emit("hidden", path)
    try:
        attributes = getattr(path.stat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(int(attributes) & int(getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2)))


def _prepare_upstream(snapshot: dict[str, Any], reporter: _Reporter) -> dict[str, Any]:
    """Execute saved prerequisites inside this worker, never through a GUI thread."""
    context = snapshot.get("upstream") or {}
    if not isinstance(context, dict) or not context.get("scenario") or not context.get("reference"):
        raise ValueError(
            "Für die ausgewählte Dateiliste ist noch keine gespeicherte Ergebnistabelle verfügbar. "
            "Die vorherige Aufgabe zuerst ausführen oder eine Vorschau erzeugen"
        )
    from app.core.source_preview import source_preview_checkpoint, source_preview_snapshot
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository

    reporter.emit("upstream", context["reference"])
    raw_paths = context.get("paths", {})
    paths = AppPaths(
        app_dir=Path(raw_paths["app_dir"]), data_dir=Path(raw_paths["data_dir"]),
        scenarios_dir=Path(raw_paths["scenarios_dir"]), logs_dir=Path(raw_paths["logs_dir"]),
        portable_mode=bool(raw_paths.get("portable_mode", True)),
    )
    scenario, target = source_preview_snapshot(context["scenario"], str(context["reference"]))
    repository = ScenarioRepository(paths)
    runner = ScenarioRunner(
        repository, paths, scenario,
        # Actual completed task/record notifications are progress; elapsed-time
        # heartbeats are deliberately not manufactured by this engine.
        # The runner prefixes log lines with a clock. Logs are informational,
        # not an inactivity heartbeat; only actual steps/counters reset it.
        progress=lambda message: reporter.emit("upstream_log", str(context["reference"]), message=str(message)),
        step_changed=lambda index, status: reporter.emit("upstream", f"{index}:{status}"),
        task_progress=lambda index, current, total, label: reporter.emit(
            "upstream", str(label), upstream_current=int(current), upstream_total=int(total)),
    )
    try:
        result = runner.preview(target, CSV_STRUCTURE_SAMPLE_ROWS, full_file_references=True)
        producer = next(step for step in scenario["steps"] if str(step.get("id", "")) == target)
        return source_preview_checkpoint(result, str(context["reference"]), str(producer.get("output", "")))
    finally:
        runner.close()


def _candidate_references(snapshot: dict[str, Any], settings: dict[str, Any], base: Path,
                          reporter: _Reporter) -> Iterator[dict[str, str]]:
    if snapshot.get("step_type") == "csv_load":
        path = _resolve(settings.get("file", ""), base)
        reporter.emit("file", path)
        if str(settings.get("file", "")).strip() and path.is_file():
            yield {"kind": "file", "path": str(path)}
        return
    exclusions = SourceExclusionMatcher(settings, lambda raw: _resolve(raw, base))
    selected = copy.deepcopy(snapshot.get("selected_output"))
    if selected is not None:
        database = str(selected.get("checkpoint_database", "") or "").strip()
        table = str(selected.get("checkpoint_table", "") or "").strip()
        reporter.emit("checkpoint", database)
        if not database or not table or not _resolve(database, base).is_file():
            checkpoint = _prepare_upstream(snapshot, reporter)
            selected.update(checkpoint)
            snapshot["_selected_output_checkpoint"] = checkpoint
        references = iter_checkpoint_file_references(
            str(selected.get("checkpoint_database", "")), str(selected.get("checkpoint_table", "")),
            {".csv"}, allow_zip=True, limit=None, resolve_path=lambda value: _resolve(value, base),
            report_progress=reporter.receive,
        )
        accepted = 0
        try:
            while accepted < CSV_STRUCTURE_SAMPLE_FILES:
                reporter.emit("checkpoint", str(selected.get("checkpoint_database", "")))
                try:
                    reference = next(references)
                except StopIteration:
                    break
                if reference.get("kind") != "zip" and exclusions.reason(Path(str(reference.get("path", "")))):
                    continue
                accepted += 1
                yield reference
        finally:
            references.close()
        return
    raw_directory = str(settings.get("source_directory", "") or "").strip()
    if not raw_directory:
        return
    directory = _resolve(raw_directory, base)
    reporter.emit("folder", directory)
    if not directory.is_dir():
        return
    paths = iter_csv_structure_paths(
        directory, recursive=bool(settings.get("recursive", True)),
        include_hidden=bool(settings.get("include_hidden_files", True)),
        is_hidden_or_dot_path=lambda path: _hidden(path, reporter), exclusions=exclusions,
        mask=str(settings.get("file_mask", "*.csv") or "*.csv"), limit=CSV_STRUCTURE_SAMPLE_FILES,
        report_progress=reporter.receive,
    )
    try:
        while True:
            reporter.emit("scan", directory)
            try:
                path = next(paths)
            except StopIteration:
                break
            yield {"kind": "file", "path": str(path)}
    finally:
        paths.close()


def discover_csv_structure(snapshot: dict[str, Any], report_progress: Progress | None = None) -> dict[str, Any]:
    """Discover direct/checkpoint CSV structure with the shared file/record caps.

    This function is intended to run only in the supervised child. All path
    probes, exclusion reconciliation, upstream execution and parsing occur here.
    """
    snapshot = copy.deepcopy(snapshot)
    reporter = _Reporter(report_progress)
    result: dict[str, Any] = {
        "status": "error", "columns": [], "raw_columns": [],
        "preview": {"columns": [], "rows": []}, "encoding": "", "delimiter": "",
        "files": 0, "records": 0, "folders": 0, "errors": [], "exclusion_corrections": [],
    }
    references = None
    try:
        settings = copy.deepcopy(snapshot.get("settings") or {})
        step_type = str(snapshot.get("step_type", "csv_merge"))
        if step_type not in {"csv_load", "csv_merge"}:
            raise ValueError(f"CSV-Strukturerkennung unterstützt diesen Aufgabentyp nicht: {step_type}")
        settings["header_mode"] = normalize_csv_header_mode(
            settings.get("header_mode", "first_row"), multiple_files=step_type == "csv_merge",
        )
        settings["_step_type"] = step_type
        settings["_report_progress"] = reporter.receive
        base = Path(str(snapshot.get("base_directory") or os.getcwd()))
        corrected, changes = _reconcile_exclusions(settings, base, reporter)
        settings["excluded_paths"] = corrected
        result["exclusion_corrections"] = changes
        result["excluded_paths"] = corrected
        references = _candidate_references(snapshot, settings, base, reporter)
        common = None
        union: list[str] = []
        frames = []
        sample_size = CSV_STRUCTURE_SAMPLE_ROWS if step_type == "csv_merge" else 51
        maximum = CSV_STRUCTURE_SAMPLE_FILES if step_type == "csv_merge" else 1
        while result["files"] < maximum and result["records"] < sample_size:
            remaining = sample_size - result["records"]
            if settings.get("csv_format_mode") == "automatic" and remaining < 2:
                break
            reporter.emit("candidate", files=result["files"], records=result["records"])
            try:
                reference = next(references)
            except StopIteration:
                break
            index = result["files"]
            result["files"] += 1
            records_before = result["records"]
            label = source_reference_label(reference)
            reporter.emit("read", label, files=result["files"], records=result["records"])
            try:
                _columns, encoding, delimiter, frame = read_csv_preview_columns(
                    reference, settings, file_index=index, common_columns=common, source_row_limit=remaining,
                )
                used = frame.attrs.get("source_records_read", remaining)
                result["records"] = records_before + min(remaining, max(0, int(used)))
                raw = list(frame.attrs.get("source_raw_columns", frame.columns))
                if common is None:
                    common = list(raw)
                for column in raw:
                    if column not in union:
                        union.append(column)
                if not frame.empty:
                    frames.append(frame.head(10) if step_type == "csv_merge" else frame)
                result["encoding"] = result["encoding"] or encoding
                result["delimiter"] = result["delimiter"] or delimiter
            except Exception as exc:
                used = getattr(exc, "source_records_read", remaining)
                result["records"] = records_before + min(remaining, max(0, int(used)))
                result["errors"].append(f"{label}: {exc}")
            reporter.emit("read_done", label, files=result["files"], records=result["records"])
        if not result["files"]:
            raise ValueError("Keine CSV-Dateien in der ausgewählten Dateiliste oder Ordnersuche gefunden")
        if not union:
            raise ValueError("Die Struktur konnte aus keiner passenden CSV-Datei gelesen werden")
        protected = protect_source_column_names(union)
        for frame in frames:
            frame.columns = protect_source_column_names(
                frame.attrs.get("source_raw_columns", frame.columns), source_columns=union,
            )
        preview = (pd.concat(frames, ignore_index=True, sort=False).reindex(columns=protected)
                   if frames else pd.DataFrame(columns=protected))
        missing_mode = str(settings.get("missing_value_mode", "empty"))
        fill = {"kein_wert": "kein Wert", "unbekannt": "unbekannt",
                "custom": str(settings.get("missing_value_custom", ""))}.get(missing_mode, "")
        preview = preview.fillna(fill)
        result.update(status="ok", columns=protected, raw_columns=union,
                      preview={"columns": protected, "rows": preview.values.tolist()})
    except Exception as exc:
        result["message"] = str(exc)
        result["errors"].append(str(exc))
    finally:
        if references is not None:
            references.close()
        result["folders"] = int(reporter.state.get("folders", 0))
        if snapshot.get("_selected_output_checkpoint"):
            result["selected_output_checkpoint"] = dict(snapshot["_selected_output_checkpoint"])
        reporter.emit("done", files=result["files"], records=result["records"])
    return result
