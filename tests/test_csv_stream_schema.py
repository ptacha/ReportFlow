"""One-pass staging keeps late headers separate from generated metadata."""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.provenance import (
    PROVENANCE_SOURCE_ROW, attach_provenance, drop_internal_provenance,
    provenance_logical_type_overrides,
)
from app.system_columns import QUELLDATEI, QUELLPFAD
from app.task_catalog import STEP_TEMPLATES
from app.tasks.csv_stream_schema import CsvStreamSchema
from app.core.execution import ScenarioCancelled
from test_service_source_metadata_7313 import runner


class Staging:
    def __init__(self, runner, **overrides):
        self.runner = runner
        self.settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
        self.settings.update({"csv_format_mode": "manual", "discovered_columns": [], "selected_columns": [],
                              "column_structure_mode": "flexible", **overrides})
        self.schema = CsvStreamSchema(runner, self.settings)
        self.store = runner._store()
        self.table = self.store.new_name("schema_staging")
        self.created = False

    def file(self, index, blocks):
        path = Path(self.runner.paths.app_dir) / f"file_{index}.csv"
        self.schema.start_file(index, str(path))
        total = 0
        for names, rows in blocks:
            ids = self.schema.map_columns(names, self.settings, None, str(path))
            frame = pd.DataFrame(rows, columns=ids)
            frame = attach_provenance(frame, source_file=path.name, source_path=str(path),
                                      source_rows=list(range(total + 2, total + len(frame) + 2)))
            shape = self.schema.record_chunk(index, len(frame), frame.columns)
            frame[self.schema.file_column] = index
            frame[self.schema.shape_column] = shape
            frame[self.schema.source_file_column] = path.name
            frame[self.schema.source_path_column] = str(path)
            columns = list(dict.fromkeys([*self.schema.staging_columns, *frame.columns]))
            frame = frame.reindex(columns=columns).fillna(self.runner._missing_value_fill(self.settings))
            self.store.append_frame(self.table, frame, create=not self.created,
                                    new_column_fill=self.runner._missing_value_fill(self.settings),
                                    logical_types={**{column: "text" for column in frame},
                                                   **provenance_logical_type_overrides(frame.columns),
                                                   self.schema.file_column: "integer",
                                                   self.schema.shape_column: "integer"})
            self.created = True
            total += len(frame)
        self.schema.finish_file(index, total)

    def result(self):
        return self.schema.finalize(self.store, self.table, "final")


def test_late_business_service_header_does_not_overwrite_generated_metadata(runner):
    staging = Staging(runner, add_source_file_column=True, add_source_path_column=True)
    staging.file(0, [(["ID", "Quelldatei"], [["0005", "business-first"]])])
    staging.file(1, [(["ID", "Quelldatei", "_service.quelldatei"],
                      [["0006", "business-last", "reserved"]])])
    ref = staging.result()
    result = drop_internal_provenance(ref.head(10))
    assert result.columns.tolist() == ["ID", "Quelldatei", "_service.quelldatei", QUELLDATEI + "_2", QUELLPFAD]
    assert result["ID"].tolist() == ["0005", "0006"]
    assert result["_service.quelldatei"].tolist() == ["", "reserved"]
    assert result[QUELLDATEI + "_2"].tolist() == ["file_0.csv", "file_1.csv"]
    assert ref.logical_types["ID"] == "text"
    assert ref.logical_types[PROVENANCE_SOURCE_ROW] == "integer"
    assert staging.schema.kept_files == staging.schema.kept_rows == 2


def test_late_literal_public_alias_and_private_looking_header_both_survive(runner):
    private = "__ReportFlow_Herkunft_Datei"
    public = "Quelle_" + private
    staging = Staging(runner)
    staging.file(0, [(["ID", private], [["1", "private-looking-business"]])])
    staging.file(1, [(["ID", public], [["2", "literal-business"]])])
    ref = staging.result()
    frame = ref.head(10)
    visible = drop_internal_provenance(frame)
    assert visible.columns.tolist() == ["ID", public + "_2", public]
    assert visible[public + "_2"].tolist() == ["private-looking-business", ""]
    assert visible[public].tolist() == ["", "literal-business"]
    assert frame["__ReportFlow_Herkunft_Datei"].tolist() == ["file_0.csv", "file_1.csv"]


def test_ambiguous_saved_private_alias_selection_still_requires_structure_refresh(runner):
    private = "__ReportFlow_Herkunft_Datei"
    public = "Quelle_" + private
    staging = Staging(runner, selected_columns=[public], discovered_columns=[public])
    staging.file(0, [([private], [["a"]])])
    staging.file(1, [([public], [["b"]])])
    with pytest.raises(ValueError, match="Spaltenstruktur erneut ermitteln"):
        staging.result()


def test_exact_case_distinct_fields_keep_values_and_declared_text_types(runner):
    staging = Staging(runner, column_name_comparison="exact")
    staging.file(0, [(["ID", "id"], [["0001", "0002"]])])
    result = staging.result()
    assert drop_internal_provenance(result.head()).to_dict("records") == [{"ID": "0001", "id": "0002"}]
    assert result.logical_types["ID"] == result.logical_types["id"] == "text"


