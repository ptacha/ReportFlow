from __future__ import annotations

import ast
import copy
import os
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from app.step_description import limit_description
from app.texts_de import TASK_DESCRIPTION_LABEL, TASK_DESCRIPTION_IMPORTANT

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'app/ui/step_chain.py').read_text(encoding='utf-8')
TREE = ast.parse(SOURCE)


def _node(class_name: str, name: str) -> ast.FunctionDef:
    cls = next(n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _source(class_name: str, name: str) -> str:
    return ast.get_source_segment(SOURCE, _node(class_name, name)) or ''


def _function_node(name: str) -> ast.FunctionDef:
    return next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _method(class_name: str, name: str, globals_: dict | None = None):
    """Execute the actual coordinate methods independently of Qt rendering."""
    method = copy.deepcopy(_node(class_name, name))
    method.decorator_list = []
    module = ast.Module(body=[
        ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0),
        method,
    ], type_ignores=[])
    ast.fix_missing_locations(module)
    ns = dict(globals_ or {})
    exec(compile(module, str(ROOT / 'app/ui/step_chain.py'), 'exec'), ns)
    return ns[name]


class Point:
    def __init__(self, x: int, y: int):
        self._x, self._y = x, y

    def y(self) -> int:
        return self._y


class Geometry:
    """Coordinate-only double: not a replacement for the real Qt GUI tests."""
    def __init__(self, y: int, height: int, *, inset: int = 0):
        self.y, self._height, self.inset = y, height, inset

    def height(self) -> int:
        return self._height

    def mapToGlobal(self, point: Point) -> Point:
        return Point(0, self.y + point.y())

    def mapFromGlobal(self, point: Point) -> Point:
        return Point(0, point.y() - self.y)

    def contentsRect(self):
        return SimpleNamespace(top=lambda: self.inset, height=lambda: self._height - 2 * self.inset)


def _coordinate_card(*, description=True, count=3, y=240, height=100):
    card = SimpleNamespace(
        description_block=Geometry(y, height, inset=1) if description else None,
        _input_row_widgets=[Geometry(120, 20), Geometry(144, 20)],
        _output_row_widgets=[Geometry(170 + index * 24, 20) for index in range(count)],
        _row_anchor_y=_method('StepCard', '_row_anchor_y', {'QPoint': Point}),
    )
    for name in ('input_anchor_y', 'output_anchor_y'):
        setattr(card, name, MethodType(_method('StepCard', name, {'QPoint': Point}), card))
    return card


def test_step_description_wording_is_consistent_without_optional_suffix():
    assert TASK_DESCRIPTION_LABEL == 'Schrittbeschreibung'
    assert TASK_DESCRIPTION_IMPORTANT == 'Wichtig'
    assert all(not text.endswith('.') for text in (TASK_DESCRIPTION_LABEL, TASK_DESCRIPTION_IMPORTANT))
    assert 'Beschreibung für das grafische Layout' not in (ROOT / 'app/texts_de.py').read_text(encoding='utf-8')


def test_joined_block_is_conditional_and_follows_action_buttons():
    init = _source('StepCard', '__init__')
    assert init.index('outer.addLayout(actions)') < init.index('self._add_description_block()')
    call_guard = next(
        node for node in ast.walk(_node('StepCard', '__init__'))
        if isinstance(node, ast.If) and any(
            isinstance(part, ast.Call) and isinstance(part.func, ast.Attribute)
            and part.func.attr == '_add_description_block'
            for part in ast.walk(node)
        )
    )
    assert ast.unparse(call_guard.test) == 'self._description.strip()'
    assert 'self._card_layout = QVBoxLayout(self)' in init
    assert 'self._card_layout.setSpacing(0)' in init
    assert 'self._card_layout.setContentsMargins(0, 0, 0, 0)' in init
    assert 'self._card_layout.addWidget(self.body)' in init
    assert 'self._card_layout.addWidget(block)' in _source('StepCard', '_add_description_block')


