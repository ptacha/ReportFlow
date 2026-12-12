from __future__ import annotations

import copy

from app.task_catalog import STEP_TEMPLATES


def test_new_replacement_task_has_no_default_empty_rule() -> None:
    settings = copy.deepcopy(STEP_TEMPLATES["replace_column_values"])
    assert settings["rules"] == []
    assert settings["case_sensitive"] is True


def test_replacement_template_copy_does_not_mutate_catalog() -> None:
    settings = copy.deepcopy(STEP_TEMPLATES["replace_column_values"])
    settings["rules"].append({
        "column": "Status",
        "old_value": "A",
        "new_value": "B",
        "target_column": "",
    })
    assert STEP_TEMPLATES["replace_column_values"]["rules"] == []
