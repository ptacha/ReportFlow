from __future__ import annotations

import codecs
from typing import Any

DEFAULT_TEXT_ENCODING = "utf-8-sig"

_BOM_ENCODINGS: tuple[tuple[bytes, str], ...] = (
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\xef\xbb\xbf", "utf-8-sig"),
    (b"\xfe\xff", "utf-16"),
    (b"\xff\xfe", "utf-16"),
)


def normalize_encoding(value: Any) -> str:
    encoding = str(value or DEFAULT_TEXT_ENCODING).strip().lower().replace("_", "-")
    aliases = {
        "utf8": "utf-8",
        "utf8-sig": "utf-8-sig",
        "utf-8-bom": "utf-8-sig",
        "utf8-bom": "utf-8-sig",
        "utf16": "utf-16",
        "utf16-le": "utf-16-le",
        "utf16-be": "utf-16-be",
        "utf16le": "utf-16-le",
        "utf16be": "utf-16-be",
        "utf-16le": "utf-16-le",
        "utf-16be": "utf-16-be",
        "utf-16-le-bom": "utf-16-le",
        "utf-16-be-bom": "utf-16-be",
        "utf16-le-bom": "utf-16-le",
        "utf16-be-bom": "utf-16-be",
        "utf16le-bom": "utf-16-le",
        "utf16be-bom": "utf-16-be",
        "utf32": "utf-32",
        "windows-1252": "cp1252",
        "windows-1251": "cp1251",
    }
    return aliases.get(encoding, encoding)


def detect_bom_encoding(raw: bytes) -> str | None:
    for signature, encoding in _BOM_ENCODINGS:
        if raw.startswith(signature):
            return encoding
    return None


def _looks_like_utf16(raw: bytes) -> str | None:
    sample = raw[:4096]
    if len(sample) < 4:
        return None
    even = sample[0::2]
    odd = sample[1::2]
    even_nul_ratio = even.count(0) / max(1, len(even))
    odd_nul_ratio = odd.count(0) / max(1, len(odd))
    if odd_nul_ratio >= 0.35 and even_nul_ratio <= 0.10:
        return "utf-16-le"
    if even_nul_ratio >= 0.35 and odd_nul_ratio <= 0.10:
        return "utf-16-be"
    return None


def clean_decoded_text(text: str) -> str:
    text = text.lstrip("\ufeff")
    for marker in ("ï»¿", "ÿþ", "þÿ"):
        if text.startswith(marker):
            text = text[len(marker):]
            break
    return text


def _decode_strict(raw: bytes, encoding: str, *, allow_incomplete_tail: bool) -> str:
    # Incremental UTF-16/32 decoders also require a BOM for the generic codec.
    # final=False postpones only an unfinished sample tail, never invalid data.
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    return decoder.decode(raw, final=not allow_incomplete_tail)


def decode_text_bytes_strict(
    raw: bytes, requested_encoding: Any = DEFAULT_TEXT_ENCODING, source_name: str = "", *,
    allow_incomplete_tail: bool = False,
) -> tuple[str, str]:
    """Decode an explicit choice, consuming compatible BOMs without guessing."""
    requested = normalize_encoding(requested_encoding)
    canonical = codecs.lookup(requested).name
    effective = requested
    found_bom = False
    for signature, bom_codec in _BOM_ENCODINGS:
        if not raw.startswith(signature):
            continue
        found_bom = True
        if bom_codec == "utf-8-sig":
            label = "UTF-8 mit BOM"
            compatible = {"utf-8", "utf-8-sig"}
        elif bom_codec == "utf-16":
            endian = "le" if signature == b"\xff\xfe" else "be"
            label = f"UTF-16 {endian.upper()} mit BOM"
            compatible = {"utf-16", f"utf-16-{endian}"}
        else:
            endian = "le" if signature == b"\xff\xfe\x00\x00" else "be"
            label = f"UTF-32 {endian.upper()} mit BOM"
            compatible = {"utf-32", f"utf-32-{endian}"}
        if canonical not in compatible:
            location = f'Datei "{source_name}"' if source_name else "Die Datei"
            reason = (
                f"BOM-Konflikt: {location} enthält {label}; ausgewählt ist {requested}. "
                f"Bitte die passende Kodierung {label} oder Automatisch wählen"
            )
            raise UnicodeDecodeError(requested, raw, 0, len(signature), reason)
        effective = bom_codec
        break
    if raw and not found_bom and canonical in {"utf-16", "utf-32"}:
        possible_partial_bom = allow_incomplete_tail and any(
            codec == canonical and signature.startswith(raw)
            for signature, codec in _BOM_ENCODINGS
        )
        if not possible_partial_bom:
            location = f'Datei "{source_name}"' if source_name else "Die Datei"
            label = canonical.upper()
            raise UnicodeDecodeError(
                requested, raw, 0, min(len(raw), 4 if canonical == "utf-32" else 2),
                f"BOM-Konflikt: {location} enthält keinen {label}-BOM. "
                f"Bitte die tatsächliche Byte-Reihenfolge als {label} LE oder {label} BE auswählen",
            )
    text = _decode_strict(raw, effective, allow_incomplete_tail=allow_incomplete_tail)
    return text.lstrip("\ufeff"), effective


def decode_text_bytes(
    raw: bytes, requested_encoding: Any = DEFAULT_TEXT_ENCODING, source_name: str = "", *,
    allow_incomplete_tail: bool = False,
) -> tuple[str, str]:
    requested = normalize_encoding(requested_encoding)
    bom_encoding = detect_bom_encoding(raw)
    if bom_encoding:
        # A BOM is authoritative. Falling back after a damaged Unicode stream
        # would reinterpret it as a single-byte codec and silently corrupt data.
        decoded = _decode_strict(raw, bom_encoding, allow_incomplete_tail=allow_incomplete_tail)
        return decoded.lstrip("\ufeff"), bom_encoding
    candidates: list[str] = []

    def add(value: str | None) -> None:
        if value and value not in candidates:
            candidates.append(value)

    add(_looks_like_utf16(raw))
    add(requested)
    add(DEFAULT_TEXT_ENCODING)
    add("utf-8")
    add("cp1252")
    add("cp1251")
    add("latin-1")

    errors: list[str] = []
    for candidate in candidates:
        try:
            decoded = _decode_strict(raw, candidate, allow_incomplete_tail=allow_incomplete_tail)
            return clean_decoded_text(decoded), candidate
        except (UnicodeDecodeError, LookupError) as exc:
            errors.append(f"{candidate}: {exc}")

    label = source_name or "Textdatei"
    raise UnicodeError(
        f"Konnte nicht gelesen werden: {label}. Geprüfte Kodierungen: {', '.join(candidates)}. "
        f"Details: {'; '.join(errors)}"
    )