def test_inline_text_is_plain_selectable_wrapped_and_not_height_limited():
    block = _source('StepCard', '_add_description_block')
    assert 'text.setTextFormat(Qt.TextFormat.PlainText)' in block
    assert 'text.setText(self._description)' in block
    assert 'text.setWordWrap(True)' in block
    assert 'TextSelectableByMouse' in block and 'TextSelectableByKeyboard' in block
    assert 'policy.setHeightForWidth(False)' in block
    for forbidden in ('setFixedHeight(', 'setMaximumHeight(', 'setHtml(', 'QTextBrowser', 'setToolTip(', 'setOpenExternalLinks(', '[:'):
        assert forbidden not in block


def test_output_anchors_stay_on_result_rows_with_or_without_description():
    target = Geometry(50, 600)
    expected = [130, 154, 178]
    for description in (False, True):
        card = _coordinate_card(description=description)
        assert [card.output_anchor_y(i, target) for i in range(3)] == expected


def test_output_anchor_indices_are_clamped_to_result_rows():
    card = _coordinate_card(count=3)
    target = Geometry(0, 600)
    assert card.output_anchor_y(-99, target) == card.output_anchor_y(0, target)
    assert card.output_anchor_y(999, target) == card.output_anchor_y(2, target)


def test_incoming_anchors_do_not_move_into_description():
    for description in (False, True):
        card = _coordinate_card(description=description)
        assert [card.input_anchor_y(i, Geometry(50, 600)) for i in range(2)] == [80, 104]


def test_description_reposition_or_resize_does_not_move_output_anchor():
    card = _coordinate_card(count=2)
    target = Geometry(50, 600)
    before = card.output_anchor_y(0, target)
    card.description_block.y += 123
    card.description_block._height += 60
    assert card.output_anchor_y(0, target) == before
    target.y += 38
    assert card.output_anchor_y(0, target) == before - 38


def test_dependency_rail_and_unused_marks_use_stable_result_row_anchors():
    producer = _coordinate_card(description=True, count=3)
    consumer = _coordinate_card(description=False, count=1)
    rail = Geometry(60, 1000)
    rail._cards = {'producer': producer, 'consumer': consumer}
    edge = {'producer_id': 'producer', 'consumer_id': 'consumer', 'producer_output_index': 1, 'consumer_input_index': 0}
    edge_y = _method('DependencyRail', '_base_edge_y')(rail, edge)
    assert edge_y == (producer.output_anchor_y(1, rail), consumer.input_anchor_y(0, rail))
    before = edge_y[0]
    producer.description_block.y += 100
    producer.description_block._height += 80
    assert _method('DependencyRail', '_base_edge_y')(rail, edge)[0] == before
    assert _method('DependencyRail', '_unused_y')(rail, {'producer_id': 'producer', 'producer_output_index': 2}) == producer.output_anchor_y(2, rail)


def test_connection_lanes_depend_on_task_order_not_comment_geometry():
    from app.connection_routing import assign_connection_lanes_dynamic

    edges = [
        {'producer_id': 'a', 'consumer_id': 'd', 'output_ref': 'long'},
        {'producer_id': 'a', 'consumer_id': 'b', 'output_ref': 'short-a'},
        {'producer_id': 'b', 'consumer_id': 'c', 'output_ref': 'short-b'},
    ]

    def edge_key(edge):
        return (edge['producer_id'], edge['consumer_id'], edge['output_ref'])

    lane_method = _method(
        'DependencyRail',
        '_calculate_lane_assignment',
        {
            'assign_connection_lanes_dynamic': assign_connection_lanes_dynamic,
            'DEPENDENCY_MIN_LANES': 6,
            'DEPENDENCY_BASE_LANES': 10,
            'DEPENDENCY_MAX_LANES': 15,
        },
    )
    first = SimpleNamespace(_cards={'a': object(), 'b': object(), 'c': object(), 'd': object()}, _edges=edges, _edge_key=edge_key)
    second = SimpleNamespace(_cards={'a': Geometry(0, 100), 'b': Geometry(500, 600), 'c': Geometry(1300, 80), 'd': Geometry(1600, 900)}, _edges=edges, _edge_key=edge_key)
    first_lanes, first_count = lane_method(first)
    second_lanes, second_count = lane_method(second)
    assert first_count == second_count
    assert first_lanes == second_lanes
    assert first_lanes[('a', 'd', 'long')] < first_lanes[('a', 'b', 'short-a')]


