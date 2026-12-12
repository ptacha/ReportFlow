"""Pull-driven filesystem candidates for the bounded CSV structure preview."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Iterator

from .source_exclusions import SourceExclusionMatcher


def iter_csv_structure_paths(
    directory: Path,
    *,
    recursive: bool,
    include_hidden: bool,
    is_hidden_or_dot_path: Callable[[Path], bool],
    exclusions: SourceExclusionMatcher,
    mask: str = '*.csv',
    limit: int = 25,
    report_progress: Callable[[dict[str, Any]], None] | None = None,
) -> Iterator[Path]:
    """Yield a matching file immediately; never enumerate a whole tree first.

    A depth-first scandir stack also closes every open directory when the
    consumer stops after its row budget or closes the generator early.
    """
    maximum = max(0, int(limit))
    if not maximum or exclusions.reason(directory, is_dir=True):
        return
    opened = []
    opened_paths = []
    produced = 0
    folders = 0
    entries = 0

    def report(phase: str, path: Path) -> None:
        if report_progress is not None:
            report_progress({"phase": phase, "path": str(path), "folders": folders, "entries": entries})

    try:
        report("folder_open", directory)
        opened.append(os.scandir(directory))
        opened_paths.append(directory)
        folders += 1
        while opened:
            report("folder_next", opened_paths[-1])
            try:
                entry = next(opened[-1])
            except StopIteration:
                opened.pop().close()
                opened_paths.pop()
                continue
            entries += 1
            path = directory / entry.name if len(opened) == 1 else Path(entry.path)
            try:
                report("entry_type", path)
                is_directory = entry.is_dir()
            except OSError:
                continue
            if is_directory:
                report("entry_link", path)
                if (recursive and not entry.is_symlink()
                        and not exclusions.reason(path, is_dir=True)
                        and (include_hidden or not is_hidden_or_dot_path(path))):
                    try:
                        report("folder_open", path)
                        opened.append(os.scandir(path))
                        opened_paths.append(path)
                        folders += 1
                    except OSError:
                        # Match os.walk's default behavior for inaccessible subfolders.
                        continue
                continue
            if path.suffix.lower() != '.csv' or not path.match(mask or '*.csv'):
                continue
            if not recursive:
                try:
                    report("entry_file", path)
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
            if ((not include_hidden and is_hidden_or_dot_path(path))
                    or exclusions.reason(path)):
                continue
            produced += 1
            yield path
            if produced >= maximum:
                return
    finally:
        for iterator in reversed(opened):
            iterator.close()
