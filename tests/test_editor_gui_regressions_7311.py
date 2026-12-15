"""Функциональные проверки редактора в настоящем Qt, без подмены виджетов."""
from __future__ import annotations

import copy
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    yield instance


def wait_for_csv(page, timeout=20, jobs_seen=None):
    from PySide6.QtTest import QTest
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QTest.qWait(10)
        controller = page._csv_structure_controller
        if jobs_seen is not None:
            for job in controller._jobs.values():
                if job not in jobs_seen:
                    jobs_seen.append(job)
        if (not page._csv_structure_token and not page._csv_structure_debounce.isActive()
                and not controller._jobs):
            return
    pytest.fail("CSV child did not finish: " + page.widgets["csv_structure_status"].text())


@pytest.fixture
def gui(app, monkeypatch):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QMessageBox
    from shiboken6 import isValid
    from app.qt_callback_guard import capture_qt_callback_exceptions
    original = {id(widget) for widget in QApplication.topLevelWidgets()}
    messages = []
    def fail_modal(*args, **kwargs):
        messages.append(str(args[2] if len(args) > 2 else kwargs.get("text", "")))
        return QMessageBox.StandardButton.Ok
    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, fail_modal)
    with capture_qt_callback_exceptions() as failures:
        yield app
        for widget in QApplication.topLevelWidgets():
            if id(widget) not in original and isValid(widget):
                widget.hide()
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    assert not failures, "\n".join(failures)
    assert not messages, "Unerwartetes Fenster: " + " | ".join(messages)


def test_fixed_results_prefix_survives_select_delete_cut_undo_and_home(gui):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from app.ui.results_directory_edit import ResultsSubdirectoryEdit
    field = ResultsSubdirectoryEdit(r"results\MeineDateien")
    field.resize(600, 36)
    field.show()
    gui.processEvents()
    field.selectAll()
    QTest.keyClick(field, Qt.Key.Key_Delete)
    assert field.text() == "results\\"
    QTest.keyClicks(field, "Metadaten")
    QTest.keyClick(field, Qt.Key.Key_Home)
    QTest.keyClick(field, Qt.Key.Key_Backspace)
    assert field.text() == r"results\Metadaten"
    field.selectAll()
    field.cut()
    assert field.text() == "results\\"
    field.undo()
    assert field.text() == r"results\Metadaten"
    field.selectAll()
    gui.clipboard().setText("Neu_2")
    field.paste()
    assert field.text() == r"results\Neu_2"
    assert field.subdirectory_name() == "Neu_2"
    assert field._prefix.isVisible() and not field._prefix.isEnabled()


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_csv_detection_failure_is_red_bold_and_success_resets_it(tmp_path, gui, kind):
    from app.ui.dialogs import SettingsPage, PathPicker
    from app.task_catalog import STEP_TEMPLATES
    PathPicker.default_directory = tmp_path
    source = tmp_path / "broken.csv"
    source.write_bytes(b"")
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    settings["file" if kind == "csv_load" else "source_directory"] = str(source if kind == "csv_load" else tmp_path)
    page = SettingsPage(kind, settings)
    page._refresh_structure_automatically(show_messages=False)
    wait_for_csv(page)
    status = page.widgets["csv_structure_status"]
    assert status.property("csvStructureError") is True
    assert status.font().bold() and "#C00000" in status.styleSheet()
    assert not page.structure_ready()
    mode = page.widgets["csv_format_mode"]
    assert mode.isEnabled() and all(button.isEnabled() for button in mode._buttons)
    source.write_text('"Header 1";"Header 2"\n"Wert 1";"Wert 2"\n', encoding="utf-8-sig")
    page._invalidate_structure()
    page._refresh_structure_automatically(show_messages=False)
    wait_for_csv(page)
    assert page.structure_ready()
    assert status.property("csvStructureError") is False
    assert not status.font().bold()
    assert page._discovered_columns == ["Header 1", "Header 2"]


@pytest.mark.parametrize("name", [
    "Import einer CSV-Datei", "Import einer CSV-Datei 2",
    "Import einer CSV-Datei 1 2", "Meine Metadaten 2",
])
def test_type_change_uses_unique_default_name_of_new_type(gui, name):
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.texts_de import TYPE_LABELS
    from app.ui.dialogs import StepDialog
    original = new_step("csv_load", copy.deepcopy(STEP_TEMPLATES["csv_load"]))
    original["name"] = name
    new_base = TYPE_LABELS["csv_merge"]
    dialog = StepDialog(original, [], existing_names=[new_base])
    dialog.back_button.click()
    dialog._type_buttons["csv_merge"].click()
    dialog.next_button.click()
    assert dialog.name_edit.text() == new_base + " 1"
    assert original["name"] == name


