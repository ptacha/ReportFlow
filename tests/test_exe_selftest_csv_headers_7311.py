"""Regression: packaged EXE self-test must not guess its own CSV header."""
from __future__ import annotations

import importlib.util
import sys
from types import ModuleType

import pytest

from app.csv_auto_format import detect_auto_csv_format
from app.self_test import run_self_test


EXE_SAMPLE = (
    b"abc;ABC;Code;Betrag;Text\n"
    b"low;UP;001;1,25;=1+1\n"
    b"low2;UP2;002;2,50;Normal\n"
)


def test_case_sensitive_csv_headers_are_not_misread_as_data():
    profile = detect_auto_csv_format(EXE_SAMPLE)
    assert profile.delimiter == ";"
    assert profile.header_mode == "first_row"
    assert profile.columns == 5


def test_truly_duplicate_headers_are_not_silently_treated_as_data():
    sample = b"ID;ID;Wert\n1;2;3\n4;5;6\n"
    with pytest.raises(ValueError, match="Kopfzeile.*nicht sicher"):
        detect_auto_csv_format(sample)


def test_embedded_exe_pipeline_self_test_completes(tmp_path, monkeypatch):
    # QtCore is imported for a bundle check but is not used by the pipeline.
    # Provide a minimal import stub only when testing on a machine without Qt.
    if importlib.util.find_spec("PySide6") is None:
        qt = ModuleType("PySide6")
        qt.__path__ = []
        qt_core = ModuleType("PySide6.QtCore")
        qt.QtCore = qt_core
        monkeypatch.setitem(sys.modules, "PySide6", qt)
        monkeypatch.setitem(sys.modules, "PySide6.QtCore", qt_core)

    marker = tmp_path / "exe_self_test_result.txt"
    assert run_self_test(marker) == 0, marker.read_text(encoding="utf-8")
    assert marker.read_text(encoding="utf-8") == "OK\n"
