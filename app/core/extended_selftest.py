from __future__ import annotations

import json
import tempfile
from pathlib import Path

from app.core.atomic_json import atomic_write_json, load_json_with_backup
from app.core.column_resolution import resolve_physical_column
from app.core.date_parsing import parse_datetime_flexible
from app.core.scenario_validation import _validate_scenario_container


def run_extended_selftest() -> dict[str, object]:
    checks: dict[str, bool] = {}

    parsed = parse_datetime_flexible("01.02.2026")
    checks["german_date"] = bool(getattr(parsed, "day", None) == 1 and getattr(parsed, "month", None) == 2)
    checks["scenario_structure"] = bool(_validate_scenario_container({"steps": [{"settings": []}]}))
    checks["column_resolution"] = resolve_physical_column("ABC", {"abc": "c1", "ABC": "c2"}) == "c2"

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "sample.json"
        atomic_write_json(path, {"value": 1})
        atomic_write_json(path, {"value": 2})
        path.write_text("{broken", encoding="utf-8")
        restored = load_json_with_backup(path, expected_type=dict)
        checks["json_backup"] = restored == {"value": 2}

    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise RuntimeError("Extended self-test failed: " + ", ".join(failed))
    return {"ok": True, "checks": checks}


def main() -> int:
    result = run_extended_selftest()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
