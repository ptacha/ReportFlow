from pathlib import Path

from app.connection_routing import direct_incoming_edge_keys


ROOT = Path(__file__).resolve().parents[1]


def edge(producer: str, consumer: str, ref: str, out_index: int = 0, in_index: int = 0):
    return {
        "producer_id": producer,
        "consumer_id": consumer,
        "output_ref": ref,
        "producer_output_index": out_index,
        "consumer_input_index": in_index,
    }


def test_selected_bottom_task_highlights_only_edges_entering_it_directly():
    edges = [
        edge("1", "3", "a"),
        edge("2", "3", "b"),
        edge("1", "4", "a"),
        edge("2", "4", "b"),
        edge("3", "4", "c"),
    ]
    active = direct_incoming_edge_keys(edges, "4")
    assert active == {
        ("1", "4", "a", 0, 0),
        ("2", "4", "b", 0, 0),
        ("3", "4", "c", 0, 0),
    }
    assert ("1", "3", "a", 0, 0) not in active
    assert ("2", "3", "b", 0, 0) not in active


def test_selected_middle_task_does_not_highlight_its_outgoing_connections():
    edges = [
        edge("1", "3", "a"),
        edge("2", "3", "b"),
        edge("3", "4", "c"),
    ]
    active = direct_incoming_edge_keys(edges, "3")
    assert active == {
        ("1", "3", "a", 0, 0),
        ("2", "3", "b", 0, 0),
    }
    assert ("3", "4", "c", 0, 0) not in active


def test_source_task_with_no_inputs_highlights_no_connections():
    assert direct_incoming_edge_keys([edge("1", "2", "a")], "1") == set()
    assert direct_incoming_edge_keys([edge("1", "2", "a")], "") == set()


def test_duplicate_direct_inputs_remain_individually_highlighted():
    edges = [
        edge("1", "3", "a", 0, 0),
        edge("1", "3", "a", 0, 1),
    ]
    active = direct_incoming_edge_keys(edges, "3")
    assert len(active) == 2
    assert ("1", "3", "a", 0, 0) in active
    assert ("1", "3", "a", 0, 1) in active


def test_dependency_rail_uses_direct_incoming_highlight_helper_without_graph_walk():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    start = source.index("    def _rebuild_active_edges(self) -> None:")
    end = source.index("\n    def _base_edge_y", start)
    block = source[start:end]
    assert "direct_incoming_edge_keys" in block
    assert "direct_outgoing_edge_keys" in block
    assert "while pending" not in block
    assert "ancestors" in block or "descendants" in block


def test_unused_output_marks_do_not_become_active_for_selected_source():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    paint = source[source.index("        for item in self._unused_outputs:"):source.index("\n        painter.end()")]
    assert "producer_id == self._selected_step_id" not in paint
    assert "QPen(color, 1.0" in paint
