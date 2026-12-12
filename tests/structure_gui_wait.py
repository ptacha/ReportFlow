"""Wait for the real import-structure child, including its owned cleanup."""
from __future__ import annotations

import time

import pytest
pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QTimer, Qt


def wait_for_structure(page, *, ready=True, status="ok", timeout=20):
    deadline = time.monotonic() + timeout

    def finished():
        controller = page._csv_structure_controller
        return (not page._csv_structure_token and not page._csv_structure_debounce.isActive()
                and not controller._jobs)

    callback_error = None
    settled = finished()
    if not settled:
        loop = QEventLoop()
        poll = QTimer()
        poll.setTimerType(Qt.TimerType.PreciseTimer)
        poll.setInterval(10)

        def inspect():
            nonlocal settled, callback_error
            try:
                if time.monotonic() >= deadline:
                    loop.quit()
                elif finished():
                    settled = True
                    loop.quit()
            except Exception as exc:
                callback_error = exc
                loop.quit()

        poll.timeout.connect(inspect)
        poll.start()
        try:
            # Run the normal Qt event loop while awaiting the process supervisor.
            loop.exec()
        finally:
            poll.stop()

    if callback_error is not None:
        raise callback_error

    panel = page._csv_structure_panel
    if not settled:
        pytest.fail("Structure child did not finish/reap: " + panel.phase_label.text() + ": "
                    + panel.reason_text.toPlainText())
    assert panel.state == status, panel.reason_text.toPlainText()
    assert page.structure_ready() is ready
    if status == "ok":
        result = page._csv_structure_result
        assert isinstance(result, dict) and result["status"] == "ok"
        return result
    return None


def refresh_structure(page, *, ready=True, status="ok", timeout=20):
    # The return value now describes readiness while the request is pending.
    page._refresh_structure_automatically(show_messages=False)
    return wait_for_structure(page, ready=ready, status=status, timeout=timeout)
