"""Isolate native MDB readers so Stop can interrupt a blocked driver call."""
from __future__ import annotations

import multiprocessing
from pathlib import Path
from typing import Any, Callable, Iterator

from .core.diagnostics import log_ignored_exception
from .mdb_reader import MDBContentError


_POLL_SECONDS = 0.1
_STOP_SECONDS = 0.5


class _ParentDisconnected(BaseException):
    pass


def _mdb_reader_worker(connection: Any, path: str, table: str, options: dict[str, Any]) -> None:
    from .mdb_reader import iter_mdb_odbc_chunks, iter_mdb_table_chunks

    def send(message: tuple[Any, ...]) -> None:
        try:
            connection.send(message)
        except (OSError, EOFError) as exc:
            raise _ParentDisconnected from exc

    try:
        arguments = dict(options)
        mode = str(arguments.pop("mode"))
        if mode == "odbc-ace":
            iterator = iter_mdb_odbc_chunks(path, table, **arguments)
        else:
            iterator = iter_mdb_table_chunks(path, table, mode=mode, **arguments)
        for frame in iterator:
            # A Pipe supplies backpressure: the worker cannot queue an entire
            # database while its consumer writes the preceding chunk to disk.
            send(("chunk", frame))
        send(("done",))
    except _ParentDisconnected:
        return
    except Exception as exc:
        try:
            send(("error", str(exc)))
        except _ParentDisconnected:
            return
    finally:
        connection.close()


def _stop_worker(process: Any) -> None:
    if process.is_alive():
        process.terminate()
    process.join(timeout=_STOP_SECONDS)
    if process.is_alive():
        process.kill()
        process.join(timeout=_STOP_SECONDS)
    if process.is_alive():
        log_ignored_exception("MDB-Readerprozess konnte nicht beendet werden", RuntimeError("Readerprozess läuft weiter"))
    else:
        process.close()


def iter_mdb_worker_chunks(
    value: str | Path,
    table_name: str,
    *,
    mode: str = "standard",
    selected_columns: list[str] | None = None,
    chunk_size: int = 5000,
    row_limit: int | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> Iterator[Any]:
    if mode not in {"standard", "legacy-null-bitmap", "odbc-ace"}:
        raise ValueError(f"Unbekannter MDB-Readermodus: {mode}")
    if check_cancelled is not None:
        check_cancelled()
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    options = {"mode": mode, "selected_columns": selected_columns,
               "chunk_size": chunk_size, "row_limit": row_limit}
    process = context.Process(target=_mdb_reader_worker,
                              args=(send, str(value), str(table_name), options), daemon=True)
    started = False
    try:
        try:
            process.start()
            started = True
        except Exception as exc:
            raise MDBContentError(f"Separater MDB-Readerprozess konnte nicht gestartet werden: {exc}") from exc
        finally:
            send.close()
        while True:
            if check_cancelled is not None:
                check_cancelled()
            if receive.poll(_POLL_SECONDS):
                try:
                    message = receive.recv()
                except (EOFError, OSError) as exc:
                    raise MDBContentError("MDB-Readerprozess wurde ohne vollständiges Ergebnis beendet") from exc
                if message[0] == "chunk":
                    yield message[1]
                elif message[0] == "done":
                    return
                elif message[0] == "error":
                    raise MDBContentError(str(message[1]))
                else:
                    raise MDBContentError("Ungültige Antwort des MDB-Readerprozesses")
            elif not process.is_alive():
                raise MDBContentError(f"MDB-Readerprozess wurde unerwartet beendet (Code {process.exitcode})")
    finally:
        receive.close()
        if started:
            _stop_worker(process)
        else:
            process.close()
