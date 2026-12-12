from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.atomic_json import atomic_write_json, load_json_with_backup


def test_invalid_utf8_primary_restores_latest_committed_backup(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    backup = path.with_suffix(".json.bak")
    atomic_write_json(path, {"version": 1})
    latest = {"version": 2, "name": "Köln"}
    atomic_write_json(path, latest)
    committed_backup = backup.read_bytes()
    path.write_bytes(b'\xff{"version": 3}')

    assert load_json_with_backup(path, expected_type=dict) == latest
    assert json.loads(path.read_text(encoding="utf-8")) == latest
    assert backup.read_bytes() == committed_backup
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("primary", [b"\xff", b"{"])
def test_wrong_type_backup_does_not_replace_damaged_primary(
    tmp_path: Path, primary: bytes
) -> None:
    path = tmp_path / "settings.json"
    backup = path.with_suffix(".json.bak")
    path.write_bytes(primary)
    backup_payload = b"[]\n"
    backup.write_bytes(backup_payload)

    with pytest.raises(ValueError) as error:
        load_json_with_backup(path, expected_type=dict)

    message = str(error.value)
    assert message.startswith("JSON-Datei und Sicherung konnten nicht gelesen werden: ")
    assert str(path) in message
    assert str(backup) in message
    assert "JSON-Wurzel muss dict sein" in message
    assert path.read_bytes() == primary
    assert backup.read_bytes() == backup_payload
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("primary", [b"\xff", b"{"])
def test_invalid_utf8_backup_reports_both_errors_without_rewriting_files(
    tmp_path: Path, primary: bytes
) -> None:
    path = tmp_path / "settings.json"
    backup = path.with_suffix(".json.bak")
    backup_payload = b'\xfe{"version": 2}'
    path.write_bytes(primary)
    backup.write_bytes(backup_payload)

    with pytest.raises(ValueError) as error:
        load_json_with_backup(path, expected_type=dict)

    message = str(error.value)
    assert message.startswith("JSON-Datei und Sicherung konnten nicht gelesen werden: ")
    assert f"{path}: " in message
    assert f"{backup}: " in message
    assert "utf-8" in message
    assert " | " in message
    assert path.read_bytes() == primary
    assert backup.read_bytes() == backup_payload
    assert not list(tmp_path.glob("*.tmp"))


def test_valid_primary_takes_priority_over_invalid_utf8_backup(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    backup = path.with_suffix(".json.bak")
    primary = b'{"version": 3}\n'
    backup_payload = b"\xff"
    path.write_bytes(primary)
    backup.write_bytes(backup_payload)

    assert load_json_with_backup(path, expected_type=(dict, list)) == {"version": 3}
    assert path.read_bytes() == primary
    assert backup.read_bytes() == backup_payload


def test_invalid_utf8_primary_without_backup_reports_normal_load_error(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    primary = b"\xff"
    path.write_bytes(primary)

    with pytest.raises(ValueError) as error:
        load_json_with_backup(path, expected_type=dict)

    message = str(error.value)
    assert message.startswith("JSON-Datei und Sicherung konnten nicht gelesen werden: ")
    assert str(path) in message
    assert str(path.with_suffix(".json.bak")) in message
    assert path.read_bytes() == primary
    assert not path.with_suffix(".json.bak").exists()
