"""Four fixed-width layout controls and the independent unused-results marker."""

from pathlib import Path
import os

import pytest

from app.connection_routing import unconsumed_result_step_ids


ROOT = Path(__file__).resolve().parents[1]


def _edge(producer: str, consumer: str, ref: str) -> dict[str, object]:
    return {"producer_id": producer, "consumer_id": consumer, "output_ref": ref}


def test_tasks_with_any_unconsumed_output_are_unused():
    outputs = {"source": ["main", "rejected"], "other": ["other"], "last": ["last"], "empty": []}
    edges = [_edge("source", "last", "main"), _edge("other", "last", "other")]
    assert unconsumed_result_step_ids(outputs, edges) == {"source", "last"}
    assert unconsumed_result_step_ids(outputs, edges, terminal_step_ids={"last"}) == {"source"}


def test_unconnected_source_is_unused_even_if_its_task_is_not_last():
    outputs = {"source": ["first"], "isolated": ["lonely"], "consumer": ["next"]}
    edges = [_edge("source", "consumer", "first")]
    assert unconsumed_result_step_ids(outputs, edges) == {"isolated", "consumer"}


def test_multi_output_task_with_only_one_connected_result_is_flagged():
    outputs = {"producer": ["main", "excluded"], "consumer": ["result"]}
    edges = [_edge("producer", "consumer", "main")]
    assert unconsumed_result_step_ids(outputs, edges) == {"producer", "consumer"}


def test_all_connected_outputs_or_optional_second_output_absent_are_not_unused():
    outputs = {"dedup": ["unique", "removed"], "main_export": [], "removed_export": []}
    edges = [_edge("dedup", "main_export", "unique"), _edge("dedup", "removed_export", "removed")]
    assert unconsumed_result_step_ids(outputs, edges, terminal_step_ids={"main_export", "removed_export"}) == set()

    outputs["dedup"] = ["unique"]  # Optional duplicates table not configured.
    assert unconsumed_result_step_ids(outputs, edges[:1], terminal_step_ids={"main_export"}) == set()


def test_consumption_is_matched_to_specific_producer_not_just_same_ref():
    outputs = {"first": ["data"], "second": ["data"], "export": []}
    edges = [_edge("first", "export", "data")]
    assert unconsumed_result_step_ids(outputs, edges, terminal_step_ids={"export"}) == {"second"}


def test_control_labels_and_independent_filter_connections_in_source():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    for text in ('"Eingehend"', '"Ausgehend"', '"Nebenlinien"', '"Ungenutzt"'):
        assert f".setText({text})" in source
    assert "LINE_MODE_BAR_WIDTH = STEP_CARD_MIN_WIDTH" in source
    assert "self._line_mode_bar.setFixedWidth(LINE_MODE_BAR_WIDTH)" in source
    assert "self._unused_lines_button.toggled.connect(self._set_unused_highlight_enabled)" in source
    assert "self._line_mode_group.addButton(self._unused_lines_button)" not in source
    assert "unconsumed_result_step_ids(" in source


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Qt required to verify actual card highlights and fixed geometry")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["reportflow-unused-task-test"])
    yield app
    for widget in app.topLevelWidgets():
        widget.close()
    app.processEvents()


def _step(step_id: str, kind: str, output: str, input_ref: str = "") -> dict:
    return {
        "id": step_id,
        "type": kind,
        "name": step_id,
        "settings": {},
        "inputs": {"source": input_ref} if input_ref else {},
        "output": output,
    }


def test_fixed_four_segments_and_independent_filters_at_minimum_and_wide_width(qt_app):
    from app.ui.step_chain import STEP_CARD_MIN_WIDTH, StepChainWidget

    chain = StepChainWidget()
    for width in (chain.minimumWidth(), 1200):
        chain.resize(width, 460)
        chain.show()
        for _ in range(4):
            qt_app.processEvents()
        chain._fit_line_mode_bar_to_column()
        buttons = chain._line_mode_buttons()
        assert len(buttons) == 4
        assert chain._line_mode_bar.width() == STEP_CARD_MIN_WIDTH
        assert sum(button.width() for button in buttons) == STEP_CARD_MIN_WIDTH - 2
        assert max(button.width() for button in buttons) - min(button.width() for button in buttons) <= 1
        assert chain._line_mode_bar.x() >= 0
        assert chain._line_mode_bar.x() + chain._line_mode_bar.width() <= chain._step_column.width()
        for button in buttons:
            assert button.fontMetrics().horizontalAdvance(button.text()) < button.width()

    chain._unused_lines_button.click()
    assert chain.unused_highlight_enabled()
    assert chain.line_highlight_mode() == "incoming"
    chain._dotted_lines_button.click()
    assert chain.inactive_lines_dotted()
    assert chain.unused_highlight_enabled()
    chain._outgoing_lines_button.click()
    assert chain.line_highlight_mode() == "outgoing"
    assert chain.inactive_lines_dotted()
    assert chain.unused_highlight_enabled()