def test_duplicating_a_task_copy_advances_its_suffix(tmp_path, gui):
    from app.models import new_step
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Task copy names")
    original = new_step(settings={"source_directory": str(tmp_path)})
    original.update(name="A", description="Description", description_important=True)
    taken = new_step()
    taken["name"] = "a 3"
    scenario["steps"] = [original, taken]
    repository.save_scenario(scenario)

    window = MainWindow(repository, paths)
    window.show()
    window.refresh_scenarios(scenario["id"])
    gui.processEvents()
    source_id = original["id"]
    for row, name in enumerate(("A 1", "A 2", "A 4"), start=1):
        window.duplicate_step_by_id(source_id)
        saved = repository.get_scenario(scenario["id"])["steps"]
        duplicate = saved[row]
        assert duplicate["name"] == name
        assert duplicate["id"] != source_id
        assert duplicate["description"] == saved[0]["description"] == "Description"
        assert duplicate["description_important"] is True
        assert duplicate["settings"] == saved[0]["settings"]
        source_id = duplicate["id"]

    assert [step["name"] for step in saved] == ["A", "A 1", "A 2", "A 4", "a 3"]
    assert len({step["output"] for step in saved}) == len(saved)


@pytest.mark.parametrize(
    "type_selections",
    [("pdf_page_count",), ("ocr_text_search", "pdf_page_count", "ocr_text_search")],
    ids=["same-type", "different-types"],
)
def test_type_selection_replaces_configuration_and_keeps_task_identity(tmp_path, gui, type_selections):
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import StepDialog

    original_type = "pdf_page_count"
    new_type = "ocr_text_search"
    settings = copy.deepcopy(STEP_TEMPLATES[original_type])
    settings.update(source_directory=str(tmp_path), path_column="Eigener Pfad", pdf_include_page_overview=True)
    original = new_step(original_type, settings)
    original.update(
        name="Eigene PDF-Prüfung",
        description="Wichtiger Hinweis zur ursprünglichen Aufgabe",
        description_important=True,
        output="persisted_output_reference",
        inputs={"source": "files"},
        legacy_configuration={"obsolete": True},
    )
    saved = copy.deepcopy(original)
    outputs = [
        {"value": "files", "label": "Dateiliste", "schema": ["Vollständiger Pfad", "Eigener Pfad"]},
        {"value": "rules", "label": "Suchbegriffe", "schema": ["Suchbegriff"]},
    ]
    dialog = StepDialog(original, outputs)
    unchanged = dialog.value()
    assert unchanged["inputs"] == saved["inputs"]
    assert unchanged["settings"]["source_directory"] == str(tmp_path)
    assert unchanged["settings"]["path_column"] == "Eigener Pfad"
    assert unchanged["settings"]["pdf_include_page_overview"] is True
    assert unchanged["description"] == saved["description"]
    assert unchanged["description_important"] is True

    dialog.back_button.click()
    dialog.next_button.click()
    assert dialog.currentId() == StepDialog.PAGE_SETTINGS
    assert dialog.value() == unchanged

    for switch_number, selected_type in enumerate(type_selections):
        dialog.back_button.click()
        dialog._type_buttons[selected_type].click()
        dialog.next_button.click()
        gui.processEvents()
        assert dialog.currentId() == StepDialog.PAGE_SETTINGS

        fresh = StepDialog(None, outputs)
        fresh._type_buttons[selected_type].click()
        fresh.next_button.click()
        expected = fresh.value()
        expected.update(id=saved["id"], output=saved["output"])

        assert dialog.value() == expected
        assert expected["schema_version"] == new_step(selected_type)["schema_version"]
        assert expected["inputs"] == {}
        assert original == saved

        if switch_number == 0 and selected_type == new_type:
            dialog.source_combo.setCurrentIndex(dialog.source_combo.findData("files"))
            dialog.ocr_rules_combo.setCurrentIndex(dialog.ocr_rules_combo.findData("rules"))
            assert dialog.value()["inputs"] == {"source": "files", "rules": "rules"}


def test_pdf_all_five_labels_inside_row_centered_on_real_ticks_no_map_warning(gui):
    from PySide6.QtCore import QPoint, qInstallMessageHandler
    from PySide6.QtWidgets import QLabel, QSlider, QWidget
    from app.pdf_analysis_levels import PDF_DEPTHS
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import SettingsPage
    warnings = []
    previous = qInstallMessageHandler(lambda _kind, _context, message: warnings.append(message))
    try:
        page = SettingsPage("pdf_page_count", copy.deepcopy(STEP_TEMPLATES["pdf_page_count"]))
        page.show()
        slider = page.findChild(QSlider, "pdfAnalysisDepthSlider")
        row = page.findChild(QWidget, "pdfInspectionDepthLabels")
        for width in (800, 1100, 1450, 900):
            page.resize(width, 900)
            gui.processEvents()
            assert slider.width() == row.width()
            labels = row.findChildren(QLabel)
            assert [label.text() for label in labels] == [name for _, name, _ in PDF_DEPTHS]
            for (level, _name, _description), label in zip(PDF_DEPTHS, labels):
                assert label.isVisible()
                assert label.geometry().left() >= -1
                assert label.geometry().right() <= row.width()
                center = row.mapFromGlobal(slider.mapToGlobal(QPoint(slider._tick_x(level), 0))).x()
                assert abs(label.geometry().center().x() - center) <= 2
            for (level, _name, _description), label in zip(PDF_DEPTHS, labels):
                slider.setValue(level)
                gui.processEvents()
                assert label.font().bold()
        assert not any("parent must be in parent hierarchy" in warning for warning in warnings)
    finally:
        qInstallMessageHandler(previous)


