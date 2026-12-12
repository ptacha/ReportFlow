from __future__ import annotations

from bisect import bisect_left
from typing import Any

from .excel_outputs import excel_passthrough_output_refs
from .document_outputs import document_outputs
from .conversion_errors import conversion_error_output
from .source_exclusions import excluded_output
from .xml_outputs import xml_rejected_output


def step_outputs(step: dict[str, Any]) -> set[str]:
    outputs: set[str] = set()
    main_output = str(step.get("output", "")).strip()
    if main_output:
        outputs.add(main_output)
    if str(step.get("type", "")) == "excel_export":
        outputs.update(excel_passthrough_output_refs(step))

    settings = step.get("settings", {}) or {}
    outputs.update(reference for reference, _columns, _label in document_outputs(step))
    if str(step.get("type", "")) in {"file_list", "zip_content", "csv_merge"}:
        omitted = excluded_output(settings)
        if omitted:
            outputs.add(omitted)
    if str(step.get("type", "")) == "xml_read":
        rejected = xml_rejected_output(settings)
        if rejected:
            outputs.add(rejected)
    if str(step.get("type", "")) == "deduplicate":
        removed = str((settings.get("deduplication", {}) or {}).get("removed_output", "")).strip()
        if removed:
            outputs.add(removed)

    if str(step.get("type", "")) == "convert_data_type":
        rejected = conversion_error_output(settings)
        if rejected:
            outputs.add(rejected)

    for key in ("unmatched_output", "right_unmatched_output"):
        value = str(settings.get(key, "")).strip()
        if value:
            outputs.add(value)
    return outputs


def step_input_references(step: dict[str, Any]) -> set[str]:
    return {
        str(value).strip()
        for value in (step.get("inputs", {}) or {}).values()
        if str(value).strip()
    }


def preview_dependency_steps(
    steps: list[dict[str, Any]], target_step_id: str
) -> list[dict[str, Any]]:
    """Return only the selected task and its transitive input producers.

    Task position is not a dependency: an unrelated task placed earlier in the
    scenario must not run during preview.  Include producers of *additional*
    outputs as well as primary outputs, and preserve the scenario's execution
    order for the actual dependencies.
    """
    target_index = next(
        (index for index, step in enumerate(steps) if str(step.get("id", "")) == target_step_id),
        None,
    )
    if target_index is None:
        raise ValueError("Ausgewählte Aufgabe nicht gefunden. Aufgabe erneut auswählen")

    producers: dict[str, list[int]] = {}
    for index, step in enumerate(steps[: target_index + 1]):
        for output in step_outputs(step):
            producers.setdefault(output, []).append(index)

    required = {target_index}
    pending = [target_index]
    while pending:
        consumer_index = pending.pop()
        for source in step_input_references(steps[consumer_index]):
            candidates = producers.get(source, [])
            prior_count = bisect_left(candidates, consumer_index)
            if prior_count > 1:
                raise ValueError(
                    f"Ergebnistabelle '{source}' wird mehrfach von vorherigen Aufgaben "
                    "erzeugt. Verknüpfungen vor der Vorschau korrigieren"
                )
            if not prior_count:
                # Validation of the selected subgraph will report missing or
                # forward references using the existing task-specific wording.
                continue
            dependency_index = candidates[0]
            if dependency_index not in required:
                required.add(dependency_index)
                pending.append(dependency_index)
    return [steps[index] for index in sorted(required)]


def can_swap_with_previous(steps: list[dict[str, Any]], index: int) -> bool:
    if index <= 0:
        return False
    return not bool(step_outputs(steps[index - 1]) & step_input_references(steps[index]))


def can_swap_with_next(steps: list[dict[str, Any]], index: int) -> bool:
    if index >= len(steps) - 1:
        return False
    return not bool(step_outputs(steps[index]) & step_input_references(steps[index + 1]))


def step_order_is_dependency_safe(steps: list[dict[str, Any]]) -> bool:
    available: set[str] = set()
    for step in steps:
        if not step_input_references(step).issubset(available):
            return False
        available.update(step_outputs(step))
    return True



def move_step_to_index(steps: list[dict[str, Any]], source_index: int, target_index: int) -> bool:
    """Move one task atomically to a zero-based index, preserving dependencies.

    Invalid indices are programming errors; a dependency violation returns
    False without changing the original list.  All other tasks retain their
    relative order.  The dialog enforces the user-facing 1..N range.
    """
    if not (0 <= source_index < len(steps) and 0 <= target_index < len(steps)):
        raise ValueError("Ungültige Aufgabenposition")
    if source_index == target_index:
        return True
    reordered = list(steps)
    reordered.insert(target_index, reordered.pop(source_index))
    if not step_order_is_dependency_safe(reordered):
        return False
    steps[:] = reordered
    return True


def dependent_step_names(steps: list[dict[str, Any]], producer_index: int) -> list[str]:
    if not (0 <= producer_index < len(steps)):
        return []
    outputs = step_outputs(steps[producer_index])
    if not outputs:
        return []
    return [
        str(step.get("name", "Aufgabe"))
        for step in steps[producer_index + 1 :]
        if outputs & step_input_references(step)
    ]
