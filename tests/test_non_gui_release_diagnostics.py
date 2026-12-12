from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tools import run_release_tests as runner


def test_reporter_extracts_all_pytest_failure_nodes():
    sample = (
        "E       AssertionError: bad value\n"
        "FAILED tests/test_example.py::test_first - AssertionError: bad value\n"
        "FAILED tests/test_other.py::test_second - OSError: temporary failure\n"
        "1 passed, 2 failed in 0.4s\n"
    )
    assert runner._failure_identifiers(sample) == [
        "FAILED tests/test_example.py::test_first",
        "FAILED tests/test_other.py::test_second",
    ]


def test_reporter_identifies_native_crash_and_import_error():
    sample = "Fatal Python error: Segmentation fault\nModuleNotFoundError: No module named 'x'\n"
    assert runner._failure_identifiers(sample) == [
        "Fatal Python error: Segmentation fault", "ModuleNotFoundError: No module named 'x'"
    ]


def font_failure_log():
    return """============================= FAILURES =============================
____________________ test_settings_font_fits ____________________

    def test_settings_font_fits():
        geometry = {'font': 'Segoe UI', 'required': 128, 'available': 124}
>       assert required <= available, geometry
E       AssertionError: {'font': 'Segoe UI', 'required': 128, 'available': 124}
E       assert 128 <= 124

tests/test_fonts.py:21: AssertionError
____________________ test_task_card_font_fits ____________________

    def test_task_card_font_fits():
>       assert text_bottom <= card_bottom, measurements
E       AssertionError: {'font': 'Arial', 'text_bottom': 81, 'card_bottom': 78}
E       assert 81 <= 78

tests/test_fonts.py:45: AssertionError
===================== short test summary info =====================
FAILED tests/test_fonts.py::test_settings_font_fits - AssertionError: font width
FAILED tests/test_fonts.py::test_task_card_font_fits - AssertionError: card height
===================== 2 failed in 0.4s =====================
Release-Test-Worker (GUI): another worker
tests/test_later.py::test_unrelated PASSED
===================== 1 passed in 0.2s =====================
"""


def test_failure_details_keep_two_assertions_and_geometry_after_later_worker_output():
    details = runner._failure_details(font_failure_log())
    first = details.index("FAILED tests/test_fonts.py::test_settings_font_fits")
    second = details.index("FAILED tests/test_fonts.py::test_task_card_font_fits")
    first_excerpt = "\n".join(details[first + 1:second])
    second_excerpt = "\n".join(details[second + 1:])
    assert "assert required <= available" in first_excerpt
    assert "AssertionError: {'font': 'Segoe UI', 'required': 128, 'available': 124}" in first_excerpt
    assert "tests/test_fonts.py:21" in first_excerpt
    assert "card_bottom" not in first_excerpt
    assert "assert text_bottom <= card_bottom" in second_excerpt
    assert "'text_bottom': 81, 'card_bottom': 78" in second_excerpt
    assert "tests/test_fonts.py:45" in second_excerpt
    assert "available" not in second_excerpt
    assert "test_unrelated" not in "\n".join(details)


@pytest.mark.parametrize("left_padding,right_padding", [("_", "__"), ("__", "_")])
@pytest.mark.parametrize("windows_source_paths", [False, True])
def test_long_font_failure_names_with_short_pytest_headings_keep_their_own_context(
    left_padding, right_padding, windows_source_paths,
):
    name = "test_history_reserves_message_width_with_larger_platform_fonts"
    first = f"{name}[14-Fusion]"
    second = f"{name}[14-Windows]"
    source = "tests/test_terminal_message_wrap_7313.py"
    trace_source = source.replace("/", "\\") if windows_source_paths else source
    sample = (
        f"{left_padding} {first} {right_padding}\n"
        ">       assert message_height >= needed_height, fusion_geometry\n"
        "E       AssertionError: {'style': 'Fusion', 'message_height': 42, 'needed_height': 44}\n"
        f"{trace_source}:132: AssertionError\n"
        f"{right_padding} {second} {left_padding}\n"
        ">       assert message_width >= needed_width, windows_geometry\n"
        "E       AssertionError: {'style': 'Windows', 'message_width': 118, 'needed_width': 123}\n"
        f"{trace_source}:157: AssertionError\n"
        "===================== short test summary info =====================\n"
        f"FAILED {source}::{first}\n"
        f"FAILED {source}::{second}\n"
        "Later worker: 23 passed\n"
    )

    details = runner._failure_details(sample)

    first_index = details.index(f"FAILED {source}::{first}")
    second_index = details.index(f"FAILED {source}::{second}")
    first_excerpt = "\n".join(details[first_index + 1:second_index])
    second_excerpt = "\n".join(details[second_index + 1:])
    assert "assert message_height >= needed_height, fusion_geometry" in first_excerpt
    assert "'style': 'Fusion', 'message_height': 42, 'needed_height': 44" in first_excerpt
    assert f"{trace_source}:132" in first_excerpt
    assert "Windows" not in first_excerpt and ":157" not in first_excerpt
    assert "assert message_width >= needed_width, windows_geometry" in second_excerpt
    assert "'style': 'Windows', 'message_width': 118, 'needed_width': 123" in second_excerpt
    assert f"{trace_source}:157" in second_excerpt
    assert "Fusion" not in second_excerpt and ":132" not in second_excerpt


