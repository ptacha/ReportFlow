from __future__ import annotations

import copy
import tempfile
from pathlib import Path

import pandas as pd
import pytest

from app.barcode_pdf import BarcodeScanResult, _scan_page, selected_pdf_pages
from app.paths import AppPaths
from app.provenance import (
    PROVENANCE_SOURCE_FILE,
    PROVENANCE_SOURCE_PATH,
    PROVENANCE_SOURCE_ROW,
    attach_provenance,
    drop_internal_provenance,
    provenance_columns,
    visible_columns,
)
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import CREATABLE_TASK_TYPES, STEP_TEMPLATES
from app.tasks.pdf_runtime import _pdf_barcode_worker


ROOT = Path(__file__).resolve().parents[1]


def _environment(root: Path) -> tuple[AppPaths, ScenarioRepository]:
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return paths, ScenarioRepository(paths)


def test_barcode_page_selection_supports_first_all_and_clipped_range() -> None:
    assert selected_pdf_pages(4, {"scan_scope": "first"}) == ([1], "")
    assert selected_pdf_pages(4, {"scan_scope": "all"}) == ([1, 2, 3, 4], "")
    assert selected_pdf_pages(10, {"scan_scope": "range", "page_start": 3, "page_end": 5}) == ([3, 4, 5], "")

    pages, warning = selected_pdf_pages(4, {"scan_scope": "range", "page_start": 3, "page_end": 9})
    assert pages == [3, 4]
    assert "3-9" in warning
    assert "4 Seite(n)" in warning

    pages, warning = selected_pdf_pages(4, {"scan_scope": "range", "page_start": 8, "page_end": 9})
    assert pages == []
    assert "nicht verfügbar" in warning
    assert "4 Seite(n)" in warning


def test_barcode_range_validation_rejects_reversed_range() -> None:
    with pytest.raises(ValueError, match="letzte Seite"):
        selected_pdf_pages(10, {"scan_scope": "range", "page_start": 7, "page_end": 3})


