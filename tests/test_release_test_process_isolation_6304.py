from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_release_runner_does_not_run_mixed_suite_in_controller_process():
    source = (ROOT / "tools" / "run_release_tests.py").read_text(encoding="utf-8")
    controller_start = source.index("def _controller(")
    controller_end = source.index("\ndef main(", controller_start)
    controller = source[controller_start:controller_end]
    assert "subprocess.run" not in controller  # child creation is centralized in _run_child
    assert "_run_child([_WORKER_NON_GUI" in controller
    assert "_run_child([_WORKER_GUI" in controller
    assert "pytest.main" not in controller


def test_every_gui_file_is_started_separately_in_controller_loop():
    source = (ROOT / "tools" / "run_release_tests.py").read_text(encoding="utf-8")
    assert "for index, path in enumerate(gui_files, start=1):" in source
    assert "GUI-Datei {index}/{total}" in source
    assert "label=relative" in source


def test_native_child_status_is_reported_but_normalized_for_batch_file():
    source = (ROOT / "tools" / "run_release_tests.py").read_text(encoding="utf-8")
    assert "Unterprozess-Fehlercode: {returncode}" in source
    assert "PROCESS_CODES[label] = returncode" in source
    assert "return 1" in source
