"""Cancellable, read-only network CSV streams in one owned child process.

Parsing stays in the scenario worker. Only bounded byte buffers and file
fingerprints cross the pipe, so values and source coordinates are unchanged.
"""
from __future__ import annotations

from contextlib import contextmanager
import io
import multiprocessing
import os
from pathlib import Path
import stat
import time
from typing import Any, Callable, Iterator
import zipfile

from .csv_structure_process import CsvStructureProcessScope, csv_structure_process_entry
from .diagnostics import log_ignored_exception
from .execution import SourceFingerprint
from ..zip_member_identity import select_zip_member, zip_member_name
from ..zip_archive_session import ZipArchiveSession


MAX_READ_BYTES = 256 * 1024
POLL_SECONDS = 0.1
WAIT_MESSAGE_SECONDS = 5.0
STARTUP_SECONDS = 15.0
STOP_SECONDS = 0.3


def _file_info(raw_path: str) -> dict[str, Any]:
    path = Path(raw_path).resolve()
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Quelldatei nicht gefunden: {path}. Pfad prüfen") from exc
    if not stat.S_ISREG(info.st_mode):
        raise FileNotFoundError(f"Quelldatei nicht gefunden: {path}. Pfad prüfen")
    return {"path": str(path), "size": int(info.st_size), "modified_ns": int(info.st_mtime_ns)}


def csv_network_worker(connection: Any, snapshot: dict[str, Any]) -> None:
    """Serve a single sequential stream, never write to a source or cache file."""
    handle = archive = archive_context = None
    archives = ZipArchiveSession(max_open=4)

    def close_current() -> None:
        nonlocal handle, archive, archive_context
        try:
            if handle is not None:
                handle.close()
        finally:
            handle = None
            if archive_context is not None:
                archive_context.__exit__(None, None, None)
                archive_context = None
            archive = None

    try:
        connection.send(("reader_ready", {}))
        while True:
            command, payload = connection.recv()
            try:
                if command == "open":
                    close_current()
                    reference = payload
                    kind = reference.get("kind")
                    raw_path = reference.get("archive_path") if kind == "zip" else reference.get("path")
                    info = _file_info(str(raw_path))
                    canonical = info["path"]
                    if kind == "file":
                        handle = Path(canonical).open("rb")
                        name, source_path = Path(canonical).name, canonical
                    elif kind == "zip":
                        member = str(reference["member_path"])
                        context = archives.open(canonical, fingerprint=(info["size"], info["modified_ns"]))
                        archive = context.__enter__()
                        archive_context = context
                        handle = archive.open(select_zip_member(archive, member), "r")
                        name = Path(zip_member_name(member)).name
                        source_path = f"{canonical}::{member}"
                    else:
                        raise ValueError("Ungültige CSV-Dateireferenz")
                    connection.send(("ok", {"name": name, "source_path": source_path, "fingerprint": info}))
                elif command == "read":
                    if handle is None:
                        raise ValueError("Kein CSV-Datenstrom geöffnet")
                    count = int(payload)
                    if not 0 <= count <= MAX_READ_BYTES:
                        raise ValueError("Ungültige CSV-Leseblockgröße")
                    connection.send(("ok", handle.read(count)))
                elif command == "close":
                    close_current()
                    connection.send(("ok", None))
                else:
                    raise ValueError("Ungültiger CSV-Leseauftrag")
            except Exception as exc:
                # Keep the original built-in category across the spawn boundary.
                connection.send(("io_error", {"type": type(exc).__name__, "message": str(exc),
                                               "errno": getattr(exc, "errno", None),
                                               "filename": getattr(exc, "filename", None)}))
    except (EOFError, BrokenPipeError, OSError):
        return
    finally:
        try:
            close_current()
        finally:
            try:
                archives.close()
            finally:
                connection.close()


