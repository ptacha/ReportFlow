from __future__ import annotations

from typing import Any

NO_PAD_TOKENS = {
    "%#H": "%H",
    "%#M": "%M",
    "%#S": "%S",
    "%#I": "%I",
}

ALLOWED_FORMAT_TOKENS = {
    "%Y", "%y", "%m", "%d", "%H", "%M", "%S", "%f", "%I", "%p", "%%",
    *NO_PAD_TOKENS,
}


def validate_datetime_format(value: str, label: str) -> None:
    text = str(value or "")
    if not text.strip():
        raise ValueError(f"{label} darf nicht leer sein")
    index = 0
    while index < len(text):
        if text[index] != "%":
            index += 1
            continue
        if index + 2 < len(text) and text[index:index + 2] == "%#":
            token = text[index:index + 3]
            size = 3
        else:
            token = text[index:index + 2]
            size = 2
        if token not in ALLOWED_FORMAT_TOKENS:
            allowed = ", ".join(sorted(ALLOWED_FORMAT_TOKENS))
            raise ValueError(
                f"{label} enthält eine ungültige Maske: {token or text[index:]}. "
                f"Erlaubt sind {allowed}"
            )
        index += size


def normalize_datetime_parse_format(value: str) -> str:
    result = str(value or "")
    for token, portable in NO_PAD_TOKENS.items():
        result = result.replace(token, portable)
    return result


def format_datetime_value(value: Any, display_format: str) -> str:
    fmt = str(display_format or "")
    if not fmt:
        return str(value)

    placeholders = {
        "%#H": "{__RF_HOUR24__}",
        "%#M": "{__RF_MINUTE__}",
        "%#S": "{__RF_SECOND__}",
        "%#I": "{__RF_HOUR12__}",
    }
    prepared = fmt
    for token, placeholder in placeholders.items():
        prepared = prepared.replace(token, placeholder)

    rendered = value.strftime(prepared)
    hour = int(getattr(value, "hour", 0) or 0)
    minute = int(getattr(value, "minute", 0) or 0)
    second = int(getattr(value, "second", 0) or 0)
    replacements = {
        "{__RF_HOUR24__}": str(hour),
        "{__RF_MINUTE__}": str(minute),
        "{__RF_SECOND__}": str(second),
        "{__RF_HOUR12__}": str((hour % 12) or 12),
    }
    for placeholder, text in replacements.items():
        rendered = rendered.replace(placeholder, text)
    return rendered
