"""Deleting a scenario must never unexpectedly close ReportFlow due to Excel locks."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from app.paths import AppPaths
from app.scenario_deletion import ScenarioDeletionBlocked
from app.storage import ScenarioRepository


def _repository(root: Path) -> ScenarioRepository:
    paths = AppPaths(
        app_dir=root,
        data_dir=root / "data",
        scenarios_dir=root / "data" / "scenarios",
        logs_dir=root / "logs",
        portable_mode=True,
    )
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(paths)


def _scenario_with_excel(root: Path) -> tuple[ScenarioRepository, str, Path, Path]:
    repo = _repository(root)
    scenario = repo.create_scenario("Excel Report")
    sid = str(scenario["id"])
    report = repo.results_dir(sid) / "Ergebnis.xlsx"
    report.write_bytes(b"synthetic test report")
    log = repo.logs_dir(sid) / "run_1.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("Scenario run log", encoding="utf-8")
    return repo, sid, report, log


def test_scenario_delete_preflight_never_removes_anything_when_excel_locked(tmp_path: Path):
    repo, sid, report, log = _scenario_with_excel(tmp_path)
    before = {p.relative_to(repo.scenario_dir(sid)): p.read_bytes()
              for p in repo.scenario_dir(sid).rglob('*') if p.is_file()}

    def blocked(path: Path, *, directory: bool) -> None:
        if path == report:
            raise PermissionError("The file is open in Microsoft Excel")

    with patch("app.scenario_deletion._require_delete_access", side_effect=blocked), \
         patch("app.storage.shutil.rmtree", side_effect=AssertionError("Deletion must not begin")):
        with pytest.raises(ScenarioDeletionBlocked, match="Ergebnis.xlsx") as error:
            repo.delete_scenario(sid)
    assert error.value.path == report
    assert log.read_text(encoding="utf-8") == "Scenario run log"
    assert {p.relative_to(repo.scenario_dir(sid)): p.read_bytes()
            for p in repo.scenario_dir(sid).rglob('*') if p.is_file()} == before


def test_scenario_delete_after_excel_closed_removes_scenario_and_logs(tmp_path: Path):
    repo, sid, report, log = _scenario_with_excel(tmp_path)
    repo.delete_scenario(sid)
    assert not report.exists()
    assert not log.exists()
    assert not repo.scenario_dir(sid).exists()
    assert not repo.logs_dir(sid).exists()
    assert not repo.get_scenario(sid)


def test_scenario_delete_preflight_checks_logs_before_deleting_results(tmp_path: Path):
    repo, sid, report, log = _scenario_with_excel(tmp_path)
    def blocked(path: Path, *, directory: bool) -> None:
        if path == log:
            raise PermissionError("Log is held open")
    with patch("app.scenario_deletion._require_delete_access", side_effect=blocked):
        with pytest.raises(ScenarioDeletionBlocked) as error:
            repo.delete_scenario(sid)
    assert error.value.path == log
    assert report.exists()
    assert repo.get_scenario(sid)


def test_scenario_delete_ui_catches_locked_excel_and_remains_open(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Windows Qt GUI test")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["reportflow-delete-lock-test"])
    repo, sid, report, log = _scenario_with_excel(tmp_path)
    window = MainWindow(repository=repo, paths=repo.paths)
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: warnings.append(str(a[2])))
    try:
        window.show()
        app.processEvents()
        with patch("app.scenario_deletion._require_delete_access", side_effect=lambda path, **kw:
                   (_ for _ in ()).throw(PermissionError("Excel in use")) if path == report else None):
            window.delete_scenario_by_id(sid)
        assert len(warnings) == 1
        assert "schließen" in warnings[0]
        assert "Ergebnis.xlsx" in warnings[0]
        assert repo.get_scenario(sid) is not None
        assert log.is_file()
        assert window.isVisible()  # The ordinary deletion warning did not close ReportFlow.
    finally:
        window.close()
        app.processEvents()


def test_scenario_delete_ui_catches_late_windows_permission_error(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Windows Qt GUI test")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["reportflow-delete-late-error-test"])
    repo, sid, report, _log = _scenario_with_excel(tmp_path)
    window = MainWindow(repository=repo, paths=repo.paths)
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: warnings.append(str(a[2])))
    try:
        with patch.object(repo, "delete_scenario", side_effect=PermissionError("File in use after preflight")):
            window.delete_scenario_by_id(sid)
        assert warnings and "konnte nicht vollständig gelöscht werden" in warnings[0]
        assert report.exists()
    finally:
        window.close()
        app.processEvents()


@pytest.mark.skipif(os.name != "nt", reason="Checks real Windows file-sharing semantics")
def test_open_windows_file_without_delete_sharing_blocks_whole_scenario(tmp_path: Path):
    import ctypes
    from ctypes import wintypes
    repo, sid, report, log = _scenario_with_excel(tmp_path)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    # Simulate how Excel opens workbooks without allowing FILE_SHARE_DELETE.
    handle = create_file(str(report), 0x80000000, 0x00000001, None, 3, 0, None)
    assert handle is not None and handle != ctypes.c_void_p(-1).value
    try:
        with pytest.raises(ScenarioDeletionBlocked) as exc:
            repo.delete_scenario(sid)
        assert exc.value.path == report
        assert report.is_file() and log.is_file()
    finally:
        close_handle(handle)
    repo.delete_scenario(sid)
    assert not repo.scenario_dir(sid).exists()
