"""Offline service entry point for an explicitly known former data directory.

Close ReportFlow first. Normal startup performs automatic migration; use this
command only when a nonstandard old root cannot be inferred from stored records.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.path_migration import DataPathMigration
from app.paths import AppPaths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gespeicherte Datenpfade lokal migrieren; ReportFlow vorher schließen")
    parser.add_argument("--data-dir", required=True, help="Aktuell verwendetes Datenverzeichnis")
    parser.add_argument("--app-dir", help="Programmverzeichnis, falls data nicht neben dem Programm liegt")
    parser.add_argument("--old-data-dir", action="append", default=[], help="Bekanntes früheres Datenverzeichnis, bei Bedarf mehrfach")
    args = parser.parse_args(argv)
    data = Path(args.data_dir).expanduser().resolve()
    if not data.is_dir() or not (data / "scenarios").is_dir():
        parser.error("Im angegebenen Datenverzeichnis fehlt der Ordner scenarios")
    app = Path(args.app_dir).expanduser().resolve() if args.app_dir else data.parent
    paths = AppPaths(app, data, data / "scenarios", data / "logs", data == app / "data")
    for old_root in args.old_data_dir:
        if not paths.path_resolver.register_root(old_root) and old_root not in paths.path_resolver.data_roots:
            parser.error("Ungültiges früheres Datenverzeichnis: " + old_root)
    migration = DataPathMigration(paths)
    migration.migrate()
    print(json.dumps({"changed_files": migration.report["changed_files"], "errors": migration.report["errors"],
                      "backup_directory": str(migration.backup_directory or "")}, ensure_ascii=False, indent=2))
    return 1 if migration.report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
