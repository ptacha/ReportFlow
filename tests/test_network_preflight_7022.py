"""Network-source preflight regression tests for ReportFlow 7.2.0.2.

A synthetic PowerShell child allows the 8/15-second state machine to be
verified without waiting 15 real seconds or requiring an actual VPN.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import pytest

from app.core import scenario_analysis as network


class _Clock:
    now = 100.0

    def monotonic(self):
        return self.now


class _PowerShellProcess:
    def __init__(self, clock, outcomes):
        self.clock = clock
        self.outcomes = list(outcomes)
        self.args = ["powershell.exe"]
        self.stderr = io.StringIO()
        self.returncode = None
        self.killed = False
        self.calls = []

    def communicate(self, timeout=None):
        self.calls.append(timeout)
        if self.killed:
            return None, ""
        outcome = self.outcomes.pop(0)
        if outcome == "timeout":
            self.clock.now += timeout
            raise subprocess.TimeoutExpired(self.args, timeout)
        self.clock.now += outcome[1]
        self.returncode = outcome[0]
        return None, outcome[2] if len(outcome) > 2 else ""

    def kill(self):
        self.killed = True
        self.returncode = -9


def _run_simulated_probe(outcomes):
    clock = _Clock()
    process = _PowerShellProcess(clock, outcomes)
    with patch.object(network.time, "monotonic", clock.monotonic), patch.object(
        network.subprocess, "Popen", return_value=process
    ) as popen:
        result = network._run_powershell_network_probe(
            ["powershell.exe", "-Command", "probe"], {"K": "V"}, 0,
            network.NETWORK_SOURCE_TIMEOUT_SECONDS,
        )
    return result, process, popen


def test_fast_source_finishes_on_first_wait():
    result, process, popen = _run_simulated_probe([(0, 3.5)])
    assert result == ("ok", "")
    assert len(process.calls) == 1
    assert process.calls[0] == pytest.approx(8.0)
    assert not process.killed
    assert popen.call_count == 1


def test_late_vpn_response_succeeds_without_restarting_powershell():
    result, process, popen = _run_simulated_probe(["timeout", (0, 2.0)])
    assert result == ("ok", "")
    assert process.calls[:2] == pytest.approx([8.0, 7.0])
    assert process.clock.now == pytest.approx(110.0)
    assert not process.killed
    assert popen.call_count == 1


def test_fifteen_seconds_is_total_deadline_and_stalled_child_is_killed():
    result, process, popen = _run_simulated_probe(["timeout", "timeout"])
    assert result == ("timeout", "keine Antwort innerhalb von 15 s")
    assert process.calls[:2] == pytest.approx([8.0, 7.0])
    assert process.clock.now == pytest.approx(115.0)
    assert process.killed
    assert popen.call_count == 1


def test_shell_error_is_reported_without_retry():
    result, process, popen = _run_simulated_probe([(2, 0.5, "Access denied")])
    assert result == ("unavailable", "Access denied")
    assert len(process.calls) == 1
    assert popen.call_count == 1


def _folder_step(number, path):
    return {
        "id": str(number), "name": f"Quelle {number}", "type": "file_list",
        "inputs": {}, "output": f"result_{number}",
        "settings": {"source_directory": path},
    }


def test_case_insensitive_unc_paths_are_checked_once_per_scenario():
    paths = [r"\\SERVER\share\Folder", r"\\server\SHARE\folder\\", r"//server/share/folder"]
    scenario = {"steps": [_folder_step(index, path) for index, path in enumerate(paths, 1)]}
    with patch.object(network, "_probe_network_source", return_value=("ok", "")) as probe:
        issues = network.analyze_scenario(scenario, require_export=False)
    assert probe.call_count == 1
    assert not any(issue.code.startswith("network_source_") for issue in issues)


def test_one_failed_probe_creates_error_for_every_affected_task():
    scenario = {"steps": [
        _folder_step(1, r"\\server\share\folder"),
        _folder_step(2, r"\\SERVER\SHARE\FOLDER"),
    ]}
    with patch.object(network, "_probe_network_source", return_value=("timeout", "keine Antwort innerhalb von 15 s")) as probe:
        issues = network.analyze_scenario(scenario, require_export=False)
    errors = [issue for issue in issues if issue.code == "network_source_timeout"]
    assert probe.call_count == 1
    assert {issue.step_id for issue in errors} == {"1", "2"}
    assert all("15 s" in issue.message for issue in errors)


def test_no_more_than_two_unique_network_sources_run_simultaneously():
    scenario = {"steps": [_folder_step(i, rf"\\server\share\folder_{i}") for i in range(1, 8)]}
    lock = threading.Lock()
    active = 0
    peak = 0
    calls = []

    def fake_probe(path, kind):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            calls.append(path)
        time.sleep(0.02)
        with lock:
            active -= 1
        return "ok", ""

    with patch.object(network, "_probe_network_source", side_effect=fake_probe):
        issues = network.analyze_scenario(scenario, require_export=False)
    assert len(calls) == 7
    assert 1 <= peak <= 2
    assert not any(issue.code.startswith("network_source_") for issue in issues)


def test_different_expected_types_are_validated_separately():
    path = r"\\server\share\item"
    scenario = {"steps": [
        _folder_step(1, path),
        {"id": "2", "name": "CSV", "type": "csv_load", "inputs": {},
         "output": "csv", "settings": {"file": path}},
    ]}
    with patch.object(network, "_probe_network_source", side_effect=lambda _p, kind: (
        ("ok", "") if kind == "directory" else ("unavailable", "Datei erwartet")
    )) as probe:
        issues = network.analyze_scenario(scenario, require_export=False)
    assert probe.call_count == 2
    assert any(issue.code == "network_source_unavailable" and issue.step_id == "2" for issue in issues)
    assert not any(issue.code.startswith("network_source_") and issue.step_id == "1" for issue in issues)


def test_mapped_network_drive_is_classified_only_once():
    scenario = {"steps": [
        _folder_step(1, r"Z:\Data\a"),
        _folder_step(2, r"z:\Data\b"),
        _folder_step(3, r"Z:\Data\c"),
    ]}
    with patch.object(network, "_is_network_path", return_value=True) as classify, patch.object(
        network, "_probe_network_source", return_value=("ok", "")
    ) as probe:
        network.analyze_scenario(scenario, require_export=False)
    assert classify.call_count == 1
    assert probe.call_count == 3  # Three different directories on the same drive.


def test_path_canonicalization_is_lexical_no_network_probe():
    assert network._network_source_key(r"\\SERVER\Share\A\..\B\\", "directory") == (
        network._network_source_key(r"\\server\share\b", "directory")
    )


def test_actual_process_is_reused_after_first_deadline():
    # Exercise actual Popen/communicate on both Windows and Linux without VPN.
    with patch.object(network, "NETWORK_SOURCE_INITIAL_TIMEOUT_SECONDS", 0.05):
        result = network._run_powershell_network_probe(
            [sys.executable, "-c", "import time; time.sleep(0.18)"],
            os.environ.copy(), 0, 5.0,
        )
    assert result == ("ok", "")


def test_actual_stalled_process_is_terminated_at_deadline():
    with patch.object(network, "NETWORK_SOURCE_INITIAL_TIMEOUT_SECONDS", 0.05):
        started = time.monotonic()
        result = network._run_powershell_network_probe(
            [sys.executable, "-c", "import time; time.sleep(3)"],
            os.environ.copy(), 0, 0.35,
        )
        elapsed = time.monotonic() - started
    assert result == ("timeout", "keine Antwort innerhalb von 1 s")  # 1 s minimum.
    assert elapsed < 6.0
