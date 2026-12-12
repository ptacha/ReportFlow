from __future__ import annotations

"""Stable release-test controller for Windows and local test runs.

Qt/Shiboken wrappers are native objects.  On Windows with modern CPython, a long
pytest process that mixes many GUI objects with unrelated tests can eventually enter
cyclic GC while Qt wrappers are being created or destroyed.  A native access violation
cannot be caught by pytest or Python.

The release runner therefore uses process isolation:

* non-GUI tests run once in a clean worker with normal cyclic GC;
* every GUI-heavy test file runs in its own fresh worker;
* GUI workers preload openpyxl first, then disable cyclic GC for the lifetime of that
  short-lived process.  The operating system reclaims remaining cycles at process exit.

This also makes a native Qt failure attributable to one concrete test file instead of
terminating the entire mixed suite at an arbitrary later allocation site.
"""

import gc
import importlib.metadata
import os
import platform
import re
import signal
import threading
import time
import subprocess
import sys
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
SELF = Path(__file__).resolve()
DIAGNOSTICS_DIR = ROOT / "release_test_logs"
PROCESS_LOGS: dict[str, Path] = {}
PROCESS_CODES: dict[str, int] = {}
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Static source markers intentionally err on the side of isolation.  A file that
# imports app.ui is cheap to run in a GUI worker and must never leak Qt wrappers into
# the long non-GUI process.
GUI_SOURCE_MARKERS = (
    "PySide6",
    "QApplication",
    "QT_QPA_PLATFORM",
    "from app.ui",
    "import app.ui",
)

_WORKER_NON_GUI = "--reportflow-worker-non-gui"
_WORKER_GUI = "--reportflow-worker-gui"


def _version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return "nicht installiert"


def _gui_test_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(TESTS.glob("test_*.py")):
        source = path.read_text(encoding="utf-8", errors="ignore")
        if any(marker in source for marker in GUI_SOURCE_MARKERS):
            files.append(path)
    return files


def _preload_excel() -> object:
    # Collect only before any Qt wrapper can exist in this worker.
    gc.collect()
    from app.excel_compat import preload_openpyxl

    return preload_openpyxl()


def _print_worker_banner(kind: str, openpyxl: object) -> None:
    print(
        f"Release-Test-Worker ({kind}): "
        f"Python {platform.python_version()} | "
        f"openpyxl {getattr(openpyxl, '__version__', '?')} | "
        f"PySide6 {_version('PySide6')} | pytest {_version('pytest')}",
        flush=True,
    )


def _run_pytest(args: list[str], *, gui_worker: bool) -> int:
    openpyxl = _preload_excel()

    if gui_worker:
        # Never start cyclic collection while native Qt/Shiboken wrappers are alive.
        # Reference-counted destruction and Qt deleteLater still work normally.  This
        # worker is deliberately short-lived, so remaining Python cycles are reclaimed
        # by the OS when the process exits.
        gc.disable()
        gc.collect = lambda *args, **kwargs: 0  # type: ignore[assignment]
        os.environ["REPORTFLOW_GUI_TEST_WORKER"] = "1"

    # pytest itself is imported only after the Excel runtime is initialized and, for
    # GUI workers, after cyclic GC has been disabled.
    import pytest

    _print_worker_banner("GUI" if gui_worker else "non-GUI", openpyxl)
    if gui_worker:
        from tools.release_test_watchdog import TestWatchdog, timeout_seconds
        timeout = timeout_seconds("REPORTFLOW_GUI_TEST_TIMEOUT", 180.0)
        plugin = TestWatchdog(timeout)
        # Иначе -q и буферизация скрывают имя теста вплоть до зависания.
        effective_args = [*args, "-vv", "-s", "-o", "faulthandler_timeout=60"]
        try:
            return int(pytest.main(effective_args, plugins=[plugin]))
        finally:
            plugin.stop()
    return int(pytest.main(args))


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    env["PYTHONIOENCODING"] = "utf-8:replace"
    env["PYTHONFAULTHANDLER"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    # Pixel/layout checks are useful for manual UI audits but deliberately do not
    # gate a release: Qt style, Windows font metrics and DPI can legitimately change
    # exact geometry without changing the feature's behaviour. Functional GUI tests
    # remain mandatory.
    env["REPORTFLOW_RUN_OPTIONAL_VISUAL_GUI_TESTS"] = "0"
    return env


def _log_path(label: str) -> Path:
    if label == "non-GUI-Tests":
        name = "non-GUI-Tests.log"
    else:
        name = f"GUI_{Path(label.replace(chr(92), '/')).stem}.log"
    return DIAGNOSTICS_DIR / name


def _failure_identifiers(text: str) -> list[str]:
    """Extract pytest node IDs even when other workers run after the failure."""
    result: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("FAILED ", "ERROR ")):
            name = line.split(" - ", 1)[0]
            if name not in result:
                result.append(name)
        elif line.startswith(("TIMEOUT:", "Fatal Python error:", "INTERNALERROR>", "ImportError:",
                              "ModuleNotFoundError:", "PermissionError:", "OSError:")):
            if line not in result:
                result.append(line[:300])
    return result[:40]


