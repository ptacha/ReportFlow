from __future__ import annotations

from pathlib import Path

from .execution import SourceFingerprint
from .resources import normalize_resource_path


class SourceProtectionMixin:
    def _register_source_file(self, value: str | Path) -> Path:
        path = self._resolve(value).resolve()
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Quelldatei nicht gefunden: {path}. Pfad prüfen")
        if path not in self.source_fingerprints:
            stat = path.stat()
            self.source_fingerprints[path] = SourceFingerprint(
                size=stat.st_size,
                modified_ns=stat.st_mtime_ns,
            )
        return path


    def _assert_output_is_not_source(self, output: Path) -> None:
        normalized = normalize_resource_path(output)
        source_paths = {normalize_resource_path(path) for path in self.source_fingerprints}
        if normalized in source_paths:
            raise PermissionError(
                f"Die Ausgabedatei darf nicht in die Quelldatei geschrieben werden: {output}. "
                "Andere Ausgabedatei wählen; Quelldateien werden ausschließlich gelesen"
            )
