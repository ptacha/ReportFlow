"""Manual CSV previews retain ZIP entry identity and decode bounded UTF samples."""
from __future__ import annotations

import warnings
import zipfile

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from app.ui.dialogs import SettingsPage
from app.zip_member_identity import zip_member_references


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication(["csv-preview-boundaries"])
    widget = SettingsPage("csv_load", {"csv_format_mode": "manual", "encoding": "utf-8-sig"})
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_preview_reads_each_same_named_zip_entry_and_displays_original_name(page, tmp_path):
    path = tmp_path / "same_names.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("same.csv", "ID;Text\n001;FIRST\n")
            archive.writestr("same.csv", "ID;Text\n002;SECOND\n")
    with zipfile.ZipFile(path) as archive:
        references = [reference for _info, reference in zip_member_references(archive)]
    seen = []
    for reference in references:
        source = {"kind": "zip", "archive_path": str(path), "member_path": reference}
        text, encoding, automatic = page._decode_csv_preview(source)
        assert encoding == "utf-8-sig"
        assert automatic is None
        seen.append(text)
        label = page._source_reference_label(source)
        assert "same.csv" in label
        assert "__ReportFlow_ZIP_Entry_" not in label
    assert "FIRST" in seen[0] and "SECOND" not in seen[0]
    assert "SECOND" in seen[1] and "FIRST" not in seen[1]


def test_manual_preview_defers_only_the_incomplete_utf8_character_at_its_size_limit(page, tmp_path):
    limit = 2 * 1024 * 1024
    prefix = b"ID;Text\n"
    path = tmp_path / "boundary.csv"
    path.write_bytes(prefix + b"A" * (limit - len(prefix) - 1) + "Ж\n".encode("utf-8"))
    text, encoding, _automatic = page._decode_csv_preview(path)
    assert encoding == "utf-8-sig"
    assert text.startswith("ID;Text\n")
    assert text.endswith("A")
    assert len(text) == limit - 1


@pytest.mark.parametrize("invalid", [b"ID;Text\n1;\xd0", b"ID;Text\n1;\xff\n"])
def test_manual_preview_still_rejects_invalid_utf8_and_incomplete_real_eof(page, tmp_path, invalid):
    path = tmp_path / "invalid.csv"
    path.write_bytes(invalid)
    with pytest.raises(UnicodeDecodeError):
        page._decode_csv_preview(path)
