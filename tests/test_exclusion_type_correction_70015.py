"""Exclusion type corrections require real file-kind evidence and user notice."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.source_exclusions import SourceExclusionMatcher, reconcile_exclusion_types


def _resolve(text: str) -> Path:
    return Path(text)


def test_existing_file_automatically_corrected_from_folder(tmp_path: Path):
    csv = tmp_path / "example.csv"
    csv.write_text("ID\n1\n", encoding="utf-8")
    rules = [{"type": "folder", "path": str(csv)}]
    corrected, changes = reconcile_exclusion_types(rules, _resolve)
    assert corrected == [{"type": "file", "path": str(csv)}]
    assert changes == [(0, "folder", "file", str(csv))]
    assert rules == [{"type": "folder", "path": str(csv)}]  # No mutation.
    assert SourceExclusionMatcher({"excluded_paths": corrected}, _resolve).reason(csv) == "Datei ausgeschlossen"
    assert reconcile_exclusion_types(corrected, _resolve)[1] == []


def test_existing_folder_automatically_corrected_from_file(tmp_path: Path):
    folder = tmp_path / "example"
    folder.mkdir()
    rules = [{"type": "file", "path": str(folder)}]
    corrected, changes = reconcile_exclusion_types(rules, _resolve)
    assert corrected == [{"type": "folder", "path": str(folder)}]
    assert changes == [(0, "file", "folder", str(folder))]
    assert SourceExclusionMatcher({"excluded_paths": corrected}, _resolve).reason(folder / "anything.csv") == "Ordner ausgeschlossen"


def test_nonexistent_and_unreadable_paths_are_not_guessed(tmp_path: Path):
    missing = tmp_path / "directory.with.csv"
    rules = [{"type": "folder", "path": str(missing)}]
    assert reconcile_exclusion_types(rules, _resolve) == (rules, [])

    def unavailable(_path: str) -> Path:
        raise PermissionError("inaccessible")

    assert reconcile_exclusion_types(rules, unavailable) == (rules, [])


def test_only_mistyped_rows_change_and_file_contents_are_not_read(tmp_path: Path, monkeypatch):
    source = tmp_path / "data.csv"
    source.write_text("test", encoding="utf-8")
    folder = tmp_path / "archives"
    folder.mkdir()
    rules = [
        {"type": "folder", "path": str(source)},
        {"type": "file", "path": str(folder)},
        {"type": "file", "path": str(source)},
        {"type": "folder", "path": str(folder)},
    ]
    def never_open(*_args, **_kwargs):
        raise AssertionError("No source content should be opened")
    monkeypatch.setattr(Path, "open", never_open)
    corrected, changes = reconcile_exclusion_types(rules, _resolve)
    assert [item["type"] for item in corrected] == ["file", "folder", "file", "folder"]
    assert [row for row, *_ in changes] == [0, 1]


def test_editor_save_has_notice_and_updates_types_before_accepted():
    code = (Path(__file__).resolve().parents[1] / "app/ui/dialogs.py").read_text(encoding="utf-8")
    assert '"Ausschlusstyp korrigiert"' in code
    assert 'QMessageBox.information(' in code
    method = code.split('def _validate_all_settings(self) -> bool:', 1)[1].split('def validateCurrentPage(self) -> bool:', 1)[0]
    assert 'reconcile_exclusion_types(editor.definitions(), PathPicker.resolve_path)' in method
    assert method.index('QMessageBox.information(') < method.index('editor.apply_corrected_types(corrected)')
    assert method.index('editor.apply_corrected_types(corrected)') < method.rindex('return True')


@pytest.fixture
def qt_app():
    pytest.importorskip("PySide6", reason="Qt GUI required")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_real_gui_save_notifies_then_persists_corrected_type(qt_app, tmp_path: Path, monkeypatch):
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import StepDialog
    import app.ui.dialogs as dialogs_module
    import copy

    example = tmp_path / "sample.pdf"
    example.write_text("sample", encoding="utf-8")
    settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
    settings["source_directory"] = str(tmp_path)
    settings["excluded_paths"] = [{"type": "folder", "path": str(example)}]
    editor = StepDialog(new_step("file_list", settings), [], base_directory=tmp_path)
    events = []
    monkeypatch.setattr(dialogs_module.QMessageBox, "information", lambda *_args: events.append(_args[2]))
    editor.accepted.connect(lambda: events.append("saved"))
    try:
        exclusions = editor._settings_pages["file_list"].widgets["excluded_paths"]
        assert exclusions.definitions()[0]["type"] == "folder"
        editor._finish()
        assert len(events) == 2
        assert "Ordner → Datei" in events[0]
        assert events[1] == "saved"
        assert exclusions.definitions() == [{"type": "file", "path": str(example)}]
        persisted = editor.value()
        assert persisted["settings"]["excluded_paths"] == [{"type": "file", "path": str(example)}]
        # Subsequent saving must not issue a duplicate notice.
        editor._finish()
        assert events.count("saved") == 2 and len(events) == 3
    finally:
        editor.close()


def test_real_gui_save_fixes_folder_and_multiple_rows(qt_app, tmp_path: Path, monkeypatch):
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import StepDialog
    import app.ui.dialogs as dialogs_module
    import copy

    folder = tmp_path / "target"
    folder.mkdir()
    missing = tmp_path / "not_yet_created.txt"
    settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
    settings["source_directory"] = str(tmp_path)
    settings["excluded_paths"] = [
        {"type": "file", "path": str(folder)},
        {"type": "folder", "path": str(missing)},
    ]
    editor = StepDialog(new_step("file_list", settings), [], base_directory=tmp_path)
    messages = []
    monkeypatch.setattr(dialogs_module.QMessageBox, "information", lambda *_args: messages.append(_args[2]))
    try:
        editor._finish()
        assert len(messages) == 1
        assert "Datei → Ordner" in messages[0]
        assert editor.value()["settings"]["excluded_paths"] == [
            {"type": "folder", "path": str(folder)},
            {"type": "folder", "path": str(missing)},
        ]
    finally:
        editor.close()