def test_barcode_worker_keeps_file_when_requested_range_does_not_exist(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / "kurz.pdf"
    path.write_bytes(b"dummy")

    def fake_scan(_path, _settings):
        return BarcodeScanResult(
            page_count=2,
            pages=[],
            warning="Angeforderter Seitenbereich 5-7 ist nicht verfügbar; die PDF-Datei enthält nur 2 Seite(n)",
        )

    monkeypatch.setattr("app.tasks.pdf_runtime.scan_pdf_barcodes", fake_scan)
    rows, ok, has_barcodes, warning = _pdf_barcode_worker((str(path), {"scan_scope": "range"}))
    assert ok is True
    assert has_barcodes is False
    assert len(rows) == 1
    assert rows[0]["_Service.Dateiname"] == "kurz.pdf"
    assert rows[0]["_Service.Seitenanzahl"] == 2
    assert rows[0]["_Service.Seite"] is None
    assert rows[0]["_Service.Lesestatus"] == "Teilweise"
    assert rows[0]["_Service.Fehlermeldung"] == warning
    assert "nicht verfügbar" in warning


def test_barcode_editor_uses_first_all_and_range_without_scan_quality_option() -> None:
    source = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    barcode = source[source.index("def _build_pdf_barcode_scan"):source.index("def _build_xml_read")]
    assert barcode.index('self._form_group("Barcode-Typen")') < barcode.index('self._form_group("Seiten")')
    assert '("Nur erste Seite", "first")' in barcode
    assert '("Alle Seiten", "all")' in barcode
    assert '("Bereich", "range")' in barcode
    assert '"Seitenbereich", "range"' not in barcode
    assert "Scanqualität:" not in barcode
    assert 'self.widgets["scan_quality"]' not in barcode
    assert 'result.pop("scan_quality", None)' in source
    assert "scan_quality" not in STEP_TEMPLATES["pdf_barcode_scan"]


def test_barcode_scan_is_automatic_200_then_300_and_legacy_quality_is_irrelevant() -> None:
    from types import SimpleNamespace

    import numpy as np

    class Page:
        rect = SimpleNamespace(width=72.0, height=72.0)

        def __init__(self) -> None:
            self.dpis: list[int] = []

        def get_pixmap(self, *, dpi, colorspace, alpha):
            del colorspace, alpha
            self.dpis.append(int(dpi))
            return SimpleNamespace(samples=b"\x00", height=1, width=1)

    class Decoder:
        def __init__(self, hit_on_call: int) -> None:
            self.hit_on_call = hit_on_call
            self.calls = 0

        def read_barcodes(self, image, **kwargs):
            del image, kwargs
            self.calls += 1
            if self.calls != self.hit_on_call:
                return []
            return [SimpleNamespace(valid=True, format="qr", text="Treffer")]

    pymupdf = SimpleNamespace(csGRAY=object())

    first_page = Page()
    first_decoder = Decoder(hit_on_call=1)
    first_result = _scan_page(
        first_page, formats=["qr"], format_labels={"qr": "QR Code"},
        np=np, pymupdf=pymupdf, zxingcpp=first_decoder,
    )
    assert first_page.dpis == [200]
    assert first_result == [{"type": "QR Code", "value": "Treffer"}]

    retry_page = Page()
    retry_decoder = Decoder(hit_on_call=2)
    retry_result = _scan_page(
        retry_page, formats=["qr"], format_labels={"qr": "QR Code"},
        np=np, pymupdf=pymupdf, zxingcpp=retry_decoder,
    )
    assert retry_page.dpis == [200, 300]
    assert retry_result == [{"type": "QR Code", "value": "Treffer"}]

    runtime_source = (ROOT / "app" / "barcode_pdf.py").read_text(encoding="utf-8")
    assert 'settings.get("scan_quality"' not in runtime_source


def test_no_resume_prompt_and_every_start_reads_sources_afresh() -> None:
    source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert '"Unterbrochener Lauf gefunden"' not in source
    assert '"Fortsetzen (gespeicherten Datenstand verwenden)"' not in source
    assert "assess_resume_candidate" not in source
    assert 'snapshot_override=snapshot,' in source and 'output_stamp=str(getattr(summary,' in source
    assert "resume_run" not in (ROOT / "app" / "runner.py").read_text(encoding="utf-8")
    assert "resume_run" not in (ROOT / "app" / "workers.py").read_text(encoding="utf-8")


def test_task_chooser_uses_original_titles_only_without_extended_descriptions() -> None:
    source = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    chooser = source[source.index("def _build_type_page"):source.index("def _create_name_editor")]
    assert len(CREATABLE_TASK_TYPES) == 26
    assert {"ocr_text_search", "table_group", "csv_table_export"}.issubset(CREATABLE_TASK_TYPES)
    assert "button = TaskTypeButton(label, content)" in chooser
    assert "TASK_TYPE_DESCRIPTIONS" not in chooser
    assert "_compact_type_view_button" not in chooser
    assert "_detailed_type_view_button" not in chooser
    assert "_set_task_type_view_mode" not in source
    assert 'QSettings().value("task_type_view_mode"' not in source
    assert "self.grid.addWidget(button, row, column)" in source
    assert "Beschreibung folgt." not in source


def test_release_barcode_dependency_has_windows_python_313_wheel_preflight() -> None:
    release = (ROOT / "requirements-release.txt").read_text(encoding="utf-8")
    runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    build = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert "zxing-cpp==3.1.1" in release
    assert "zxing-cpp>=3.1.1,<4" in runtime
    assert 'set "BUILD_STAGE=Barcode-Wheel-Pruefung"' in build
    assert '--only-binary=:all: --no-deps' in build
    assert '--only-binary=zxing-cpp' in build
    assert build.index('set "BUILD_STAGE=Barcode-Wheel-Pruefung"') < build.index('set "BUILD_STAGE=Abhaengigkeiten"')


def test_release_requirements_are_exact_and_build_uses_release_file() -> None:
    requirements = (ROOT / "requirements-release.txt").read_text(encoding="utf-8").splitlines()
    lines = [line.strip() for line in requirements if line.strip() and not line.lstrip().startswith("#")]
    assert lines
    assert all("==" in line and not any(token in line for token in (">=", "<=", "~=", "!=", "<", ">")) for line in lines)
    build = (ROOT / "build_windows.bat").read_text(encoding="utf-8", errors="replace")
    assert "--requirement requirements-release.txt" in build
    assert "tools\\verify_release_requirements.py" in build
    assert "tools\\verify_release_requirements.py --installed" in build
    assert '"%PYTHON%" -m pip check' in build
    assert 'rmdir /s /q "%BUILD_VENV%"' in build
    assert "tools\\gui_soak_test.py --cycles 120" in build
    assert 'set "QT_QPA_PLATFORM=windows"' in build
    assert "--gui-smoke" in build


def test_release_gui_soak_uses_normal_gc_and_exe_smoke_creates_real_window() -> None:
    soak = (ROOT / "tools" / "gui_soak_test.py").read_text(encoding="utf-8")
    smoke = (ROOT / "app" / "gui_smoke.py").read_text(encoding="utf-8")
    assert "gc.enable()" in soak
    assert "gc.collect()" in soak
    assert "StepChainWidget" in soak
    assert "MainWindow" in smoke
    assert ".show()" in smoke
    assert ".close()" in smoke


def test_csv_conversion_error_contains_exact_source_file_path_and_physical_line() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source_path = root / "input.csv"
        source_path.write_text("ID;Datum\n1;falsch\n2;02.01.2026\n", encoding="utf-8")

        csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
        csv_settings.update({
            "file": str(source_path),
            "delimiter": ";",
            "header_mode": "first_row",
            "discovered_columns": ["ID", "Datum"],
            "selected_columns": ["ID", "Datum"],
        })
        conversion_settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
        conversion_settings.update({
            "rules": [{"column": "Datum", "operations": ["to_date"]}],
            "source_date_format": "%d.%m.%Y",
            "target_date_format": "%d.%m.%Y",
            "conversion_error_mode": "separate",
            "conversion_error_output": "errors",
        })
        scenario = {"id": "origin", "name": "Origin", "options": {}, "steps": []}
        runner = ScenarioRunner(repo, paths, scenario, run_id="origin_run")
        try:
            source = runner._csv_load({"inputs": {}, "output": "source", "settings": csv_settings})
            internal = source.head(10)
            assert internal[PROVENANCE_SOURCE_FILE].tolist() == ["input.csv", "input.csv"]
            assert internal[PROVENANCE_SOURCE_PATH].tolist() == [str(source_path), str(source_path)]
            assert internal[PROVENANCE_SOURCE_ROW].tolist() == [2, 3]
            runner.values["source"] = source
            outcome = runner._convert_data_types({
                "inputs": {"source": "source"},
                "output": "clean",
                "settings": conversion_settings,
            })
            assert drop_internal_provenance(outcome.value.head(10))["ID"].tolist() == ["2"]
            errors = outcome.extras["errors"].head(10)
            assert errors["_Service.ReportFlow_Quelldatei"].tolist() == ["input.csv"]
            assert errors["_Service.ReportFlow_Quellpfad"].tolist() == [str(source_path)]
            assert errors["_Service.ReportFlow_Quellzeile"].tolist() == [2]
        finally:
            runner.close()



def test_csv_provenance_uses_first_physical_line_for_quoted_multiline_record() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source_path = root / "multiline.csv"
        source_path.write_text(
            'ID;Text\n1;"erste Zeile\nzweite Zeile"\n2;normal\n',
            encoding="utf-8",
        )
        settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
        settings.update({
            "file": str(source_path),
            "delimiter": ";",
            "header_mode": "first_row",
            "discovered_columns": ["ID", "Text"],
            "selected_columns": ["ID", "Text"],
        })
        runner = ScenarioRunner(repo, paths, {"id": "multiline", "name": "Multiline", "steps": []}, run_id="multiline_run")
        try:
            source = runner._csv_load({"inputs": {}, "output": "source", "settings": settings})
            frame = source.head(10)
            assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2, 4]
        finally:
            runner.close()