def _failure_details(text: str) -> list[str]:
    """Keep each failure ID plus a bounded assertion excerpt from its traceback."""
    lines = text.splitlines()
    blocks: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    for raw in lines:
        heading = re.match(r"^_+\s+(.+?)\s+_+$", raw.strip())
        if heading:
            current = (heading.group(1), [])
            blocks.append(current)
        elif raw.lstrip().startswith("==="):
            current = None
        elif current is not None:
            current[1].append(raw)

    def bounded(line: str) -> str:
        value = line.strip()
        return value if len(value) <= 600 else value[:450] + " ... [gekuerzt] ... " + value[-130:]

    result: list[str] = []
    for identifier in _failure_identifiers(text):
        result.append(identifier)
        if not identifier.startswith(("FAILED ", "ERROR ")):
            continue
        node = identifier.split(" ", 1)[1]
        file_name, *parts = node.split("::")
        test_name = parts[-1] if parts else ""
        matches = [body for label, body in blocks
                   if test_name and (label == test_name or label.endswith("." + test_name)
                                     or label.endswith(" of " + test_name))]
        # Identically named tests can live in different files. Prefer the
        # traceback which actually names the node's source file.
        normalized_file = file_name.replace("\\", "/")
        matching_file = [body for body in matches
                         if any(normalized_file in raw.replace("\\", "/") for raw in body)]
        body = matching_file[0] if matching_file else (matches[0] if matches else [])
        assert_lines = [index for index, raw in enumerate(body) if raw.lstrip().startswith(">")][:2]
        error_lines = [index for index, raw in enumerate(body)
                       if re.match(r"^E(?:\s|$)", raw.lstrip())][:3]
        locations = [index for index, raw in enumerate(body)
                     if re.search(r"\.py:\d+:\s*\S", raw.strip())]
        selected = sorted(set([*assert_lines, *error_lines, *locations[-1:]]))[:6]
        details = [bounded(body[index]) for index in selected]
        if not details:
            summary = next((raw.strip()[len(identifier) + 3:]
                            for raw in lines if raw.strip().startswith(identifier + " - ")), "")
            if summary:
                details.append(bounded(summary))
        result.extend("    " + detail for detail in details)
    return result


def _report_failures(failed_processes: list[str]) -> Path:
    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    report: list[str] = [
        "ReportFlow - fehlgeschlagene Release-Tests",
        f"Python: {platform.python_version()} | System: {platform.platform()}",
        f"PySide6: {_version('PySide6')} | pytest: {_version('pytest')}",
        "",
    ]
    for label in failed_processes:
        log = PROCESS_LOGS.get(label, _log_path(label))
        report.append(f"Testprozess: {label}")
        report.append(f"Fehlercode: {PROCESS_CODES.get(label, '?')}")
        report.append(f"Vollstaendiges Protokoll: {log}")
        lines: list[str] = []
        if log.is_file():
            content = log.read_text(encoding="utf-8", errors="replace")
            lines = _failure_details(content)
            if not lines:
                lines = content.splitlines()[-45:]
        else:
            lines = ["Kein Testprotokoll vorhanden."]
        report.extend("  " + line for line in lines)
        report.append("")
    result = DIAGNOSTICS_DIR / "FEHLERBERICHT.txt"
    result.write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\nKonkrete Testfehler:", file=sys.stderr, flush=True)
    for line in report[4:]:
        print(line, file=sys.stderr, flush=True)
    print(f"Fehlerbericht: {result}", file=sys.stderr, flush=True)
    return result


def _stop_test_process(process: subprocess.Popen) -> None:
    """Остановить только процесс теста и созданных им потомков."""
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False,
            )
            if process.poll() is None:
                process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        # Процесс мог завершиться одновременно с таймером.
        if process.poll() is None:
            process.kill()


