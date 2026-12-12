"""CSV-Unterordner: редактируемое имя, фиксированный корень и единый формат."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qt_application():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    # Один QApplication на весь файл; отдельные тесты удаляют только свои виджеты.
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def gui_context(qt_application, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QMessageBox
    from shiboken6 import isValid
    from app.qt_callback_guard import capture_qt_callback_exceptions
    messages = []
    before = {id(widget) for widget in QApplication.topLevelWidgets()}

    def unexpected_message(*args, **kwargs):
        messages.append(str(args[2] if len(args) > 2 else kwargs.get("text", "")))
        # Не блокировать unattended build. Неожиданное окно - провал теста, не успех.
        return QMessageBox.StandardButton.Ok

    for name in ("warning", "critical", "information", "question"):
        monkeypatch.setattr(QMessageBox, name, unexpected_message)
    with capture_qt_callback_exceptions() as callback_errors:
        yield qt_application
        for widget in QApplication.topLevelWidgets():
            if id(widget) not in before and isValid(widget):
                widget.hide()
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qt_application.processEvents()
    assert not messages, "Unerwartetes modales Fenster: " + " | ".join(messages)
    assert not callback_errors, "\n".join(callback_errors)


def test_export_editor_has_one_subfolder_field_without_external_picker():
    source = (Path(__file__).resolve().parents[1]/"app/ui/dialogs.py").read_text(encoding="utf-8")
    section = source.split("    def _build_csv_row_export(self) -> None:",1)[1].split("    def _build_excel_export(self) -> None:",1)[0]
    assert 'PathPicker("directory")' not in section
    assert 'csvFixedResultsDirectory' not in section
    assert 'Zielverzeichnis im Szenario:' not in section
    assert 'csvOutputSubdirectory' in section
    assert 'destination.addInlineRow("Unterordner:", subdir)' in section
    assert 'subdir.setEnabled(False)' not in section
    assert 'self.widgets["destination_directory"]' not in section
    assert 'result.pop("destination_directory", None)' in source
    assert 'self._fix_duplicate_csv_subdirectory()' in source


def test_csv_subfolder_display_is_editable_and_only_relative_name_is_saved(gui_context):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLineEdit
    from app.ui.dialogs import SettingsPage
    from app.task_catalog import STEP_TEMPLATES
    app = gui_context
    page = SettingsPage("csv_row_export", dict(STEP_TEMPLATES['csv_row_export'],
                        destination_directory=r'C:\unused\old'))
    try:
        field = page.widgets['output_subdirectory']
        assert isinstance(field, QLineEdit)
        assert field.text() == r'results\CSV-Export_{datetime}'
        assert field.isEnabled() and not field.isReadOnly()
        assert page.findChild(QLineEdit, 'csvFixedResultsDirectory') is None
        assert page.value()['output_subdirectory'] == 'CSV-Export_{datetime}'
        field.setText(r'results\Metadaten_{datetime}')
        assert page.value()['output_subdirectory'] == 'Metadaten_{datetime}'
        assert 'destination_directory' not in page.value()
        field.setText('../fremd')
        assert page.value()['output_subdirectory'] == '../fremd'  # Исправление через валидацию, не авария textChanged.
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('existing', [False, True])
def test_editor_prefills_visible_unique_name_and_normalizes_manual_changes(tmp_path, existing, gui_context):
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import StepDialog
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    app = gui_context
    step = new_step('csv_row_export', dict(STEP_TEMPLATES['csv_row_export'])) if existing else None
    dialog = StepDialog(step, [], existing_csv_output_names=['CSV-Export_{datetime}', 'CSV-Export_{datetime}_2'],
                        excel_output_results_dir=tmp_path)
    try:
        if not existing:
            dialog._select_type('csv_row_export')
            dialog._go_next()
        field = dialog._settings_pages['csv_row_export'].widgets['output_subdirectory']
        assert field.text() == r'results\CSV-Export_{datetime}_3'
        field.setText('CSV-Export_{datetime}')
        field.editingFinished.emit()
        assert field.text() == r'results\CSV-Export_{datetime}_3'
        assert dialog.value()['settings']['output_subdirectory'] == 'CSV-Export_{datetime}_3'
        field.setText('Metadaten')
        field.editingFinished.emit()
        assert field.text() == r'results\Metadaten'
        assert dialog.value()['settings']['output_subdirectory'] == 'Metadaten'
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()



def test_path_picker_commits_only_changed_nonempty_user_paths(gui_context):
    """Empty / unchanged fields must not pop a missing-source dialog on focus loss."""
    from app.ui.dialogs import PathPicker

    app = gui_context
    picker = PathPicker("file", "CSV (*.csv)")
    seen = []
    picker.pathCommitted.connect(seen.append)
    try:
        picker.show()
        app.processEvents()
        # Qt emits editingFinished on some Windows focus transitions even when
        # the user has not chosen any file. That is not a committed selection.
        picker.edit.editingFinished.emit()
        assert seen == []

        picker.edit.setText("C:/test/data.csv")
        picker.edit.editingFinished.emit()
        assert seen == ["C:/test/data.csv"]
        picker.edit.editingFinished.emit()
        assert seen == ["C:/test/data.csv"]

        picker.edit.clear()
        picker.edit.editingFinished.emit()
        assert seen == ["C:/test/data.csv"]

        # Restoring an existing value programmatically must not trigger
        # detection merely because the user tabs away from the field.
        picker.setText("C:/saved/source.csv")
        picker.edit.editingFinished.emit()
        assert seen == ["C:/test/data.csv"]
    finally:
        picker.close()
        picker.deleteLater()
        app.processEvents()


def test_format_widgets_order_and_disabled_state_in_all_csv_editors(gui_context):
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication, QLabel
    from app.ui.dialogs import SettingsPage, InlineRadioChoice, WrappedRadioChoice
    from app.task_catalog import STEP_TEMPLATES
    app = gui_context
    pages = []
    try:
        for kind in ('csv_load', 'csv_merge', 'csv_row_export'):
            page = SettingsPage(kind, dict(STEP_TEMPLATES[kind]))
            pages.append(page)
            if kind != 'csv_row_export':
                mode = page.widgets['csv_format_mode']
                mode.setCurrentIndex(mode.findData('manual'))
            else:
                assert 'csv_format_mode' not in page.widgets
            page.resize(1350, 2000)
            page.show()
            app.processEvents()
            key = 'delimiter_mode' if kind == 'csv_row_export' else 'delimiter'
            controls = [page.widgets[k] for k in ('encoding', key, 'quote_character', 'header_mode')]
            assert all(isinstance(w, InlineRadioChoice) for w in controls[1:])
            if kind == 'csv_row_export':
                assert isinstance(controls[0], InlineRadioChoice)
            else:
                # Additional Unicode choices share the same radio semantics
                # while wrapping the encoding group onto a second row.
                assert isinstance(controls[0], WrappedRadioChoice)
            ys = [w.mapTo(page, w.rect().topLeft()).y() for w in controls]
            assert ys == sorted(ys) and len(set(ys)) == 4
            if kind == 'csv_row_export':
                assert controls[0].count() == controls[3].count() == 1
                assert not controls[0].isEnabled() and not controls[3].isEnabled()
                assert controls[1].isEnabled() and controls[2].isEnabled()
                assert all(not b.isEnabled() for w in (controls[0], controls[3]) for b in w._buttons)
                for text in ('Kodierung:', 'Kopfzeile:'):
                    assert not next(l for l in page.findChildren(QLabel) if l.text() == text).isEnabled()
    finally:
        for page in pages:
            page.close()
            page.deleteLater()
        app.processEvents()
