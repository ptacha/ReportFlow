from __future__ import annotations

from datetime import date

import pandas as pd
import pytest


def test_saved_checkpoint_preview_uses_persisted_target_date_format(tmp_path) -> None:
    pytest.importorskip("PySide6", reason="Real Qt modules are required for MainWindow preview integration")

    from app.disk_table import RunTableStore
    from app.ui.main_window import MainWindow

    database = tmp_path / "pipeline.sqlite"
    store = RunTableStore(database)
    table_name = store.new_name("converted")
    store.append_frame(
        table_name,
        pd.DataFrame({"Datum": [date(2026, 7, 1)]}),
        create=True,
        logical_types={"Datum": "date"},
        display_formats={"Datum": "%d.%m.%Y"},
    )

    loaded = MainWindow._disk_checkpoint_preview(
        object(),
        {"pipeline_database": str(database)},
        {"checkpoint_table": table_name},
        10,
    )

    assert loaded is not None
    frame, total_rows, columns = loaded
    assert total_rows == 1
    assert columns == ["Datum"]
    assert frame.iloc[0]["Datum"] == "01.07.2026"
    store.close()