def _run_child(arguments: Iterable[str], *, label: str) -> int:
    from tools.release_test_watchdog import timeout_seconds

    arguments = list(arguments)
    gui = _WORKER_GUI in arguments
    limit = timeout_seconds("REPORTFLOW_GUI_PROCESS_TIMEOUT" if gui else "REPORTFLOW_TEST_PROCESS_TIMEOUT",
                            600.0 if gui else 1800.0)
    cmd = [sys.executable, str(SELF), *arguments]
    DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = _log_path(label)
    PROCESS_LOGS[label] = log_path
    returncode = 1
    completed = threading.Event()
    timed_out = threading.Event()
    lock = threading.Lock()
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        def write(text: str) -> None:
            with lock:
                log.write(text)
                log.flush()
                print(text, end="", flush=True)

        try:
            with subprocess.Popen(
                cmd, cwd=ROOT, env=_child_env(), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                bufsize=1, start_new_session=(os.name != "nt"),
            ) as process:
                started = time.monotonic()

                def monitor() -> None:
                    interval = min(30.0, max(0.02, limit / 10.0))
                    while not completed.wait(interval):
                        elapsed = time.monotonic() - started
                        if elapsed >= limit:
                            timed_out.set()
                            write(f"\nTIMEOUT: {label} (Prozesslimit {limit:g} Sekunden). "
                                  "Siehe letzte Testmeldung und ggf. Stacktrace im Protokoll.\n")
                            _stop_test_process(process)
                            return
                        write(f"Testprozess laeuft seit {elapsed:.0f} Sekunden: {label}\n")

                watcher = threading.Thread(target=monitor, name="ReportFlow-Testprozess-Watchdog", daemon=True)
                watcher.start()
                try:
                    assert process.stdout is not None
                    for line in process.stdout:
                        write(line)
                    returncode = process.wait()
                finally:
                    completed.set()
                    watcher.join(timeout=12)
                if timed_out.is_set():
                    returncode = 124
        except OSError as error:
            completed.set()
            write(f"Release-Testprozess konnte nicht gestartet werden: {error}\n")
    PROCESS_CODES[label] = returncode
    if returncode == 0:
        return 0
    print(
        f"\nRelease-Testprozess fehlgeschlagen: {label}\n"
        f"Unterprozess-Fehlercode: {returncode}\n"
        f"Testprotokoll: {log_path}",
        file=sys.stderr, flush=True,
    )
    return 1


def _controller(pytest_args: list[str]) -> int:
    (DIAGNOSTICS_DIR / "FEHLERBERICHT.txt").unlink(missing_ok=True)
    args = list(pytest_args or ["-q"])
    gui_files = _gui_test_files()

    print(
        "Release-Test-Controller: "
        f"Python {platform.python_version()} | openpyxl {_version('openpyxl')} | "
        f"PySide6 {_version('PySide6')} | pytest {_version('pytest')}",
        flush=True,
    )
    print(
        f"Testisolation: 1 non-GUI-Prozess + {len(gui_files)} getrennte GUI-Dateiprozesse.",
        flush=True,
    )

    non_gui_args = list(args)
    for path in gui_files:
        non_gui_args.append(f"--ignore={path.relative_to(ROOT).as_posix()}")

    failed_processes: list[str] = []

    print("\n[1/2] Starte non-GUI-Tests mit normalem GC...", flush=True)
    if _run_child([_WORKER_NON_GUI, *non_gui_args], label="non-GUI-Tests"):
        failed_processes.append("non-GUI-Tests")

    print("\n[2/2] Starte GUI-Tests dateiweise in isolierten Prozessen...", flush=True)
    total = len(gui_files)
    for index, path in enumerate(gui_files, start=1):
        relative = path.relative_to(ROOT).as_posix()
        print(f"\nGUI-Datei {index}/{total}: {relative}", flush=True)
        if _run_child([_WORKER_GUI, relative, *args], label=relative):
            failed_processes.append(relative)

    if failed_processes:
        print("\nReportFlow-Testlauf wurde vollstaendig bis zum Ende ausgefuehrt.", file=sys.stderr, flush=True)
        print("Fehlgeschlagene Testprozesse:", file=sys.stderr, flush=True)
        for label in failed_processes:
            print(f"  - {label}", file=sys.stderr, flush=True)
        _report_failures(failed_processes)
        return 1

    print("\nAlle isolierten ReportFlow-Testprozesse wurden erfolgreich abgeschlossen.", flush=True)
    return 0


def _only_non_gui(pytest_args: list[str]) -> int:
    (DIAGNOSTICS_DIR / "FEHLERBERICHT.txt").unlink(missing_ok=True)
    args = list(pytest_args or ["-q"])
    for path in _gui_test_files():
        args.append(f"--ignore={path.relative_to(ROOT).as_posix()}")
    print("Starte ausschliesslich non-GUI-Tests (vorhandene Build-Umgebung).", flush=True)
    if _run_child([_WORKER_NON_GUI, *args], label="non-GUI-Tests"):
        _report_failures(["non-GUI-Tests"])
        return 1
    print("Alle non-GUI-Tests erfolgreich abgeschlossen.", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])

    if args and args[0] == "--reportflow-non-gui-only":
        return _only_non_gui(args[1:])

    if args and args[0] == _WORKER_NON_GUI:
        worker_args = args[1:] or ["-q"]
        return _run_pytest(worker_args, gui_worker=False)

    if args and args[0] == _WORKER_GUI:
        if len(args) < 2:
            print("GUI-Worker wurde ohne Testdatei gestartet.", file=sys.stderr)
            return 2
        test_file = args[1]
        worker_args = list(args[2:] or ["-q"])
        worker_args.append(test_file)
        return _run_pytest(worker_args, gui_worker=True)

    return _controller(args)


if __name__ == "__main__":
    raise SystemExit(main())
