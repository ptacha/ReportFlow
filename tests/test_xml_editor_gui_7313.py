"""Windows GUI regression: unified XML options and input activation."""
from __future__ import annotations

import copy
import pytest
from structure_gui_wait import refresh_structure


def test_xml_editor_common_prefix_and_disabled_custom_inputs(tmp_path):
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication(['xml-editor-test'])
    (tmp_path / 'a.xml').write_text(
        '<Home><Order><Id>1</Id><Value>10</Value><Value>20</Value></Order></Home>', encoding='utf-8',
    )
    settings = copy.deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(source_directory=str(tmp_path), recursive=False)
    page = SettingsPage('xml_read', settings)
    try:
        refresh_structure(page)
        assert page.structure_ready()
        prefix = page.widgets['prefix_to_remove']
        assert prefix.findData('Home') >= 0
        assert prefix.findData('Home.Order') >= 0
        prefix.setCurrentIndex(prefix.findData('Home.Order'))
        assert page.original['discovered_xml_paths'] == ['Id', 'Value[0]', 'Value[1]']

        mode = page.widgets['multiple_mode']
        separator = page.widgets['separator_mode']
        custom = page.widgets['separator_custom']
        missing = page.widgets['missing_value_mode']
        missing_custom = page.widgets['missing_value_custom']
        assert not separator.isEnabled()
        assert not custom.isEnabled()
        assert not missing_custom.isEnabled()
        mode.setCurrentIndex(mode.findData('join'))
        assert separator.isEnabled()
        assert not custom.isEnabled()
        separator.setCurrentIndex(separator.findData('custom'))
        assert custom.isEnabled()
        assert page.original['discovered_xml_paths'] == ['Id', 'Value']
        missing.setCurrentIndex(missing.findData('custom'))
        assert missing_custom.isEnabled()
        missing.setCurrentIndex(missing.findData('empty'))
        assert not missing_custom.isEnabled()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_xml_editor_reopens_saved_common_prefix(tmp_path):
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication(['xml-saved-prefix-test'])
    (tmp_path / 'order.xml').write_text(
        '<Home><Order><Id>001</Id><Value>10</Value></Order></Home>', encoding='utf-8',
    )
    settings = copy.deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(source_directory=str(tmp_path), recursive=False, prefix_to_remove='Home.Order')
    page = SettingsPage('xml_read', settings)
    try:
        refresh_structure(page)
        choice = page.widgets['prefix_to_remove']
        assert choice.currentData() == 'Home.Order'
        assert page.original['discovered_xml_paths'] == ['Id', 'Value']
        choice.setCurrentIndex(0)
        assert choice.currentData() == ''
        assert page.original['discovered_xml_paths'] == ['Home.Order.Id', 'Home.Order.Value']
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
