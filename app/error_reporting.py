from __future__ import annotations

from types import TracebackType
from typing import Any


def _safe_text(value: Any) -> str:
    try:
        return str(value)
    except BaseException:
        try:
            return repr(value)
        except BaseException:
            return "<Fehlertext nicht darstellbar>"


def safe_exception_text(exc: BaseException) -> str:
    """Keep a broken exception formatter or invalid Unicode out of error UI."""
    return _safe_text(exc).encode("utf-8", errors="backslashreplace").decode("utf-8")


def safe_exception_report(exc: BaseException) -> str:
    """Retain technical causes behind actionable messages, with bounded traversal."""
    lines: list[str] = []
    seen_exceptions: set[int] = set()
    current: BaseException | None = exc
    for _ in range(10):
        if current is None:
            break
        if id(current) in seen_exceptions:
            lines.append("<Zyklische Ausnahmeursache ausgelassen>")
            break
        seen_exceptions.add(id(current))
        lines.append(f"{type(current).__name__}: {safe_exception_text(current)}")
        try:
            tb: TracebackType | None = current.__traceback__
        except BaseException:
            tb = None
        frames: list[str] = []
        seen_frames = 0
        while tb is not None and seen_frames < 200:
            try:
                code = tb.tb_frame.f_code
                frames.append(f'  File "{code.co_filename}", line {tb.tb_lineno}, in {code.co_name}')
                tb = tb.tb_next
            except BaseException:
                frames.append("  <Traceback konnte nicht vollständig gelesen werden>")
                break
            seen_frames += 1
        if frames:
            lines.append("Traceback (vereinfachte Form):")
            lines.extend(frames)
        try:
            cause = current.__cause__
            context = current.__context__ if not current.__suppress_context__ else None
        except BaseException:
            cause = context = None
        current = cause if cause is not None else context
        if current is not None:
            lines.extend(["", "Verursacht durch:" if cause is not None else "Vorherige Ausnahme:"])
    else:
        if current is not None:
            lines.append("<Weitere Ausnahmeursachen ausgelassen>")
    return "\n".join(lines)
