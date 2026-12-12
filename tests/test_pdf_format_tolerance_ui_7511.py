from __future__ import annotations

import os

import pytest


@pytest.mark.parametrize(("task", "row_name"), [
    ("pdf_page_count", "pdfAnalysisFormatToleranceRow"),
    ("pdf_barcode_scan", "barcodeFormatToleranceRow"),
])
@pytest.mark.parametrize(("saved_tolerance", "displayed_mm", "normalized_cm"), [
    (None, 4, 0.4),
    ("0,2", 2, 0.2),
    (0.35, 4, 0.35),
])
def test_pdf_format_tolerance_editor_uses_integer_mm_and_saves_cm(
    task, row_name, saved_tolerance, displayed_mm, normalized_cm,
):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel, QSpinBox

    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication(["ReportFlow PDF format tolerance test"])
    key = "pdf_page_format_tolerance_cm"
    settings = {"pdf_include_page_overview": True, "pdf_include_page_sizes": True}
    if saved_tolerance is not None:
        settings[key] = saved_tolerance
    page = SettingsPage(task, settings)
    try:
        page.resize(820, 920)
        page.show()
        app.processEvents()
        field = page.widgets[key]
        assert isinstance(field, QSpinBox)
        assert (field.minimum(), field.maximum(), field.singleStep()) == (0, 7, 1)
        assert field.value() == displayed_mm
        assert field.suffix() == " mm"
        assert page.value()[key] == normalized_cm

        row = field.parentWidget()
        assert row.objectName() == row_name
        label = next(label for label in row.findChildren(QLabel) if label.buddy() is field)
        assert label.text() == "Toleranz für das Seitenformat (0 bis 7 mm):"
        assert label.geometry().right() < field.geometry().left()
        assert row.width() - field.geometry().right() > 70

        field.setValue(7)
        assert page.value()[key] == 0.7
        field.setValue(0)
        assert page.value()[key] == 0
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