def test_path_separators_get_equal_invisible_wrap_opportunities():
    fn_node = _function_node('_flow_text_with_path_breaks')
    module = ast.Module(body=[
        ast.Assign(targets=[ast.Name(id='FLOW_SOFT_BREAK', ctx=ast.Store())], value=ast.Constant(value='\u200b')),
        copy.deepcopy(fn_node),
    ], type_ignores=[])
    ast.fix_missing_locations(module)
    ns = {}
    exec(compile(module, str(ROOT / 'app/ui/step_chain.py'), 'exec'), ns)
    wrap = ns['_flow_text_with_path_breaks']
    assert wrap(r'C:\Ordner\Unterordner\Datei.csv') == 'C:\​Ordner\​Unterordner\​Datei.csv'
    assert wrap('//server/share/folder/file.csv') == '/​/​server/​share/​folder/​file.csv'
    assert wrap('Schritt 2: Tabelle') == 'Schritt 2: Tabelle'


def test_row_count_outputs_keep_path_wrap_opportunities_in_rich_text():
    init = _source('StepCard', '__init__')
    assert 'escape(_flow_text_with_path_breaks(value_text))' in init
    assert 'escape(value_text)} (<b>{row_text} Zeilen</b>)' not in init


def test_relayout_triggers_dependency_rail_repaint_without_i_reader():
    assert 'card.geometry_changed.connect(self._dependency_rail.update)' in _source('StepChainWidget', 'set_steps')
    for name in ('resizeEvent', 'moveEvent'):
        assert 'self.geometry_changed.emit()' in _source('StepCard', name)
    assert 'description_button' not in _source('StepCard', '__init__')


@pytest.fixture
def qt_app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6', reason='Real Qt is required to test inline-description geometry and painting')
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(['reportflow-inline-description-test'])
    yield app
    for widget in app.topLevelWidgets():
        widget.close()
    app.processEvents()


def _card(description='', *, outputs=3):
    from app.ui.step_chain import StepCard
    return StepCard(
        step_id='a', position=1, category='Transformationen', name='Schritt A',
        input_values=['Quelle'], output_values=[f'Ergebnis {i}' for i in range(outputs)],
        output_rows=[None] * outputs, editable=True, can_move_up=False, can_move_down=False,
        description=description,
    )


@pytest.mark.parametrize('text', ['', ' \n\t', None])
def test_real_empty_cards_have_no_description_block(qt_app, text):
    card = _card(text)
    card.show()
    qt_app.processEvents()
    assert card.description_block is None and card.description_label is None
    assert card._card_layout.count() == 1
    for i in range(3):
        assert card.output_anchor_y(i, card) == card._row_anchor_y(card._output_row_widgets, i, card)


def test_real_description_joins_card_at_full_width_after_buttons(qt_app):
    from PySide6.QtCore import QPoint
    card = _card('Zweck des Schritts\nПояснение')
    card.resize(720, card.sizeHint().height())
    card.show()
    qt_app.processEvents()
    block = card.description_block
    assert block.isVisible()
    assert block.geometry().top() == card.body.geometry().bottom() + 1
    assert block.geometry().left() == card.body.geometry().left()
    assert block.width() == card.body.width()
    assert card._card_layout.spacing() == 0
    for index in range(card._actions_layout.count()):
        widget = card._actions_layout.itemAt(index).widget()
        if widget is not None:
            bottom = widget.mapTo(card, QPoint(0, widget.height())).y()
            assert bottom <= block.geometry().top()
    anchors = [card.output_anchor_y(i, card) for i in range(3)]
    assert anchors == sorted(set(anchors))
    assert all(y < block.geometry().top() for y in anchors)
    assert anchors == [card._row_anchor_y(card._output_row_widgets, i, card) for i in range(3)]
    assert card.input_anchor_y(0, card) < block.geometry().top()


