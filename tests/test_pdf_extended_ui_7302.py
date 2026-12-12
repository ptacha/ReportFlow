"""UI settings for optional, offline qpdf and Poppler PDF inspection."""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from app.branding import APP_COPYRIGHT_SECTIONS, APP_VERSION
from app.pdf_analysis_levels import PDF_DEPTHS
from app.task_catalog import STEP_TEMPLATES
from app.version_history import VERSION_HISTORY_ROWS


def test_pdf_levels_are_cumulative_and_default_does_not_require_external_tools():
    options = STEP_TEMPLATES["pdf_page_count"]
    assert options["pdf_analysis_depth"] == 1
    assert options["qpdf_mode"] == options["poppler_mode"] == "auto"
    assert [depth for depth, _name, _label in PDF_DEPTHS] == [1, 2, 3, 4, 5]
    assert "qpdf" in PDF_DEPTHS[1][2]
    assert "Poppler" in PDF_DEPTHS[2][2]
    assert "PDF/A-Validierung" in PDF_DEPTHS[4][2]


def test_pdf_settings_use_full_width_horizontal_slider_and_auto_or_manual_paths():
    source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
    start = source.index("    def _build_pdf_page_count(self) -> None:")
    end = source.index("    def _build_pdf_barcode_scan(self) -> None:", start)
    body = source[start:end]
    for token in (
        'self._form_group("Prüftiefe")', 'PdfDepthSlider(Qt.Orientation.Horizontal',
        'setObjectName("pdfAnalysisDepthSlider")', 'slider.setRange(1, 5)',
        'QSizePolicy.Policy.Expanding', 'summary.setWordWrap(True)',
        'self._form_group("Zusätzliche PDF-Prüfwerkzeuge")',
        '("qpdf", "qpdf:"', '("poppler", "Poppler:"',
        '"Automatisch erkennen"', '"Manuell auswählen"',
        'mode.currentIndexChanged.connect(update_tool)',
    ):
        assert token in body
    assert "veraPDF" not in body


def test_pdf_depth_keeps_original_full_width_groove_and_centers_ticks():
    source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
    assert 'class PdfDepthSlider(QSlider):' in source
    assert 'QStyleOptionSlider()' in source
    assert 'groove.subControls = QStyle.SubControl.SC_SliderGroove' in source
    assert 'QStyle.SubControl.SC_SliderTickmarks | QStyle.SubControl.SC_SliderHandle' in source
    assert 'first_caption_center = self.width() / (2 * self.stop_count())' in source
    assert 'depth_layout.addWidget(slider)' in source
    assert 'slider_track_layout' not in source


def test_pdf_depth_captions_follow_painted_marks_on_resize():
    source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
    assert 'class PdfDepthLabels(QWidget):' in source
    assert 'slider.installEventFilter(self)' in source
    assert 'self._slider.mapTo(self, QPoint(self._slider._tick_x(level), 0)).x()' not in source
    assert 'self._slider.mapToGlobal(QPoint(self._slider._tick_x(level), 0))' in source
    assert 'self.mapFromGlobal(' in source
    assert 'label.setGeometry(center - caption_width // 2, 0, caption_width, self.height())' in source
    assert 'level_header = PdfDepthLabels(slider, depth_host)' in source
    assert 'depth_layout.addWidget(slider)' in source
    assert 'slider_track_layout' not in source


def test_pdf_tool_licenses_have_separate_copyright_sections_and_version_note():
    sections = dict(APP_COPYRIGHT_SECTIONS)
    assert "qpdf - optionale PDF-Strukturprüfung" in sections
    assert "Poppler - optionale PDF-Inhaltsprüfung" in sections
    assert "Apache License 2.0" in sections["qpdf - optionale PDF-Strukturprüfung"]
    assert "GNU GPL" in sections["Poppler - optionale PDF-Inhaltsprüfung"]
    assert "Tools/poppler" in sections["Poppler - optionale PDF-Inhaltsprüfung"]
    assert APP_VERSION == "7.5.1.1"
    versions = [version for version, _description in VERSION_HISTORY_ROWS]
    assert versions.index("7.3.0.2") < versions.index("7.3.1.4")


def test_qt_slider_changes_setting_and_reveals_validated_manual_path_when_available():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QSlider, QWidget
    from app.ui.dialogs import PdfDepthSlider, SettingsPage
    app = QApplication.instance() or QApplication([])
    page = SettingsPage("pdf_page_count", dict(STEP_TEMPLATES["pdf_page_count"]))
    try:
        slider = page.findChild(QSlider, "pdfAnalysisDepthSlider")
        summary = page.findChild(QLabel, "pdfInspectionDepthDescription")
        assert slider is not None and summary is not None
        assert slider.orientation().name == "Horizontal"
        assert slider.minimum() == 1 and slider.maximum() == 5
        labels_host = page.findChild(QWidget, "pdfInspectionDepthLabels")
        assert labels_host is not None
        labels = labels_host.findChildren(QLabel)
        assert [label.text() for label in labels] == [name for _, name, _ in PDF_DEPTHS]
        assert isinstance(slider, PdfDepthSlider)
        assert slider.parentWidget() is page.findChild(QWidget, "pdfInspectionDepthHost")
        page.resize(1020, 840)
        page.show()
        app.processEvents()
        for width in (1020, 1250):
            page.resize(width, 840)
            app.processEvents()
            # The slider and label row keep the same unpadded width.
            assert slider.width() == labels_host.width(), (
                f"Unequal slider/caption widths at page width {width}: "
                f"slider={slider.width()} captions={labels_host.width()}"
            )
            for (level, _name, _hint), label in zip(PDF_DEPTHS, labels):
                # Positions of native painted ticks and labels must agree.
                tick_in_labels = labels_host.mapFromGlobal(slider.mapToGlobal(QPoint(slider._tick_x(level), 0))).x()
                offset = abs(label.geometry().center().x() - tick_in_labels)
                assert offset <= 2, (
                    f"Level {level} at page width {width}: caption center "
                    f"{label.geometry().center().x()}, mark center {tick_in_labels}, "
                    f"offset {offset}, slider width {slider.width()}"
                )
        assert summary.text() == f"Hinweis: {PDF_DEPTHS[0][2]}"
        # Click/drag should select the visually aligned stops, not native edge positions.
        for level in (3, 1, 5):
            QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider._tick_x(level), slider.height() // 2))
            assert slider.value() == level, (
                f"Clicking painted stop {level} selected {slider.value()}"
            )
        slider.setValue(1)
        assert labels[0].font().bold()
        assert page.widgets["qpdf_mode"].isEnabled() is False
        slider.setValue(5)
        assert summary.text() == f"Hinweis: {PDF_DEPTHS[4][2]}"
        assert labels[4].font().bold()
        assert not labels[0].font().bold()
        assert page.widgets["qpdf_mode"].isEnabled()
        assert page.widgets["poppler_mode"].isEnabled()
        assert page.value()["pdf_analysis_depth"] == 5
        assert page.value()["qpdf_mode"] == "auto"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
