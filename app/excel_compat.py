from __future__ import annotations

# Excel is intentionally imported before QApplication in normal ReportFlow startup.
# On Windows, native Qt/Shiboken objects and CPython's cyclic garbage collector can
# interact badly with a large first-time import later in the process.  Keep the
# initial openpyxl import deterministic, single-threaded and outside a GC cycle.

import gc
import importlib.abc
import os
import sys
import threading
from types import ModuleType


class _LxmlBlocker(importlib.abc.MetaPathFinder):

    marker = "reportflow_openpyxl_lxml_blocker"

    def find_spec(self, fullname: str, path=None, target=None):  # type: ignore[override]
        if fullname == "lxml" or fullname.startswith("lxml."):
            raise ModuleNotFoundError(
                "lxml is disabled by ReportFlow for Excel stability on Windows Python 3.13+",
                name=fullname,
            )
        return None


_BLOCKER: _LxmlBlocker | None = None
_IMPORT_LOCK = threading.RLock()


def pure_python_xml_required() -> bool:
    """Use stdlib XML on Windows Python 3.13+ for a predictable Excel runtime."""

    return sys.platform.startswith("win") and sys.version_info >= (3, 13)


def configure_openpyxl_runtime(*, force: bool = False) -> bool:

    global _BLOCKER
    if not (force or pure_python_xml_required()):
        return False

    os.environ["OPENPYXL_LXML"] = "False"

    if _BLOCKER is None:
        _BLOCKER = _LxmlBlocker()
        sys.meta_path.insert(0, _BLOCKER)
    return True


def import_openpyxl() -> ModuleType:
    """Import openpyxl once with a stable first-import sequence.

    The first import allocates a large object graph.  In ReportFlow it is deliberately
    completed before QApplication is created.  The temporary GC pause prevents the
    import itself from becoming the point at which unrelated native Qt wrappers are
    finalized on Windows.  GC is restored immediately after the import.
    """

    configure_openpyxl_runtime()
    with _IMPORT_LOCK:
        loaded = sys.modules.get("openpyxl")
        if isinstance(loaded, ModuleType):
            return loaded

        gc_was_enabled = gc.isenabled()
        if gc_was_enabled:
            gc.disable()
        try:
            import openpyxl
        finally:
            if gc_was_enabled:
                gc.enable()

        return openpyxl


def preload_openpyxl() -> ModuleType:

    return import_openpyxl()
