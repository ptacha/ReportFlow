"""ZIP source exclusions reuse the existing file/folder editor and save rules."""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QToolButton

from app.models import new_step
from app.system_columns import ZIP_CONTENT_SCHEMA
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import ExcludedPathsEditor, SettingsPage, StepDialog


@pytest.fixture
def gui():
    app = QApplication.instance() or QApplication(["zip-exclusions"])
    widgets = []

    def keep(widget):
        widgets.append(widget)
        return widget

    yield app, keep
    for widget in reversed(widgets):
        widget.close()
        widget.deleteLater()
    app.processEvents()


def settings_for(folder, **changes):
    settings = copy.deepcopy(STEP_TEMPLATES["zip_content"])
    settings["source_directory"] = str(folder)
    settings.update(changes)
    return settings


def test_zip_defaults_keep_exclusions_optional_and_owner_control_absent(gui):
    _app, keep = gui
    assert STEP_TEMPLATES["zip_content"]["excluded_paths"] == []
    assert STEP_TEMPLATES["zip_content"]["excluded_output"] == ""
    page = keep(SettingsPage("zip_content", {}))
    assert isinstance(page.widgets["excluded_paths"], ExcludedPathsEditor)
    assert page.value()["excluded_paths"] == []
    assert page.value()["excluded_output"] == ""
    assert not page.widgets["save_excluded_output"].isChecked()
    assert "owner_mode" not in page.widgets


def test_zip_uses_same_last_section_and_actions_as_file_listing(gui):
    _app, keep = gui
    definitions = [{"type": "folder", "path": r"C:\Archiv"},
                   {"type": "file", "path": r"C:\Daten\skip.zip"}]
    pages = [keep(SettingsPage(kind, {"excluded_paths": definitions}))
             for kind in ("file_list", "zip_content")]
    for page in pages:
        assert page.sections[-1][0] == "Auszuschließende Dateien und Ordner (optional)"
        editor = page.widgets["excluded_paths"]
        assert isinstance(editor, ExcludedPathsEditor)
        assert [editor.table.horizontalHeaderItem(i).text() for i in range(3)] == ["Typ", "Pfad", "Aktionen"]
        assert editor.definitions() == definitions
        for row in range(2):
            assert [button.property("tableActionIcon") for button in editor.table.cellWidget(row, 2).findChildren(QToolButton)] == ["folder", "delete"]


@pytest.mark.parametrize("report", ["", "Ausgeschlossene_ZIP"])
def test_zip_exclusion_paths_and_report_survive_save_and_reopen(gui, tmp_path, report):
    _app, keep = gui
    definitions = [{"type": "folder", "path": str(tmp_path / "skip")},
                   {"type": "file", "path": str(tmp_path / "bad.zip")}]
    page = keep(SettingsPage("zip_content", settings_for(tmp_path, excluded_paths=definitions, excluded_output=report)))
    saved = page.value()
    assert saved["excluded_paths"] == definitions
    assert saved["excluded_output"] == report
    assert "save_excluded_output" not in saved
    reopened = keep(SettingsPage("zip_content", saved))
    assert reopened.widgets["excluded_paths"].definitions() == definitions
    assert reopened.widgets["save_excluded_output"].isChecked() == bool(report)
    assert reopened.value()["excluded_output"] == report


def test_enabling_report_gets_stable_unique_name_from_step_id(gui, tmp_path):
    _app, keep = gui
    outputs = []
    for suffix in ("zip_one", "zip_two"):
        step = new_step("zip_content", settings_for(tmp_path))
        step["id"] = suffix
        dialog = keep(StepDialog(step, [], base_directory=tmp_path))
        page = dialog._settings_pages["zip_content"]
        page.widgets["save_excluded_output"].setChecked(True)
        result = dialog.value()
        assert result["settings"]["excluded_output"].startswith("Ausgeschlossene_Eintraege_")
        assert result["settings"]["excluded_output"] != "__AUTO__"
        assert result["schema"] == list(ZIP_CONTENT_SCHEMA)
        reopened = keep(StepDialog(result, [], base_directory=tmp_path))
        assert reopened.value()["settings"]["excluded_output"] == result["settings"]["excluded_output"]
        outputs.append(result["settings"]["excluded_output"])
    assert len(set(outputs)) == 2


def test_disabling_zip_report_removes_saved_output_name(gui, tmp_path):
    _app, keep = gui
    page = keep(SettingsPage("zip_content", settings_for(tmp_path, excluded_output="old_report")))
    page.widgets["save_excluded_output"].setChecked(False)
    assert page.value()["excluded_output"] == ""


