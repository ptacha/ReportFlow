from __future__ import annotations

from typing import Any

TASK_DESCRIPTION_MAX_LENGTH = 450


def description_is_important(value: object) -> bool:
    """Only the explicit JSON boolean enables important documentation styling."""
    return value is True


def normalize_description(text: object) -> str:
    """Return documentation as one logical line without hard line breaks.

    The editor remains a wrapping text area, but Enter/newlines are not part of the
    stored value. CRLF is replaced as one separator; other Unicode line separators
    are flattened as well so clipboard and legacy input follow the same rule.
    """
    plain = str(text or "")
    return (
        plain.replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
    )


def description_length_valid(text: str) -> bool:
    """Validate the one-line stored description against the hard limit."""
    return len(normalize_description(text)) <= TASK_DESCRIPTION_MAX_LENGTH


def limit_description(text: object) -> str:
    """Return one logical line of at most 450 Unicode code points.

    Applied to working descriptions only. Historical files are not rewritten.
    Python slicing does not split supplementary Unicode characters into UTF-16 units.
    """
    return normalize_description(text)[:TASK_DESCRIPTION_MAX_LENGTH]


def limit_scenario_descriptions(scenario: dict[str, Any]) -> None:
    """Normalize current scenario data in memory before use or persistence.

    Do not call this on the stored pre-save state: preserving that state separately
    lets the repository record truncation as a new revision without losing history.
    """
    for step in scenario.get("steps", []) or []:
        if isinstance(step, dict):
            step["description"] = limit_description(step.get("description", ""))


def description_overflow_span(current: str, limit: int, inserted_end: int) -> tuple[int, int] | None:
    """Locate excess new code points using the exact insertion end, not a text diff.

    A diff cannot distinguish old and new repeated text. Qt reports the edited
    range directly, so preserve the exact untouched suffix even for repeated text.
    All editor operations use TASK_DESCRIPTION_MAX_LENGTH as the ceiling.
    """
    if limit < 0:
        raise ValueError("Invalid description editing ceiling")
    excess = len(current) - limit
    if excess <= 0:
        return None
    end = max(0, min(len(current), inserted_end))
    if end < excess:
        raise ValueError("Invalid description insertion range")
    return end - excess, end


def python_text_position(text: str, qt_position: int) -> int:
    """Translate a Qt UTF-16 offset without splitting a supplementary character."""
    units = 0
    for index, char in enumerate(text):
        units += 2 if ord(char) > 0xFFFF else 1
        if units > qt_position:
            return index
    return len(text)


def qt_text_position(text: str) -> int:
    """Translate Python code-point positions into Qt's UTF-16 cursor positions."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2