def test_failure_details_are_bounded_unique_and_keep_timeout_markers():
    sample = font_failure_log().replace("'font': 'Segoe UI'", "'font': '" + "x" * 5000 + "'")
    sample += "\n" + "\n".join(
        f"FAILED tests/test_many.py::test_failure_{index} - AssertionError: details\n" * 2
        for index in range(50)
    )
    details = runner._failure_details(sample)
    identifiers = [line for line in details if line.startswith(("FAILED ", "ERROR "))]
    assert len(identifiers) == len(set(identifiers)) == 40
    assert len(details) <= 40 * 7
    assert all(len(line) <= 604 for line in details)
    assert "[gekuerzt]" in "\n".join(details)
    assert runner._failure_details("TIMEOUT: tests/test_hanging.py (180 Sekunden)\n") == [
        "TIMEOUT: tests/test_hanging.py (180 Sekunden)"
    ]


def test_failure_report_keeps_per_process_counts_ids_and_actionable_excerpts(tmp_path, monkeypatch, capsys):
    logs = tmp_path / "release_test_logs"
    logs.mkdir()
    fonts = logs / "fonts.log"
    fonts.write_text(font_failure_log(), encoding="utf-8")
    timeout = logs / "timeout.log"
    timeout.write_text("TIMEOUT: hanging process (180 Sekunden)\n", encoding="utf-8")
    monkeypatch.setattr(runner, "DIAGNOSTICS_DIR", logs)
    monkeypatch.setattr(runner, "PROCESS_LOGS", {"fonts": fonts, "hanging": timeout})
    monkeypatch.setattr(runner, "PROCESS_CODES", {"fonts": 1, "hanging": 124})

    report = runner._report_failures(["fonts", "hanging"])

    content = report.read_text(encoding="utf-8")
    assert content.count("Testprozess:") == 2
    assert content.count("FAILED tests/test_fonts.py::test_settings_font_fits") == 1
    assert content.count("FAILED tests/test_fonts.py::test_task_card_font_fits") == 1
    assert "Fehlercode: 124" in content
    assert "assert required <= available" in content
    assert "'required': 128, 'available': 124" in content
    assert "'text_bottom': 81, 'card_bottom': 78" in content
    assert "TIMEOUT: hanging process" in content
    assert "'required': 128, 'available': 124" in capsys.readouterr().err


def test_failed_child_creates_log_and_readable_final_report(tmp_path, monkeypatch, capsys):
    child = tmp_path / "child.py"
    child.write_text(
        "import sys\n"
        "print('FAILED tests/test_example.py::test_broken - AssertionError: failed', flush=True)\n"
        "sys.exit(1)\n", encoding="utf-8",
    )
    monkeypatch.setattr(runner, "SELF", child)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "DIAGNOSTICS_DIR", tmp_path / "release_test_logs")
    monkeypatch.setattr(runner, "PROCESS_LOGS", {})
    monkeypatch.setattr(runner, "PROCESS_CODES", {})
    assert runner._run_child(["--ignored-by-child"], label="non-GUI-Tests") == 1
    log = tmp_path / "release_test_logs" / "non-GUI-Tests.log"
    assert log.is_file()
    assert "FAILED tests/test_example.py::test_broken" in log.read_text(encoding="utf-8")
    report = runner._report_failures(["non-GUI-Tests"])
    assert "FAILED tests/test_example.py::test_broken" in report.read_text(encoding="utf-8")
    assert "Testprotokoll:" in capsys.readouterr().err


def test_non_gui_bat_reuses_existing_venv_without_reinstall():
    source = (Path(__file__).resolve().parents[1] / "run_non_gui_tests.bat").read_text(encoding="utf-8")
    assert ".venv_build\\Scripts\\python.exe" in source
    assert "--reportflow-non-gui-only -q" in source
    assert "pip install" not in source
    assert "FEHLERBERICHT.txt" in source


def test_non_gui_logs_are_excluded_from_source_packages():
    from tools.source_archive import FORBIDDEN_PARTS

    assert "release_test_logs" in FORBIDDEN_PARTS
    gitignore = Path(__file__).resolve().parents[1] / ".gitignore"
    if gitignore.exists():
        assert "release_test_logs/" in gitignore.read_text(encoding="utf-8")


def test_successful_diagnostic_run_clears_old_failure_summary(tmp_path, monkeypatch):
    logs = tmp_path / "release_test_logs"
    logs.mkdir()
    (logs / "FEHLERBERICHT.txt").write_text("outdated", encoding="utf-8")
    monkeypatch.setattr(runner, "DIAGNOSTICS_DIR", logs)
    monkeypatch.setattr(runner, "_gui_test_files", lambda: [])
    monkeypatch.setattr(runner, "_run_child", lambda *args, **kwargs: 0)
    assert runner._only_non_gui(["-q"]) == 0
    assert not (logs / "FEHLERBERICHT.txt").exists()
