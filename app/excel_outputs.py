from __future__ import annotations

import re
from typing import Any, Iterable


def _text(value: Any) -> str:
    return str(value or "").strip()


_EXCEL_SHEET_INVALID_RE = re.compile(r"[\\/*?:\[\]\x00-\x1F]")


def unique_excel_sheet_name(name: Any, used: set[str]) -> str:
    base = _EXCEL_SHEET_INVALID_RE.sub("_", str(name or "")).strip()[:31] or "Sheet"
    candidate = base
    counter = 2
    while candidate.casefold() in used:
        suffix = f" {counter}"
        candidate = f"{base[:31 - len(suffix)].rstrip()}{suffix}"
        counter += 1
    used.add(candidate.casefold())
    return candidate


def configured_excel_sources(step: dict[str, Any]) -> list[dict[str, str]]:
    settings = step.get("settings", {}) or {}
    inputs = step.get("inputs", {}) or {}
    sheets = settings.get("sheets", []) or []
    result: list[dict[str, str]] = []
    if isinstance(sheets, list) and sheets:
        for position, item in enumerate(sheets, start=1):
            if not isinstance(item, dict):
                continue
            input_name = _text(item.get("input")) or ("source" if position == 1 else f"sheet_{position}")
            source_ref = _text(inputs.get(input_name))
            if not source_ref:
                continue
            sheet_name = _text(item.get("sheet_name")) or f"Blatt{position}"
            result.append({"input": input_name, "source": source_ref, "sheet_name": sheet_name})
        return result

    if _text(inputs.get("source")):
        result.append({
            "input": "source",
            "source": _text(inputs.get("source")),
            "sheet_name": _text(settings.get("sheet_name")) or "Ergebnis",
        })
        return result

    for position, (input_name, source_ref_raw) in enumerate(inputs.items(), start=1):
        source_ref = _text(source_ref_raw)
        if not source_ref:
            continue
        result.append({
            "input": _text(input_name) or f"sheet_{position}",
            "source": source_ref,
            "sheet_name": _text(input_name) or f"Blatt{position}",
        })
    return result


def ensure_excel_passthrough_specs(
    step: dict[str, Any],
    *,
    sources: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    if _text(step.get("type")) != "excel_export":
        return []
    output = _text(step.get("output"))
    if not output:
        return []

    normalized_sources: list[dict[str, str]] = []
    for position, item in enumerate(list(sources) if sources is not None else configured_excel_sources(step), start=1):
        if not isinstance(item, dict):
            continue
        source_ref = _text(item.get("source"))
        if not source_ref:
            continue
        normalized_sources.append({
            "input": _text(item.get("input")) or ("source" if position == 1 else f"sheet_{position}"),
            "source": source_ref,
            "sheet_name": _text(item.get("sheet_name")) or f"Blatt{position}",
        })

    settings = step.setdefault("settings", {})
    existing = settings.get("passthrough_tables", []) or []
    existing_by_key: dict[tuple[str, str, str], str] = {}
    existing_by_source: dict[str, list[str]] = {}
    if isinstance(existing, list):
        for item in existing:
            if not isinstance(item, dict):
                continue
            value = _text(item.get("output"))
            source_ref = _text(item.get("source"))
            if not value or not source_ref:
                continue
            key = (_text(item.get("input")), source_ref, _text(item.get("sheet_name")))
            existing_by_key[key] = value
            existing_by_source.setdefault(source_ref, []).append(value)

    used = {output}
    specs: list[dict[str, str]] = []
    source_occurrences: dict[str, int] = {}
    for position, item in enumerate(normalized_sources, start=1):
        source_ref = item["source"]
        source_occurrences[source_ref] = source_occurrences.get(source_ref, 0) + 1
        if position == 1:
            alias = output
        else:
            key = (item["input"], source_ref, item["sheet_name"])
            alias = _text(existing_by_key.get(key))
            if not alias:
                candidates = existing_by_source.get(source_ref, [])
                occurrence = source_occurrences[source_ref] - 1
                if occurrence < len(candidates):
                    alias = _text(candidates[occurrence])
            if not alias or alias in used:
                base = f"{output}__sheet_{position}"
                alias = base
                index = 2
                while alias in used:
                    alias = f"{base}_{index}"
                    index += 1
        used.add(alias)
        specs.append({**item, "output": alias})

    settings["passthrough_tables"] = specs
    return specs


def excel_passthrough_specs(step: dict[str, Any]) -> list[dict[str, str]]:
    settings = step.get("settings", {}) or {}
    raw = settings.get("passthrough_tables", []) or []
    result: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            output = _text(item.get("output"))
            source_ref = _text(item.get("source"))
            if output and source_ref:
                result.append({
                    "input": _text(item.get("input")),
                    "source": source_ref,
                    "sheet_name": _text(item.get("sheet_name")) or "Ergebnis",
                    "output": output,
                })
    if result:
        return result
    return ensure_excel_passthrough_specs(step)


def excel_passthrough_output_refs(step: dict[str, Any]) -> list[str]:
    return [item["output"] for item in excel_passthrough_specs(step) if _text(item.get("output"))]