class _NetworkBinary(io.RawIOBase):
    def __init__(self, session: "CsvNetworkReaderSession") -> None:
        super().__init__()
        self.session = session

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            raise ValueError("I/O operation on closed CSV stream")
        remaining = int(size)
        if remaining == 0:
            return b""
        blocks: list[bytes] = []
        while remaining != 0:
            wanted = MAX_READ_BYTES if remaining < 0 else min(MAX_READ_BYTES, remaining)
            data = self.session._request("read", wanted, "Einlesen der CSV-Daten")
            if not isinstance(data, bytes) or len(data) > wanted:
                raise RuntimeError("Ungültige Antwort des CSV-Leseprozesses")
            if not data:
                break
            blocks.append(data)
            if remaining > 0:
                remaining -= len(data)
        return b"".join(blocks)

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


class CsvNetworkReaderSession:
    """One lazy read-only child for this merge, with bounded cancellation.

    ``on_wait(phase, path, elapsed)`` must retain the caller's real counters.
    Waiting messages never claim an additional file or row was completed.
    """
    def __init__(self, runner: Any, on_wait: Callable[[str, str, float], None] | None = None, *,
                 startup_seconds: float = STARTUP_SECONDS,
                 wait_message_seconds: float = WAIT_MESSAGE_SECONDS,
                 _worker_target: Callable[..., None] = csv_network_worker,
                 _worker_snapshot: dict[str, Any] | None = None) -> None:
        self.runner = runner
        self.on_wait = on_wait
        self.startup_seconds = max(0.1, float(startup_seconds))
        self.wait_message_seconds = max(0.01, float(wait_message_seconds))
        self.worker_target = _worker_target
        self.worker_snapshot = dict(_worker_snapshot or {})
        self._connection = self._process = self._scope = None
        self._closed = False
        self._active = False
        self._path = ""
        self.process_pid: int | None = None
        self.process_exitcode: int | None = None

    def __enter__(self) -> "CsvNetworkReaderSession":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def handles(self, reference: dict[str, str]) -> bool:
        raw = reference.get("archive_path") if reference.get("kind") == "zip" else reference.get("path")
        if not raw:
            return False
        # AppPaths resolves portable tokens lexically; canonicalization/stat is
        # deliberately deferred to the disposable reader.
        path = self.runner._resolve(str(raw))
        return bool(self.runner._is_network_path(path))

    def _wait_message(self, phase: str, elapsed: float) -> None:
        if self.on_wait is not None:
            self.on_wait(phase, self._path, elapsed)
        else:
            self.runner._log(f"Warten auf Netzwerkantwort: {self._path} | Vorgang: {phase}; Wartezeit: {elapsed:.0f} s")

    def _receive(self, phase: str, *, timeout: float | None = None) -> tuple[str, Any]:
        started = last_message = time.monotonic()
        while True:
            self.runner._check_cancelled()
            now = time.monotonic()
            if timeout is not None and now - started >= timeout:
                raise TimeoutError(f"CSV-Leseprozess konnte nicht innerhalb von {timeout:g} Sekunden gestartet werden")
            if now - last_message >= self.wait_message_seconds:
                self._wait_message(phase, now - started)
                last_message = now
            if self._connection.poll(POLL_SECONDS):
                packet = self._connection.recv()
                if not isinstance(packet, tuple) or len(packet) != 2:
                    raise RuntimeError("Ungültige Antwort des CSV-Leseprozesses")
                return packet
            if not self._process.is_alive() and not self._connection.poll(0):
                raise RuntimeError(f"CSV-Leseprozess wurde unerwartet beendet (Code {self._process.exitcode})")

    def _start(self) -> None:
        if self._closed:
            raise RuntimeError("CSV-Lesesitzung ist geschlossen")
        if self._process is not None:
            return
        self.runner._check_cancelled()
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=True)
        scope = CsvStructureProcessScope()
        process = context.Process(target=csv_structure_process_entry,
                                  args=(child, self.worker_snapshot, self.worker_target), daemon=False)
        self._connection, self._process, self._scope = parent, process, scope
        try:
            process.start()
            self.process_pid = process.pid
            scope.assign(process)
            child.close()
            kind, value = self._receive("Starten des CSV-Leseprozesses", timeout=self.startup_seconds)
            if kind != "ready" or not isinstance(value, dict) or value.get("pid") != process.pid:
                raise RuntimeError("Ungültiger Start des CSV-Leseprozesses")
            parent.send(("start", scope.start_options(process)))
            if self._receive("Starten des CSV-Leseprozesses", timeout=self.startup_seconds)[0] != "reader_ready":
                raise RuntimeError("CSV-Leseprozess ist nicht bereit")
        except BaseException:
            child.close()
            self.close()
            raise

    @staticmethod
    def _raise_remote(value: Any) -> None:
        if not isinstance(value, dict):
            raise RuntimeError("Ungültiger Fehler des CSV-Leseprozesses")
        category = value.get("type", "")
        message = str(value.get("message", "CSV-Netzwerkzugriff fehlgeschlagen"))
        classes = {"FileNotFoundError": FileNotFoundError, "PermissionError": PermissionError,
                   "IsADirectoryError": IsADirectoryError, "NotADirectoryError": NotADirectoryError,
                   "OSError": OSError, "ValueError": ValueError, "KeyError": KeyError,
                   "BadZipFile": zipfile.BadZipFile}
        raise classes.get(str(category), RuntimeError)(message)

    def _request(self, command: str, payload: Any, phase: str) -> Any:
        try:
            self._start()
            self.runner._check_cancelled()
            self._connection.send((command, payload))
            kind, value = self._receive(phase)
            if kind == "io_error":
                self._raise_remote(value)
            if kind != "ok":
                raise RuntimeError("Ungültige Antwort des CSV-Leseprozesses")
            return value
        except BaseException:
            self.close()
            raise

    @contextmanager
    def open_reference(self, reference: dict[str, str]) -> Iterator[tuple[io.RawIOBase, str, str]]:
        if self._active:
            raise RuntimeError("Es ist bereits ein CSV-Datenstrom geöffnet")
        resolved = dict(reference)
        key = "archive_path" if reference.get("kind") == "zip" else "path"
        resolved[key] = str(self.runner._resolve(reference[key]))
        self._path = resolved[key]
        self.runner.current_source_label = self._path
        binary = None
        failed = True
        try:
            result = self._request("open", resolved, "Öffnen der CSV-Datei")
            info = result["fingerprint"]
            path = Path(info["path"])
            fingerprint = SourceFingerprint(int(info["size"]), int(info["modified_ns"]))
            # Keep the source identity for overwrite protection. Imported bytes
            # are the task's snapshot; do not recheck earlier reads of this path.
            self.runner.source_fingerprints[path] = fingerprint
            self._path = str(result["source_path"])
            self.runner.current_source_label = self._path
            self._active = True
            binary = _NetworkBinary(self)
            yield binary, str(result["name"]), self._path
            failed = False
        finally:
            self._active = False
            if binary is not None:
                binary.close()
            if failed:
                self.close()
            elif self._process is not None:
                self._request("close", None, "Schließen der CSV-Datei")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        connection, process, scope = self._connection, self._process, self._scope
        self._connection = self._process = self._scope = None
        try:
            if connection is not None:
                connection.close()
        finally:
            if scope is not None:
                try:
                    scope.close()
                except OSError as exc:
                    log_ignored_exception("CSV-Netzwerkleser: Prozessgruppe konnte nicht geschlossen werden", exc)
            if process is not None:
                # start() itself may have failed before creating an OS process.
                if process.pid is not None:
                    if process.is_alive():
                        try:
                            process.terminate()
                        except OSError as exc:
                            log_ignored_exception("CSV-Netzwerkleser: Beendigung fehlgeschlagen", exc)
                    process.join(timeout=STOP_SECONDS)
                    if process.is_alive():
                        try:
                            process.kill()
                        except OSError as exc:
                            log_ignored_exception("CSV-Netzwerkleser: Erzwungene Beendigung fehlgeschlagen", exc)
                        process.join(timeout=STOP_SECONDS)
                    self.process_exitcode = process.exitcode
                    if process.is_alive():
                        # A native driver can keep process termination pending.
                        # Its owned JobObject has already received termination;
                        # never let multiprocessing's exit hook wait forever.
                        from multiprocessing.process import _children
                        _children.discard(process)
                        self.runner._log("CSV-Leseprozess: Beendigung wurde angefordert; ausstehende Betriebssystemantwort")
                        return
                process.close()
