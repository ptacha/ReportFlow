"""Optional file-owner reads isolated from the scenario's metadata threads.

Windows security and domain-name lookups are synchronous. A separate, reusable
process lets the caller stop a stalled request without leaving a blocked thread
behind. This module deliberately imports no GUI or tabular-processing packages.
"""
from __future__ import annotations

import multiprocessing
import os
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, MutableMapping

from .core.diagnostics import log_ignored_exception


_SID_CACHE_LIMIT = 4096
_POLL_SECONDS = 0.05


@lru_cache(maxsize=1)
def _windows_owner_api() -> tuple[Any, ...]:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    security_info = advapi32.GetNamedSecurityInfoW
    security_info.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    security_info.restype = wintypes.DWORD
    account_name = advapi32.LookupAccountSidW
    account_name.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ]
    account_name.restype = wintypes.BOOL
    sid_string = advapi32.ConvertSidToStringSidW
    sid_string.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    sid_string.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    return security_info, account_name, sid_string, local_free, wintypes


def read_file_owner(path: Path, sid_cache: MutableMapping[str, str] | None = None) -> str:
    """Read one file's owner; cache account names by SID, never by directory."""
    try:
        if os.name != "nt":
            import pwd

            return str(pwd.getpwuid(path.stat().st_uid).pw_name)

        import ctypes

        security_info, account_name, sid_string, local_free, wintypes = _windows_owner_api()
        owner_sid = ctypes.c_void_p()
        descriptor = ctypes.c_void_p()
        try:
            # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION. A failed call can
            # still have allocated a descriptor, so cleanup covers this call.
            result = security_info(
                str(path), 1, 1, ctypes.byref(owner_sid), None, None, None,
                ctypes.byref(descriptor),
            )
            if result != 0 or not owner_sid.value:
                return ""

            cache_key = ""
            sid_text = ctypes.c_wchar_p()
            try:
                if sid_string(owner_sid, ctypes.byref(sid_text)):
                    cache_key = sid_text.value or ""
            finally:
                if sid_text:
                    local_free(ctypes.cast(sid_text, ctypes.c_void_p))
            if cache_key and sid_cache is not None and cache_key in sid_cache:
                return sid_cache[cache_key]

            name_size = wintypes.DWORD(0)
            domain_size = wintypes.DWORD(0)
            sid_type = wintypes.DWORD(0)
            ctypes.set_last_error(0)
            account_name(
                None, owner_sid, None, ctypes.byref(name_size), None,
                ctypes.byref(domain_size), ctypes.byref(sid_type),
            )
            name = ""
            if ctypes.get_last_error() == 122 and name_size.value:
                name_buffer = ctypes.create_unicode_buffer(name_size.value)
                domain_buffer = ctypes.create_unicode_buffer(max(1, domain_size.value))
                if account_name(
                    None, owner_sid, name_buffer, ctypes.byref(name_size),
                    domain_buffer, ctypes.byref(domain_size), ctypes.byref(sid_type),
                ):
                    account = name_buffer.value.strip()
                    domain = domain_buffer.value.strip()
                    name = f"{domain}\\{account}" if domain and account else account
            if cache_key and sid_cache is not None:
                if len(sid_cache) >= _SID_CACHE_LIMIT:
                    sid_cache.pop(next(iter(sid_cache)))
                sid_cache[cache_key] = name
            return name
        finally:
            if descriptor.value:
                local_free(descriptor)
    except Exception:
        # An inaccessible/deleted file or an unmapped SID has no owner value.
        return ""


def _owner_worker(connection: Any) -> None:
    cache: dict[str, str] = {}
    try:
        connection.send(("ready",))
        while True:
            raw_path = connection.recv()
            if raw_path is None:
                return
            started = time.monotonic()
            value = read_file_owner(Path(raw_path), cache)
            connection.send((value, time.monotonic() - started))
    except (EOFError, BrokenPipeError, OSError):
        return
    finally:
        connection.close()


@dataclass(frozen=True, slots=True)
class OwnerLookupResult:
    value: str = ""
    status: str = "ok"
    elapsed: float = 0.0


class _CancellationRaised(BaseException):
    def __init__(self, original: BaseException) -> None:
        self.original = original


