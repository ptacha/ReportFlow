"""UTF-16 CSVs retain their data through explicit, automatic and ZIP imports."""
from __future__ import annotations

import codecs
import copy
import zipfile

import pytest

import app.tasks.csv_profile_runtime as profiles
from app.csv_auto_format import detect_auto_csv_format
from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.text_encoding import decode_text_bytes, decode_text_bytes_strict, normalize_encoding


TEXT = ('Code;Wert;Text\r\n001;Grüße;"Москва 😀"\r\n'
        '002;Köln;"zweite; Zeile"\r\n003;Äpfel;"mehr\r\nZeilen"\r\n')
EXPECTED = [
    {"Code": "001", "Wert": "Grüße", "Text": "Москва 😀"},
    {"Code": "002", "Wert": "Köln", "Text": "zweite; Zeile"},
    {"Code": "003", "Wert": "Äpfel", "Text": "mehr\r\nZeilen"},
]


def encoded(text, endian, *, bom=True):
    marker = codecs.BOM_UTF16_LE if endian == "le" else codecs.BOM_UTF16_BE
    return (marker if bom else b"") + text.encode("utf-16-" + endian)


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("CSV UTF-16"),
                              run_id="csv_utf16")
    try:
        yield instance
    finally:
        instance.close()


def read(runner, source, *, kind="csv_load", mode="manual", encoding="utf-16", inputs=None,
         header_mode="each_file", legacy=False):
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    settings.update(csv_format_mode=mode, encoding=encoding, delimiter=";",
                    quote_character='"', header_mode=header_mode)
    if legacy:
        settings.pop("csv_format_mode")
    if kind == "csv_load":
        settings["file"] = str(source)
        method = runner._csv_load
    else:
        settings.update(source_directory=str(source), recursive=False)
        method = runner._csv_merge
    table = method({"inputs": inputs or {}, "output": "loaded", "settings": settings})
    return drop_internal_provenance(table.head(100))


@pytest.mark.parametrize("alias,expected", [
    ("UTF-16-LE-BOM", "utf-16-le"), ("UTF16_LE_BOM", "utf-16-le"),
    ("utf16le", "utf-16-le"), ("UTF-16-BE-BOM", "utf-16-be"),
    ("UTF16_BE_BOM", "utf-16-be"), ("utf16be", "utf-16-be"),
])
def test_saved_utf16_encoding_aliases_remain_usable(alias, expected):
    assert normalize_encoding(alias) == expected


@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("choice", ["automatic", "utf-16", "endian"])
@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_real_import_preserves_bom_headers_unicode_quotes_and_multiline_fields(
    runner, tmp_path, endian, choice, kind,
):
    folder = tmp_path / "sources"
    folder.mkdir()
    source = folder / "unicode.csv"
    payload = encoded(TEXT, endian)
    source.write_bytes(payload)
    encoding = "utf-16-" + endian if choice == "endian" else "utf-16"
    frame = read(runner, source if kind == "csv_load" else folder, kind=kind,
                 mode="automatic" if choice == "automatic" else "manual", encoding=encoding)
    assert frame.to_dict("records") == EXPECTED
    assert list(frame.columns) == ["Code", "Wert", "Text"]
    assert source.read_bytes() == payload


@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_explicit_endian_also_reads_files_without_bom(runner, tmp_path, endian, kind):
    folder = tmp_path / "sources"
    folder.mkdir()
    source = folder / "without_bom.csv"
    source.write_bytes(encoded(TEXT, endian, bom=False))
    frame = read(runner, source if kind == "csv_load" else folder, kind=kind,
                 encoding="utf-16-" + endian)
    assert frame.to_dict("records") == EXPECTED


@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_headerless_import_consumes_bom_from_first_data_value(runner, tmp_path, endian, kind):
    folder = tmp_path / "sources"
    folder.mkdir()
    source = folder / "headerless.csv"
    source.write_bytes(encoded("001;Grüße\n002;Москва\n", endian))
    frame = read(runner, source if kind == "csv_load" else folder, kind=kind,
                 encoding="utf-16-" + endian, header_mode="no_header")
    assert frame.iloc[:, 0].tolist() == ["001", "002"]
    assert frame.iloc[:, 1].tolist() == ["Grüße", "Москва"]
    assert not any("\ufeff" in str(value) for row in frame.values for value in row)


@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_wrong_explicit_utf8_reports_actual_bom_and_file(runner, tmp_path, endian, kind):
    folder = tmp_path / "sources"
    folder.mkdir()
    source = folder / "matching_encoding_needed.csv"
    source.write_bytes(encoded(TEXT, endian))
    with pytest.raises(UnicodeDecodeError) as caught:
        read(runner, source if kind == "csv_load" else folder, kind=kind, encoding="utf-8-sig")
    message = str(caught.value)
    assert source.name in message
    assert "BOM-Konflikt" in message
    assert "UTF-16 " + endian.upper() in message
    assert "Automatisch" in message


@pytest.mark.parametrize("endian,wrong", [("le", "utf-16-be"), ("be", "utf-16-le")])
def test_wrong_endian_is_rejected_instead_of_swapping_all_characters(endian, wrong):
    with pytest.raises(UnicodeDecodeError, match="BOM-Konflikt"):
        decode_text_bytes_strict(encoded(TEXT, endian), wrong, "opposite_order.csv")


