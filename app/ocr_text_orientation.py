"""Estimate a clockwise correction for the dominant reading direction."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from math import atan2, degrees, isfinite
import re
from statistics import median
from typing import TYPE_CHECKING

from .system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD, service_column_name,
)

if TYPE_CHECKING:
    from .ocr_backends import OcrPage

ORIENTATION_STATUS = service_column_name("Textausrichtung")
RECOMMENDED_ROTATION = service_column_name("Empfohlene Drehung (°)")
ORIENTATION_REASON = service_column_name("Begründung der Textausrichtung")
OCR_TEXT_ORIENTATION_COLUMNS = (
    DATEINAME, VOLLSTAENDIGER_PFAD, SEITENANZAHL, SEITE, ORIENTATION_STATUS, RECOMMENDED_ROTATION,
    ORIENTATION_REASON, service_column_name("Textquelle"), service_column_name("OCR-Sprache"), LESESTATUS,
    FEHLERMELDUNG,
)
OCR_TEXT_ORIENTATION_TYPES = {SEITENANZAHL: "integer", SEITE: "integer", RECOMMENDED_ROTATION: "integer"}

_ROTATIONS = (0, 90, 180, 270)
_MAX_CARDINAL_SKEW = 12
_WORD = re.compile(r"[^\W\d_]{2,}")
_OCR_WORD_EDGES = ".,;:!?()[]{}'\"…<>-_+=/^~‘’“”«»"
_COMMON_WORDS = frozenset("""
    aber alle als am an auch auf aus bei bis bitte das dass dem den der des die diese dieser dieses
    doch durch ein eine einem einen einer eines er es für fuer gegen gern haben hat heute ich ihr
    im in ist jede jeder kann kein keine können koennen mit morgen muss nach nicht noch nur oder ohne per schon
    sehr sein sie sind so über ueber um und uns unter vom von vor war waren was wegen weil wenn wer werden
    wie wieder wir wird wo zu zum zur zusammen zwischen
    adresse auftrag bericht bescheid bestellung betrag datum euro firma fragen frist information
    kontakt konto kunde kunden kundennummer lieferschein lieferung name nummer oben rechnung seite
    sendung summe tabelle telefon unten vertrag zahlung
    about after all also am an and any are as at back be been before being below both but by can
    could day do does for from had has have here how if in into is it its just like may more most
    must my new no not of on one only or other our out over per please said see she since so some
    such than that the their them then there these they this those through to under up us use was
    we were what when where which who will with would you your
    account address amount balance company contact customer date delivery document due information
    invoice name notice number order page payment price report service statement table telephone total
