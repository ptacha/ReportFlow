"""Raster OCR hardware requirements at scenario entry points."""
from __future__ import annotations

import re

import pymupdf
import pytest

from app import ocr_hardware
from app.core.execution import ScenarioValidationError
from app.core.scenario_analysis import analyze_scenario
from app.models import new_scenario, new_step
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.tasks.ocr_runtime import LocalOcr


def _scenario(tmp_path, mode):
    inputs = tmp_path / "sources"
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    for directory in (inputs, paths.scenarios_dir, paths.logs_dir):
        directory.mkdir(parents=True)
    repository = ScenarioRepository(paths)
    scenario = new_scenario("OCR-Systemvoraussetzungen")
    step = new_step("ocr_text_search", {
        "source_directory": str(inputs),
        "ocr_search_terms": "Rechnung",
        "ocr_page_text_mode": "txt",
        "ocr_check_text_margins": True,
        "ocr_check_text_orientation": True,
        **({"ocr_text_mode": mode} if mode is not None else {}),
    })
    step["output"] = "Suche"
    scenario["steps"] = [step]
    return scenario, step, inputs, repository, paths


@pytest.mark.parametrize("mode", [None, "auto", "always"])
def test_raster_ocr_is_blocked_in_preflight_run_and_preview(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(ocr_hardware, "raster_ocr_available", lambda: False)
    scenario, step, _inputs, repository, paths = _scenario(tmp_path, mode)
    requirements = ocr_hardware.RASTER_OCR_REQUIREMENTS
    if mode is None:
        assert "ocr_text_mode" not in step["settings"]
    issues = analyze_scenario(scenario, check_local_paths=False)
    assert any(issue.severity == "error" and requirements in issue.message for issue in issues)

    runner = ScenarioRunner(repository, paths, scenario)
    try:
        with pytest.raises(ScenarioValidationError, match=re.escape(requirements)):
            runner.run()
        preview = runner.preview(step["id"])
        assert preview["status"] == "error"
        assert requirements in preview["error"]["message"]
        assert runner.table_store is None
        with pytest.raises(ValueError, match=re.escape(requirements)):
            runner._execute_step(step)
    finally:
        runner.close()


def test_native_pdf_with_both_checks_runs_below_hardware_requirements(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_hardware, "raster_ocr_available", lambda: False)
    scenario, step, inputs, repository, paths = _scenario(tmp_path, "native")
    with pymupdf.open() as document:
        page = document.new_page(width=150, height=150)
        page.insert_text((8, 25), "Rechnung und Bericht", fontsize=9)
        document.save(inputs / "Bericht.pdf")

    def unexpected_ocr(*_args, **_kwargs):
        pytest.fail("Text-layer reading must not call a raster OCR backend")

    monkeypatch.setattr(LocalOcr, "recognize", unexpected_ocr)
    monkeypatch.setattr(LocalOcr, "recognize_with_orientation_metadata", unexpected_ocr)

    assert not ScenarioRunner.validate(scenario)
    runner = ScenarioRunner(repository, paths, scenario)
    try:
        preview = runner.preview(step["id"])
        assert preview["status"] == "success", preview.get("error")
        assert preview["rows"] == 1
        assert runner.values["Suche__Textrand"].row_count == 1
        assert runner.values["Suche__Textausrichtung"].row_count == 1
    finally:
        runner.close()

    runner = ScenarioRunner(repository, paths, scenario)
    try:
        result = runner.run()
        assert result["status"] == "success", result.get("error")
        assert runner.values["Suche"].row_count == 1
        assert runner.values["Suche__Textrand"].row_count == 1
        assert runner.values["Suche__Textausrichtung"].row_count == 1
    finally:
        runner.close()
