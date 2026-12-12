"""Shared import-reader spawn boundary, retaining the CSV compatibility API."""
from __future__ import annotations

import os
import signal
from typing import Any, Callable


class _ParentDisconnected(BaseException):
    pass


def csv_structure_process_entry(connection: Any, snapshot: dict[str, Any],
                                target: Callable[..., None]) -> None:
    """Wait for the parent's process-tree boundary before touching sources."""
    restore = None
    try:
        if os.name != "nt":
            os.setsid()
        connection.send(("ready", {"pid": os.getpid()}))
        start = connection.recv()
        if not isinstance(start, tuple) or len(start) != 2 or start[0] != "start":
            return
        if os.name == "nt":
            options = start[1] if isinstance(start[1], dict) else {}
            restore = _install_child_job_guard(int(options.get("job_handle", 0)))
        target(connection, snapshot)
    except (EOFError, OSError, _ParentDisconnected):
        return
    except Exception as exc:
        try:
            connection.send(("error", str(exc)))
        except (OSError, EOFError):
            pass
    finally:
        if restore is not None:
            restore()
        connection.close()


def _install_child_job_guard(job_handle: int) -> Callable[[], None]:
    """Contain native children even when a packaged Python breaks inheritance.

    This replacement exists only in the disposable reader. Children start
    suspended, join its exact owned JobObject, and only then execute any code.
    """
    import ctypes
    from ctypes import wintypes
    import _winapi

    if not job_handle:
        raise ValueError("Der Leseprozess hat keine Prozessgruppen-Zuordnung erhalten")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel.IsProcessInJob.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    original = _winapi.CreateProcess

    def create_process(application, command, process_attributes, thread_attributes,
                       inherit_handles, creation_flags, environment, directory, startup_info):
        suspended = bool(creation_flags & 0x4)  # Preserve the caller's CREATE_SUSPENDED contract.
        values = original(application, command, process_attributes, thread_attributes,
                          inherit_handles, creation_flags | 0x4, environment, directory, startup_info)
        process_handle, thread_handle, _pid, _tid = values
        try:
            member = wintypes.BOOL()
            if not kernel.IsProcessInJob(process_handle, job_handle, ctypes.byref(member)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not member.value and not kernel.AssignProcessToJobObject(job_handle, process_handle):
                raise ctypes.WinError(ctypes.get_last_error())
            if not suspended and kernel.ResumeThread(thread_handle) == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            try:
                _winapi.TerminateProcess(process_handle, 1)
            finally:
                _winapi.CloseHandle(thread_handle)
                _winapi.CloseHandle(process_handle)
            raise
        return values

    _winapi.CreateProcess = create_process

    def restore() -> None:
        if _winapi.CreateProcess is create_process:
            _winapi.CreateProcess = original
        kernel.CloseHandle(job_handle)

    return restore


class CsvStructureProcessScope:
    """Kill only this reader and its descendants, including native helpers."""
    def __init__(self) -> None:
        self._handle: Any = None
        self._pid: int | None = None
        self._kernel: Any = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                        ("PerJobUserTimeLimit", ctypes.c_longlong), ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.TerminateJobObject.restype = wintypes.BOOL
        kernel.GetCurrentProcess.argtypes = []
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                          ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.DuplicateHandle.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            kernel.CloseHandle(handle)
            raise error
        self._handle, self._kernel = handle, kernel

    def assign(self, process: Any) -> None:
        self._pid = process.pid
        if self._handle is not None:
            import ctypes
            if not self._kernel.AssignProcessToJobObject(self._handle, process.sentinel):
                raise ctypes.WinError(ctypes.get_last_error())

    def start_options(self, process: Any) -> dict[str, Any]:
        if self._handle is None:
            return {}
        import ctypes
        from ctypes import wintypes

        child_handle = wintypes.HANDLE()
        if not self._kernel.DuplicateHandle(self._kernel.GetCurrentProcess(), self._handle, process.sentinel,
                                            ctypes.byref(child_handle), 0, False, 2):
            raise ctypes.WinError(ctypes.get_last_error())
        return {"job_handle": int(child_handle.value)}

    def close(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle, None
            import ctypes
            error = None
            # Explicit termination is independent of any duplicate job handle
            # retained by a native launcher/helper. CloseHandle remains the
            # crash/abrupt-parent-exit safety net, not the ordinary stop path.
            if not self._kernel.TerminateJobObject(handle, 1):
                error = ctypes.WinError(ctypes.get_last_error())
            if not self._kernel.CloseHandle(handle) and error is None:
                error = ctypes.WinError(ctypes.get_last_error())
            if error is not None:
                raise error
        elif os.name != "nt" and self._pid is not None:
            try:
                os.killpg(self._pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self._pid = None


def _run_structure_worker(connection: Any, snapshot: dict[str, Any], *, csv_only: bool) -> None:
    """Only plain snapshot/result values cross the process boundary."""
    def send(kind: str, value: Any) -> None:
        try:
            connection.send((kind, value))
        except (OSError, EOFError, BrokenPipeError) as exc:
            raise _ParentDisconnected from exc

    try:
        send("progress", {"phase": "starting", "path": "", "folders": 0, "files": 0, "records": 0})
        if csv_only:
            from app.core.csv_structure_discovery import discover_csv_structure as discover
        else:
            from app.core.structure_discovery import discover_structure as discover
        if not csv_only and snapshot.get("step_type") == "xml_read":
            result = discover(snapshot, lambda event: send("progress", dict(event)),
                              report_partial=lambda partial: send("partial", partial))
        else:
            result = discover(snapshot, lambda event: send("progress", dict(event)))
        if not isinstance(result, dict):
            raise ValueError("Ungültiges Ergebnis der Strukturerkennung")
        send("result", result)
    except _ParentDisconnected:
        return
    except Exception as exc:
        try:
            send("error", str(exc))
        except _ParentDisconnected:
            return
    finally:
        connection.close()


def csv_structure_worker(connection: Any, snapshot: dict[str, Any]) -> None:
    """Compatibility target: use the original CSV adapter and default identity."""
    _run_structure_worker(connection, snapshot, csv_only=True)


def structure_worker(connection: Any, snapshot: dict[str, Any]) -> None:
    """Default target for all import adapters through the same owned process."""
    _run_structure_worker(connection, snapshot, csv_only=False)