def test_provenance_public_names_do_not_overwrite_user_columns() -> None:
    from app.provenance import expose_provenance_record

    record = {
        "ReportFlow_Quelldatei": "Benutzerwert",
        PROVENANCE_SOURCE_FILE: "input.csv",
        PROVENANCE_SOURCE_ROW: 7,
    }
    exposed = expose_provenance_record(record)
    assert exposed["ReportFlow_Quelldatei"] == "Benutzerwert"
    assert exposed["_Service.ReportFlow_Quelldatei"] == "input.csv"
    assert exposed["_Service.ReportFlow_Quellzeile"] == 7
    assert PROVENANCE_SOURCE_FILE not in exposed


def test_hidden_provenance_does_not_prevent_whole_row_deduplication() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "dedup_origin", "name": "Dedup", "steps": []}, run_id="dedup_run")
        try:
            frame = attach_provenance(
                pd.DataFrame({"ID": ["1", "1"], "Wert": ["gleich", "gleich"]}),
                source_file="eins.csv",
                source_path=str(root / "eins.csv"),
                source_rows=[2, 3],
            )
            frame.loc[frame.index[1], PROVENANCE_SOURCE_FILE] = "zwei.csv"
            frame.loc[frame.index[1], PROVENANCE_SOURCE_PATH] = str(root / "zwei.csv")
            source = runner._store().from_frame(frame, "source")
            runner.values["source"] = source
            outcome = runner._deduplicate({
                "inputs": {"source": "source"},
                "output": "clean",
                "settings": {
                    "deduplication": {
                        "columns_mode": "all",
                        "columns": [],
                        "keep": "first",
                        "case_sensitive": True,
                        "trim_strings": False,
                        "empty_values_as_duplicates": True,
                        "removed_output": "removed",
                    }
                },
            })
            assert outcome.value.row_count == 1
            assert outcome.extras["removed"].row_count == 1
            assert provenance_columns(outcome.value.columns)
        finally:
            runner.close()