def test_main_zip_wizard_blocks_an_unfinished_exclusion(gui, tmp_path, monkeypatch):
    import app.ui.dialogs as dialogs

    _app, keep = gui
    step = new_step("zip_content", settings_for(tmp_path))
    editor = keep(StepDialog(step, [], base_directory=tmp_path))
    exclusions = editor._settings_pages["zip_content"].widgets["excluded_paths"]
    exclusions._add_inline_row()
    warnings, accepted = [], []
    monkeypatch.setattr(dialogs.QMessageBox, "warning", lambda *_args: warnings.append(_args[2]))
    editor.accepted.connect(lambda: accepted.append(True))
    editor._finish()
    assert warnings
    assert not accepted
    assert exclusions.definitions() == [{"type": "file", "path": ""}]


def test_main_zip_wizard_validates_exclusion_rules(gui, tmp_path, monkeypatch):
    import app.ui.dialogs as dialogs

    _app, keep = gui
    editor = keep(StepDialog(new_step("zip_content", settings_for(tmp_path)), [], base_directory=tmp_path))
    page = editor._settings_pages["zip_content"]
    invalid = settings_for(tmp_path, excluded_paths=[{"type": "invalid", "path": str(tmp_path)}])
    monkeypatch.setattr(page, "value", lambda: invalid)
    warnings = []
    monkeypatch.setattr(dialogs.QMessageBox, "warning", lambda *_args: warnings.append(_args[2]))
    assert not editor._validate_all_settings()
    assert any("Datei oder Ordner" in text for text in warnings)


def test_main_zip_wizard_corrects_wrong_existing_type_before_save(gui, tmp_path, monkeypatch):
    import app.ui.dialogs as dialogs

    _app, keep = gui
    example = tmp_path / "skip.zip"
    example.write_bytes(b"source contents must not be opened during type correction")
    settings = settings_for(tmp_path, excluded_paths=[{"type": "folder", "path": str(example)}])
    editor = keep(StepDialog(new_step("zip_content", settings), [], base_directory=tmp_path))
    events = []
    monkeypatch.setattr(dialogs.QMessageBox, "information", lambda *_args: events.append(_args[2]))
    editor.accepted.connect(lambda: events.append("saved"))
    editor._finish()
    assert len(events) == 2
    assert "Ordner → Datei" in events[0]
    assert events[1] == "saved"
    assert editor.value()["settings"]["excluded_paths"] == [{"type": "file", "path": str(example)}]
    editor._finish()
    assert events.count("saved") == 2 and len(events) == 3


@pytest.fixture
def zip_window(gui, tmp_path):
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow

    app, keep = gui
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("ZIP exclusions")
    step = new_step("zip_content", settings_for(tmp_path, excluded_output="zip_excluded",
        excluded_paths=[{"type": "folder", "path": str(tmp_path / "skip")}]))
    step["output"] = "zip_members"
    scenario["steps"] = [step]
    repository.save_scenario(scenario)
    window = keep(MainWindow(repository, paths))
    window.current_scenario = scenario
    window.refresh_steps(select_row=0)
    app.processEvents()
    return window, step


def test_zip_report_is_offered_as_source_and_shown_in_graph(zip_window, monkeypatch):
    from app.source_exclusions import EXCLUDED_SCHEMA
    from app.ui.step_chain import StepChainWidget

    window, step = zip_window
    options = {option["value"]: option for option in window._available_output_options_before(1)}
    report = options["zip_excluded"]
    assert report["schema"] == list(EXCLUDED_SCHEMA)
    assert report["producer_step_id"] == step["id"]
    assert report["producer_step_type"] == "zip_content"
    assert report["output_kind"] == "excluded_entries"
    assert "Ausgeschlossene Einträge" in report["label"]
    assert StepChainWidget._ordered_output_refs(step) == ["zip_members", "zip_excluded"]
    captured = {}
    original = window.step_chain.set_steps

    def capture(*args, **kwargs):
        captured.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(window.step_chain, "set_steps", capture)
    window.refresh_steps(select_row=0)
    assert captured["output_labels"]["zip_excluded"] == "Schritt 1: Ausgeschlossene Einträge"


def test_copying_zip_task_gives_each_report_a_unique_output(zip_window):
    window, original = zip_window
    for _ in range(2):
        window.refresh_steps(select_row=0)
        window.duplicate_step()
    steps = window.current_scenario["steps"]
    assert len(steps) == 3
    assert {step["settings"]["excluded_output"] for step in steps} == {
        "zip_excluded", "zip_excluded_copy", "zip_excluded_copy_2",
    }
    assert len({step["output"] for step in steps}) == 3
    assert len({step["id"] for step in steps}) == 3
    steps[1]["settings"]["excluded_paths"][0]["path"] = "changed"
    assert original["settings"]["excluded_paths"][0]["path"] != "changed"
