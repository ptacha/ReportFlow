"""Keep the favorite-star Qt classes available in ScenarioCard at runtime."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_favorite_star_qt_types_are_imported() -> None:
    module = ast.parse((ROOT / "app/ui/main_window.py").read_text(encoding="utf-8"))
    gui_imports = {
        alias.asname or alias.name
        for node in module.body
        if isinstance(node, ast.ImportFrom) and node.module == "PySide6.QtGui"
        for alias in node.names
    }
    assert {"QPixmap", "QPolygonF", "QIcon"}.issubset(gui_imports)


def test_all_referenced_qt_names_in_main_window_are_imported() -> None:
    module = ast.parse((ROOT / "app/ui/main_window.py").read_text(encoding="utf-8"))
    imported = {
        alias.asname or alias.name
        for node in module.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    defined = {node.name for node in module.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    qt_names = {
        node.id for node in ast.walk(module)
        if isinstance(node, ast.Name) and node.id.startswith("Q")
    }
    assert not (qt_names - imported - defined), sorted(qt_names - imported - defined)
