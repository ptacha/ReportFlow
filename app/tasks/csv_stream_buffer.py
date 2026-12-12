"""Bounded batches for a single-pass CSV stream; never retain a whole source set."""
from __future__ import annotations

import time
from typing import Callable

import pandas as pd


MAX_BUFFER_BYTES = 16 * 1024 * 1024
MAX_BUFFER_FRAMES = 1024
MAX_BUFFER_SECONDS = 5.0


class CsvStreamBuffer:
    """Persist a first result immediately, then combine small parser frames.

    The byte budget estimates the frames' values, indexes and column labels;
    concatenation has a further bounded temporary array cost. A parser frame
    already at a limit is passed straight to the writer without a concatenated
    copy. In particular, a single oversized row is never accumulated with
    other frames or copied solely for batching.
    """

    def __init__(self, write: Callable[[pd.DataFrame], None], *, max_rows: int,
                 check_cancelled: Callable[[], None], max_bytes: int = MAX_BUFFER_BYTES,
                 max_frames: int = MAX_BUFFER_FRAMES, max_seconds: float = MAX_BUFFER_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.write = write
        self.check_cancelled = check_cancelled
        self.max_rows = max(1, int(max_rows))
        self.max_bytes = max(1, int(max_bytes))
        self.max_frames = max(1, int(max_frames))
        self.max_seconds = max(0.0, float(max_seconds))
        self.clock = clock
        self._frames: list[pd.DataFrame] = []
        self.buffered_rows = 0
        self.buffered_bytes = 0
        self.saved_rows = 0
        self.write_count = 0
        self.peak_rows = self.peak_bytes = self.peak_frames = 0
        self._last_write = clock()

    @staticmethod
    def frame_bytes(frame: pd.DataFrame) -> int:
        return int(frame.memory_usage(index=True, deep=True).sum()
                   + frame.columns.memory_usage(deep=True))

    def _write(self, frame: pd.DataFrame) -> None:
        self.check_cancelled()
        self.write(frame)
        self.saved_rows += len(frame)
        self.write_count += 1
        self._last_write = self.clock()

    def append(self, frame: pd.DataFrame) -> None:
        self.check_cancelled()
        rows = len(frame)
        if not rows:
            return
        if not self.write_count or rows >= self.max_rows:
            self.flush()
            self._write(frame)
            return
        size = self.frame_bytes(frame)
        if size >= self.max_bytes:
            self.flush()
            self._write(frame)
            return
        if self._frames and (self.buffered_rows + rows > self.max_rows
                             or self.buffered_bytes + size > self.max_bytes
                             or len(self._frames) >= self.max_frames):
            self.flush()
        self._frames.append(frame)
        self.buffered_rows += rows
        self.buffered_bytes += size
        self.peak_rows = max(self.peak_rows, self.buffered_rows)
        self.peak_bytes = max(self.peak_bytes, self.buffered_bytes)
        self.peak_frames = max(self.peak_frames, len(self._frames))
        if (self.buffered_rows >= self.max_rows or self.buffered_bytes >= self.max_bytes
                or len(self._frames) >= self.max_frames):
            self.flush()

    def flush_due(self) -> None:
        """Bound the age of pending rows before opening the next source."""
        if self._frames and self.clock() - self._last_write >= self.max_seconds:
            self.flush()

    def flush(self) -> None:
        if not self._frames:
            return
        self.check_cancelled()
        frames, self._frames = self._frames, []
        self.buffered_rows = self.buffered_bytes = 0
        try:
            frame = frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True, sort=False)
            self._write(frame)
        finally:
            frames.clear()

    def clear(self) -> None:
        """Discard unpublished buffered rows during success or failure cleanup."""
        self._frames.clear()
        self.buffered_rows = self.buffered_bytes = 0
