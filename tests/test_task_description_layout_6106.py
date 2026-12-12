from __future__ import annotations

import ast
import copy
import os
from pathlib import Path

import pytest

from app.branding import APP_VERSION
from app.texts_de import TASK_DESCRIPTION_LABEL

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = ROOT / 'app' / 'ui' / 'dialogs.py'


def _method_source(class_name: str, method_name: str) -> str:
    source = DIALOGS.read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == method_name)
    return ast.get_source_segment(source, method) or ''


def test_description_label_and_release_identity():
    assert APP_VERSION == '7.5.1.2'
    assert TASK_DESCRIPTION_LABEL == 'Schrittbeschreibung'
    assert not TASK_DESCRIPTION_LABEL.endswith('.')


def test_description_has_no_placeholder_or_unused_placeholder_constant():
    block = _method_source('StepDialog', '_build_settings_page')
    assert 'self.description_edit.setPlaceholderText(' not in block
    for path in (DIALOGS, ROOT / 'app' / 'texts_de.py'):
        source = path.read_text(encoding='utf-8')
        assert 'TASK_DESCRIPTION_PLACEHOLDER' not in source
        assert 'Zweck dieses Schritts und Besonderheiten beschreiben' not in source


def test_description_follows_settings_inside_the_same_scrolling_content():
    block = _method_source('StepDialog', '_build_settings_page')
    assert 'FlowSection(TASK_DESCRIPTION_LABEL, content)' in block
    assert 'content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)' in block
    settings = block.index('content_layout.addWidget(self._settings_host')
    description = block.index('content_layout.addWidget(self._description_section')
    spacer = block.index('content_layout.addItem(self._settings_bottom_spacer)')
    scroll = block.index('scroll.setWidget(content)')
    assert settings < description < spacer < scroll
    assert 'content_layout.addStretch' not in block[:description]
    assert 'Qt.AlignmentFlag.AlignBottom' not in block


def test_task_specific_fields_do_not_expand_before_the_description():
    settings = _method_source('SettingsPage', '__init__')
    activate = _method_source('StepDialog', '_activate_settings')
    assert 'self.main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)' in settings
    assert 'self._settings_layout.addWidget(settings_page, 0, Qt.AlignmentFlag.AlignTop)' in activate


def test_description_retains_standard_width_fixed_height_and_text():
    block = _method_source('StepDialog', '_build_settings_page')
    assert 'description_host = centered_flow_content(self._description_section)' in block
    assert 'self.description_edit.setFixedHeight(max(100, self.description_edit.fontMetrics().lineSpacing() * 4 + 24))' in block
    assert 'self._description_section.title_divider.label.setWordWrap(True)' in block
    assert 'setFixedWidth' not in block
    assert 'setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)' not in block
    assert 'self.description_edit.load_description(str(self._original.get("description", "") or ""))' in block


@pytest.fixture
def qt_app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6', reason='PySide6 is required to verify actual description-field geometry')
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(['reportflow-description-layout-test'])
    yield app
    for window in app.topLevelWidgets():
        window.close()
    app.processEvents()


def _editor(task_type: str, *, description: str = ''):
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import StepDialog
    step = new_step(task_type, copy.deepcopy(STEP_TEMPLATES[task_type]))
    step['description'] = description
    return StepDialog(step, [])


def _settle(app) -> None:
    # Scrollbar visibility may require a second layout pass.
    for _ in range(4):
        app.processEvents()


def test_all_task_types_keep_description_adjacent_when_window_height_changes(qt_app):
    from PySide6.QtCore import QPoint, Qt
    from app.task_catalog import CREATABLE_TASK_TYPES

    for task_type in CREATABLE_TASK_TYPES:
        editor = _editor(task_type)
        try:
            editor.resize(1200, 1800)
            editor.show()
            _settle(qt_app)
            section = editor._description_section
            content = section.parentWidget()
            layout = content.layout()
            assert layout.alignment() & Qt.AlignmentFlag.AlignTop
            assert layout.indexOf(section) == layout.indexOf(editor._settings_host) + 1
            top_before = section.y()
            gap_before = section.y() - (editor._settings_host.y() + editor._settings_host.height())
            assert 0 <= gap_before <= 8, (task_type, gap_before)
            field = editor.description_edit
            assert field.placeholderText() == ''
            assert field.accessibleName() == TASK_DESCRIPTION_LABEL
            assert abs(field.width() - editor.name_edit.width()) <= 1, task_type
            assert abs(field.mapTo(content, QPoint()).x() - editor.name_edit.mapTo(content, QPoint()).x()) <= 1
            assert field.minimumHeight() == field.maximumHeight()

            editor.resize(1200, 2600)
            _settle(qt_app)
            assert abs(section.y() - top_before) <= 2, (task_type, top_before, section.y())
            gap_after = section.y() - (editor._settings_host.y() + editor._settings_host.height())
            assert 0 <= gap_after <= 8, (task_type, gap_after)
        finally:
            editor.close()
            editor.deleteLater()
            _settle(qt_app)


def test_description_scrolls_with_settings_and_flattens_hard_breaks(qt_app):
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QPlainTextEdit, QScrollArea

    text = 'Erster Absatz\nZweiter Absatz\nПояснение'
    editor = _editor('file_list', description=text)
    editor.resize(1000, 500)
    editor.show()
    _settle(qt_app)
    section = editor._description_section
    content = section.parentWidget()
    scroll = next(s for s in editor.page(editor.PAGE_SETTINGS).findChildren(QScrollArea) if s.widget() is content)
    assert scroll.verticalScrollBar().maximum() > 0
    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
    _settle(qt_app)
    field_rect = QRect(editor.description_edit.mapTo(scroll.viewport(), editor.description_edit.rect().topLeft()), editor.description_edit.size())
    assert scroll.viewport().rect().intersects(field_rect)
    assert editor.description_edit.lineWrapMode() == QPlainTextEdit.LineWrapMode.WidgetWidth
    assert editor.description_edit.toPlainText() == text.replace('\n', ' ')
    assert editor.value()['description'] == text.replace('\n', ' ')


def test_navigation_with_same_task_type_keeps_description_and_top_aligned_layout(qt_app):
    from PySide6.QtCore import Qt
    from app.ui.dialogs import StepDialog

    editor = StepDialog(None, [])
    editor._go_next()
    editor.description_edit.setPlainText('Beschreibung bleibt erhalten')
    section = editor._description_section
    editor._go_back()
    editor._go_next()
    assert editor._description_section is section
    assert section.parentWidget().layout().alignment() & Qt.AlignmentFlag.AlignTop
    assert editor.description_edit.placeholderText() == ''
    assert editor.description_edit.toPlainText() == 'Beschreibung bleibt erhalten'


def test_inline_comment_cap_tracks_rendered_body_geometry_after_resize():
    step_chain = ROOT / 'app' / 'ui' / 'step_chain.py'
    source = step_chain.read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'StepCard')
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == '_update_description_height')
    block = ast.get_source_segment(source, method) or ''
    assert 'current_body_height = int(self.body.height())' in block
    assert 'if self.isVisible() and current_body_height > 0:' in block
    assert 'body_height = current_body_height' in block
    assert 'desired_height = min(' in block
    assert 'body_height,' in block
    assert 'viewport_width if viewport_width > 1 else fallback_width' in block
    assert 'max(1, viewport_width, layout_width, fallback_width)' not in block
    assert 'self.body.installEventFilter(self)' in source
    assert 'watched is self.body' in source
    assert 'event.type() == QEvent.Type.Resize' in source
