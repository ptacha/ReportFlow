from __future__ import annotations

from pathlib import Path
import ast

from app.branding import APP_RELEASE_DATE, APP_VERSION


ROOT = Path(__file__).resolve().parents[1]


def test_release_6101_identity():
    assert APP_VERSION == "7.5.1.1"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_removed_dead_runtime_code_stays_removed():
    assert not (ROOT / "app" / "tasks" / "transform_tasks.py").exists()

    removed_symbols = {
        ROOT / "main.py": ("OPTIONAL_MODULES", "show_startup_info", "show_startup_warning"),
        ROOT / "app" / "barcode_pdf.py": ("selected_barcode_labels",),
        ROOT / "app" / "storage.py": ("_require_scenario_mapping",),
        ROOT / "app" / "ui" / "dialogs.py": (
            "CurrentPageSizeStackedWidget",
            "FlowArrowSeparator",
            "SingleClickAccordionTree",
            "parse_optional_int",
        ),
        ROOT / "app" / "ui" / "task_visuals.py": (
            "_puzzle_path",
            "_contrast_icon_color",
            "FirstRowTopBorderDelegate",
            "round_hover_icon",
        ),
    }
    for path, symbols in removed_symbols.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        defined = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        assigned = {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for symbol in symbols:
            assert symbol not in defined
            assert symbol not in assigned
