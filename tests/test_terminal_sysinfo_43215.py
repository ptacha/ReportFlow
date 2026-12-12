from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository

ROOT = Path(__file__).resolve().parents[1]


class TerminalAndSysInfo43215Tests(unittest.TestCase):
    def _environment(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return temp, root, paths, ScenarioRepository(paths)

    def test_terminal_and_history_share_one_main_tab_and_scenario_check_dialog_is_not_used(self):
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('self.tabs.addTab(self.history_tab, "Terminal / Verlauf")', source)
        self.assertNotIn('self.tabs.addTab(self.terminal_tab, "Terminal")', source)
        self.assertIn('ExecutionSplitter(Qt.Orientation.Vertical)', source)
        self.assertIn("ScenarioTerminal", source)
        self.assertNotIn("ScenarioCheckDialog", source)

    def test_terminal_is_black_log_only_without_progress_bar(self):
        source = (ROOT / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn("CHECK_BACKGROUND", source)
        self.assertNotIn("SegmentedProgressBar", source)
        self.assertNotIn("self.progress", source)
        self.assertIn('background: {CHECK_BACKGROUND}', source)
        self.assertIn('layout.setContentsMargins(0, 0, 0, 0)', source)
        self.assertIn('TerminalLogView(self)', source)
        self.assertIn('self.log.append_entry', source)
        renderer = (ROOT / "app/ui/terminal_log_view.py").read_text(encoding="utf-8")
        self.assertIn('WrapAtWordBoundaryOrAnywhere', renderer)
        self.assertNotIn('LineWrapMode.NoWrap', source + renderer)
        self.assertNotIn('<pre', source + renderer)
        self.assertNotIn('QLabel("Terminal")', source)
        self.assertNotIn('self.context_label', source)
        self.assertNotIn('self.current_label', source)

    def test_terminal_scenario_check_logs_start_first_and_end_last(self):
        source = (ROOT / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
        start_pos = source.index('f"Start: {datetime.now().strftime')
        thread_pos = source.index('self._thread = QThread(self)', start_pos)
        self.assertLess(start_pos, thread_pos)
        summary_pos = source.index('self._append_check_log(APP_NAME, status, f"{prefix}: {details}")')
        end_pos = source.index('f"Ende: {datetime.now().strftime', summary_pos)
        emit_pos = source.index('self.check_completed.emit', end_pos)
        self.assertLess(summary_pos, end_pos)
        self.assertLess(end_pos, emit_pos)

    def test_locked_scenario_watermark_uses_full_constructor_tab_stack(self):
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn("QStackedLayout", source)
        self.assertIn("QStackedLayout.StackingMode.StackAll", source)
        self.assertIn("tab_stack.addWidget(content_host)", source)
        self.assertIn("tab_stack.addWidget(self.constructor_lock_watermark)", source)

    def test_excel_sysinfo_sheet_has_only_styled_general_metadata(self):
        temp, root, paths, repo = self._environment()
        try:
            source = root / "input.csv"
            output = root / "result.xlsx"
            source.write_text("Code;Wert\n001;A\n", encoding="utf-8")
            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            csv_settings.update({
                "file": str(source),
                "delimiter": ";",
                "discovered_columns": ["Code", "Wert"],
                "selected_columns": ["Code", "Wert"],
            })
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output),
                "overwrite": True,
                "include_run_info": True,
                "sheets": [{
                    "input": "source",
                    "sheet_name": "Daten",
                    "selected_columns": ["Code", "Wert"],
                    "selected_columns_order": ["Code", "Wert"],
                    "rename_columns": {},
                }],
            })
            scenario = {"id": "sysinfo", "name": "SysInfo Test", "options": {}, "steps": [
                {"id": "1", "name": "Quelle", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Code", "Wert"], "settings": csv_settings},
                {"id": "2", "name": "Excel Ausgabe", "type": "excel_export", "inputs": {"source": "a"}, "output": "b", "schema": ["Code", "Wert"], "settings": excel_settings},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="run_sysinfo")
            try:
                result = runner.run()
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")

            workbook = import_openpyxl().load_workbook(output, read_only=False, data_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["Daten", "SysInfo"])
                sheet = workbook["SysInfo"]
                self.assertEqual([sheet.cell(1, 1).value, sheet.cell(1, 2).value], ["Parameter", "Wert"])
                self.assertTrue(sheet.cell(1, 1).font.bold)
                self.assertEqual(sheet.cell(1, 1).alignment.horizontal, "center")
                self.assertEqual(sheet.cell(1, 2).alignment.horizontal, "center")
                self.assertEqual(sheet.cell(2, 1).alignment.horizontal, "left")
                self.assertEqual(sheet.cell(2, 2).alignment.horizontal, "left")
                self.assertEqual(sheet.cell(1, 1).border.left.style, "thin")
                self.assertEqual(sheet.cell(1, 2).border.bottom.style, "thin")

                values = {
                    str(sheet.cell(row, 1).value): sheet.cell(row, 2).value
                    for row in range(2, sheet.max_row + 1)
                }
                branding = __import__("app.branding", fromlist=["APP_NAME", "APP_VERSION"])
                self.assertEqual(values.get("Programm"), branding.APP_NAME)
                self.assertEqual(values.get("Programmversion"), branding.APP_VERSION)
                self.assertNotIn("ReportFlow-Version", values)
                self.assertEqual(values.get("Szenario"), "SysInfo Test")
                self.assertTrue(values.get("Python-Version"))
                self.assertTrue(values.get("Betriebssystem"))
                self.assertTrue(values.get("Systemarchitektur"))
                self.assertTrue(values.get("Computername"))
                self.assertTrue(values.get("Benutzer"))
                self.assertTrue(values.get("Datum und Uhrzeit der Berichtserstellung"))
                self.assertEqual(values.get("Dateiname"), "result.xlsx")
                self.assertEqual(values.get("Ausführungs-ID"), "run_sysinfo")
                self.assertNotIn("Szenariostart", values)
                self.assertNotIn("Szenarioende", values)
                self.assertNotIn("Dauer", values)
                self.assertNotIn("Ausgabeformat", values)
                self.assertNotIn("Excel-Engine", values)
                self.assertNotIn("Lauf-ID", values)
                self.assertNotIn("Run-Prozess", values)
                self.assertNotIn("Originaldateiname", values)
                self.assertNotIn("Excel-Aufgabe", values)
                self.assertNotIn("Warnungen", values)
                self.assertNotIn("Nr.", values)
                self.assertFalse(any(
                    sheet.cell(row, 1).value == "Nr."
                    for row in range(1, sheet.max_row + 1)
                ))
                self.assertEqual(sheet.max_column, 2)
            finally:
                workbook.close()
        finally:
            temp.cleanup()

    def test_sysinfo_name_is_explicit_in_excel_editor(self):
        source = (ROOT / "app/ui/dialogs.py").read_text(encoding="utf-8")
        self.assertIn('_form_group("SysInfo")', source)
        self.assertIn('_check("include_run_info", "SysInfo-Blatt erstellen", True)', source)


if __name__ == "__main__":
    unittest.main()
