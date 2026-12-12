"""A failed chunked task cannot expose or retain a partial result."""
from __future__ import annotations

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    obj = ScenarioRunner(ScenarioRepository(paths), paths,
                         {"id": "atomic_transform", "name": "Atomic transform", "steps": [], "options": {}},
                         run_id="atomic_transform")
    obj.chunk_size = 2
    yield obj
    obj.close()


def database_state(store):
    """Include rows in metadata tables, so orphaned schema is detected too."""
    with store.connect() as connection:
        names = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )]
        return {name: connection.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall()
                for name in names}


@pytest.mark.parametrize("failure_stage", ["second_chunk", "after_write", "cancelled"])
def test_failed_transform_removes_only_its_partial_table_and_metadata(runner, failure_stage):
    frame = pd.DataFrame({"A": pd.Series([9007199254740993, 2, 3, pd.NA], dtype="Int64")})
    source = runner._persist_tabular_value(frame, "source")
    runner.values["source"] = source
    store = runner._store()
    before = database_state(store)
    original = ScenarioCancelled("Abbruch") if failure_stage == "cancelled" else ValueError("Fehler in Zeile 3")
    observed_partial = []
    cancelled = False

    def transform(chunk, offset):
        if offset == 2 and failure_stage == "second_chunk":
            observed_partial.append(database_state(store) != before)
            raise original
        result = chunk.copy()
        result["Calculated"] = pd.Series([7] * len(chunk), index=chunk.index, dtype="Int64")
        return result

    def progress(_index, current, _total, _label):
        nonlocal cancelled
        if current == 2:
            observed_partial.append(database_state(store) != before)
            if failure_stage == "after_write":
                raise original
            cancelled = failure_stage == "cancelled"

    runner.task_progress = progress
    runner.cancel_check = lambda: cancelled
    expected_error = ScenarioCancelled if failure_stage == "cancelled" else ValueError
    with pytest.raises(expected_error) as caught:
        runner._transform_table_chunks(
            {"inputs": {"source": "source"}, "output": "partial"}, transform,
            logical_types={"A": "integer", "Calculated": "integer"},
            output_columns=["A", "Calculated"],
        )
    if failure_stage != "cancelled":
        assert caught.value is original
    assert any(observed_partial)
    assert database_state(store) == before
    pd.testing.assert_frame_equal(source.head(10), frame)
    assert set(runner.values) == {"source"}


def test_later_calculation_overflow_does_not_leave_a_partial_result(runner):
    frame = pd.DataFrame({"A": pd.Series([1, 2, 9223372036854775807], dtype="Int64")})
    source = runner._persist_tabular_value(frame, "source")
    runner.values["source"] = source
    before = database_state(runner._store())
    with pytest.raises(ValueError, match=r"(?s)Result.*Zeile 3"):
        runner._calculated_or_conditional_columns({
            "inputs": {"source": "source"}, "output": "calculated",
            "settings": {"calculations": [{"name": "Result", "rows": [
                {"kind": "column", "column": "A", "operation": "add"},
                {"kind": "constant", "value": "1", "operation": ""},
            ]}]},
        })
    assert database_state(runner._store()) == before
    pd.testing.assert_frame_equal(source.head(10), frame)
    assert "calculated" not in runner.values
