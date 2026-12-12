"""A completed source counter must not claim a still-running task has seconds left."""
from __future__ import annotations

import copy
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def window(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from app.ui import main_window

    clock = [1200.0]
    monkeypatch.setattr(main_window.time, "monotonic", lambda: clock[0])

    class Window:
        _median_duration = staticmethod(main_window.MainWindow._median_duration)
        _format_eta = staticmethod(main_window.MainWindow._format_eta)
        _estimate_remaining_seconds = main_window.MainWindow._estimate_remaining_seconds
        _eta_text = main_window.MainWindow._eta_text
        _update_card_progress = main_window.MainWindow._update_card_progress
        _refresh_running_eta_labels = main_window.MainWindow._refresh_running_eta_labels
        _task_progress_changed = main_window.MainWindow._task_progress_changed
        _step_status_changed = main_window.MainWindow._step_status_changed

        def __init__(self):
            self.clock = clock
            self.state = {
                "mode": "run", "completed": False,
                "snapshot": {"steps": [
                    {"id": "merge", "name": "CSV", "type": "csv_merge"},
                    {"id": "next", "name": "Filter", "type": "filter_rows"},
                ]},
                "step_statuses": {"merge": "running", "next": "pending"},
                "current_step_index": 0, "progress_step_count": 2,
                "progress_units_per_step": 1000,
                "eta_current_step_started_monotonic": 0.0,
                "eta_progress_phase_started_monotonic": 0.0,
                "eta_progress_phase_reset": False, "eta_progress_unquantified": False,
                "eta_task_current": 1985, "eta_task_total": 1985,
                "eta_smoothed_seconds": 15.0,
                "eta_step_estimates": {"merge": 600.0, "next": 15.0},
                "eta_type_estimates": {}, "eta_actual_durations": {},
            }
            self.paints = []
            self._scenario_cards = {}

        def _execution_state(self, scenario_id):
            assert scenario_id == "scenario"
            return self.state

        def _selected_scenario_id(self):
            return "another-scenario"

        def _update_scenario_card(self, scenario_id):
            self.paints.append(scenario_id)

    return Window()


@pytest.mark.parametrize("elapsed", [1200.0, 2400.0])
@pytest.mark.parametrize("future_seconds", [0.0, 15.0])
@pytest.mark.parametrize("task_type", ["csv_merge", "xml_read", "pdf_analysis", "pdf_barcode_scan"])
def test_twenty_minutes_after_last_file_running_task_eta_is_unknown(window, elapsed, future_seconds, task_type):
    state = window.state
    state["snapshot"]["steps"][0]["type"] = task_type
    if future_seconds:
        state["eta_step_estimates"]["next"] = future_seconds
    else:
        state["snapshot"]["steps"] = state["snapshot"]["steps"][:1]
    window.clock[0] = elapsed
    assert window._estimate_remaining_seconds(state) is None
    assert state["eta_smoothed_seconds"] is None
    assert window._eta_text(state) == "Restzeit: wird ermittelt…"
    assert state["step_statuses"]["merge"] == "running"
    assert not state["eta_actual_durations"]


def test_counter_event_does_not_finish_task_or_estimate_only_future_steps(window):
    state = window.state
    state["eta_task_current"] = 1984
    window._task_progress_changed("scenario", 0, 1985, 1985, "CSV-Dateien gelesen: 1985/1985")
    assert state["progress_value"] < 1000
    assert state["task_progress_value"] < 1000
    assert state["eta_smoothed_seconds"] is None
    window.clock[0] += 1200
    assert window._estimate_remaining_seconds(state) is None
    assert state["step_statuses"]["merge"] == "running"


def test_explicit_unquantified_finalization_remains_unknown_across_timer_ticks(window):
    state = window.state
    label = "Abschluss der CSV-Zusammenführung: 1985/1985; Datensätze: 1985"
    window._task_progress_changed("scenario", 0, 0, 0, label)
    assert state["task_progress_indeterminate"]
    assert state["current_step_name"] == label
    assert state["eta_task_current"] == state["eta_task_total"] == 0
    assert state["eta_progress_unquantified"]
    for elapsed in (1200.0, 2400.0, 3600.0):
        window.clock[0] = elapsed
        window._task_progress_changed("scenario", 0, 0, 0, label)
        assert window._eta_text(state) == "Restzeit: wird ermittelt…"
        assert state["eta_smoothed_seconds"] is None


def test_new_quantified_phase_uses_its_own_clock_and_keeps_future_task_estimates(window):
    state = window.state
    window._task_progress_changed("scenario", 0, 0, 0, "Abschluss")
    window.clock[0] = 1300.0
    window._task_progress_changed("scenario", 0, 0, 100, "Speicherung")
    assert not state["eta_progress_unquantified"]
    assert window._estimate_remaining_seconds(state) is None
    window.clock[0] = 1310.0
    window._task_progress_changed("scenario", 0, 50, 100, "Speicherung")
    # Ten seconds of this phase remain, followed by the known 15-second task.
    # The preceding 1300 seconds and old 15-second smoothing are not reused.
    assert window._estimate_remaining_seconds(state) == pytest.approx(25.0)


def test_counter_restart_without_zero_total_also_starts_a_fresh_phase(window):
    state = window.state
    state.update(eta_task_current=50, eta_task_total=100, eta_smoothed_seconds=15.0)
    window.clock[0] = 2000.0
    window._task_progress_changed("scenario", 0, 0, 1000, "Nächster Verarbeitungsschritt")
    assert window._estimate_remaining_seconds(state) is None
    window.clock[0] = 2010.0
    window._task_progress_changed("scenario", 0, 100, 1000, "Nächster Verarbeitungsschritt")
    assert window._estimate_remaining_seconds(state) == pytest.approx(105.0)


def test_ordinary_partial_progress_and_early_history_blending_are_preserved(window):
    state = window.state
    window.clock[0] = 10.0
    state.update(eta_task_current=50, eta_task_total=100, eta_smoothed_seconds=None)
    assert window._estimate_remaining_seconds(state) == pytest.approx(25.0)
    state.update(eta_task_current=10, eta_task_total=1000, eta_smoothed_seconds=None)
    state["eta_step_estimates"]["merge"] = 100.0
    assert window._estimate_remaining_seconds(state) == pytest.approx(240.0)


def test_task_without_a_quantified_phase_retains_historical_eta(window):
    state = window.state
    window.clock[0] = 20.0
    state.update(eta_task_current=0, eta_task_total=0, eta_smoothed_seconds=None)
    state["eta_step_estimates"]["merge"] = 100.0
    window._task_progress_changed("scenario", 0, 0, 0, "Vorbereitung")
    assert not state["eta_progress_unquantified"]
    assert window._estimate_remaining_seconds(state) == pytest.approx(95.0)


def test_expired_history_no_longer_displays_five_seconds_for_active_task(window):
    state = window.state
    state["snapshot"]["steps"] = state["snapshot"]["steps"][:1]
    state["eta_step_estimates"] = {"merge": 30.0}
    state.update(eta_task_current=0, eta_task_total=0, eta_smoothed_seconds=None)
    window.clock[0] = 20.0
    assert window._eta_text(state) == "Restzeit: ca. 10 Sek."
    for elapsed in (30.0, 1200.0):
        window.clock[0] = elapsed
        assert window._eta_text(state) == "Restzeit: wird ermittelt…"
        assert state["eta_smoothed_seconds"] is None
    window._task_progress_changed("scenario", 0, 10, 100, "Dateien gelesen")
    assert window._estimate_remaining_seconds(state) == pytest.approx(10800.0)


def test_ocr_eta_uses_current_measurements_and_refreshes_during_a_slow_page(window):
    state = window.state
    state["snapshot"]["steps"] = [{"id": "merge", "type": "ocr_text_search"}]
    state["progress_step_count"] = 1
    state["eta_step_estimates"] = {"merge": 100.0}
    state.update(eta_task_current=0, eta_task_total=0)
    labels = []
    window.execution_states = {"scenario": state}
    window._scenario_cards = {
        "scenario": SimpleNamespace(
            last_run_label=SimpleNamespace(setText=labels.append),
            update_execution_progress=lambda _state, *, running: None,
        ),
    }
    window._scenario_worker = lambda _scenario: object()

    window.clock[0] = 10.0
    window._task_progress_changed("scenario", 0, 0, 0, "Dokumente werden ermittelt")
    assert state["eta_progress_unquantified"]
    assert window._eta_text(state) == "Restzeit: wird ermittelt…"
    assert state["eta_smoothed_seconds"] is None

    window.clock[0] = 20.0
    window._task_progress_changed("scenario", 0, 0, 5, "Seiten geprüft: 0/5")
    assert state["eta_progress_phase_started_monotonic"] == 20.0
    assert window._estimate_remaining_seconds(state) is None

    window.clock[0] = 30.0
    window._task_progress_changed("scenario", 0, 1, 5, "Seiten geprüft: 1/5")
    window._refresh_running_eta_labels()
    window.clock[0] = 40.0
    window._refresh_running_eta_labels()
    assert labels[-2:] == ["Restzeit: ca. 40 Sek.", "Restzeit: ca. 55 Sek."]

    window.clock[0] = 50.0
    window._task_progress_changed("scenario", 0, 0, 0, "OCR-Ergebnisse werden gespeichert")
    window._refresh_running_eta_labels()
    assert labels[-1] == "Restzeit: wird ermittelt…"
    assert state["eta_smoothed_seconds"] is None


def test_ocr_timer_renders_last_throttled_progress_when_the_worker_stops_emitting(window):
    state = window.state
    state["snapshot"]["steps"][0]["type"] = "ocr_text_search"
    state.update(eta_task_current=0, eta_task_total=0)
    window.execution_states = {"scenario": state}
    rendered = []

    def update_execution_progress(live_state, *, running):
        assert running
        rendered.append((live_state["current_step_name"], live_state["task_progress_indeterminate"]))

    window._scenario_cards = {
        "scenario": SimpleNamespace(
            last_run_label=SimpleNamespace(setText=lambda _text: None),
            update_execution_progress=update_execution_progress,
        ),
    }
    window._scenario_worker = lambda _scenario: object()

    window._task_progress_changed("scenario", 0, 0, 0, "Dokumente werden ermittelt")
    window.clock[0] = 1200.05
    window._task_progress_changed("scenario", 0, 0, 5, "Dokumente geprüft: 0/5")
    window.clock[0] = 1200.10
    window._task_progress_changed("scenario", 0, 1, 5, "Dokumente geprüft: 1/5")
    window._refresh_running_eta_labels()
    assert rendered == [("Dokumente werden ermittelt", True)]

    window.clock[0] = 1201.0
    window._refresh_running_eta_labels()
    assert rendered[-1] == ("Dokumente geprüft: 1/5", False)
    window._refresh_running_eta_labels()
    assert len(rendered) == 2

    window.clock[0] = 1201.05
    window._task_progress_changed("scenario", 0, 0, 0, "OCR-Ergebnisse werden gespeichert")
    assert len(rendered) == 2
    window._step_status_changed("scenario", 1, "running")
    window.clock[0] = 1202.0
    window._refresh_running_eta_labels()
    assert len(rendered) == 2
    assert state["current_step_name"] == "Filter"
    assert not state["task_progress_indeterminate"]
    assert window.paints == ["scenario"]


def test_ocr_eta_is_withdrawn_for_a_slow_tail_and_resumes_at_the_next_completion(window):
    state = window.state
    state["snapshot"]["steps"] = [{"id": "merge", "type": "ocr_text_search"}]
    state["progress_step_count"] = 1
    state.update(eta_task_current=0, eta_task_total=0)
    window.clock[0] = 0.0
    window._task_progress_changed("scenario", 0, 0, 0, "Dokumente werden ermittelt")
    window._task_progress_changed("scenario", 0, 0, 12, "Dokumente werden bearbeitet")

    window.clock[0] = 10.0
    window._task_progress_changed("scenario", 0, 10, 12, "Dokumente bearbeitet: 10/12")
    assert window._estimate_remaining_seconds(state) == pytest.approx(2.0)

    window.clock[0] = 26.0
    assert window._eta_text(state) == "Restzeit: wird ermittelt…"

    window.clock[0] = 38.0
    window._task_progress_changed("scenario", 0, 11, 12, "Dokumente bearbeitet: 11/12")
    assert window._estimate_remaining_seconds(state) == pytest.approx(38 / 11)


def test_barcode_outlier_sample_guard_still_applies_and_clears_stale_smoothing(window):
    state = window.state
    window.clock[0] = 20.0
    state["snapshot"]["steps"][0]["type"] = "pdf_barcode_scan"
    state.update(eta_task_current=1, eta_task_total=993, eta_step_estimates={"next": 15.0})
    assert window._estimate_remaining_seconds(state) is None
    assert state["eta_smoothed_seconds"] is None
    state["eta_task_current"] = 10
    assert window._estimate_remaining_seconds(state) == pytest.approx(1981.0)


@pytest.mark.parametrize("status", ["success", "warning"])
def test_actual_success_finishes_current_task_then_next_task_resets_phase_state(window, status):
    state = window.state
    window._task_progress_changed("scenario", 0, 0, 0, "Abschluss")
    window._step_status_changed("scenario", 0, status)
    assert state["eta_actual_durations"][0] == 1200.0
    assert state["task_progress_value"] == 1000
    assert window._estimate_remaining_seconds(state) == pytest.approx(15.0)
    window.clock[0] = 1300.0
    window._step_status_changed("scenario", 1, "running")
    assert not state["eta_progress_unquantified"]
    assert not state["eta_progress_phase_reset"]
    assert state["eta_progress_phase_started_monotonic"] == 1300.0
    window.clock[0] = 1305.0
    assert window._estimate_remaining_seconds(state) == pytest.approx(10.0)


@pytest.mark.parametrize("status", ["error", "cancelled"])
def test_failed_or_cancelled_task_does_not_show_future_task_eta(window, status):
    window._step_status_changed("scenario", 0, status)
    assert window._eta_text(window.state) == "Restzeit: wird ermittelt…"


@pytest.mark.parametrize("status", ["error", "cancelled"])
@pytest.mark.parametrize("unquantified", [False, True])
def test_interrupted_ocr_freezes_both_bars_at_the_last_reached_value(window, status, unquantified):
    state = window.state
    state["snapshot"]["steps"][0].update(name="Textsuche", type="ocr_text_search")
    window._step_status_changed("scenario", 0, "running")
    window._task_progress_changed("scenario", 0, 31, 187, "Dokumente bearbeitet: 31/187")
    assert state["progress_value"] == state["task_progress_value"] == 166
    if unquantified:
        window._task_progress_changed("scenario", 0, 0, 0, "Ergebnisse werden gespeichert")
        assert state["task_progress_indeterminate"]

    window._step_status_changed("scenario", 0, status)
    window._step_status_changed("scenario", 1, "skipped")
    window._task_progress_changed("scenario", 0, 32, 187, "Verspätete Meldung")

    assert state["step_statuses"] == {"merge": status, "next": "skipped"}
    assert state["current_step_index"] == 0
    assert state["progress_value"] == state["task_progress_value"] == 166
    assert not state["progress_indeterminate"]
    assert not state["task_progress_indeterminate"]
    assert window._estimate_remaining_seconds(state) is None


def test_unknown_future_duration_and_completed_run_are_not_given_false_eta(window):
    state = window.state
    state.update(eta_task_current=50, eta_task_total=100, eta_step_estimates={}, eta_actual_durations={})
    assert window._estimate_remaining_seconds(state) is None
    assert state["eta_smoothed_seconds"] is None
    before = copy.deepcopy(state)
    state["completed"] = True
    assert window._estimate_remaining_seconds(state) is None
    assert state["step_statuses"] == before["step_statuses"]


def test_completed_file_counter_then_unknown_finalization_does_not_reset_overall_bar(window):
    state = window.state
    window._task_progress_changed("scenario", 0, 1985, 1985, "CSV-Dateien gelesen: 1985/1985")
    before = state["progress_value"]
    assert 0 < before < 1000
    for elapsed in (1200.0, 2400.0):
        window.clock[0] = elapsed
        window._task_progress_changed("scenario", 0, 0, 0, "Abschluss")
        assert state["progress_value"] == before
        assert state["task_progress_indeterminate"]
        assert window._eta_text(state) == "Restzeit: wird ermittelt…"


def test_next_task_initial_unknown_progress_starts_at_its_own_boundary(window):
    state = window.state
    window._task_progress_changed("scenario", 0, 1985, 1985, "CSV-Dateien gelesen")
    window._task_progress_changed("scenario", 0, 0, 0, "Abschluss")
    window._step_status_changed("scenario", 0, "success")
    window._step_status_changed("scenario", 1, "running")
    window._task_progress_changed("scenario", 1, 0, 0, "Vorbereitung")
    assert state["progress_value"] == 1000
    assert state["task_progress_indeterminate"]
    assert not state["eta_progress_unquantified"]
    assert window._estimate_remaining_seconds(state) == pytest.approx(15.0)


def test_quantified_phase_restart_retains_its_existing_counter_based_bar_behavior(window):
    state = window.state
    window._task_progress_changed("scenario", 0, 1985, 1985, "CSV-Dateien gelesen")
    window._task_progress_changed("scenario", 0, 0, 0, "Abschluss")
    window.clock[0] = 1300.0
    window._task_progress_changed("scenario", 0, 0, 100, "Nächster Verarbeitungsschritt")
    assert state["progress_value"] == state["task_progress_value"] == 0
    assert not state["task_progress_indeterminate"]
    assert not state["eta_progress_unquantified"]
    window.clock[0] = 1310.0
    window._task_progress_changed("scenario", 0, 50, 100, "Nächster Verarbeitungsschritt")
    assert state["progress_value"] == state["task_progress_value"] == 500
    assert window._estimate_remaining_seconds(state) == pytest.approx(25.0)
