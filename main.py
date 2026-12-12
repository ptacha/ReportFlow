from __future__ import annotations

import importlib.util
import faulthandler
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from app.branding import APP_NAME, APP_VERSION
from app.error_reporting import safe_exception_report, safe_exception_text

# Запуск из исходников блокируют только пакеты, необходимые для создания приложения
# и обычной табличной обработки. Зависимости отдельных форматов и считывателей
# импортируются только соответствующими задачами и не должны мешать запуску ReportFlow.
REQUIRED_MODULES = {
    "PySide6": "PySide6>=6.7,<7",
    "pandas": "pandas>=2.2,<3",
    "openpyxl": "openpyxl>=3.1,<4",
}

def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def application_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def startup_log_path() -> Path:
    # Application-wide and per-scenario logs share the same root next to the
    # EXE (or main.py). Resolving this path does not create a spurious log.
    return application_dir() / "logs" / "startup_error.log"


def write_startup_error(message: str) -> Path | None:
    path = startup_log_path()
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", errors="backslashreplace") as handle:
            handle.write(f"\n[{timestamp}] {APP_NAME} {APP_VERSION}\n")
            handle.write(message.rstrip() + "\n")
    except OSError:
        return None
    return path


def fatal_log_details(log_path: Path | None) -> str:
    if log_path is None:
        return "Fehlerdetails konnten nicht gespeichert werden."
    return f"Details wurden gespeichert unter:\n{log_path}"


def _show_qt_fatal_message(message: str) -> None:
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.critical(None, APP_NAME, message, QMessageBox.StandardButton.Ok)


def _show_qt_fatal_error(message: str) -> bool:
    """Use Qt as a fallback, keeping modal widgets on the application thread."""
    try:
        from PySide6.QtCore import QThread
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            app = QApplication([APP_NAME])
        if QThread.currentThread() == app.thread():
            _show_qt_fatal_message(message)
            return True
        if hasattr(app, "fatalNotificationRequested"):
            result = {"shown": False}
            app.fatalNotificationRequested.emit(message, result)
            return bool(result["shown"])
    except BaseException:
        pass
    return False


def show_fatal_error(message: str) -> None:
    if os.name == "nt":
        try:
            import ctypes

            if ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x10):
                return
        except Exception:
            pass
    if _show_qt_fatal_error(message):
        return
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr)
    except BaseException:
        pass


_FATAL_ERROR_ACTIVE = False
_FATAL_ERROR_LOCK = threading.Lock()


def emergency_shutdown_message(exc_type: type[BaseException], exc_value: BaseException, log_path: Path | None) -> str:
    return (
        "ReportFlow wird aufgrund eines unerwarteten Fehlers beendet.\n\n"
        f"{exc_type.__name__}: {safe_exception_text(exc_value)}\n\n"
        "Klicken Sie auf OK, um das Programm zu schließen.\n\n"
        f"{fatal_log_details(log_path)}"
    )


def trigger_emergency_shutdown(exc_type: type[BaseException], exc_value: BaseException) -> None:
    """Show one fatal notification and request a nonzero exit on the GUI thread."""
    global _FATAL_ERROR_ACTIVE
    with _FATAL_ERROR_LOCK:
        if _FATAL_ERROR_ACTIVE:
            return
        _FATAL_ERROR_ACTIVE = True
    try:
        details = safe_exception_report(exc_value)
        log_path = write_startup_error(details)
        show_fatal_error(emergency_shutdown_message(exc_type, exc_value, log_path))
    finally:
        # QApplication.exit() is not thread-safe. The signal is queued into Qt's
        # GUI thread even when the exception originates in a worker thread.
        try:
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None and hasattr(app, "emergencyExitRequested"):
                app.emergencyExitRequested.emit()
        except Exception:
            pass


def fail_with_exception(title: str, exc: BaseException) -> int:
    details = safe_exception_report(exc)
    log_path = write_startup_error(details)
    show_fatal_error(
        f"{title}\n\n{type(exc).__name__}: {safe_exception_text(exc)}\n\n"
        f"{fatal_log_details(log_path)}"
    )
    return 1


def ensure_supported_python() -> None:
    """Разрешает запуск ReportFlow только на Python 3.13.x.

    Проверка работает как для исходников, так и для EXE. Windows EXE,
    собранный на Python 3.13, уже содержит подходящий интерпретатор.
    """
    if sys.version_info[:2] != (3, 13):
        message = (
            "ReportFlow unterstützt ausschließlich Python 3.13.x.\n"
            f"Erkannte Python-Version: {sys.version.split()[0]}\n"
            "Für den Start aus dem Quellcode wird Python 3.13 benötigt. "
            "Die mit Python 3.13 erstellte EXE funktioniert ohne separat installiertes Python."
        )
        log_path = write_startup_error(message)
        show_fatal_error(f"{message}\n\n{fatal_log_details(log_path)}")
        raise SystemExit(1)