def test_rebuilding_cards_hides_old_widgets_before_modal_loop(gui):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog
    from shiboken6 import isValid
    from app.ui.step_chain import StepChainWidget
    from app.models import new_step
    from app.texts_de import TYPE_CATEGORIES
    from app.task_catalog import STEP_TEMPLATES
    chain = StepChainWidget()
    chain.resize(850, 950)
    steps = [new_step(kind, copy.deepcopy(STEP_TEMPLATES[kind])) for kind in
             ("file_list", "csv_load", "csv_merge", "csv_row_export")]
    for index, step in enumerate(steps, 1):
        step["name"] = f"Schritt {index}"
    arguments = dict(rows_by_id={}, additional_rows_by_id={}, type_categories=TYPE_CATEGORIES, output_labels={})
    chain.set_steps(steps, **arguments)
    chain.show()
    gui.processEvents()
    for cycle in range(15):
        old_cards = list(chain._cards.values())
        chain.set_steps(steps, **arguments)
        assert all(not isValid(card) or card.isHidden() for card in old_cards)
        checks = []
        dialog = QDialog(chain)
        def inspect_and_close():
            try:
                boxes = [card.geometry() for card in chain._cards.values()]
                checks.append(all(first.bottom() < second.top() for first, second in zip(boxes, boxes[1:])))
                checks.append(all(not isValid(card) or card.isHidden() for card in old_cards))
            finally:
                dialog.accept()
        QTimer.singleShot(0, inspect_and_close)
        dialog.exec()
        assert checks == [True, True], (cycle, checks)
        dialog.deleteLater()
    assert chain.container.updatesEnabled()


def test_selecting_file_list_builds_checkpoint_then_reads_csv_without_manual_preview(tmp_path, gui):
    import json
    from pathlib import Path
    from app.paths import AppPaths
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.system_columns import FILE_LIST_SCHEMA
    from app.ui.dialogs import StepDialog
    from app.ui.csv_structure_process import CsvStructureController
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    (incoming / "test.csv").write_text('"Header 1";"Header 2"\n"Wert 1";"Wert 2"\n', encoding="utf-8-sig")
    listing = new_step("file_list", {**STEP_TEMPLATES["file_list"], "source_directory": str(incoming)})
    merge = new_step("csv_merge", copy.deepcopy(STEP_TEMPLATES["csv_merge"]))
    scenario = {"id": "editor-auto", "name": "Test", "steps": [listing, merge], "options": {}}
    option = {"value": listing["output"], "label": "Dateiliste", "schema": list(FILE_LIST_SCHEMA),
              "producer_step_id": listing["id"], "producer_step_type": "file_list"}
    context = {"scenario": {**scenario, "steps": [listing]}, "paths": {
        "app_dir": str(paths.app_dir), "data_dir": str(paths.data_dir),
        "scenarios_dir": str(paths.scenarios_dir), "logs_dir": str(paths.logs_dir),
        "portable_mode": paths.portable_mode,
    }}
    json.dumps(context)  # The production host passes plain data into the child.
    editor = StepDialog(merge, [option], tmp_path, paths=paths, csv_structure_context=context)
    page = editor._settings_pages["csv_merge"]
    controller = page._csv_structure_controller
    assert isinstance(controller, CsvStructureController)
    completed = []
    controller.completed.connect(lambda token, result: completed.append(result))
    children = []
    try:
        editor.source_combo.setCurrentIndex(editor.source_combo.findData(listing["output"]))
        wait_for_csv(page, jobs_seen=children)
        assert len(completed) == 1, completed
        assert completed[0]["status"] == "ok", completed
        checkpoint = completed[0]["selected_output_checkpoint"]
        assert Path(checkpoint["checkpoint_database"]).is_file()
        assert checkpoint["checkpoint_table"] and checkpoint["checkpoint_limited"] is False
        selected = page._selected_source_output_option()
        assert selected["checkpoint_database"] == checkpoint["checkpoint_database"]
        assert selected["checkpoint_table"] == checkpoint["checkpoint_table"]
        assert not controller.is_running()
        assert children and all(child.process_pid and child.process_exitcode is not None for child in children)
        assert (completed[0]["files"], completed[0]["records"]) == (1, 2)
        assert completed[0]["preview"]["rows"] == [["Wert 1", "Wert 2"]]
        assert page.structure_ready(), page.widgets["csv_structure_status"].text()
        assert page._discovered_columns == ["Header 1", "Header 2"]
        assert editor.primary_button.isEnabled()
    finally:
        editor.shutdown_background_readers()
        wait_for_csv(page)
        assert not controller.is_running(), "Background preview did not stop"
