"""Bounded archive reuse owned by one PDF process-pool operation.

AdaptiveWorkers creates and shuts down its pools for each map operation.  A
spawned process consequently owns at most one four-archive session, closed by
the multiprocessing finalizer when its pool exits.  Thread/main-process calls
use ordinary lexical scopes and never retain process-global archive handles.
"""
from __future__ import annotations

from contextlib import contextmanager
import multiprocessing
from multiprocessing.util import Finalize
from typing import Any, Iterator

from .zip_archive_session import scoped_zip_session


_worker_scope = None
_worker_token = ""
_worker_finalizer = None


def _close_worker_scope() -> None:
    global _worker_scope, _worker_token, _worker_finalizer
    scope, _worker_scope = _worker_scope, None
    _worker_token = ""
    if scope is not None:
        scope.__exit__(None, None, None)
    finalizer, _worker_finalizer = _worker_finalizer, None
    if finalizer is not None and finalizer.still_active():
        finalizer.cancel()


@contextmanager
def pdf_worker_zip_scope(operation_token: str = "") -> Iterator[None]:
    global _worker_scope, _worker_token, _worker_finalizer
    # A token is supplied only to actual process-map jobs.  The MainProcess
    # branch also makes thread-based executor substitutes safe and isolated.
    if not operation_token or multiprocessing.current_process().name == "MainProcess":
        with scoped_zip_session(max_open=4):
            yield
        return
    if _worker_scope is None or _worker_token != operation_token:
        _close_worker_scope()
        scope = scoped_zip_session(max_open=4)
        scope.__enter__()
        _worker_scope, _worker_token = scope, operation_token
        _worker_finalizer = Finalize(None, _close_worker_scope, exitpriority=10)
    yield


@contextmanager
def pdf_mapped_results(mapper: Any, worker: Any, payloads: Any, **kwargs: Any) -> Iterator[Any]:
    """Close the iterator/pool before releasing the owning archive session."""
    with scoped_zip_session(max_open=4):
        results = mapper(worker, payloads, **kwargs)
        try:
            yield results
        finally:
            close = getattr(results, "close", None)
            if close is not None:
                close()


@contextmanager
def pdf_output_guard(store: Any, *table_names: str) -> Iterator[None]:
    """A failed or cancelled PDF task never exposes partially written tables."""
    try:
        yield
    except BaseException:
        for name in table_names:
            if name:
                store.drop(name)
        raise
