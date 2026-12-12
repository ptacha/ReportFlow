from __future__ import annotations

import copy
import csv
import os
import tempfile
import time
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.core.parallel_workers import normalise_parallel_workers
from app.storage import ScenarioRepository



def _process_peak_mib() -> float:
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            process = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                return float(counters.PeakWorkingSetSize) / (1024 * 1024)
        except (AttributeError, OSError, ValueError):
            return 0.0
        return 0.0
    try:
        import resource
        peak = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024
    except (ImportError, ValueError):
        return 0.0

def _write_sources(folder: Path, *, files: int, rows: int, columns: int) -> list[str]:
    names = [f"C{index:02d}" for index in range(columns)]
    rows_per_file = max(1, rows // files)
    written = 0
    for file_index in range(files):
        remaining = rows - written
        count = remaining if file_index == files - 1 else min(rows_per_file, remaining)
        path = folder / f"source_{file_index + 1:02d}.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(names)
            for local_index in range(count):
                row_id = written + local_index
                writer.writerow([row_id if col == 0 else f"V{col}_{row_id % 1000}" for col in range(columns)])
        written += count
    return names


def run_performance_check() -> dict[str, float | int | str]:
    files = max(1, int(os.getenv("REPORTFLOW_PERF_FILES", "100")))
    rows = max(files, int(os.getenv("REPORTFLOW_PERF_ROWS", "100000")))
    columns = max(2, int(os.getenv("REPORTFLOW_PERF_COLUMNS", "50")))
    workers = normalise_parallel_workers(os.getenv("REPORTFLOW_PERF_WORKERS", "3"))
    with tempfile.TemporaryDirectory(prefix="reportflow_perf_") as temp:
        root = Path(temp)
        source_dir = root / "csv"
        source_dir.mkdir()
        column_names = _write_sources(source_dir, files=files, rows=rows, columns=columns)
        output = root / "performance.xlsx"
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        repo = ScenarioRepository(paths)

        merge_settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
        merge_settings.update({
            "source_directory": str(source_dir),
            "recursive": False,
            "delimiter": ";",
            "header_mode": "each_file",
            "discovered_columns": column_names,
            "selected_columns": column_names,
            "column_structure_mode": "strict",
            "column_name_comparison": "exact",
        })
        filter_settings = copy.deepcopy(STEP_TEMPLATES["filter_rows"])
        filter_settings.update({"conditions": [{"column": column_names[0], "operator": "greater_equal", "value": str(rows // 2)}]})
        excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
        excel_settings.update({
            "output_file_name": str(output),
            "overwrite": True,
            "include_run_info": False,
            "sheets": [{
                "input": "source",
                "sheet_name": "Ergebnis",
                "selected_columns": column_names[:2],
                "selected_columns_order": column_names[:2],
                "rename_columns": {},
            }],
        })
        scenario = {"id": "performance", "name": "Performance", "options": {"chunk_rows": 5000, "parallel_workers": workers}, "steps": [
            {"id": "1", "name": "CSV Merge", "type": "csv_merge", "inputs": {}, "output": "merged", "schema": column_names, "settings": merge_settings},
            {"id": "2", "name": "Filter", "type": "filter_rows", "inputs": {"source": "merged"}, "output": "filtered", "schema": column_names, "settings": filter_settings},
            {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "filtered"}, "output": "excel", "schema": column_names, "settings": excel_settings},
        ]}

        started = time.perf_counter()
        runner = ScenarioRunner(repo, paths, scenario, run_id="performance_run")
        try:
            result = runner.run()
            database_path = Path(runner.table_store.database_path) if runner.table_store is not None else Path()
        finally:
            runner.close()
        elapsed = time.perf_counter() - started
        peak_mib = _process_peak_mib()
        if result.get("status") not in {"success", "warning"}:
            raise RuntimeError(result.get("stop_reason") or result.get("error", {}).get("message") or "Performance-Szenario fehlgeschlagen")

        from app.excel_compat import import_openpyxl
        workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
        try:
            worksheet = workbook[workbook.sheetnames[0]]
            header = next(worksheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
        finally:
            workbook.close()
        if len(header) != 2:
            raise RuntimeError(f"Performance-Profil erwartet 2 Excel-Spalten, erhalten: {len(header)}")

        return {
            "files": files,
            "rows": rows,
            "columns": columns,
            "workers": workers,
            "exported_columns": len(header),
            "elapsed_seconds": round(elapsed, 3),
            "rows_per_second": round(rows / elapsed, 1) if elapsed > 0 else 0,
            "process_peak_mib": round(peak_mib, 2),
            "sqlite_mib": round(database_path.stat().st_size / (1024 * 1024), 2) if database_path.is_file() else 0,
            "xlsx_mib": round(output.stat().st_size / (1024 * 1024), 2) if output.is_file() else 0,
            "status": str(result.get("status")),
        }


def main() -> int:
    metrics = run_performance_check()
    print("ReportFlow Performance Check")
    for key, value in metrics.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
