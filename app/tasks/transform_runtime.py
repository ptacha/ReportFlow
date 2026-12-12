from __future__ import annotations

from typing import Any, Callable

import pandas as pd

from ..disk_table import DiskTableRef
from ..core.diagnostics import log_ignored_exception


class TransformTaskRuntimeMixin:
    def _transform_table_chunks(
        self,
        step: dict[str, Any],
        transform: Callable[[pd.DataFrame, int], pd.DataFrame],
        *,
        input_name: str = "source",
        label: str = "transform",
        logical_types: dict[str, str] | None = None,
        display_formats: dict[str, str] | None = None,
        output_columns: list[str] | None = None,
    ) -> DiskTableRef:
        source = self._table_ref(step, input_name)
        table_name = self._store().new_name(str(step.get("output") or label))
        created = False
        processed = 0
        total = source.row_count
        try:
            for chunk in self._store().iter_chunks(source, chunk_size=self.chunk_size):
                self._check_cancelled()
                result = transform(chunk, processed)
                if result is None:
                    result = pd.DataFrame()
                inherited_types = dict(source.logical_types if logical_types is None else logical_types)
                inherited_formats = dict(source.display_formats if display_formats is None else display_formats)
                self._store().append_frame(
                    table_name, result, create=not created, logical_types=inherited_types, display_formats=inherited_formats
                )
                created = True
                processed += len(chunk)
                self._report_task_progress(min(processed, total), max(1, total), f"Zeilen verarbeitet: {min(processed, total)}/{total}")
            if not created:
                inherited_types = dict(source.logical_types if logical_types is None else logical_types)
                inherited_formats = dict(source.display_formats if display_formats is None else display_formats)
                self._store().append_frame(
                    table_name, pd.DataFrame(columns=list(output_columns or source.columns)), create=True,
                    logical_types=inherited_types, display_formats=inherited_formats
                )
            return self._store().ref(table_name)
        except Exception:
            # A later chunk must not leave a partially calculated/filtered table
            # or its schema metadata behind after failure or cancellation.
            try:
                self._store().drop(table_name)
            except Exception as cleanup_error:
                log_ignored_exception(f"Temporäre Ergebnistabelle konnte nicht entfernt werden: {table_name}", cleanup_error)
            raise
