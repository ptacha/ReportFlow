"""Проверка контейнера сценария без изменения исходных данных."""
from __future__ import annotations

from typing import Any


def validate_scenario_container(scenario: Any) -> list[str]:
    if not isinstance(scenario, dict):
        return ["Szenario muss ein Objekt sein"]
    steps = scenario.get("steps", [])
    if not isinstance(steps, list):
        return ["Die Szenariodatei ist ungültig: Die Aufgabenliste ('steps') muss eine Liste sein"]
    errors: list[str] = []
    if "options" in scenario and not isinstance(scenario["options"], dict):
        errors.append("Szenariofeld 'options' muss ein Objekt sein")
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            errors.append(f"Schritt {index}: Der Eintrag muss ein Objekt sein")
            continue
        if "settings" in step and not isinstance(step["settings"], dict):
            errors.append(f"Schritt {index}: settings muss ein Objekt sein")
        if "type" in step and not isinstance(step["type"], str):
            errors.append(f"Schritt {index}: Aufgabentyp muss Text sein")
        if "inputs" in step:
            if not isinstance(step["inputs"], dict):
                errors.append(f"Schritt {index}: Eingaben müssen ein Objekt sein")
            elif any(not isinstance(value, str) for value in step["inputs"].values()):
                errors.append(f"Schritt {index}: Tabellenverweise müssen Text sein")
    return errors