class BoundedOwnerResolver:
    """A lazy, thread-safe owner reader with cancellable, bounded waits."""

    def __init__(
        self, timeout_seconds: float = 2.0, startup_timeout_seconds: float = 8.0,
        check_cancelled: Callable[[], None] | None = None,
    ) -> None:
        self.timeout_seconds = max(0.01, float(timeout_seconds))
        self.startup_timeout_seconds = max(0.01, float(startup_timeout_seconds))
        self._check_cancelled = check_cancelled or (lambda: None)
        self._lock = threading.Lock()
        self._process: Any = None
        self._connection: Any = None
        self._closed = False

    def __enter__(self) -> BoundedOwnerResolver:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _check(self) -> None:
        try:
            self._check_cancelled()
        except BaseException as exc:
            # ScenarioCancelled is a RuntimeError. Keep callback exceptions
            # distinct from process/IPC failures that return an empty value.
            raise _CancellationRaised(exc) from None

    def _acquire(self) -> None:
        while not self._lock.acquire(timeout=_POLL_SECONDS):
            self._check()
        try:
            self._check()
        except BaseException:
            self._lock.release()
            raise

    def _stop_worker(self) -> None:
        connection, process = self._connection, self._process
        self._connection = self._process = None
        try:
            if connection is not None:
                try:
                    connection.close()
                except OSError as exc:
                    log_ignored_exception(
                        "Besitzerermittlung: Kommunikationskanal konnte nicht geschlossen werden", exc,
                    )
        finally:
            if process is not None:
                try:
                    if process.is_alive():
                        process.terminate()
                    process.join(timeout=0.3)
                    if process.is_alive():
                        process.kill()
                        process.join(timeout=0.3)
                finally:
                    # close() releases OS handles once the worker has exited.
                    if not process.is_alive():
                        process.close()

    def _receive(self, timeout: float) -> Any:
        deadline = time.monotonic() + timeout
        while True:
            self._check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if self._connection.poll(min(_POLL_SECONDS, remaining)):
                return self._connection.recv()
            if not self._process.is_alive():
                raise EOFError

    def _start_worker(self) -> None:
        if self._process is not None and self._process.is_alive():
            return
        self._stop_worker()
        context = multiprocessing.get_context("spawn")
        parent_connection, child_connection = context.Pipe(duplex=True)
        process = context.Process(target=_owner_worker, args=(child_connection,), daemon=True)
        try:
            process.start()
        except BaseException:
            parent_connection.close()
            child_connection.close()
            process.close()
            raise
        self._connection, self._process = parent_connection, process
        child_connection.close()
        if self._receive(self.startup_timeout_seconds) != ("ready",):
            raise ValueError("Invalid owner-worker handshake")

    def lookup(self, path: Path) -> OwnerLookupResult:
        try:
            self._acquire()
        except _CancellationRaised as exc:
            raise exc.original
        started: float | None = None
        try:
            if self._closed:
                return OwnerLookupResult(status="error")
            self._start_worker()
            self._check()
            started = time.monotonic()
            self._connection.send(os.fspath(path))
            value, elapsed = self._receive(self.timeout_seconds)
            if not isinstance(value, str) or not isinstance(elapsed, (int, float)):
                raise ValueError("Invalid owner-worker response")
            return OwnerLookupResult(value, "ok" if value else "unavailable", max(0.0, float(elapsed)))
        except _CancellationRaised as exc:
            self._stop_worker()
            raise exc.original
        except TimeoutError:
            elapsed = 0.0 if started is None else time.monotonic() - started
            self._stop_worker()
            return OwnerLookupResult(status="timeout", elapsed=elapsed)
        except (OSError, EOFError, ValueError, RuntimeError):
            elapsed = 0.0 if started is None else time.monotonic() - started
            self._stop_worker()
            return OwnerLookupResult(status="error", elapsed=elapsed)
        except BaseException:
            self._stop_worker()
            raise
        finally:
            self._lock.release()

    def close(self) -> None:
        # Do not call the cancellation callback here: cleanup must also work
        # after the scenario's cancellation flag has already been set.
        with self._lock:
            self._closed = True
            self._stop_worker()


class ListingOwnerReader:
    """Per-list owner policy; a slow source never changes another task's mode."""

    SLOW_QUERY_SECONDS = 0.1
    MIN_AUTO_QUERIES = 3
    SLOW_QUERY_STREAK = 2

    def __init__(self, mode: str, network: bool, check_cancelled: Callable[[], None],
                 log: Callable[[str], None], *,
                 resolver_factory: Callable[..., BoundedOwnerResolver] = BoundedOwnerResolver):
        self.mode = mode
        self.network = network
        self.check_cancelled = check_cancelled
        self.log = log
        self.resolver_factory = resolver_factory
        self.resolver: BoundedOwnerResolver | None = None
        self.lock = threading.Lock()
        self.queried = 0
        self.found = 0
        self.unavailable = 0
        self.skipped = 0
        self.timeouts = 0
        self.errors = 0
        self.slow_streak = 0
        self.disabled_reason = ""

    def __enter__(self) -> ListingOwnerReader:
        if self.mode != "never":
            self.resolver = self.resolver_factory(
                timeout_seconds=2.0, startup_timeout_seconds=8.0,
                check_cancelled=self.check_cancelled,
            )
            self.resolver.__enter__()
        return self

    def read(self, path: Path) -> str:
        self.check_cancelled()
        while not self.lock.acquire(timeout=0.05):
            self.check_cancelled()
        try:
            self.check_cancelled()
            if self.mode == "never" or self.disabled_reason:
                self.skipped += 1
                return ""
            assert self.resolver is not None
            result = self.resolver.lookup(path)
            self.queried += 1
            value = str(result.value or "")
            if value:
                self.found += 1
            else:
                self.unavailable += 1
            if result.status == "timeout":
                self.timeouts += 1
            elif result.status == "error":
                self.errors += 1
            if self.mode == "auto":
                if result.status in {"timeout", "error"}:
                    self.disabled_reason = (
                        "Zeitlimit der Besitzerabfrage erreicht" if result.status == "timeout"
                        else "Besitzerabfrage konnte nicht ausgeführt werden"
                    )
                elif self.network:
                    self.slow_streak = (self.slow_streak + 1
                                        if result.elapsed >= self.SLOW_QUERY_SECONDS else 0)
                    if (self.queried >= self.MIN_AUTO_QUERIES
                            and self.slow_streak >= self.SLOW_QUERY_STREAK):
                        self.disabled_reason = "Netzwerk antwortet bei Besitzerabfragen zu langsam"
            return value
        finally:
            self.lock.release()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        try:
            if self.resolver is not None:
                self.resolver.__exit__(exc_type, exc, traceback)
        finally:
            text = (f"Besitzer: {self.found} ermittelt, {self.unavailable} nicht verfügbar, "
                    f"{self.skipped} nicht abgefragt")
            if self.mode == "never":
                text += " (Nicht ermitteln)"
            if self.disabled_reason:
                text += f"; weitere Abfragen für diesen Lauf deaktiviert: {self.disabled_reason}"
            if self.timeouts or self.errors:
                text += f"; Zeitlimits: {self.timeouts}, Abfragefehler: {self.errors}"
            self.log(text)