def test_insensitive_names_use_first_seen_spelling_for_later_new_columns(runner):
    staging = Staging(runner, column_name_comparison="insensitive")
    staging.file(0, [(["ID"], [["1"]])])
    staging.file(1, [(["id", "Amount"], [["2", "5.0"]])])
    staging.file(2, [(["ID", "amount"], [["3", "5,0"]])])
    result = drop_internal_provenance(staging.result().head(10))
    assert result.columns.tolist() == ["ID", "Amount"]
    assert result["Amount"].tolist() == ["", "5.0", "5,0"]


@pytest.mark.parametrize("action", ["skip", "skip_file", "fill", "error"])
def test_selected_missing_policy_uses_actual_chunk_shape_not_final_file_union(runner, action):
    staging = Staging(runner, selected_columns=["ID", "Extra"], discovered_columns=["ID", "Extra"],
                      missing_column_action=action, missing_value_mode="custom", missing_value_custom="MISSING")
    staging.file(0, [(["ID"], [["1"]]), (["ID", "Extra"], [["2", "kept"]])])
    if action == "error":
        with pytest.raises(KeyError, match="Extra"):
            staging.result()
        return
    result = drop_internal_provenance(staging.result().head(10))
    if action in {"skip", "skip_file"}:
        assert result.to_dict("records") == [{"ID": "2", "Extra": "kept"}]
        assert staging.schema.kept_rows == staging.schema.kept_files == 1
    else:
        assert result.to_dict("records") == [{"ID": "1", "Extra": "MISSING"}, {"ID": "2", "Extra": "kept"}]


def test_header_only_file_reserves_late_service_name_without_rows(runner):
    staging = Staging(runner, add_source_file_column=True)
    staging.file(0, [(["ID"], [["1"]])])
    staging.schema.start_file(1, "header.csv")
    staging.schema.map_columns(["ID", QUELLDATEI], staging.settings, None, "header.csv")
    staging.schema.finish_file(1, 0)
    result = drop_internal_provenance(staging.result().head(10))
    assert result.columns.tolist() == ["ID", QUELLDATEI, QUELLDATEI + "_2"]
    assert result.iloc[0].tolist() == ["1", "", "file_0.csv"]


def test_selection_reserves_unselected_source_name_for_metadata(runner):
    staging = Staging(runner, selected_columns=["ID"], discovered_columns=["ID", QUELLDATEI],
                      add_source_file_column=True)
    staging.file(0, [(["ID", QUELLDATEI], [["1", "business"]])])
    result = drop_internal_provenance(staging.result().head(10))
    assert result.columns.tolist() == ["ID", QUELLDATEI + "_2"]
    assert result.iloc[0].tolist() == ["1", "file_0.csv"]


def test_include_new_projection_and_missing_fill_remain_in_source_order(runner):
    staging = Staging(runner, selected_columns=["ID"], discovered_columns=["ID", "Excluded"],
                      include_new_columns=True)
    staging.file(0, [(["ID", "Excluded"], [["1", "ignored"]])])
    staging.file(1, [(["ID", "Late"], [["2", "new"]])])
    result = drop_internal_provenance(staging.result().head(10))
    assert result.to_dict("records") == [{"ID": "1", "Late": ""}, {"ID": "2", "Late": "new"}]


def test_all_rows_skipped_cannot_publish_a_successful_empty_result(runner):
    staging = Staging(runner, selected_columns=["Missing"], missing_column_action="skip_file")
    staging.file(0, [(["ID"], [["1"]])])
    with pytest.raises(ValueError, match="keine CSV-Dateien übrig"):
        staging.result()


def test_cancellation_immediately_after_local_projection_removes_unpublished_table(runner, monkeypatch):
    staging = Staging(runner)
    staging.file(0, [(["ID"], [["0001"]])])
    original = staging.store.create_as_select
    created = []

    def after_commit(*args, **kwargs):
        result = original(*args, **kwargs)
        created.append(result.table_name)
        monkeypatch.setattr(runner, "_check_cancelled", lambda: (_ for _ in ()).throw(ScenarioCancelled("cancel")))
        return result

    monkeypatch.setattr(staging.store, "create_as_select", after_commit)
    with pytest.raises(ScenarioCancelled):
        staging.result()
    with staging.store.connect() as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert created and not (set(created) & tables)


def test_preview_budget_counts_accepted_rows_without_publishing_final_schema(runner):
    staging = Staging(runner, selected_columns=["Wanted"], missing_column_action="skip_file")
    staging.file(0, [(["Other"], [[str(i)] for i in range(100)])])
    assert staging.schema.preview_accepted_rows() == 0
    assert staging.schema.kept_rows == 0
    assert "_source_column_context" not in staging.settings
    staging.file(1, [(["Wanted"], [["0001"], ["0002"]])])
    assert staging.schema.preview_accepted_rows() == 2
    assert staging.schema.kept_rows == 0
    assert "_source_column_context" not in staging.settings
    result = drop_internal_provenance(staging.result().head(10))
    assert result["Wanted"].tolist() == ["0001", "0002"]
    assert staging.schema.kept_rows == 2