def test_append_strict_compares_business_columns_but_keeps_provenance() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "append_origin", "name": "Append", "steps": []}, run_id="append_run")
        try:
            first = runner._store().from_frame(
                attach_provenance(
                    pd.DataFrame({"ID": ["1"], "Wert": ["A"]}),
                    source_file="a.csv", source_path=str(root / "a.csv"), source_rows=[2],
                ),
                "first",
            )
            second = runner._store().from_frame(
                attach_provenance(
                    pd.DataFrame({"ID": ["2"], "Wert": ["B"]}),
                    source_file="b.csv", source_path=str(root / "b.csv"), source_rows=[2],
                ),
                "second",
            )
            runner.values.update({"a": first, "b": second})
            outcome = runner._append_tables({
                "inputs": {"source_1": "a", "source_2": "b"},
                "output": "combined",
                "settings": {
                    "column_structure_mode": "strict",
                    "add_source_table_column": False,
                    "empty_table_action": "skip",
                },
            })
            assert visible_columns(outcome.value.columns) == ["ID", "Wert"]
            assert provenance_columns(outcome.value.columns)
            assert outcome.value.row_count == 2
        finally:
            runner.close()


def test_join_keeps_both_row_origins_even_with_selected_output_columns() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "join_origin", "name": "Join", "steps": []}, run_id="join_run")
        try:
            left = runner._store().from_frame(
                attach_provenance(
                    pd.DataFrame({"ID": ["1"], "Links": ["A"]}),
                    source_file="links.csv", source_path=str(root / "links.csv"), source_rows=[2],
                ),
                "left",
            )
            right = runner._store().from_frame(
                attach_provenance(
                    pd.DataFrame({"ID": ["1"], "Rechts": ["B"]}),
                    source_file="rechts.csv", source_path=str(root / "rechts.csv"), source_rows=[2],
                ),
                "right",
            )
            runner.values.update({"left": left, "right": right})
            outcome = runner._data_join({
                "inputs": {"left": "left", "right": "right"},
                "output": "joined",
                "settings": {
                    "join_type": "inner",
                    "keys": [{
                        "left_column": "ID", "right_column": "ID",
                        "left_transformations": [], "right_transformations": [],
                    }],
                    "left_columns_mode": "selected", "left_columns": ["ID", "Links"],
                    "right_columns_mode": "selected", "right_columns": ["Rechts"],
                    "right_suffix": "_right", "name_conflict_action": "suffix",
                    "multiple_matches": "expand", "unmatched_output": "", "right_unmatched_output": "",
                },
            })
            assert visible_columns(outcome.value.columns) == ["ID", "Links", "Rechts"]
            hidden = provenance_columns(outcome.value.columns)
            assert len(hidden) == 14
            assert any(column.endswith("_right") for column in hidden)
        finally:
            runner.close()


