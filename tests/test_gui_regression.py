from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

GUI_TESTS_REQUIRED = os.getenv("REPORTFLOW_REQUIRE_GUI_TESTS", "0") == "1"
GUI_IMPORT_ERROR = ""
try:
    from PySide6.QtWidgets import QApplication, QLabel
    HAS_QT = True
except Exception as exc:
    HAS_QT = False
    GUI_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"


class GuiDependencyTests(unittest.TestCase):
    @unittest.skipUnless(GUI_TESTS_REQUIRED, "GUI-Pflichttest nur beim Windows-Build")
    def test_115_gui_dependency_is_available_for_release_build(self):
        self.assertTrue(HAS_QT, f"PySide6/Qt konnte im Release-Build nicht geladen werden: {GUI_IMPORT_ERROR}")


@unittest.skipUnless(HAS_QT, "PySide6 ist in diesem Testsystem nicht installiert")
class GuiRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["reportflow-test"])

    def test_116_task_list_has_only_add_action_below_tasks(self):
        from app.ui.step_chain import StepChainWidget
        chain = StepChainWidget()
        try:
            self.assertFalse(hasattr(chain, "check_button"))
            self.assertFalse(hasattr(chain, "check_requested"))
        finally:
            chain.close()

    def test_117_csv_merge_structure_survives_editor_open_save(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import StepDialog
        settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
        settings.update({"discovered_columns": ["abc", "ABC", "Wert"], "selected_columns": ["abc", "ABC", "Wert"]})
        step = {"id": "step_csv", "name": "CSV Merge", "type": "csv_merge", "inputs": {"source": "files"}, "output": "table", "settings": settings}
        outputs = [{"label": "Dateiliste", "value": "files", "schema": ["Vollständiger Pfad", "Dateiname"]}]
        editor = StepDialog(step, outputs)
        result = editor.value()
        self.assertEqual(result["settings"]["discovered_columns"], ["abc", "ABC", "Wert"])
        self.assertEqual(result["settings"]["selected_columns"], ["abc", "ABC", "Wert"])

    def test_118_replacement_target_column_survives_editor(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import StepDialog
        settings = copy.deepcopy(STEP_TEMPLATES["replace_column_values"])
        settings["rules"] = [{"column": "Status", "old_value": "A", "new_value": "Aktiv", "target_column": "Status_neu"}]
        step = {"id": "step_replace", "name": "Replace", "type": "replace_column_values", "inputs": {"source": "source"}, "output": "out", "settings": settings}
        editor = StepDialog(step, [{"label": "Quelle", "value": "source", "schema": ["Status"]}])
        result = editor.value()
        self.assertEqual(result["settings"]["rules"][0]["target_column"], "Status_neu")

    def test_119_unused_output_is_marked_on_card(self):
        from app.ui.step_chain import StepChainWidget
        chain = StepChainWidget()
        steps = [
            {"id": "1", "name": "Quelle", "type": "file_list", "inputs": {}, "output": "unused", "settings": {}},
        ]
        chain.set_steps(steps, rows_by_id={}, additional_rows_by_id={}, type_categories={"file_list": "Dateien"}, output_labels={}, editable=True)
        card = chain._cards["1"]
        row = card._output_row_widgets[0]
        self.assertEqual(row.toolTip(), "")
        label = getattr(row, "_flow_value_label", None)
        self.assertIsNotNone(label)
        self.assertIn("font-style: italic", label.styleSheet())

    def test_120_resizable_list_handle_has_vertical_cursor(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget
        from app.ui.dialogs import VerticalListResizeHandle
        view = QListWidget()
        handle = VerticalListResizeHandle(view)
        self.assertEqual(handle.cursor().shape(), Qt.CursorShape.SizeVerCursor)

    def test_145_excel_sources_keep_independent_columns(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import StepDialog
        settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
        settings["sheets"] = [
            {"input": "source", "sheet_name": "Links", "selected_columns": ["B"], "selected_columns_order": ["A", "B"], "rename_columns": {"B": "B_neu"}},
            {"input": "sheet_2", "sheet_name": "Rechts", "selected_columns": ["D"], "selected_columns_order": ["C", "D"], "rename_columns": {"D": "D_neu"}},
        ]
        step = {
            "id": "step_excel", "name": "Excel", "type": "excel_export",
            "inputs": {"source": "left", "sheet_2": "right"}, "output": "excel", "settings": settings,
        }
        outputs = [
            {"label": "Linke Tabelle", "value": "left", "schema": ["A", "B"]},
            {"label": "Rechte Tabelle", "value": "right", "schema": ["C", "D"]},
        ]
        editor = StepDialog(step, outputs)
        result = editor.value()
        sheets = result["settings"]["sheets"]
        self.assertEqual(sheets[0]["selected_columns"], ["B"])
        self.assertEqual(sheets[0]["rename_columns"], {"B": "B_neu"})
        self.assertEqual(sheets[1]["selected_columns"], ["D"])
        self.assertEqual(sheets[1]["rename_columns"], {"D": "D_neu"})

    def test_146_excel_source_selector_loads_each_schema_immediately(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import StepDialog
        settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
        settings["sheets"] = [
            {"input": "source", "sheet_name": "Links"},
            {"input": "sheet_2", "sheet_name": "Rechts"},
        ]
        step = {
            "id": "step_excel_live", "name": "Excel", "type": "excel_export",
            "inputs": {"source": "left", "sheet_2": "right"}, "output": "excel", "settings": settings,
        }
        outputs = [
            {"label": "Linke Tabelle", "value": "left", "schema": ["A", "B"]},
            {"label": "Rechte Tabelle", "value": "right", "schema": ["C", "D", "E"]},
        ]
        editor = StepDialog(step, outputs)
        page = editor._settings_pages["excel_export"]
        selector = page.widgets["excel_source_selector"]
        columns = page.widgets["excel_selected_columns"]

        self.assertEqual(selector.count(), 2)
        self.assertEqual(str(selector.itemData(0)), "source")
        self.assertEqual(str(selector.itemData(1)), "sheet_2")
        selector.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(columns.order_values(), ["A", "B"])
        self.assertEqual(columns.values(), ["A", "B"])
        selector.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(columns.order_values(), ["C", "D", "E"])
        self.assertEqual(columns.values(), ["C", "D", "E"])



    def test_147_excel_selector_preserves_explicitly_empty_choice(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import StepDialog

        settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
        settings["sheets"] = [
            {"input": "source", "sheet_name": "Links", "selected_columns": [], "selected_columns_order": ["A", "B"]},
            {"input": "sheet_2", "sheet_name": "Rechts"},
        ]
        step = {"id": "empty_excel", "name": "Excel", "type": "excel_export",
                "inputs": {"source": "left", "sheet_2": "right"}, "output": "excel", "settings": settings}
        outputs = [
            {"label": "Links", "value": "left", "schema": ["A", "B"]},
            {"label": "Rechts", "value": "right", "schema": ["C", "D"]},
        ]
        editor = StepDialog(step, outputs)
        try:
            page = editor._settings_pages["excel_export"]
            selector = page.widgets["excel_source_selector"]
            columns = page.widgets["excel_selected_columns"]
            selector.setCurrentIndex(0)
            self.app.processEvents()
            self.assertEqual(columns.order_values(), ["A", "B"])
            self.assertEqual(columns.values(), [])
            selector.setCurrentIndex(1)
            self.app.processEvents()
            self.assertEqual(columns.order_values(), ["C", "D"])
            self.assertEqual(columns.values(), ["C", "D"])
            selector.setCurrentIndex(0)
            self.app.processEvents()
            self.assertEqual(columns.values(), [])
        finally:
            editor.close()


    def test_154_startup_check_module_is_removed(self):
        root = Path(__file__).resolve().parents[1]
        self.assertFalse((root / "app/ui/startup_screen.py").exists())

    def test_150_excel_changed_source_does_not_restore_old_columns(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import SettingsPage
        settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
        settings["sheets"] = [
            {"input": "source", "sheet_name": "Alt", "selected_columns": ["B"], "selected_columns_order": ["A", "B"], "rename_columns": {"B": "B_neu"}},
        ]
        page = SettingsPage("excel_export", settings)
        page._set_excel_sources([{
            "input_name": "source", "reference": "left", "label": "Links", "columns": ["A", "B"],
        }])
        columns = page.widgets["excel_selected_columns"]
        self.assertEqual(columns.values(), ["B"])

        page._set_excel_sources([{
            "input_name": "source", "reference": "right", "label": "Rechts", "columns": ["C", "D"],
        }])
        self.assertEqual(columns.order_values(), ["C", "D"])
        self.assertEqual(columns.values(), ["C", "D"])
        config = page.excel_source_configs()["source"]
        self.assertEqual(config["rename_columns"], {})


    def test_166_xml_requires_structure_and_source_change_invalidates_it(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import SettingsPage
        settings = copy.deepcopy(STEP_TEMPLATES["xml_read"])
        settings.update({
            "source_directory": "C:/xml-a",
            "discovered_xml_paths": ["root.id"],
        })
        page = SettingsPage("xml_read", settings)
        self.assertTrue(page.requires_structure())
        self.assertTrue(page.structure_ready())
        page.widgets["source_directory"].edit.setText("C:/xml-b")
        self.app.processEvents()
        self.assertFalse(page.structure_ready())

    def test_167_checkable_columns_keep_missing_selected_column_visible(self):
        from app.ui.dialogs import CheckableColumnEditor
        editor = CheckableColumnEditor(["Status"], ["Status"])
        editor.set_available_columns(["ID", "Datum"])
        self.assertIn("Status", editor.values())
        texts = [editor.table.item(row, 0).text() for row in range(editor.table.rowCount())]
        self.assertIn("Status (nicht verfügbar)", texts)


    def test_188_join_missing_key_is_visibly_invalid(self):
        from PySide6.QtWidgets import QComboBox
        from app.ui.dialogs import ERROR_BACKGROUND, JoinKeyTableEditor
        editor = JoinKeyTableEditor()
        editor.set_rows([["Alt_ID", "ID", "", ""]])
        editor.set_combo_options(0, ["Neu_ID"])
        editor.set_combo_options(1, ["ID"])
        host = editor.table.cellWidget(0, 0)
        combo = host.findChild(QComboBox) if host is not None else None
        self.assertIsNotNone(combo)
        self.assertIn("nicht verfügbar", combo.currentText())
        self.assertIn(ERROR_BACKGROUND, combo.styleSheet())

    def test_203_extension_filters_are_displayed_and_saved_with_leading_dots(self):
        from app.task_catalog import STEP_TEMPLATES
        from app.ui.dialogs import ExtensionFilterEditor, StepDialog

        settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
        settings["include_extensions"] = ["csv", "*.TXT"]
        settings["exclude_extensions"] = ["PDF"]
        step = {
            "id": "step_files",
            "name": "Dateiliste",
            "type": "file_list",
            "inputs": {},
            "output": "files",
            "settings": settings,
        }
        editor = StepDialog(step, [])
        try:
            settings_page = editor._settings_pages["file_list"]
            extension_editor = settings_page.widgets["extension_filter"]
            self.assertIsInstance(extension_editor, ExtensionFilterEditor)
            shown = [
                extension_editor.table.item(row, 0).text()
                for row in range(extension_editor._data_row_count())
            ]
            self.assertEqual(shown, [".csv", ".txt", ".pdf"])

            result = editor.value()
            self.assertEqual(result["settings"]["include_extensions"], [".csv", ".txt"])
            self.assertEqual(result["settings"]["exclude_extensions"], [".pdf"])
        finally:
            editor.close()

    def test_202_table_combo_keeps_native_border_and_vertical_margin(self):
        from PySide6.QtWidgets import QComboBox
        from app.ui.dialogs import ERROR_BACKGROUND, FORM_CONTROL_HEIGHT, TABLE_CONTROL_ROW_HEIGHT, JoinKeyTableEditor

        editor = JoinKeyTableEditor()
        try:
            editor.set_rows([["Alt_ID", "ID", "", ""]])
            editor.set_combo_options(0, ["Neu_ID"])
            editor.set_combo_options(1, ["ID"])
            host = editor.table.cellWidget(0, 0)
            combo = host.findChild(QComboBox) if host is not None else None
            self.assertIsNotNone(combo)
            self.assertEqual(combo.minimumHeight(), FORM_CONTROL_HEIGHT)
            self.assertGreaterEqual(editor.table.rowHeight(0), TABLE_CONTROL_ROW_HEIGHT)
            self.assertGreater(editor.table.rowHeight(0), FORM_CONTROL_HEIGHT)

            # Обновление подсветки строки не должно заменять стиль самого ComboBox.
            editor._refresh_actions()
            self.assertIn(ERROR_BACKGROUND, combo.styleSheet())
        finally:
            editor.close()

    def test_189_multisource_missing_key_is_visibly_invalid(self):
        from app.ui.dialogs import ERROR_BACKGROUND, MultiSourceKeyEditor
        editor = MultiSourceKeyEditor([{"source_1": "Alt_ID", "source_2": "ID"}])
        editor.set_sources([
            {"input_name": "source_1", "reference": "a", "label": "A", "columns": ["Neu_ID"]},
            {"input_name": "source_2", "reference": "b", "label": "B", "columns": ["ID"]},
        ])
        item = editor.table.item(0, 0)
        self.assertIsNotNone(item)
        self.assertIn("nicht verfügbar", item.text())
        self.assertEqual(item.background().color().name().lower(), ERROR_BACKGROUND.lower())

    def test_190_calculation_missing_source_column_is_visibly_invalid(self):
        from app.ui.dialogs import ERROR_BACKGROUND, CalculatedColumnsEditor
        editor = CalculatedColumnsEditor([{
            "name": "Summe",
            "rows": [{"kind": "column", "column": "Alt", "operation": ""}],
        }])
        editor.set_columns(["Neu"])
        item = editor.table.item(0, 1)
        self.assertIsNotNone(item)
        self.assertEqual(item.background().color().name().lower(), ERROR_BACKGROUND.lower())
        self.assertEqual(item.toolTip(), "")

    def test_191_excel_row_reorder_keeps_source_specific_input_identity(self):
        from app.ui.dialogs import ExportInputsEditor
        outputs = [
            {"label": "A", "value": "a", "schema": ["A"]},
            {"label": "B", "value": "b", "schema": ["B"]},
        ]
        settings = {
            "sheets": [
                {"input": "source", "sheet_name": "A", "selected_columns": ["A"]},
                {"input": "sheet_2", "sheet_name": "B", "selected_columns": ["B"]},
            ]
        }
        editor = ExportInputsEditor(outputs, {"source": "a", "sheet_2": "b"}, settings)
        editor._move_row(0, 1)
        inputs, sheets = editor.value()
        self.assertEqual(inputs["source"], "a")
        self.assertEqual(inputs["sheet_2"], "b")
        self.assertEqual([item["input"] for item in sheets], ["sheet_2", "source"])

    def test_201_task_card_does_not_repeat_automatic_name(self):
        from app.texts_de import TYPE_LABELS
        from app.ui.step_chain import StepChainWidget
        chain = StepChainWidget()
        label = TYPE_LABELS["csv_merge"]
        steps = [
            {"id": "auto", "name": f"{label} 1", "type": "csv_merge", "inputs": {}, "output": "o1", "settings": {}},
            {"id": "custom", "name": "Kundendaten", "type": "csv_merge", "inputs": {}, "output": "o2", "settings": {}},
        ]
        chain.set_steps(steps, rows_by_id={}, additional_rows_by_id={}, type_categories={"csv_merge": "Datenquellen"}, output_labels={}, editable=True)
        auto_title = chain._cards["auto"].findChild(QLabel, "stepTitle")
        custom_title = chain._cards["custom"].findChild(QLabel, "stepTitle")
        self.assertIsNotNone(auto_title)
        self.assertIsNotNone(custom_title)
        self.assertEqual(auto_title.text(), f"{label} 1")
        self.assertEqual(custom_title.text(), f"{label} - Kundendaten")


    def test_204_extension_filter_add_and_edit_run_inside_table_cell(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLineEdit
        from app.ui.dialogs import (
            ExtensionFilterEditor,
            EXTENSION_INLINE_ROW_HEIGHT,
            FORM_CONTROL_HEIGHT,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )

        editor = ExtensionFilterEditor([], [])
        try:
            editor.resize(760, 360)
            editor.show()
            self.app.processEvents()

            editor._add()
            self.app.processEvents()
            self.assertEqual(editor._data_row_count(), 1)
            self.assertGreaterEqual(editor.table.rowHeight(0), EXTENSION_INLINE_ROW_HEIGHT)
            self.assertGreater(
                editor.table.rowHeight(0),
                FORM_CONTROL_HEIGHT + (TABLE_CONTROL_VERTICAL_MARGIN * 2),
            )

            host = editor.table.cellWidget(0, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "ExtensionInlineEditor")
            self.assertIsNotNone(inline)
            self.assertEqual(inline.minimumHeight(), FORM_CONTROL_HEIGHT)
            self.assertEqual(inline.maximumHeight(), FORM_CONTROL_HEIGHT)
            margins = host.layout().contentsMargins()
            self.assertEqual(margins.left(), TABLE_CONTROL_VERTICAL_MARGIN)
            self.assertEqual(margins.top(), TABLE_CONTROL_VERTICAL_MARGIN)
            self.assertEqual(margins.right(), TABLE_CONTROL_VERTICAL_MARGIN)
            self.assertEqual(margins.bottom(), TABLE_CONTROL_VERTICAL_MARGIN)

            inline.setText("TXT")
            QTest.keyClick(inline, Qt.Key.Key_Return)
            self.app.processEvents()
            self.assertIsNone(editor.table.cellWidget(0, 0))
            item = editor.table.item(0, 0)
            self.assertIsNotNone(item)
            self.assertEqual(item.text(), ".txt")

            editor._edit_row(0)
            self.app.processEvents()
            host = editor.table.cellWidget(0, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "ExtensionInlineEditor")
            self.assertIsNotNone(inline)
            self.assertEqual(inline.text(), ".txt")
            inline.setText("*.PDF")
            QTest.keyClick(inline, Qt.Key.Key_Return)
            self.app.processEvents()

            item = editor.table.item(0, 0)
            self.assertIsNotNone(item)
            self.assertEqual(item.text(), ".pdf")
            self.assertEqual(editor.values(), ([".pdf"], []))
        finally:
            editor.close()

    def test_205_cancelled_empty_extension_row_is_removed(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLineEdit
        from app.ui.dialogs import ExtensionFilterEditor

        editor = ExtensionFilterEditor([], [])
        try:
            editor.resize(760, 360)
            editor.show()
            self.app.processEvents()
            editor._add()
            self.app.processEvents()
            host = editor.table.cellWidget(0, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "ExtensionInlineEditor")
            self.assertIsNotNone(inline)
            QTest.keyClick(inline, Qt.Key.Key_Escape)
            self.app.processEvents()
            self.assertEqual(editor._data_row_count(), 0)
        finally:
            editor.close()

    def test_206_extension_values_commit_the_current_inline_entry(self):
        from PySide6.QtWidgets import QLineEdit
        from app.ui.dialogs import ExtensionFilterEditor

        editor = ExtensionFilterEditor([], [])
        try:
            editor._add()
            host = editor.table.cellWidget(0, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "ExtensionInlineEditor")
            self.assertIsNotNone(inline)
            inline.setText("CSV")
            self.assertEqual(editor.values(), ([".csv"], []))
            self.assertIsNone(editor.table.cellWidget(0, 0))
        finally:
            editor.close()

    def test_207_duplicate_inline_extension_is_not_added(self):
        from unittest.mock import patch
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLineEdit
        from app.ui.dialogs import ExtensionFilterEditor

        editor = ExtensionFilterEditor([".csv"], [])
        try:
            editor.resize(760, 360)
            editor.show()
            self.app.processEvents()
            editor._add()
            self.app.processEvents()
            host = editor.table.cellWidget(1, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "ExtensionInlineEditor")
            self.assertIsNotNone(inline)
            inline.setText("*.CSV")
            with patch("app.ui.dialogs.QMessageBox.information") as information:
                QTest.keyClick(inline, Qt.Key.Key_Return)
                self.app.processEvents()
            information.assert_called_once()
            self.assertEqual(editor._data_row_count(), 1)
            self.assertEqual(editor.values(), ([".csv"], []))
        finally:
            editor.close()

    def test_208_string_list_edit_keeps_plain_column_name(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QLineEdit
        from app.ui.dialogs import StringListEditor

        editor = StringListEditor("Spaltenname", ["Kunde"])
        try:
            editor._edit_row(0)
            self.app.processEvents()
            host = editor.table.cellWidget(0, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "StringListInlineEditor")
            self.assertIsNotNone(inline)
            inline.setText("Betrag Netto")
            QTest.keyClick(inline, Qt.Key.Key_Return)
            self.app.processEvents()
            self.assertEqual(editor.values(), ["Betrag Netto"])
        finally:
            editor.close()



if __name__ == "__main__":
    unittest.main()
