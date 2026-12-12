from __future__ import annotations

import argparse
import gc
import os
import sys
from pathlib import Path

# Invoked as `python tools\gui_soak_test.py` by build_windows.bat.
# Python prepends the script directory (tools), not the project root, to
# sys.path, so imports from the sibling app package need an explicit path.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ReportFlow Windows GUI soak test with normal cyclic GC")
    parser.add_argument("--cycles", type=int, default=120)
    args = parser.parse_args(argv)
    cycles = max(10, int(args.cycles))

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    gc.enable()

    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from app.qt_callback_guard import capture_qt_callback_exceptions
    from app.ui.step_chain import StepChainWidget
    from app.system_columns import DATEINAME

    app = QApplication.instance() or QApplication(["reportflow-gui-soak"])
    if not gc.isenabled():
        raise RuntimeError("Cyclic GC muss während des GUI-Soak-Tests aktiviert bleiben")

    with capture_qt_callback_exceptions() as errors:
        for cycle in range(cycles):
            chain = StepChainWidget()
            chain.resize(980 if cycle % 2 else 730, 540)
            description = (
                "Monat November 20.01.2026, 2026.07 so und so - zusätzliche Dokumentation"
                if cycle % 3
                else "Test"
            )
            steps = [
                {
                    "id": "a",
                    "type": "file_list",
                    "name": "Quelle",
                    "settings": {},
                    "inputs": {},
                    "output": "a_out",
                    "description": description,
                },
                {
                    "id": "b",
                    "type": "sort_rows",
                    "name": "Sortierung",
                    "settings": {"columns": [DATEINAME]},
                    "inputs": {"source": "a_out"},
                    "output": "b_out",
                    "description": "Kurzer Kommentar",
                },
                {
                    "id": "c",
                    "type": "filter_rows",
                    "name": "Filter",
                    "settings": {"rules": []},
                    "inputs": {"source": "a_out"},
                    "output": "c_out",
                },
            ]
            chain.set_steps(
                steps,
                rows_by_id={},
                additional_rows_by_id={},
                type_categories={},
                output_labels={},
            )
            chain.show()
            for _ in range(3):
                app.processEvents()
            chain.resize(1050 if cycle % 2 else 700, 540)
            chain.set_steps(
                steps[:2] if cycle % 4 == 0 else steps,
                rows_by_id={},
                additional_rows_by_id={},
                type_categories={},
                output_labels={},
            )
            app.processEvents()
            chain.close()
            chain.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            if cycle % 2 == 0:
                gc.collect()
            if errors:
                break

        gc.collect()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    if errors:
        print(f"GUI-Soak-Test fehlgeschlagen: {len(errors)} unbehandelte Qt-Ausnahme(n)", file=sys.stderr)
        return 1
    print(f"GUI-Soak-Test mit normalem GC abgeschlossen: {cycles} Zyklen")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