def test_real_inline_description_preserves_plain_text_and_click_selects_task(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    text = '<b>Kein HTML</b>\nПроверка & данные\n{DATA_DIR}/test\nhttps://example.invalid'
    card = _card(text)
    card.show()
    qt_app.processEvents()
    label = card.description_label
    assert label.text() == limit_description(text)
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.wordWrap() and label.toolTip() == ''
    assert not label.openExternalLinks()
    assert not (label.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByMouse)
    selected = []
    card.selected.connect(selected.append)
    QTest.mouseClick(label, Qt.MouseButton.LeftButton, pos=label.rect().center())
    assert selected and selected[-1] == 'a'
    assert not hasattr(card, '_description_dialog')
    assert not hasattr(card, 'description_button')


def test_real_long_description_is_capped_to_task_body_and_uses_scroll_as_needed(qt_app):
    from PySide6.QtCore import Qt
    from app.ui.step_chain import StepChainWidget
    text = 'Langer Absatz zur Dokumentation\n' * 60
    chain = StepChainWidget()
    chain.resize(1050, 320)
    steps = [{'id': 'a', 'type': 'file_list', 'name': 'A', 'settings': {}, 'inputs': {}, 'output': 'a_out', 'description': text}]
    chain.set_steps(steps, rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
    chain.show()

    def assert_description_geometry():
        for _ in range(5):
            qt_app.processEvents()
        measured_height, line_count = card._wrapped_description_height(
            label, scroll.viewport().width()
        )
        assert line_count >= 1
        assert label.height() == measured_height
        assert card.description_block.height() <= card.body.height()
        assert scroll.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded

    for _ in range(5):
        qt_app.processEvents()
    card = chain._cards['a']
    label = card.description_label
    scroll = card.description_scroll
    assert label.text() == limit_description(text)
    assert '\n' not in label.text()
    assert_description_geometry()
    wide_height = card.height()
    wide_description_height = card.description_block.height()

    chain.resize(730, 320)
    assert_description_geometry()
    narrow_height = card.height()
    narrow_description_height = card.description_block.height()
    assert narrow_height >= wide_height
    assert narrow_description_height >= wide_description_height

    chain.resize(1050, 320)
    assert_description_geometry()
    assert card.description_block.height() <= narrow_description_height
    assert card.height() <= narrow_height
    assert card.description_block.width() == card.body.width()
    assert chain.horizontalScrollBar().maximum() == 0


def test_real_six_dates_are_flattened_and_do_not_make_comment_taller_than_task_body(qt_app):
    dates = ['01.10.2026', '02.10.2026', '03.10.2026', '04.10.2026', '05.10.2026', '07.10.2026']
    source = '\n'.join(dates) + '\nBericht fertig'
    card = _card(source, outputs=1)
    card.resize(720, card.sizeHint().height())
    card.show()
    for _ in range(5):
        qt_app.processEvents()
    assert card.description_label.text() == limit_description(source)
    assert '\n' not in card.description_label.text()
    assert card.description_block.height() <= card.body.height()
    # Hard line breaks are forbidden now. At this width the flattened text fits
    # without needing an internal vertical scrollbar.
    assert card.description_scroll.verticalScrollBar().maximum() == 0

    short = _card('Test', outputs=1)
    short.resize(720, short.sizeHint().height())
    short.show()
    for _ in range(5):
        qt_app.processEvents()
    assert short.description_block.height() < short.body.height()
    assert short.description_scroll.verticalScrollBar().maximum() == 0



def test_description_height_uses_fresh_text_layout_and_tracks_viewport_width():
    source = _source('StepCard', '_wrapped_description_height') + _source('StepCard', '_update_description_height') + _source('StepCard', '_add_description_block')
    assert 'QTextLayout(' in source
    assert 'text.heightForWidth(available_width)' not in source
    assert 'text.sizeHint().height()' not in _source('StepCard', '_update_description_height')
    assert 'scroll.viewport().installEventFilter(self)' in _source('StepCard', '_add_description_block')
    add_block = _source('StepCard', '_add_description_block')
    assert 'block.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)' in add_block
    assert 'block.setMinimumWidth(0)' in add_block
    assert 'scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)' in add_block
    assert 'scroll.setMinimumWidth(0)' in add_block


@pytest.mark.parametrize(
    'phrase',
    [
        'Monat November 20.01.2026, 2026.07 so und so',
        'месяц ноябрь 20.01.2026, 2026.07 так и сяк',
    ],
)
def test_real_single_visual_line_description_stays_compact(qt_app, phrase):
    short = _card('Test', outputs=1)
    sample = _card(phrase, outputs=1)
    for card in (short, sample):
        card.resize(720, card.sizeHint().height())
        card.show()
    for _ in range(8):
        qt_app.processEvents()

    width = sample.description_scroll.viewport().width()
    measured_height, line_count = sample._wrapped_description_height(sample.description_label, width)
    assert line_count == 1
    assert measured_height >= sample.description_label.fontMetrics().height()
    assert sample.description_label.height() == measured_height
    assert sample.description_block.height() == short.description_block.height()
    assert sample.description_block.height() < sample.body.height()
    assert sample.description_scroll.verticalScrollBar().maximum() == 0


def test_real_description_can_shrink_after_early_or_narrow_wrapping(qt_app):
    phrase = (
        'Monat November 20.01.2026, 2026.07 so und so - zusätzliche Dokumentation '
        'mit weiteren Angaben zur Auswertung'
    )
    card = _card(phrase, outputs=1)
    card.resize(560, card.sizeHint().height())
    card.show()
    for _ in range(8):
        qt_app.processEvents()

    narrow_width = card.description_scroll.viewport().width()
    narrow_measured_height, narrow_line_count = card._wrapped_description_height(
        card.description_label, narrow_width
    )
    narrow_block_height = card.description_block.height()

    card.resize(1050, card.height())
    for _ in range(8):
        qt_app.processEvents()

    wide_width = card.description_scroll.viewport().width()
    wide_measured_height, wide_line_count = card._wrapped_description_height(
        card.description_label, wide_width
    )

    # Font metrics differ slightly between Windows/Qt builds, so a particular
    # sentence is not guaranteed to become exactly one line at a hard-coded
    # widget width. The contract is relative: making the viewport wider must
    # never add visual lines, and whenever wrapping decreases the fixed label
    # and comment block must shrink to the freshly measured text height.
    assert wide_width > narrow_width
    assert wide_line_count <= narrow_line_count
    assert wide_measured_height <= narrow_measured_height
    assert card.description_label.height() == wide_measured_height
    if wide_line_count < narrow_line_count:
        assert card.description_block.height() < narrow_block_height
    else:
        assert card.description_block.height() <= narrow_block_height
    assert card.description_block.height() <= card.body.height()

def test_real_chain_refresh_adds_and_removes_only_the_matching_description(qt_app):
    from app.ui.step_chain import StepChainWidget
    chain = StepChainWidget()
    chain.resize(900, 650)
    first = {'id': 'a', 'type': 'file_list', 'name': 'A', 'settings': {}, 'inputs': {}, 'output': 'a_out'}
    second = {'id': 'b', 'type': 'sort_rows', 'name': 'B', 'settings': {}, 'inputs': {'source': 'a_out'}, 'output': 'b_out'}
    routing_offsets = None
    for text in ('Text A', '', 'Neuer Text A'):
        first['description'] = text
        chain.set_steps([first, second], rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
        chain.show()
        qt_app.processEvents()
        a, b = chain._cards['a'], chain._cards['b']
        assert (a.description_block is not None) == bool(text)
        assert b.description_block is None
        rail = chain._dependency_rail
        edge = rail._edges[0]
        base_y = rail._base_edge_y(edge)
        routed_y = rail._edge_y(edge)
        assert base_y == (a.output_anchor_y(0, rail), b.input_anchor_y(0, rail))
        assert routed_y is not None
        offsets = (routed_y[0] - base_y[0], routed_y[1] - base_y[1])
        if routing_offsets is None:
            routing_offsets = offsets
        else:
            assert offsets == routing_offsets
        assert a._description == text


def test_description_height_depends_on_wrapped_text_not_output_count():
    block = _source('StepCard', '_add_description_block')
    assert '20 + 12 * max(1, len(self._output_row_widgets))' not in block
    assert 'QSizePolicy.Policy.Fixed' in block
    assert 'QScrollArea(block)' in block
    assert 'ScrollBarAsNeeded' in block
    updater = _source('StepCard', '_update_description_height')
    assert 'layout.activate()' in updater
    assert '_wrapped_description_height(text, available_width)' in updater
    assert 'text.heightForWidth(available_width)' not in updater
    assert 'body_height = max(' in updater
    assert 'visible_text_height = min(required_text_height, max_viewport_height)' in updater
    assert 'scroll.setFixedHeight(visible_text_height)' in updater
    assert 'block.setFixedHeight(desired_height)' in updater


def test_description_height_is_recomputed_when_card_width_changes():
    resize = _source('StepCard', 'resizeEvent')
    assert 'self._queue_description_height_update' in resize