def test_consolidation_conflict_check_ignores_different_source_coordinates() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "con_origin", "name": "Con", "steps": []}, run_id="con_run")
        try:
            first = runner._store().from_frame(
                attach_provenance(
                    pd.DataFrame({"ID": ["1"], "Wert": ["gleich"]}),
                    source_file="a.csv", source_path=str(root / "a.csv"), source_rows=[2],
                ),
                "first",
            )
            second = runner._store().from_frame(
                attach_provenance(
                    pd.DataFrame({"ID": ["1"], "Wert": ["gleich"]}),
                    source_file="b.csv", source_path=str(root / "b.csv"), source_rows=[9],
                ),
                "second",
            )
            runner.values.update({"a": first, "b": second})
            outcome = runner._multi_source_consolidate({
                "inputs": {"source_1": "a", "source_2": "b"},
                "output": "consolidated",
                "settings": {
                    "keys": [{"source_1": "ID", "source_2": "ID"}],
                    "key_transformation": "none",
                    "value_conflict": "error",
                    "separator_mode": "linebreak",
                    "custom_separator": "; ",
                    "key_scope": "all",
                    "duplicate_key_action": "error",
                    "add_source_proof_column": False,
                },
            })
            assert outcome.value.row_count == 1
            assert visible_columns(outcome.value.columns) == ["ID", "Wert"]
            assert provenance_columns(outcome.value.columns)
        finally:
            runner.close()

def _cancel_scenario(root: Path, source_path: Path) -> dict:
    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update({
        "file": str(source_path),
        "delimiter": ";",
        "header_mode": "first_row",
        "discovered_columns": ["ID", "Name"],
        "selected_columns": ["ID", "Name"],
    })
    sort_settings = copy.deepcopy(STEP_TEMPLATES["sort_rows"])
    sort_settings["columns"] = [{"column": "ID", "ascending": True}]
    excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel_settings.update({
        "output_file_name": str(root / "result.xlsx"),
        "overwrite": True,
        "include_run_info": False,
        "sheets": [{
            "input": "source", "sheet_name": "Ergebnis", "selected_columns": ["ID", "Name"],
            "selected_columns_order": ["ID", "Name"], "rename_columns": {},
        }],
    })
    return {
        "id": "restart", "name": "Restart", "scenario_revision": 1, "options": {},
        "steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "source", "settings": csv_settings},
            {"id": "2", "name": "Sortieren", "type": "sort_rows", "inputs": {"source": "source"}, "output": "sorted", "settings": sort_settings},
            {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "sorted"}, "output": "excel", "settings": excel_settings},
        ],
    }


def test_cancelled_run_is_not_resumable_and_fresh_start_reads_modified_data() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source_path = root / "input.csv"
        source_path.write_text("ID;Name\n2;B\n1;A\n", encoding="utf-8")
        scenario = _cancel_scenario(root, source_path)
        should_cancel = {"value": False}

        def status_changed(index: int, status: str) -> None:
            if index == 0 and status in {"success", "warning"}:
                should_cancel["value"] = True

        first = ScenarioRunner(
            repo, paths, scenario, run_id="stopped_run",
            step_changed=status_changed, cancel_check=lambda: should_cancel["value"],
        )
        try:
            interrupted = first.run()
        finally:
            first.close()
        assert interrupted["status"] == "cancelled"
        assert interrupted["steps"][0]["status"] == "success"
        assert "checkpoint_format_version" not in interrupted
        assert "resume_count" not in interrupted
        assert repo.latest_run(scenario["id"])["status"] == "cancelled"

        # New data must be read from scratch, not from the stopped execution.
        source_path.write_text("ID;Name\n5;Neu\n", encoding="utf-8")
        second = ScenarioRunner(repo, paths, scenario, run_id="fresh_run")
        try:
            completed = second.run()
            sorted_frame = drop_internal_provenance(second.values["sorted"].head(10))
        finally:
            second.close()
        assert completed["id"] == "fresh_run"
        assert completed["status"] == "success"
        assert [record["status"] for record in completed["steps"]] == ["success", "success", "success"]
        assert sorted_frame["ID"].tolist() == ["5"]
        assert (root / "result.xlsx").is_file()


