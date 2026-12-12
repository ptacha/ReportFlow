from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from .portable_paths import PortablePathResolver
from .app_log_paths import application_log_directory


@dataclass(frozen=True)
class AppPaths:
    app_dir: Path
    data_dir: Path
    scenarios_dir: Path
    logs_dir: Path
    portable_mode: bool
    path_resolver: PortablePathResolver = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "path_resolver", PortablePathResolver(self.app_dir, self.data_dir, self.logs_dir))

    @classmethod
    def create(cls) -> "AppPaths":
        frozen = bool(getattr(sys, "frozen", False))
        app_dir = Path(sys.executable).resolve().parent if frozen else Path(__file__).resolve().parent.parent

        preferred_data = app_dir / "data"
        portable_mode = True
        try:
            preferred_data.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(prefix=".write_test_", dir=preferred_data) as test_file:
                test_file.write(b"ok")
            data_dir = preferred_data
        except OSError:
            portable_mode = False
            local_app_data = os.getenv("LOCALAPPDATA")
            if local_app_data:
                data_dir = Path(local_app_data) / "ReportFlow" / "data"
            else:
                data_dir = Path.home() / ".reportflow" / "data"
            data_dir.mkdir(parents=True, exist_ok=True)

        scenarios_dir = data_dir / "scenarios"
        logs_dir = app_dir / "logs"
        scenarios_dir.mkdir(parents=True, exist_ok=True)
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            # Do not silently divert critical errors to AppData. The portable
            # folder next to the application must actually be writable.
            with NamedTemporaryFile(prefix=".reportflow_log_write_test_", dir=logs_dir) as probe:
                probe.write(b"ok")
        except OSError as exc:
            raise OSError(
                f"Protokollverzeichnis ist nicht beschreibbar: {logs_dir}. "
                "ReportFlow aus einem beschreibbaren Ordner starten"
            ) from exc
        return cls(
            app_dir=app_dir,
            data_dir=data_dir,
            scenarios_dir=scenarios_dir,
            logs_dir=logs_dir,
            portable_mode=portable_mode,
        )

    def resolve_user_path(self, value: str | Path, *, base_dir: Path | None = None) -> Path:
        return self.path_resolver.resolve(value, base_dir=base_dir)

    def portable_data_reference(self, value: str | Path, *, output: bool = False) -> str:
        return self.path_resolver.portable(value, output=output)
