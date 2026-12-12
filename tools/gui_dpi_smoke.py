from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCALES = (1.0, 1.25, 1.5, 1.75)


def _child(scale: float) -> int:
    # QT_SCALE_FACTOR is set by the parent before this process imports Qt.
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QApplication,
        QComboBox,
        QHBoxLayout,
        QLineEdit,
        QPushButton,
        QSpinBox,
        QTableWidget,
        QWidget,
    )

    from app.ui.theme import INTERACTION_STYLE

    app = QApplication([])
    app.setStyleSheet(
        "QLineEdit { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }"
        "QComboBox { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }"
        + INTERACTION_STYLE
    )

    widgets = (QComboBox(), QLineEdit(), QSpinBox(), QPushButton("Bearbeiten"))
    for widget in widgets:
        widget.resize(max(widget.sizeHint().width(), 180), max(widget.sizeHint().height(), 36))
        widget.show()
    app.processEvents()
    for widget in widgets:
        if widget.height() < 34:
            raise RuntimeError(f"Widgethöhe bei {scale:.0%} zu klein: {type(widget).__name__}={widget.height()}")
        geometry = widget.rect()
        if geometry.top() != 0 or geometry.height() != widget.height():
            raise RuntimeError(f"Ungültige Widget-Geometrie bei {scale:.0%}: {type(widget).__name__}")
        widget.close()

    # Reproduce the geometry used by inline editors and action buttons inside tables.
    table = QTableWidget(1, 3)
    table.setHorizontalHeaderLabels(["ComboBox", "Eingabe", "Aktion"])
    table.setRowHeight(0, 43)
    table.resize(700, 140)

    embedded: list[tuple[str, QWidget, QWidget]] = []
    controls = [QComboBox(), QLineEdit(), QPushButton("Bearbeiten")]
    controls[0].addItems(["A", "B"])
    controls[0].setFixedHeight(36)
    controls[1].setFixedHeight(36)
    controls[2].setFixedHeight(28)
    for column, control in enumerate(controls):
        host = QWidget(table)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(0)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        table.setCellWidget(0, column, host)
        embedded.append((type(control).__name__, host, control))

    table.show()
    app.processEvents()
    for name, host, control in embedded:
        top = control.geometry().top()
        bottom = host.height() - control.geometry().bottom() - 1
        if top < 0 or bottom < 0:
            raise RuntimeError(
                f"Tabellenelement bei {scale:.0%} wird abgeschnitten: {name}; oben={top}, unten={bottom}"
            )
        if abs(top - bottom) > 1:
            raise RuntimeError(
                f"Tabellenelement bei {scale:.0%} ist vertikal nicht zentriert: {name}; oben={top}, unten={bottom}"
            )
    table.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child-scale", type=float, default=0.0)
    args = parser.parse_args()
    if args.child_scale:
        return _child(args.child_scale)
    try:
        import PySide6  # noqa: F401
    except ImportError:
        print("PySide6 ist nicht installiert; GUI-DPI-Test übersprungen.")
        return 77
    for scale in SCALES:
        env = os.environ.copy()
        env["QT_SCALE_FACTOR"] = str(scale)
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        result = subprocess.run([sys.executable, __file__, "--child-scale", str(scale)], env=env)
        if result.returncode:
            return result.returncode
        print(f"GUI-DPI {scale:.0%}: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
