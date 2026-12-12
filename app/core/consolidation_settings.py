# Copyright © 2025-2026 Andrey Shpak
# SPDX-License-Identifier: AGPL-3.0-only
"""Stable key-comparison settings shared by UI, validation and runtime.

The user may select multiple compatible key transformations. Their order is
fixed so a saved scenario always compares identical normalized keys. Old
single-choice scenarios remain readable without silently changing their rule.
"""
from __future__ import annotations

from typing import Any, Mapping

from ..system_columns import SERVICE_PREFIX, service_column_name

KEY_TRANSFORM_ORDER = (
    "to_string", "trim", "lowercase", "uppercase", "digits_only", "remove_leading_zeros",
)

LEGACY_DUPLICATE_RECONFIGURE = (
    "Die bisherige Regel zur automatischen Auswahl des ersten oder letzten Datensatzes "
    "ist in der Konsolidierung nicht mehr verfügbar. Bitte vorab die Aufgabe "
    "'Entfernung von Duplikaten' verwenden und die Konsolidierung erneut speichern"
)


def key_transformations(settings: Mapping[str, Any]) -> list[str]:
    """Validate options and apply them in deterministic order.

    Old 'key_transformation' is accepted if the new list does not exist.
    Empty new lists intentionally disable all transformations.
    """
    if "key_transformations" in settings:
        raw = settings["key_transformations"]
        if not isinstance(raw, (list, tuple)):
            raise ValueError("Gespeicherter Schlüsselvergleich ist ungültig. Aufgabe erneut konfigurieren")
        selected = [str(item).strip().lower() for item in raw]
    else:
        legacy = str(settings.get("key_transformation", "trim") or "").strip().lower()
        selected = [] if legacy in {"", "none"} else [legacy]
    options = set(selected)
    if not options.issubset(KEY_TRANSFORM_ORDER) or any(not item for item in selected):
        raise ValueError("Gespeicherter Schlüsselvergleich ist ungültig. Aufgabe erneut konfigurieren")
    if "lowercase" in options and "uppercase" in options:
        raise ValueError("Für Groß-/Kleinschreibung darf nur eine Regel ausgewählt werden")
    return [operation for operation in KEY_TRANSFORM_ORDER if operation in options]


def validate_legacy_duplicate_rule(settings: Mapping[str, Any]) -> None:
    """No obsolete 'first/last' rule may silently drop source rows."""
    value = str(settings.get("duplicate_key_action", "error") or "error").strip().lower()
    if value in {"first", "last"}:
        raise ValueError(LEGACY_DUPLICATE_RECONFIGURE)
    if value != "error":
        raise ValueError("Gespeicherte Regel für doppelte Schlüssel ist ungültig. Aufgabe erneut konfigurieren")


def unified_key_output_columns(
    key_mappings: list[Mapping[str, str]], input_names: list[str],
) -> tuple[list[str], set[str]]:
    """Output names from the first source and all mapped key-column names.

    Each mapping row produces exactly one result key column.  Checking for
    duplicate output names prevents silent schema corruption when the same
    first-source column is accidentally mapped more than once.
    """
    if not input_names:
        return [], set()
    first_source = input_names[0]
    names = [str(mapping.get(first_source, "") or "").strip() for mapping in key_mappings]
    if len(names) != len(set(names)):
        raise ValueError(
            "Für zusammengeführte Schlüsselspalten muss jede Schlüsselspalte "
            "der ersten Tabelle eindeutig zugeordnet sein"
        )
    mapped = {
        str(mapping.get(input_name, "") or "").strip()
        for mapping in key_mappings
        for input_name in input_names
        if str(mapping.get(input_name, "") or "").strip()
    }
    return names, mapped


def validate_unified_key_roles(
    key_mappings: list[Mapping[str, str]],
    input_names: list[str],
    columns_by_input: Mapping[str, list[str]],
) -> None:
    """Do not silently lose ordinary fields that share another source's key name.

    Consolidation merges same-named non-key fields, so repurposing such a name
    as a unified key would hide its former non-key values. In that case a user
    must rename the field or disable key-column unification.
    """
    _output_names, all_key_names = unified_key_output_columns(key_mappings, input_names)
    for index, input_name in enumerate(input_names, 1):
        own_key_names = {
            str(mapping.get(input_name, "") or "").strip() for mapping in key_mappings
        }
        conflicts = sorted(set(columns_by_input.get(input_name, [])) & all_key_names - own_key_names)
        if conflicts:
            raise ValueError(
                f"Zugeordnete Schlüsselspalten: Spalte '{conflicts[0]}' in Datenquelle {index} "
                "ist keine zugeordnete Schlüsselspalte. Vor der Konsolidierung "
                "umbenennen oder die Schlüsselspalten-Zusammenführung deaktivieren"
            )


def source_named_output_columns(
    settings: Mapping[str, Any],
    input_columns: Mapping[str, list[str]],
    key_mappings: list[Mapping[str, str]],
) -> tuple[list[str], list[tuple[str, str, str]]]:
    """Plan unique output names before materialising source-specific fields.

    Result: unified key names and (input role, source column, output column).
    All non-key fields are prefixed in this mode, even when their name is
    unique among inputs. Without key unification the mapped keys are prefixed
    as well. The same result is used for SQL, schema previews and Excel.
    """
    input_names = list(input_columns)
    unify = bool(settings.get("merge_key_columns", False))
    keys, _mapped = unified_key_output_columns(key_mappings, input_names) if unify else ([], set())
    prefix_settings = settings.get("source_column_prefixes", {}) or {}
    if not isinstance(prefix_settings, Mapping):
        prefix_settings = {}
    used_names = {name.casefold() for name in keys}
    used_prefixes: set[str] = set()
    fields: list[tuple[str, str, str]] = []
    for input_name, columns in input_columns.items():
        prefix = str(prefix_settings.get(input_name, input_name) or input_name).strip() or input_name
        base = prefix
        ordinal = 2
        while prefix.casefold() in used_prefixes:
            prefix = f"{base}_{ordinal}"
            ordinal += 1
        used_prefixes.add(prefix.casefold())
        key_columns = {str(mapping.get(input_name, "") or "").strip() for mapping in key_mappings}
        for raw_column in columns:
            column = str(raw_column)
            if unify and column in key_columns:
                continue
            base_name = (
                service_column_name(f"{prefix}.{column.removeprefix(SERVICE_PREFIX)}")
                if column.startswith(SERVICE_PREFIX) else f"{prefix}.{column}"
            )
            output_name = base_name
            suffix = 2
            while output_name.casefold() in used_names:
                output_name = f"{base_name}_{suffix}"
                suffix += 1
            used_names.add(output_name.casefold())
            fields.append((input_name, column, output_name))
    return keys, fields
