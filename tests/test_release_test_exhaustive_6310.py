from __future__ import annotations

from pathlib import Path

import tools.run_release_tests as runner


def test_release_controller_runs_every_test_process_before_reporting_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "DIAGNOSTICS_DIR", tmp_path / "release_test_logs")
    monkeypatch.setattr(runner, "PROCESS_LOGS", {})
    monkeypatch.setattr(runner, "PROCESS_CODES", {})
    gui_files = [
        runner.ROOT / "tests" / "test_connection_mode_toggle_62032.py",
        runner.ROOT / "tests" / "test_step_description_cards_6107.py",
    ]
    calls: list[tuple[tuple[str, ...], str]] = []

    monkeypatch.setattr(runner, "_gui_test_files", lambda: gui_files)

    def fake_run_child(arguments, *, label):
        calls.append((tuple(arguments), label))
        # Deliberately fail both the non-GUI phase and the first GUI file.  The
        # controller must still execute the second GUI file so one Windows run
        # exposes every failure instead of forcing serial fix/rebuild cycles.
        return 1 if label in {"non-GUI-Tests", gui_files[0].relative_to(runner.ROOT).as_posix()} else 0

    monkeypatch.setattr(runner, "_run_child", fake_run_child)

    assert runner._controller(["-q"]) == 1
    labels = [label for _args, label in calls]
    assert labels == [
        "non-GUI-Tests",
        gui_files[0].relative_to(runner.ROOT).as_posix(),
        gui_files[1].relative_to(runner.ROOT).as_posix(),
    ]
    report = runner.DIAGNOSTICS_DIR / "FEHLERBERICHT.txt"
    assert report.is_file()
    assert "non-GUI-Tests" in report.read_text(encoding="utf-8")


def test_release_controller_source_collects_failures_instead_of_returning_inside_gui_loop():
    source = Path(runner.__file__).read_text(encoding="utf-8")
    controller = source[source.index("def _controller("):source.index("\ndef main(")]
    assert "failed_processes: list[str] = []" in controller
    assert 'failed_processes.append("non-GUI-Tests")' in controller
    assert "failed_processes.append(relative)" in controller
    assert "ReportFlow-Testlauf wurde vollstaendig bis zum Ende ausgefuehrt." in controller
