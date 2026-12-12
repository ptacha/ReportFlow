from __future__ import annotations

import copy
import tempfile
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from app.paths import AppPaths
from app.preview_data import prepare_preview_frame
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


def _runner() -> tuple[tempfile.TemporaryDirectory[str], ScenarioRunner]:
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "preview_date_7003", "name": "Preview Date", "steps": [], "options": {}}
    return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="preview_date_7003")


def test_prepare_preview_frame_applies_persisted_date_and_datetime_formats() -> None:
    frame = pd.DataFrame(
        {
            "Datum": [date(2026, 7, 1), None],
            "Zeitpunkt": [datetime(2026, 7, 1, 12, 26, 48), pd.NaT],
        }
    )

    preview = prepare_preview_frame(
        frame,
        10,
        display_formats={
            "Datum": "%d.%m.%Y",
            "Zeitpunkt": "%d.%m.%Y %H:%M:%S",
        },
    )

    assert preview["Datum"].tolist() == ["01.07.2026", ""]
    assert preview["Zeitpunkt"].tolist() == ["01.07.2026 12:26:48", ""]
    assert frame.iloc[0]["Datum"] == date(2026, 7, 1)


def test_compact_source_datetime_uses_target_format_in_live_and_completed_preview() -> None:
    temp, runner = _runner()
    try:
        source = runner._persist_tabular_value(pd.DataFrame({"Datum": ["260701122648"]}), "source")
        runner.values["source"] = source
        settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
        settings.update(
            {
                "rules": [{"column": "Datum", "operations": ["to_date"]}],
                "source_date_format": "%y%m%d%H%M%S",
                "target_date_format": "%d.%m.%Y",
                "conversion_error_mode": "error",
            }
        )

        converted = runner._convert_data_types(
            {
                "id": "convert",
                "name": "Konvertierung von Spaltentypen",
                "type": "convert_data_type",
                "output": "converted",
                "inputs": {"source": "source"},
                "settings": settings,
            }
        )

        raw = runner._store().head(converted, 10)
        assert raw.iloc[0]["Datum"] == date(2026, 7, 1)
        assert converted.display_formats["Datum"] == "%d.%m.%Y"

        live_preview = runner._table_head(converted, 10)
        assert live_preview.iloc[0]["Datum"] == "01.07.2026"

        run = {
            "steps": [
                {
                    "step_id": "convert",
                    "name": "Konvertierung von Spaltentypen",
                    "status": "success",
                    "checkpoint_table": converted.table_name,
                }
            ]
        }
        runner._attach_last_preview(run)
        assert run["preview_frame"].iloc[0]["Datum"] == "01.07.2026"
    finally:
        runner.close()
        temp.cleanup()