def test_unused_card_marking_is_persistent_across_rebuild_and_does_not_hide_cards(qt_app):
    from app.ui.step_chain import StepChainWidget

    chain = StepChainWidget()
    steps = [
        _step("a", "file_list", "a_data"),
        _step("b", "filter_rows", "b_data", "a_data"),
        _step("c", "file_list", "c_data"),
        _step("export", "excel_export", "", "b_data"),
    ]
    data = dict(rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
    chain.set_steps(steps, **data)
    chain.show()
    qt_app.processEvents()
    assert chain._unused_result_step_ids == {"c"}
    chain._unused_lines_button.click()
    assert chain._cards["c"]._unused_result_highlighted
    assert not chain._cards["a"]._unused_result_highlighted
    assert not chain._cards["b"]._unused_result_highlighted
    assert not chain._cards["export"]._unused_result_highlighted
    assert len(chain._cards) == 4

    chain._outgoing_lines_button.click()
    chain.select_step("c")
    chain.set_steps(steps, **data)
    assert chain._cards["c"]._unused_result_highlighted
    assert chain.unused_highlight_enabled()
    assert chain.line_highlight_mode() == "outgoing"
    chain._unused_lines_button.click()
    assert not any(card._unused_result_highlighted for card in chain._cards.values())


def test_unused_filter_highlights_dedup_card_if_only_one_output_is_connected(qt_app):
    from app.ui.step_chain import StepChainWidget

    source = _step("source", "file_list", "raw")
    dedup = _step("dedup", "deduplicate", "unique", "raw")
    dedup["settings"] = {"deduplication": {"removed_output": "removed"}}
    export = _step("export", "excel_export", "", "unique")
    chain = StepChainWidget()
    chain.set_steps(
        [source, dedup, export], rows_by_id={}, additional_rows_by_id={},
        type_categories={}, output_labels={},
    )
    chain.show()
    qt_app.processEvents()

    edges = chain._dependency_rail._edges
    assert any(edge["producer_id"] == "dedup" and edge["output_ref"] == "unique" for edge in edges)
    assert not any(edge["producer_id"] == "dedup" and edge["output_ref"] == "removed" for edge in edges)
    assert any(
        item["producer_id"] == "dedup" and item["output_ref"] == "removed"
        and item["producer_output_index"] == 1
        for item in chain._dependency_rail._unused_outputs
    )
    assert chain._unused_result_step_ids == {"dedup"}
    assert len(chain._cards["dedup"]._output_row_widgets) == 2
    main_label = chain._cards["dedup"]._output_row_widgets[0]._flow_value_label
    removed_label = chain._cards["dedup"]._output_row_widgets[1]._flow_value_label
    assert "font-style: italic" not in main_label.styleSheet()
    assert "font-style: italic" in removed_label.styleSheet()

    chain._unused_lines_button.click()
    assert chain._cards["dedup"]._unused_result_highlighted
    assert not chain._cards["source"]._unused_result_highlighted
    assert not chain._cards["export"]._unused_result_highlighted

    chain._unused_lines_button.click()
    assert not chain._cards["dedup"]._unused_result_highlighted
    chain.close()


def test_unused_filter_clears_multi_output_highlight_when_second_output_gets_connected(qt_app):
    from app.ui.step_chain import StepChainWidget

    source = _step("source", "file_list", "raw")
    dedup = _step("dedup", "deduplicate", "unique", "raw")
    dedup["settings"] = {"deduplication": {"removed_output": "removed"}}
    export_main = _step("export_main", "excel_export", "", "unique")
    export_removed = _step("export_removed", "csv_row_export", "", "removed")
    data = dict(rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
    chain = StepChainWidget()
    chain.set_steps([source, dedup, export_main], **data)
    chain.show()
    qt_app.processEvents()
    chain._unused_lines_button.click()
    assert chain._cards["dedup"]._unused_result_highlighted

    chain.set_steps([source, dedup, export_main, export_removed], **data)
    qt_app.processEvents()
    assert "dedup" not in chain._unused_result_step_ids
    assert not chain._cards["dedup"]._unused_result_highlighted
    assert not any(item["producer_id"] == "dedup" for item in chain._dependency_rail._unused_outputs)
    chain.close()