def ensure_source_dependencies() -> None:
    """Устанавливает только отсутствующие базовые пакеты при запуске из исходников.

    Необязательные считыватели PDF/XLS/MDB/ODBC намеренно исключены. Об отсутствии
    такой зависимости сообщает только задача, которой она действительно нужна; это
    не должно делать всё приложение незапускаемым.
    """
    missing = [package for module, package in REQUIRED_MODULES.items() if importlib.util.find_spec(module) is None]
    if not missing:
        return

    if is_frozen():
        message = (
            "In der kompilierten Version fehlen erforderliche Bibliotheken. "
            "Eine vollständige Programmversion erneut bereitstellen"
        )
        log_path = write_startup_error(message)
        show_fatal_error(f"{message}\n\n{fatal_log_details(log_path)}")
        raise SystemExit(1)

    # Полный requirements.txt здесь не устанавливается: отсутствие необязательного
    # пакета или проблема сборки отдельного считывателя не должны блокировать ReportFlow,
    # если остальная часть приложения готова к работе.
    command = [
        sys.executable, "-m", "pip", "install",
        "--disable-pip-version-check",
        *missing,
    ]

    print("Erforderliche Kernbibliotheken wurden nicht gefunden. Die Installation wird gestartet:")
    print(" ".join(missing))
    try:
        completed = subprocess.run(
            command,
            cwd=application_dir(),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
    except OSError as exc:
        details = f"Fehlende Kernbibliotheken: {', '.join(missing)}\n\n{type(exc).__name__}: {exc}"
        log_path = write_startup_error(details)
        show_fatal_error(
            "Erforderliche Kernbibliotheken konnten nicht installiert werden\n\n"
            f"Fehlend: {', '.join(missing)}\n\n"
            f"{fatal_log_details(log_path)}"
        )
        raise SystemExit(1) from exc

    if completed.returncode != 0:
        output = (completed.stdout or "").strip()
        details = (
            f"Fehlende Kernbibliotheken: {', '.join(missing)}\n"
            f"Befehl: {' '.join(command)}\n"
            f"Exit-Code: {completed.returncode}\n\n"
            f"pip-Ausgabe:\n{output}"
        )
        log_path = write_startup_error(details)
        show_fatal_error(
            "Erforderliche Kernbibliotheken konnten nicht installiert werden\n\n"
            f"Fehlend: {', '.join(missing)}\n"
            f"Der Installationsbefehl wurde mit Code {completed.returncode} beendet\n\n"
            f"{fatal_log_details(log_path)}"
        )
        raise SystemExit(completed.returncode)

    importlib.invalidate_caches()


def configure_windows_dpi_awareness() -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def apply_window_icon(app) -> None:
    from PySide6.QtGui import QIcon

    base = Path(getattr(sys, "_MEIPASS", application_dir()))
    icon_path = base / "app" / "ui" / "assets" / "reportflow_icon.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))


def main() -> int:
    try:
        ensure_supported_python()

        # Интерпретатор должен быть Python 3.13 (включая встроенный в EXE).
        # ReportFlow не устанавливает и не обновляет Python самостоятельно.

        configure_windows_dpi_awareness()
        ensure_source_dependencies()

        # Excel-компоненты загружаются до QApplication и до запуска рабочих потоков.
        # До QApplication и рабочих потоков загружаем проверенный Excel-движок
        # с чистым Python-парсером XML для устойчивого импорта Excel.
        from app.excel_compat import preload_openpyxl

        preload_openpyxl()

        if "--self-test" in sys.argv:
            position = sys.argv.index("--self-test")
            marker = sys.argv[position + 1] if position + 1 < len(sys.argv) else str(Path.cwd() / "self_test_result.txt")
            from app.self_test import run_self_test
            return run_self_test(marker)

        crash_path = startup_log_path().with_name("crash_error.log")
        try:
            crash_path.parent.mkdir(parents=True, exist_ok=True)
            crash_handle = crash_path.open("a", encoding="utf-8")
            faulthandler.enable(crash_handle, all_threads=True)
        except OSError:
            crash_handle = None

        from PySide6.QtCore import QLockFile, Qt, Signal, Slot
        from PySide6.QtWidgets import QApplication, QMessageBox, QStyleFactory

        class ReportFlowApplication(QApplication):
            emergencyExitRequested = Signal()
            fatalNotificationRequested = Signal(str, object)

            def __init__(self, argv):
                super().__init__(argv)
                self.emergencyExitRequested.connect(
                    self._exit_after_emergency, Qt.ConnectionType.QueuedConnection
                )
                self.fatalNotificationRequested.connect(
                    self._show_fatal_notification, Qt.ConnectionType.BlockingQueuedConnection
                )

            @Slot(str, object)
            def _show_fatal_notification(self, message, result):
                try:
                    _show_qt_fatal_message(message)
                    result["shown"] = True
                except BaseException:
                    result["shown"] = False

            @Slot()
            def _exit_after_emergency(self):
                self.exit(1)

            def notify(self, receiver, event):  # type: ignore[override]
                try:
                    return super().notify(receiver, event)
                except BaseException as exc:
                    trigger_emergency_shutdown(type(exc), exc)
                    return False

        # QApplication создаётся до импорта любых UI-модулей приложения.
        app = ReportFlowApplication(sys.argv)
        # Используются системный шрифт и нативная отрисовка виджетов.
        # Aufgabenname задаёт эталон внутренней геометрии однострочных полей:
        # текст имеет одинаковые боковые отступы 8 px, а по вертикали остаётся
        # центрированным внутри стандартной высоты 36 px без дополнительного padding.
        # Правило QLineEdit применяется также к внутреннему редактору SpinBox /
        # DoubleSpinBox, поэтому составные счётчики получают те же отступы текста,
        # но их внешняя рамка и кнопки увеличения/уменьшения не искажаются.
        from app.ui.theme import DISABLED_FIELD_STYLE
        app.setStyleSheet(
            "QLineEdit { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }"
            "QComboBox { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }"
            + DISABLED_FIELD_STYLE
        )
        app.setApplicationName(APP_NAME)
        app.setOrganizationName(APP_NAME)
        app.setApplicationVersion(APP_VERSION)
        apply_window_icon(app)

        if "--gui-smoke" in sys.argv:
            position = sys.argv.index("--gui-smoke")
            marker = (
                sys.argv[position + 1]
                if position + 1 < len(sys.argv)
                else str(Path.cwd() / "gui_smoke_result.txt")
            )
            from app.gui_smoke import run_gui_smoke

            return run_gui_smoke(app, marker, app_dir=application_dir())

        def handle_unhandled_exception(exc_type, exc_value, exc_traceback) -> None:
            if issubclass(exc_type, KeyboardInterrupt):
                sys.__excepthook__(exc_type, exc_value, exc_traceback)
                return
            trigger_emergency_shutdown(exc_type, exc_value)

        def handle_thread_exception(args) -> None:
            exc = args.exc_value if getattr(args, "exc_value", None) is not None else RuntimeError("Unbekannter Thread-Fehler")
            trigger_emergency_shutdown(getattr(args, "exc_type", type(exc)), exc)

        def handle_unraisable(unraisable) -> None:
            exc = unraisable.exc_value if getattr(unraisable, "exc_value", None) is not None else RuntimeError("Nicht zuordenbarer Fehler")
            trigger_emergency_shutdown(type(exc), exc)

        sys.excepthook = handle_unhandled_exception
        threading.excepthook = handle_thread_exception
        sys.unraisablehook = handle_unraisable

        from app.paths import AppPaths
        from app.storage import ScenarioRepository
        from app.ui.main_window import MainWindow

        if sys.platform.startswith("win"):
            styles = {name.lower(): name for name in QStyleFactory.keys()}
            for preferred in ("windowsvista", "windows"):
                if preferred in styles:
                    app.setStyle(styles[preferred])
                    break

        paths = AppPaths.create()
        workspace_lock = QLockFile(str(paths.data_dir.resolve() / ".reportflow-workspace.lock"))
        workspace_lock.setStaleLockTime(0)
        if not workspace_lock.tryLock(0):
            message = "Der Datenordner ist in einer anderen ReportFlow-Instanz geöffnet"
            if workspace_lock.error() != QLockFile.LockError.LockFailedError:
                message = "Der Datenordner konnte nicht für die Verwendung gesperrt werden"
            QMessageBox.warning(None, APP_NAME, message)
            return 1
        try:
            repository = ScenarioRepository(paths)
            window = MainWindow(repository=repository, paths=paths)
            window.open_workspace()
            return app.exec()
        finally:
            workspace_lock.unlock()
    except SystemExit:
        raise
    except BaseException as exc:
        return fail_with_exception('Die Anwendung konnte nicht gestartet werden', exc)


if __name__ == "__main__":
    # Required by multiprocessing in the PyInstaller Windows bundle.  CPU-heavy
    # tasks use the selected worker processes without starting another GUI.
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