""".split())
_TOO_LITTLE_TEXT = "Zu wenig zuverlässig erkennbarer Text."


@dataclass(frozen=True)
class OrientationFinding:
    rotation: int | None
    reason: str


def ocr_orientation_output(step: dict) -> str:
    if step.get("type") != "ocr_text_search" or not (step.get("settings") or {}).get("ocr_check_text_orientation"):
        return ""
    name = str(step.get("output") or "").strip()
    return f"{name}__Textausrichtung" if name else ""


def orientation_from_native(
    votes: Iterable[tuple[float, str]], *, includes_hidden_text: bool = False,
) -> OrientationFinding:
    weights: Counter[int] = Counter()
    letter_count = 0
    word_count = 0
    for angle, text in votes:
        words = _WORD.findall(text)
        letters = sum(map(len, words))
        word_count += len(words)
        letter_count += letters
        if not letters or not isfinite(angle):
            continue
        quadrant = round(angle / 90)
        if abs(angle - quadrant * 90) <= _MAX_CARDINAL_SKEW:
            weights[quadrant * 90 % 360] += letters
    if word_count < 3 or letter_count < 12:
        reason = ("Zu wenig zuverlässig erkennbarer Text in der eingebetteten PDF-Textschicht."
                  if includes_hidden_text else _TOO_LITTLE_TEXT)
        return OrientationFinding(None, reason)
    layer = "eingebettete PDF-Textschicht" if includes_hidden_text else "sichtbare PDF-Textschicht"
    if weights:
        angle, count = weights.most_common(1)[0]
        if count >= letter_count * 0.8:
            return OrientationFinding(-angle % 360, f"Die {layer} hat eine eindeutige Leserichtung.")
    return OrientationFinding(None, f"Die {layer} ist schräg oder hat keine vorherrschende Leserichtung.")


@dataclass(frozen=True)
class _OcrEvidence:
    score: int
    sufficient: bool
    long_words: int
    long_word_share: float
    uppercase_words: int
    uppercase_word_share: float


def _capped_count(words: Counter[str]) -> int:
    return sum(min(2, count) for count in words.values())


def _ocr_evidence(page: OcrPage) -> _OcrEvidence:
    words: Counter[str] = Counter()
    markers: Counter[str] = Counter()
    reliable: Counter[str] = Counter()
    long_words: Counter[str] = Counter()
    uppercase_words: Counter[str] = Counter()
    token_count = 0
    for line in page.lines:
        for part in line.parts or (line,):
            confidence = part.confidence
            for raw in part.text.split():
                word = raw.strip(_OCR_WORD_EDGES)
                token_count += any(character.isalnum() for character in word)
                if len(word) < 2 or not word.isalpha():
                    continue
                normalized = word.casefold()
                words[normalized] += 1
                if len(word) >= 3:
                    if normalized in _COMMON_WORDS and (confidence is None or confidence >= 55):
                        markers[normalized] += 1
                    if confidence is not None and confidence >= 75:
                        reliable[normalized] += 1
                    if word.isupper():
                        uppercase_words[normalized] += 1
                if len(word) >= 6:
                    long_words[normalized] += 1

    marker_score = _capped_count(markers)
    reliable_score = _capped_count(reliable)
    supporting_words = _capped_count(words)
    sufficient = (len(markers) >= 3 and supporting_words >= 5) or (len(reliable) >= 8 and reliable_score >= 10)
    denominator = max(1, token_count)
    return _OcrEvidence(marker_score * 3 + reliable_score, sufficient,
                        _capped_count(long_words), sum(long_words.values()) / denominator,
                        _capped_count(uppercase_words), sum(uppercase_words.values()) / denominator)


def _has_enough_word_shapes(evidence: _OcrEvidence) -> bool:
    return (evidence.long_words >= 36 and evidence.long_word_share >= 0.15
            and evidence.uppercase_words >= 48 and evidence.uppercase_word_share >= 0.25)


def _word_shape_orientation(evidence: dict[int, _OcrEvidence]) -> int | None:
    # Lists of names can have few common words. Require both many long words and
    # many intact uppercase words, with a clear lead over every other rotation.
    angle = max(evidence, key=lambda value: evidence[value].long_words)
    best = evidence[angle]
    if not _has_enough_word_shapes(best):
        return None
    if any(best.long_words < 2 * other.long_words or best.uppercase_words < 2 * other.uppercase_words
           for value, other in evidence.items() if value != angle):
        return None
    return angle


def _word_shapes_disagree(lexical_angle: int, evidence: dict[int, _OcrEvidence]) -> bool:
    # A noisy pass can split words into enough fragments to win by raw count.
    # Use each pass's word shares to detect disagreement without choosing a turn.
    lexical = evidence[lexical_angle]
    return any(_has_enough_word_shapes(other)
               and other.long_word_share >= 1.5 * lexical.long_word_share
               and other.uppercase_word_share >= 2 * lexical.uppercase_word_share
               and other.uppercase_words >= 1.5 * lexical.uppercase_words
               for angle, other in evidence.items() if angle != lexical_angle)


def _text_is_skewed(page: OcrPage) -> bool:
    if page.text_angle is not None and abs(page.text_angle) > _MAX_CARDINAL_SKEW:
        return True
    slopes = []
    for line in page.lines:
        centers = [((left + right) / 2, (top + bottom) / 2, bottom - top)
                   for left, top, right, bottom in (word.box for word in line.parts)
                   if right > left and bottom > top]
        if len(centers) < 2:
            continue
        left_x, left_y, _ = min(centers)
        right_x, right_y, _ = max(centers)
        span = right_x - left_x
        if span >= 2 * median(center[2] for center in centers):
            slopes.append(degrees(atan2(right_y - left_y, span)))

    clockwise = sum(angle > _MAX_CARDINAL_SKEW for angle in slopes)
    counterclockwise = sum(angle < -_MAX_CARDINAL_SKEW for angle in slopes)
    supporting_lines = max(clockwise, counterclockwise)
    return supporting_lines >= 2 and supporting_lines * 3 >= len(slopes) * 2


def orientation_from_ocr(candidates: dict[int, OcrPage]) -> OrientationFinding:
    if any(angle not in candidates or candidates[angle].status for angle in _ROTATIONS):
        return OrientationFinding(None, "Die Leserichtung konnte nicht für alle vier Drehungen geprüft werden.")
    evidence = {angle: _ocr_evidence(candidates[angle]) for angle in _ROTATIONS}
    ranked = sorted(evidence, key=lambda angle: evidence[angle].score, reverse=True)
    first, second = (evidence[angle] for angle in ranked[:2])
    lexical_angle = ranked[0] if (first.sufficient and first.score >= second.score * 1.5
                                 and first.score - second.score >= 4) else None
    shape_angle = _word_shape_orientation(evidence)
    if (lexical_angle is not None and shape_angle != lexical_angle
            and (shape_angle is not None or _word_shapes_disagree(lexical_angle, evidence))):
        return OrientationFinding(None, "Die erkannten Wörter und Wortformen weisen auf verschiedene Leserichtungen hin.")
    angle = lexical_angle if lexical_angle is not None else shape_angle
    if angle is None:
        reason = "Mehrere Drehungen liefern ähnlich gut lesbaren Text." if first.sufficient else _TOO_LITTLE_TEXT
        return OrientationFinding(None, reason)
    if _text_is_skewed(candidates[angle]):
        return OrientationFinding(None, "Der erkannte Text bleibt auch bei dieser Drehung deutlich schräg.")
    if lexical_angle is None:
        return OrientationFinding(angle, "Bei dieser Drehung wurden deutlich mehr vollständige lange Wörter und Großbuchstabenfolgen erkannt.")
    return OrientationFinding(angle, "Bei dieser Drehung wurde deutlich mehr gut lesbarer Text erkannt.")
