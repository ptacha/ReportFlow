from pathlib import Path

from app.branding import APP_VERSION


def test_release_version_62010():
    assert APP_VERSION == "7.5.1.1"


def test_user_facing_processing_block_wording_is_plain_german():
    root = Path(__file__).resolve().parents[1]
    run_context = (root / "app" / "core" / "run_context.py").read_text(encoding="utf-8")
    csv_runtime = (root / "app" / "tasks" / "csv_runtime.py").read_text(encoding="utf-8")
    csv_merge = (root / "app" / "tasks" / "csv_merge_stream.py").read_text(encoding="utf-8")
    combined = run_context + "\n" + csv_runtime + "\n" + csv_merge
    assert "Chunk-Größe" not in combined
    assert "Zeilen pro Block" in run_context
    assert "Zeilen pro Block" in csv_merge
