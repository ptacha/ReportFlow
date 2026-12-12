from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qt_app():
    pytest.importorskip("PySide6", reason="Real Qt is required for adaptive routing width checks")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication(["reportflow-capacity-test"])


def _nested_graph(edge_count: int):
    # 2*N cards create N strictly nested intervals: 0->last, 1->last-1, ...
    card_count = max(2, edge_count * 2)
    cards = {str(index): object() for index in range(card_count)}
    edges = []
    for index in range(edge_count):
        edges.append(
            {
                "producer_id": str(index),
                "consumer_id": str(card_count - 1 - index),
                "output_ref": f"out-{index}",
                "producer_output_index": 0,
                "consumer_input_index": 0,
                "level": 1,
            }
        )
    return cards, edges


def test_real_rail_keeps_117_px_through_ten_tracks_and_expands_to_fifteen(qt_app):
    from app.ui.step_chain import DEPENDENCY_RAIL_WIDTH, StepChainWidget, dependency_rail_width_for_lanes

    chain = StepChainWidget()
    cards, edges = _nested_graph(10)
    chain._dependency_rail.set_graph(cards=cards, edges=edges, unused_outputs=[], excel_sink_ids=set())
    qt_app.processEvents()
    assert chain._dependency_rail.lane_count() == 10
    assert chain._dependency_rail.width() == DEPENDENCY_RAIL_WIDTH

    cards, edges = _nested_graph(15)
    chain._dependency_rail.set_graph(cards=cards, edges=edges, unused_outputs=[], excel_sink_ids=set())
    qt_app.processEvents()
    assert chain._dependency_rail.lane_count() == 15
    assert chain._dependency_rail.width() == dependency_rail_width_for_lanes(15) == 162


def test_real_task_area_minimum_grows_with_rail_and_reserves_vertical_scrollbar(qt_app):
    from PySide6.QtCore import Qt
    from app.ui.step_chain import STEP_CHAIN_MIN_WIDTH, StepChainWidget

    chain = StepChainWidget()
    base_minimum = chain.minimumWidth()
    assert base_minimum >= STEP_CHAIN_MIN_WIDTH

    cards, edges = _nested_graph(15)
    chain._dependency_rail.set_graph(cards=cards, edges=edges, unused_outputs=[], excel_sink_ids=set())
    qt_app.processEvents()

    assert chain.minimumWidth() == chain._required_minimum_width_for_lanes(15)
    assert chain.minimumWidth() > base_minimum
    assert chain.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def test_real_task_area_minimum_shrinks_again_when_dense_graph_is_removed(qt_app):
    from app.ui.step_chain import DEPENDENCY_RAIL_WIDTH, StepChainWidget

    chain = StepChainWidget()
    cards, edges = _nested_graph(15)
    chain._dependency_rail.set_graph(cards=cards, edges=edges, unused_outputs=[], excel_sink_ids=set())
    qt_app.processEvents()
    dense = chain.minimumWidth()

    chain._dependency_rail.clear_graph()
    qt_app.processEvents()
    assert chain._dependency_rail.lane_count() == 6
    assert chain._dependency_rail.width() == DEPENDENCY_RAIL_WIDTH
    assert chain.minimumWidth() == chain._required_minimum_width_for_lanes(6)
    assert chain.minimumWidth() < dense


def test_real_dense_fifteen_lane_view_keeps_task_card_right_border_inside_viewport(qt_app):
    from PySide6.QtCore import QPoint, Qt
    from app.ui.step_chain import StepChainWidget

    chain = StepChainWidget()
    chain.resize(chain.minimumWidth(), 420)
    chain.set_steps(
        [{"id": "real", "type": "file_list", "name": "A", "settings": {}, "inputs": {}, "output": "real_out"}],
        rows_by_id={},
        additional_rows_by_id={},
        type_categories={"file_list": "Datenquellen"},
        output_labels={},
    )

    class CardStub:
        def __init__(self, index: int):
            self.index = index

        def output_anchor_y(self, _index, _target):
            return 40 + self.index * 4

        def input_anchor_y(self, _index, _target):
            return 44 + self.index * 4

    card_count = 30
    cards = {str(index): CardStub(index) for index in range(card_count)}
    edges = [
        {
            "producer_id": str(index),
            "consumer_id": str(card_count - 1 - index),
            "output_ref": f"out-{index}",
            "producer_output_index": 0,
            "consumer_input_index": 0,
            "level": 1,
        }
        for index in range(15)
    ]
    chain._dependency_rail.set_graph(cards=cards, edges=edges, unused_outputs=[], excel_sink_ids=set())
    chain.resize(chain.minimumWidth(), 420)
    chain.show()
    for _ in range(8):
        qt_app.processEvents()

    card = chain._cards["real"]
    right_edge = card.mapTo(chain.viewport(), QPoint(card.width(), 0)).x()
    assert chain.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert chain.horizontalScrollBar().maximum() == 0
    assert right_edge <= chain.viewport().width()
