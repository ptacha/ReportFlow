import os

import pytest

from app.models import new_step


@pytest.mark.parametrize(("settings", "labels"), [
    ({"ocr_check_text_margins": True, "ocr_check_text_orientation": True}, ["Textrand", "Textausrichtung"]),
    ({"ocr_include_page_text": True, "ocr_check_text_margins": True, "ocr_check_text_orientation": True},
     ["Seitentext", "Textrand", "Textausrichtung"]),
])
def test_ocr_task_card_shows_each_output_and_connects_its_own_row(settings, labels):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from app.ui.step_chain import StepChainWidget

    app = QApplication.instance() or QApplication(["ReportFlow OCR output test"])
    ocr = new_step("ocr_text_search", settings)
    ocr["output"] = "ocr"
    consumers = []
    output_counts = {}
    for index, label in enumerate(labels, start=1):
        reference = f"ocr__{label}"
        consumer = new_step("csv_table_export")
        consumer["inputs"] = {"source": reference}
        consumers.append(consumer)
        output_counts[reference] = index + 10

    chain = StepChainWidget()
    try:
        steps = [ocr, *consumers]
        chain.set_steps(steps, rows_by_id={ocr["id"]: 8}, additional_rows_by_id={ocr["id"]: output_counts},
                        type_categories={}, output_labels={})
        chain.resize(900, 850)
        chain.show()
        app.processEvents()

        card = chain._cards[ocr["id"]]
        assert [row._flow_value_label.text() for row in card._output_row_widgets] == [
            "Ergebnistabelle aus Schritt 1 (<b>8 Zeilen</b>)",
            *(f"{label} (<b>{output_counts[f'ocr__{label}']} Zeilen</b>)" for label in labels),
        ]
        edges, _unused, _sink_ids = chain._build_dependency_graph(steps)
        assert [(edge["output_ref"], edge["producer_output_index"]) for edge in edges] == [
            (f"ocr__{label}", index) for index, label in enumerate(labels, start=1)
        ]
        positions = [card.output_anchor_y(index, chain) for index in range(len(labels) + 1)]
        assert positions == sorted(set(positions))
    finally:
        chain.close()
        chain.deleteLater()
        app.processEvents()
