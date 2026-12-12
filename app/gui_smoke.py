from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from .paths import AppPaths
from .storage import ScenarioRepository
from .qt_callback_guard import capture_qt_callback_exceptions


def run_gui_smoke(app: Any, marker: str | Path, *, app_dir: Path) -> int:
    """Create and close the real main window using an isolated temporary data tree."""
    marker_path = Path(marker)
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PySide6.QtCore import QCoreApplication, QEvent
        from .ui.main_window import MainWindow

        with capture_qt_callback_exceptions() as callback_errors:
            with tempfile.TemporaryDirectory(prefix="reportflow_gui_smoke_") as temp:
                data_dir = Path(temp) / "data"
                paths = AppPaths(
                    app_dir=Path(app_dir),
                    data_dir=data_dir,
                    scenarios_dir=data_dir / "scenarios",
                    logs_dir=data_dir / "logs",
                    portable_mode=False,
                )
                paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
                paths.logs_dir.mkdir(parents=True, exist_ok=True)
                repository = ScenarioRepository(paths)
                window = MainWindow(repository=repository, paths=paths)
                window.open_workspace()
                window.show()
                for _ in range(5):
                    app.processEvents()
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
        if callback_errors:
            raise RuntimeError(
                f"GUI-Smoke-Test: {len(callback_errors)} unbehandelte Qt-Ausnahme(n):\n"
                + "\n".join(callback_errors)
            )
        marker_path.write_text("OK GUI smoke\n", encoding="utf-8")
        return 0
    except BaseException as exc:
        marker_path.write_text(f"ERROR {type(exc).__name__}: {exc}\n", encoding="utf-8")
        return 1