@pytest.mark.parametrize("endian", ["le", "be"])
def test_generic_utf16_requires_bom_and_explains_endian_choices(endian):
    with pytest.raises(UnicodeDecodeError, match="keinen UTF-16-BOM"):
        decode_text_bytes_strict(encoded(TEXT, endian, bom=False), "utf-16", "no_bom.csv")


@pytest.mark.parametrize("raw,truncated", [(b"", False), (b"\xff", True), (b"\xfe", True)])
def test_empty_or_unfinished_bom_sample_is_not_reported_as_wrong_encoding(raw, truncated):
    assert decode_text_bytes_strict(raw, "utf-16", allow_incomplete_tail=truncated) == ("", "utf-16")


@pytest.mark.parametrize("endian", ["le", "be"])
def test_legacy_saved_task_still_recognizes_utf16_bom(runner, tmp_path, endian):
    source = tmp_path / "legacy.csv"
    source.write_bytes(encoded(TEXT, endian))
    assert read(runner, source, encoding="utf-8-sig", legacy=True).to_dict("records") == EXPECTED


@pytest.mark.parametrize("zipped", [False, True])
@pytest.mark.parametrize("mode", ["automatic", "manual"])
def test_merge_profiles_each_disk_or_zip_file_with_its_own_bom(runner, tmp_path, zipped, mode):
    folder = tmp_path / "sources"
    folder.mkdir()
    payloads = {
        "little.csv": encoded("Code;Wert\n001;Grüße\n002;Berlin\n", "le"),
        "big.csv": encoded("Code;Wert\n003;Москва\n004;Paris\n", "be"),
    }
    if mode == "automatic":
        payloads["utf8.csv"] = "Code;Wert\n005;東京\n006;Zürich\n".encode("utf-8-sig")
    inputs = None
    if zipped:
        archive = folder / "mixed.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
            for name, payload in payloads.items():
                handle.writestr("nested/" + name, payload)
        runner.values["members"] = runner._zip_content({
            "type": "zip_content", "inputs": {}, "output": "members",
            "settings": {"source_directory": str(folder), "recursive": False},
        })
        inputs = {"source": "members"}
    else:
        for name, payload in payloads.items():
            (folder / name).write_bytes(payload)
    frame = read(runner, folder, kind="csv_merge", mode=mode, encoding="utf-16", inputs=inputs)
    expected = {"001": "Grüße", "002": "Berlin", "003": "Москва", "004": "Paris"}
    if mode == "automatic":
        expected.update({"005": "東京", "006": "Zürich"})
    assert dict(zip(frame["Code"], frame["Wert"])) == expected
    assert len(frame) == len(expected)


@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("mode", ["automatic", "manual"])
@pytest.mark.parametrize("cut_bytes", [1, 2])
def test_sample_boundary_inside_utf16_unit_or_surrogate_preserves_full_file(
    runner, tmp_path, monkeypatch, endian, mode, cut_bytes,
):
    text = "Code;Wert\n001;Berlin\n002;München\n003;Paris\n" + "004;😀\n" * 20
    payload = encoded(text, endian)
    limit = payload.index("😀".encode("utf-16-" + endian)) + cut_bytes
    with pytest.raises(UnicodeDecodeError):
        payload[:limit].decode("utf-16")
    monkeypatch.setattr(profiles, "CSV_AUTO_SAMPLE_BYTES", limit)
    source = tmp_path / "boundary.csv"
    source.write_bytes(payload)
    frame = read(runner, source, mode=mode, encoding="utf-16-" + endian)
    assert len(frame) == 23
    assert frame["Wert"].tolist() == ["Berlin", "München", "Paris"] + ["😀"] * 20
    assert source.read_bytes() == payload


@pytest.mark.parametrize("payload", [
    codecs.BOM_UTF16_LE + "Code;Wert\n001;ok\n".encode("utf-16-le") + b"\x00",
    codecs.BOM_UTF16_BE + "Code;Wert\n001;ok\n".encode("utf-16-be") + b"\x00",
    codecs.BOM_UTF8 + b"Code;Wert\n001;invalid\xff\n",
    codecs.BOM_UTF32_LE + "Code;Wert\n001;ok\n".encode("utf-32-le") + b"\x00",
])
def test_malformed_bom_stream_never_falls_back_to_single_byte_codec(payload):
    with pytest.raises(UnicodeDecodeError):
        decode_text_bytes(payload, "cp1252", "damaged.csv")
    with pytest.raises(UnicodeDecodeError):
        detect_auto_csv_format(payload, "damaged.csv")


@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("mode", ["automatic", "manual"])
def test_invalid_bytes_after_valid_sample_are_rejected_by_full_reader(
    runner, tmp_path, monkeypatch, endian, mode,
):
    payload = encoded("Code;Wert\n" + "001;okay\n" * 300, endian) + b"\x00"
    monkeypatch.setattr(profiles, "CSV_AUTO_SAMPLE_BYTES", 80)
    source = tmp_path / "invalid_tail.csv"
    source.write_bytes(payload)
    with pytest.raises(UnicodeDecodeError) as caught:
        read(runner, source, mode=mode, encoding="utf-16-" + endian)
    assert source.name in str(caught.value)
    assert source.read_bytes() == payload
