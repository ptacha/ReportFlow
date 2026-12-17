"""UI settings for optional, offline qpdf and Poppler PDF inspection."""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from app.branding import APP_COPYRIGHT_SECTIONS, APP_VERSION
from app.pdf_analysis_levels import PDF_DEPTHS, PDF_FRAME_PAGE_SUMMARY, pdf_page_checks_error
from app.task_catalog import STEP_TEMPLATES
from app.version_history import VERSION_HISTORY_ROWS


def test_pdf_levels_are_cumulative_and_default_does_not_require_external_tools():
    options = STEP_TEMPLATES["pdf_page_count"]
    assert options["pdf_analysis_depth"] == 1
    assert options["qpdf_mode"] == options["poppler_mode"] == "auto"
    assert [depth for depth, _name, _label in PDF_DEPTHS] == [0, 1, 2, 3, 4, 5]
    assert PDF_DEPTHS[0][1] == "Nur Seitenprüfungen"
    assert "qpdf" in PDF_DEPTHS[2][2]
    assert "Poppler" in PDF_DEPTHS[3][2]
    assert "PDF/A-Validierung" in PDF_DEPTHS[5][2]


def test_pdf_settings_use_full_width_horizontal_slider_and_auto_or_manual_paths():
    source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
    start = source.index("    def _build_pdf_page_count(self) -> None:")
    end = source.index("    def _build_pdf_barcode_scan(self) -> None:", start)
    body = source[start:end]
    for token in (
        'self._form_group("Prüftiefe")', 'PdfDepthSlider(Qt.Orientation.Horizontal',
        'setObjectName("pdfAnalysisDepthSlider")', 'slider.setRange(PDF_DEPTHS[0][0], PDF_DEPTHS[-1][0])',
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
    assert 'level_header = PdfDepthLabels(slider, depth_host, wrap_captions=True)' in source
    assert 'depth_layout.addWidget(slider)' in source
    assert 'slider_track_layout' not in source


def test_pdf_tool_licenses_have_separate_copyright_sections_and_version_note():
    sections = dict(APP_COPYRIGHT_SECTIONS)
    assert "qpdf - optionale PDF-Strukturprüfung" in sections
    assert "Poppler - optionale PDF-Inhaltsprüfung" in sections
    assert "Apache License 2.0" in sections["qpdf - optionale PDF-Strukturprüfung"]
    assert "GNU GPL" in sections["Poppler - optionale PDF-Inhaltsprüfung"]
    assert "Tools/poppler" in sections["Poppler - optionale PDF-Inhaltsprüfung"]
    assert APP_VERSION == "7.5.1.2"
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
        assert slider.minimum() == 0 and slider.maximum() == 5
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
        tools = page.findChild(QWidget, "pdfInspectionToolsGroup")
        assert not tools.isHidden()
        assert summary.text() == f"Hinweis: {PDF_DEPTHS[1][2]}"
        # Click/drag should select the visually aligned stops, not native edge positions.
        for level in (3, 0, 1, 5):
            QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(slider._tick_x(level), slider.height() // 2))
            assert slider.value() == level, (
                f"Clicking painted stop {level} selected {slider.value()}"
            )
        slider.setValue(1)
        assert labels[1].font().bold()
        assert page.widgets["qpdf_mode"].isEnabled() is False
        slider.setValue(0)
        assert tools.isHidden()
        assert summary.text() == f"Hinweis: {PDF_DEPTHS[0][2]}"
        assert labels[0].font().bold()
        slider.setValue(5)
        assert not tools.isHidden()
        assert summary.text() == f"Hinweis: {PDF_DEPTHS[5][2]}"
        assert labels[5].font().bold()
        assert not labels[0].font().bold()
        assert page.widgets["qpdf_mode"].isEnabled()
        assert page.widgets["poppler_mode"].isEnabled()
        assert page.value()["pdf_analysis_depth"] == 5
        assert page.value()["qpdf_mode"] == "auto"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_page_checks_validate_save_and_persist_frame_options(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel, QRadioButton, QWidget
    from app.models import new_step
    from app.ui.dialogs import StepDialog

    app = QApplication.instance() or QApplication([])
    old_settings = {"source_directory": str(tmp_path), "pdf_analysis_depth": 1}
    editor = StepDialog(new_step("pdf_page_count", old_settings), base_directory=tmp_path)
    restored = None
    try:
        page = editor._settings_pages["pdf_page_count"]
        slider = page.widgets["pdf_analysis_depth"]
        frame_check = page.widgets["pdf_check_black_frame"]
        scope = page.widgets["pdf_frame_scan_scope"]
        range_fields = page.findChild(QWidget, "pdfFramePageRangeControls")
        fields = [page.widgets[key] for key in ("pdf_frame_page_start", "pdf_frame_page_end")]
        buttons = {button.text(): button for button in scope.findChildren(QRadioButton)}
        message = page.findChild(QLabel, "pdfPageChecksMessage")
        assert slider.value() == 1
        assert not frame_check.isChecked()
        assert scope.currentData() == "range"
        assert [field.value() for field in fields] == [1, 5]
        assert all(not button.isEnabled() for button in buttons.values())
        assert PDF_FRAME_PAGE_SUMMARY not in editor.value()["schema"]

        slider.setValue(0)
        assert not message.isHidden()
        assert message.text() == pdf_page_checks_error(page.value())
        assert not editor.settings_save_button.isEnabled()
        for key in ("pdf_include_page_overview", "pdf_check_blank_pages"):
            page.widgets[key].setChecked(True)
            assert message.isHidden()
            assert editor.settings_save_button.isEnabled()
            page.widgets[key].setChecked(False)
            assert not editor.settings_save_button.isEnabled()

        frame_check.setChecked(True)
        assert message.isHidden()
        assert editor.settings_save_button.isEnabled()
        assert all(button.isEnabled() for button in buttons.values())
        assert not range_fields.isHidden()
        for label, saved_scope in (("Nur erste Seite", "first"), ("Alle Seiten", "all"), ("Bereich", "range")):
            buttons[label].click()
            assert scope.currentData() == saved_scope
            assert range_fields.isHidden() == (saved_scope != "range")

        fields[0].setValue(8)
        assert fields[1].minimum() == fields[1].value() == 8
        fields[1].setValue(14)
        saved = editor.value()
        assert PDF_FRAME_PAGE_SUMMARY in saved["schema"]
        assert saved["settings"]["pdf_analysis_depth"] == 0
        assert saved["settings"]["pdf_check_black_frame"] is True
        assert saved["settings"]["pdf_frame_scan_scope"] == "range"
        assert saved["settings"]["pdf_frame_page_start"] == 8
        assert saved["settings"]["pdf_frame_page_end"] == 14
        restored = StepDialog(saved, base_directory=tmp_path)
        assert restored.value()["settings"] == saved["settings"]
        assert restored.value()["schema"] == saved["schema"]
    finally:
        for widget in (editor, restored):
            if widget is not None:
                widget.close()
                widget.deleteLater()
        app.processEvents()


def test_page_checks_and_range_align_and_wrap_in_the_native_editor():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QRadioButton, QStyleFactory, QWidget
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication([])
    original_style = app.style().name()
    vista_style = QStyleFactory.create("windowsvista")
    if vista_style is not None:
        app.setStyle(vista_style)
    page = SettingsPage("pdf_page_count", {
        **STEP_TEMPLATES["pdf_page_count"], "pdf_analysis_depth": 0, "pdf_check_black_frame": True,
    })
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    try:
        scope = page.widgets["pdf_frame_scan_scope"]
        range_fields = page.findChild(QWidget, "pdfFramePageRangeControls")
        frame_rules = page.findChild(QLabel, "pdfFrameCheckRules")
        checkboxes = [page.widgets[key] for key in (
            "pdf_include_page_overview", "pdf_check_blank_pages", "pdf_check_black_frame",
        )]
        fields = [page.widgets[key] for key in ("pdf_frame_page_start", "pdf_frame_page_end")]

        def center_y(widget):
            return widget.mapTo(page, widget.rect().center()).y()

        def verify_rules_below_controls():
            controls = [checkboxes[-1], *scope.findChildren(QRadioButton), *fields]
            assert frame_rules.mapTo(page, frame_rules.rect().topLeft()).y() > max(
                control.mapTo(page, control.rect().bottomLeft()).y() for control in controls
            )
            assert scope.rect().contains(frame_rules.geometry())

        wide_width = max(1020, scope.layout().sizeHint().width() + 80)
        page.resize(wide_width, 840)
        page.show()
        QTest.qWait(20)
        assert frame_rules.isVisible()
        assert "80 %" in frame_rules.text()
        assert not checkboxes[-1].toolTip()
        verify_rules_below_controls()
        first, second, third = map(center_y, checkboxes)
        assert abs((second - first) - (third - second)) <= 1
        if vista_style is not None and checkboxes[0].height() == 20:
            assert second - first == third - second == 30
        for widget in scope.findChildren(QRadioButton) + fields:
            assert abs(center_y(widget) - third) <= 1
        assert [field.height() for field in fields] == [36, 36]

        page.resize(710, 840)
        QTest.qWait(20)
        assert page.width() < wide_width
        verify_rules_below_controls()
        assert range_fields.mapTo(scope, range_fields.rect().bottomRight()).y() < scope.height()
        assert center_y(fields[0]) == center_y(fields[1])
        assert (abs(center_y(fields[0]) - center_y(checkboxes[-1])) > 1) == (
            scope.width() < scope.layout().sizeHint().width()
        )
        page.resize(wide_width, 840)
        QTest.qWait(20)
        assert abs(center_y(fields[0]) - center_y(checkboxes[-1])) <= 1
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
        if vista_style is not None:
            app.setStyle(original_style)
