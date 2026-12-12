"""Filesystem-only CSV discovery. ZIP members are intentionally unaffected."""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from ..columns import normalize_source_column_names, source_column_references
from ..system_columns import system_source_columns

from ..source_exclusions import ExclusionReport, SourceExclusionMatcher


def iter_csv_paths(
    source: Path,
    *,
    check_cancelled: Callable[[], None],
    is_hidden_or_dot_path: Callable[[Path], bool],
    recursive: bool,
    include_hidden: bool,
    exclusions: SourceExclusionMatcher | None,
    report: ExclusionReport | None,
    on_error: Callable[[OSError], None] | None = None,
) -> Iterator[Path]:
    root_reason = exclusions.reason(source, is_dir=True) if exclusions is not None else ""
    if root_reason:
        if report is not None:
            report.record("folder", source, root_reason)
        return
    if recursive:
        for root, directory_names, file_names in os.walk(source, onerror=on_error):
            check_cancelled()
            root_path = Path(root)
            kept_dirs: list[str] = []
            for name in directory_names:
                check_cancelled()
                directory = root_path / name
                reason = exclusions.reason(directory, is_dir=True) if exclusions is not None else ""
                if reason:
                    if report is not None:
                        report.record("folder", directory, reason)
                    continue
                if not include_hidden and is_hidden_or_dot_path(directory):
                    continue
                kept_dirs.append(name)
            directory_names[:] = kept_dirs
            for name in file_names:
                check_cancelled()
                path = root_path / name
                if path.suffix.lower() != ".csv":
                    continue
                if not include_hidden and is_hidden_or_dot_path(path):
                    continue
                yield path
    else:
        for path in source.iterdir():
            check_cancelled()
            if path.suffix.lower() != ".csv" or not path.is_file():
                continue
            if not include_hidden and is_hidden_or_dot_path(path):
                continue
            yield path


def empty_csv_merge_result(runner: Any, step: dict, settings: dict, report: ExclusionReport):
    """A report-only merge is still exportable when every CSV was excluded."""
    context = settings.get("discovered_columns") or settings.get("custom_columns") or []
    selected = settings.get("selected_columns") or []
    columns = (source_column_references(selected, context) if selected
               else normalize_source_column_names(context or ["Spalte1"]))
    reserved = [*columns, *(settings.get("discovered_columns", []) or [])]
    columns.extend(system_source_columns(settings, data_columns=reserved))
    table_name = runner._store().new_name(str(step.get("output") or "csv_merge"))
    runner._store().append_frame(
        table_name, pd.DataFrame(columns=columns), create=True,
        logical_types={column: "text" for column in columns},
    )
    return report.outcome(runner._store().ref(table_name))