def test_stop_avoids_vacuum_and_synchronous_cache_pruning(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source_path = root / "input.csv"
        source_path.write_text("ID;Name\n2;B\n1;A\n", encoding="utf-8")
        scenario = _cancel_scenario(root, source_path)
        should_cancel = {"value": False}

        def status_changed(index: int, status: str) -> None:
            if index == 0 and status in {"success", "warning"}:
                should_cancel["value"] = True

        runner = ScenarioRunner(
            repo, paths, scenario, run_id="stopped_fast",
            step_changed=status_changed, cancel_check=lambda: should_cancel["value"],
        )
        monkeypatch.setattr(repo, "prune_run_caches", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("stop must not prune caches")))
        from app.disk_table import RunTableStore
        monkeypatch.setattr(RunTableStore, "compact_if_worthwhile", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("stop must not VACUUM")))
        try:
            result = runner.run()
        finally:
            runner.close()
        assert result["status"] == "cancelled"
        assert len(result["steps"]) == len(scenario["steps"])
        assert result["steps"][1]["status"] == "skipped"
        assert result["steps"][2]["status"] == "skipped"


def test_legacy_interrupted_run_metadata_cannot_reactivate_resume() -> None:
    """Old 7.0.0.7 checkpoints remain history, never an input to new execution."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source_path = root / "input.csv"
        source_path.write_text("ID;Name\n9;Aktuell\n", encoding="utf-8")
        scenario = _cancel_scenario(root, source_path)
        repo.save_run(scenario["id"], {
            "id": "legacy_stopped", "scenario_id": scenario["id"],
            "scenario_name": scenario["name"], "started_at": "2026-10-08T12:00:00",
            "status": "cancelled", "checkpoint_format_version": 1,
            "pipeline_database": str(root / "obsolete_pipeline.sqlite"),
            "steps": [{"step_id": "1", "type": "csv_load", "status": "success", "checkpoint_table": "old_csv"}],
        })
        runner = ScenarioRunner(repo, paths, scenario, run_id="new_without_checkpoint")
        try:
            result = runner.run()
            records = drop_internal_provenance(runner.values["sorted"].head(10))
        finally:
            runner.close()
        assert result["status"] == "success"
        assert result["id"] == "new_without_checkpoint"
        assert records["Name"].tolist() == ["Aktuell"]
        assert any(r.get("id") == "legacy_stopped" and r.get("checkpoint_format_version") == 1 for r in repo.list_runs(scenario["id"]))
        assert not (root / "obsolete_pipeline.sqlite").exists()


def test_cancelled_sqlite_cache_is_deleted_after_close_without_waiting(monkeypatch) -> None:
    import app.core.run_context as context_module

    scheduled: list[dict] = []

    class CapturedThread:
        def __init__(self, **kwargs):
            scheduled.append(kwargs)

        def start(self) -> None:
            # Deliberately do not run deletion synchronously in close().
            pass

    monkeypatch.setattr(context_module, "Thread", CapturedThread)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source = root / "input.csv"
        source.write_text("ID;Name\n1;Eintrag\n", encoding="utf-8")
        scenario = _cancel_scenario(root, source)
        stop = {"value": False}

        def on_step(index: int, status: str) -> None:
            if index == 0 and status == "success":
                stop["value"] = True

        runner = ScenarioRunner(repo, paths, scenario, run_id="cancel_clean", step_changed=on_step, cancel_check=lambda: stop["value"])
        result = runner.run()
        cache_dir = repo.cache_dir(scenario["id"]) / "cancel_clean"
        assert cache_dir.is_dir()
        runner.close()
        assert result["status"] == "cancelled"
        assert result["pipeline_database"] == ""
        assert all(not record.get("checkpoint_table") for record in result["steps"])
        assert all(not record.get("additional_output_checkpoints") for record in result["steps"])
        assert len(scheduled) == 1
        assert scheduled[0]["daemon"] is True
        assert cache_dir.is_dir(), "close() must not synchronously delete the large SQLite cache"
        scheduled[0]["target"](*scheduled[0]["args"])
        assert not cache_dir.exists()
        assert repo.latest_run(scenario["id"])["status"] == "cancelled"
