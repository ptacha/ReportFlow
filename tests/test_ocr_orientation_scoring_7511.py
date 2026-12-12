from dataclasses import replace

import pytest

from app.ocr_backends import OcrPage, TextLine
from app.ocr_text_orientation import ocr_orientation_output, orientation_from_native, orientation_from_ocr


@pytest.mark.parametrize("direction, correction", [(0, 0), (90, 270), (180, 180), (-90, 90), (359, 0)])
def test_native_orientation_uses_clockwise_correction(direction, correction):
    votes = [(direction, "Die Rechnung wird dem Kunden per Post zugestellt."), (90, "Randnotiz")]

    assert orientation_from_native(votes).rotation == correction


@pytest.mark.parametrize("votes", [
    [(45, "Die Rechnung wird dem Kunden per Post zugestellt.")],
    [(0, "Die Rechnung wird dem Kunden per Post zugestellt."),
     (180, "Der Versand wird dem Kunden per Post bestätigt.")],
    [(180, "ABC")],
    [(90, "123456789 123456789 123456789")],
])
def test_native_orientation_leaves_sparse_skewed_and_mixed_pages_uncertain(votes):
    finding = orientation_from_native(votes)

    assert finding.rotation is None
    assert finding.reason


_ANGLES = (0, 90, 180, 270)
_BOX = (0, 0, 200, 14)


def _trial(text: str, confidence: float | None = None) -> OcrPage:
    words = tuple(TextLine(word, _BOX, confidence=confidence) for word in text.split())
    return OcrPage((TextLine(text, _BOX, words),))


def test_ocr_prefers_readable_words_even_when_rotated_garbage_has_more_tokens():
    wrong = "LID J0H ueJuupw UI uOnal juncH lUJe EIU uI"
    trials = {angle: _trial(" ".join([wrong] * 6)) for angle in _ANGLES}
    trials[180] = _trial("Die Rechnung wird dem Kunden per Post zugestellt.")

    assert orientation_from_ocr(trials).rotation == 180


def _directory_trial() -> OcrPage:
    prefixes = ("OBER", "UNTER", "NORD", "SÜD", "OST", "WEST", "GROSS", "KLEIN")
    suffixes = ("HAUSEN", "KIRCHEN", "BERGEN", "DORFEN", "WALDEN", "BRÜCKEN", "FELDEN", "BACHEN")
    names = " ".join(prefix + suffix for prefix in prefixes for suffix in suffixes)
    return _trial(names)


@pytest.mark.parametrize("angle", [0, 180])
def test_ocr_uses_complete_word_shapes_in_a_dense_directory_in_either_direction(angle):
    noise = "as an es is on in im am X0and0R 15for# 4then2 BIS3W"
    trials = {rotation: _trial(" ".join([noise] * 15)) for rotation in _ANGLES}
    assert orientation_from_ocr(trials).rotation is None

    trials[angle] = _directory_trial()

    assert orientation_from_ocr(trials).rotation == angle


def test_ocr_remains_unclear_when_directory_shapes_and_readable_words_disagree():
    trials = {angle: OcrPage() for angle in _ANGLES}
    trials[0] = _directory_trial()
    trials[180] = _trial("The invoice is due and the payment date appears in the document.")

    assert orientation_from_ocr(trials).rotation is None

    trials[180] = _directory_trial()
    assert orientation_from_ocr(trials).rotation is None


@pytest.mark.parametrize("directory_angle", [0, 180])
def test_ocr_vetoes_a_lexical_turn_when_noisy_words_win_the_raw_long_word_count(directory_angle):
    # The noisy pass reports 80 distinct long fragments in addition to several
    # chance common words, so the pass with 64 directory words lacks a raw lead.
    fragments = [f"zrmhpq{first}{last}" for first in "abcdefgh" for last in "abcdefghij"]
    noisy_pass = _trial(" ".join([*fragments, *(["rx"] * 200), "ist", "all", "vor", "uns"]))
    lexical_angle = (directory_angle + 180) % 360
    trials = {angle: OcrPage() for angle in _ANGLES}
    trials[lexical_angle] = noisy_pass
    assert orientation_from_ocr(trials).rotation == lexical_angle

    trials[directory_angle] = _directory_trial()

    assert orientation_from_ocr(trials).rotation is None


def test_ocr_uses_whole_words_in_a_line_when_word_positions_are_unavailable():
    trials = {angle: OcrPage() for angle in _ANGLES}
    trials[90] = OcrPage((TextLine("Die Rechnung wird Ihnen per Post zugestellt.", _BOX),))

    assert orientation_from_ocr(trials).rotation == 90


def test_ocr_uses_word_confidence_for_text_without_known_common_words():
    words = "Befestigung Gelenkschrauben Hubzylinder Kompressionsring Kontrollplatte Klemmschrauben Messwandler Prüfvorrichtung Rohrverbindung Zahnriemen"
    trials = {angle: _trial(words, confidence=35) for angle in _ANGLES}
    trials[270] = _trial(words, confidence=94)

    assert orientation_from_ocr(trials).rotation == 270


def test_ocr_keeps_ties_short_text_and_incomplete_trials_uncertain():
    trials = {angle: _trial("Die Rechnung wird dem Kunden per Post zugestellt.") for angle in _ANGLES}
    assert orientation_from_ocr(trials).rotation is None

    trials = {angle: _trial("A1") for angle in _ANGLES}
    assert orientation_from_ocr(trials).rotation is None

    trials[0] = _trial("Die Rechnung wird dem Kunden per Post zugestellt.")
    trials[90] = OcrPage(status="Fehler")
    assert orientation_from_ocr(trials).rotation is None


@pytest.mark.parametrize("skew", [-15, 15])
def test_ocr_does_not_recommend_a_quarter_turn_when_text_remains_skewed(skew):
    text = "Die Rechnung liegt bei uns im Büro."
    parts = tuple(TextLine(word, (30 * i, skew * i, 30 * i + 24, skew * i + 14))
                  for i, word in enumerate(text.split()))
    trials = {angle: OcrPage() for angle in _ANGLES}
    line = TextLine(text, (0, 0, 240, 150), parts)
    trials[90] = OcrPage((line, line))

    finding = orientation_from_ocr(trials)

    assert finding.rotation is None
    assert "schräg" in finding.reason


def test_ocr_uses_the_engine_skew_estimate_when_available():
    trials = {angle: OcrPage() for angle in _ANGLES}
    trials[270] = replace(_trial("Die Rechnung liegt bei uns im Büro."), text_angle=30)

    finding = orientation_from_ocr(trials)

    assert finding.rotation is None
    assert "schräg" in finding.reason


def test_orientation_output_requires_an_enabled_ocr_step_with_an_output_name():
    step = {"type": "ocr_text_search", "settings": {"ocr_check_text_orientation": True}, "output": " Text "}

    assert ocr_orientation_output(step) == "Text__Textausrichtung"
    assert not ocr_orientation_output({**step, "settings": {}})
    assert not ocr_orientation_output({**step, "output": "  "})
