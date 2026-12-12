"""Explicit terminal levels and readable, traceable checkpoint balances."""
from __future__ import annotations
import os
from pathlib import Path
import threading
import pytest

@pytest.mark.parametrize("line,level", [
    ("12:34:56  [INFO] CSV-Datei geladen: Keine_Fehler.csv; Zeilen: 2", "INFO"),
    ("12:34:56  [INFO] [2/3] Fehler korrigieren", "INFO"),
    ("12:34:56  [ERROR] Aufgabe 2: Zugriff verweigert", "ERROR"),
    ("12:34:56  [WARN] Warnung: Keine Übereinstimmung", "WARN"),
    ("12:34:56  CSV-Datei geladen: Keine_Fehler.csv; Zeilen: 2", "INFO"),
    ("12:34:56  01 - Fehlerbericht.xlsx", "INFO"),
    ("12:34:56  [2/3] Fehler korrigieren", "INFO"),
    ("12:34:56  Warnung: Keine Übereinstimmung", "WARN"),
    ("12:34:56  Szenario wurde gestoppt. Fehler: Aufgabe 2 - Zugriff verweigert", "ERROR"),
    ("12:34:56    Bilanz: FEHLER", "ERROR"),
    ("12:34:56  Gesamtbilanz: UNVOLLSTAENDIG", "WARN"),
])
def test_terminal_level_does_not_depend_on_filenames(line, level):
    from app.ui.terminal_tab import ScenarioTerminal
    parsed=ScenarioTerminal._parse_execution_log(line)
    assert parsed is not None and parsed[1] == level
    assert "[INFO]" not in parsed[2] and "[ERROR]" not in parsed[2]

def test_logging_preserves_explicit_levels_in_file_and_string_callback(tmp_path):
    from app.core.run_logging import RunLoggingMixin
    logger=RunLoggingMixin()
    logger.log_messages=[];received=[];logger.progress=received.append
    logger.execution_log_path=tmp_path/"execution.log"
    logger.current_step_warnings=[];logger.warnings=[]
    logger._log("Fehlerbericht.xlsx gespeichert")
    logger._warn("Keine Übereinstimmung")
    logger._log("Aufgabe 3: Zugriff verweigert",level="ERROR")
    assert received==logger.log_messages==logger.execution_log_path.read_text(encoding="utf-8").splitlines()
    assert ["[INFO]" in received[0],"[WARN]" in received[1],"[ERROR]" in received[2]]==[True]*3
    assert all(isinstance(line,str) for line in received)

def _completed_chain(tmp_path):
    from tests.test_record_balance_7102 import csv,env,excel
    from tests.test_record_balance_details_7102 import filter_task,reimport,dedup_task
    source=tmp_path/"source.csv";source.write_text("ID\nA\nA\nB\nC\n",encoding="utf-8")
    checkpoint=tmp_path/"checkpoint.xlsx"
    steps=[csv("source",source,["ID"]),filter_task("filtered","source","not_equals","C"),
           excel("checkpoint",checkpoint,{"source":"filtered"},[("source","Data",["ID"])]),
           reimport("reload",checkpoint,"Data",["ID"]),dedup_task("unique","reload",keep="last"),
           excel("result",tmp_path/"result.xlsx",{"source":"unique"},[("source","Result",["ID"])])]
    runner=env(tmp_path,steps,"terminal_usability")
    try:return runner.run()
    finally:runner.close()

def test_prior_exclusions_and_scope_are_explained_without_changing_counts(tmp_path):
    run=_completed_chain(tmp_path)
    assert run["datensatzbilanz"]["status"]=="OK"
    assert run["datensatzbilanz"]["total"]==dict(source_rows=4,included=2,excluded=2,unexplained=0,unexpected=0)
    prior=[line for line in run["log"] if "Bereits in Vorstufen ausgeschlossen:" in line]
    assert len(prior)==1 and prior[0].endswith("1")
    assert any("nicht die fachliche Richtigkeit" in line for line in run["log"])
    assert run["datensatzbilanz"]["final_outputs"]==[dict(file=str(tmp_path/"result.xlsx"),sheet="Result")]

def test_same_basename_sources_are_distinguishable_in_details(tmp_path):
    from tests.test_record_balance_7102 import csv,env,excel
    paths=[tmp_path/name/"common.csv" for name in ("left","right")]
    for path in paths:
        path.parent.mkdir();path.write_text("ID\nA\nB\n",encoding="utf-8")
    append=dict(id="append",name="Append",type="append_tables",output="combined",
                inputs={"source_1":"left","source_2":"right"},
                settings={"column_structure_mode":"flexible","empty_table_action":"skip"})
    steps=[csv("left",paths[0],["ID"]),csv("right",paths[1],["ID"]),append,
           excel("result",tmp_path/"result.xlsx",{"source":"combined"},[("source","Result",["ID"])])]
    runner=env(tmp_path,steps,"source_labels")
    try:run=runner.run()
    finally:runner.close()
    report=run["datensatzbilanz"]["exports"][0]
    assert report["source_rows"]==report["included"]==4
    assert len(report["source_labels"])==2
    assert all(str(path) in report["source_labels"] for path in paths)

def test_cancelled_scenario_has_scenario_reason_and_existing_export_scope(tmp_path):
    from tests.test_record_balance_7102 import csv,env,excel
    source=tmp_path/"source.csv";source.write_text("ID\nA\nB\n",encoding="utf-8")
    steps=[csv("source",source,["ID"]),
           excel("first",tmp_path/"checkpoint.xlsx",{"source":"source"},[("source","Data",["ID"])]),
           excel("second",tmp_path/"result.xlsx",{"source":"source"},[("source","Result",["ID"])])]
    runner=env(tmp_path,steps,"incomplete_reason")
    cancelled=threading.Event()
    runner.cancel_check=cancelled.is_set
    runner.step_changed=lambda index,status:cancelled.set() if index==1 and status=="success" else None
    try:run=runner.run()
    finally:
        previous=set(threading.enumerate());runner.close()
        for thread in set(threading.enumerate())-previous:
            if thread.name=="ReportFlow-Cancel-Cleanup":thread.join(5)
    assert run["status"]=="cancelled" and run["datensatzbilanz"]["status"]=="UNVOLLSTAENDIG"
    details="\n".join(run["datensatzbilanz"]["details"])
    assert "Aufgabe 0" not in details and "Szenario nicht vollständig beendet (0)" not in details
    assert "Szenario: Szenario nicht vollständig beendet" in details
    assert any("Im bisherigen Export berücksichtigt" in line for line in run["log"])

@pytest.mark.parametrize("style_name",["Windowsvista","Windows","Fusion"])
def test_balance_numeric_column_fits_960_and_live_details_restore(tmp_path,style_name):
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    from PySide6.QtCore import QCoreApplication,QEvent
    from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QTextCursor
    from PySide6.QtWidgets import QApplication,QDialog,QVBoxLayout,QStyleFactory
    from app.ui.terminal_tab import ScenarioTerminal
    from app.qt_callback_guard import capture_qt_callback_exceptions
    app=QApplication.instance() or QApplication(["balance-visibility"])
    styles={name.casefold():name for name in QStyleFactory.keys()}
    if style_name.casefold() not in styles:pytest.skip("Style unavailable")
    original_style=app.style().objectName()
    font_id = -1
    if not QFontInfo(QFont("Consolas", 10)).family():
        # The Windows offscreen plugin has no native font database. Load the
        # same installed font used by the real application into this process.
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/consola.ttf"
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
        if not QFontInfo(QFont("Consolas", 10)).family():
            pytest.skip("No font engine for the terminal's native Consolas metrics")
    run=_completed_chain(tmp_path)
    dialog=QDialog();dialog.resize(960,600)
    layout=QVBoxLayout(dialog);terminal=ScenarioTerminal();layout.addWidget(terminal)
    try:
        app.setStyle(styles[style_name.casefold()])
        with capture_qt_callback_exceptions() as errors:
            dialog.show();app.processEvents()
            terminal.append_execution_start(run["scenario_name"],run["id"],run["started_at"])
            terminal.auto_refresh.setChecked(True)
            for line in run["log"]:terminal.append_execution_log(line)
            terminal.append_execution_result(run);app.processEvents()
            text=terminal.log.toPlainText()
            assert text.rfind("Gesamtbilanz: OK")>text.rfind("Ausführung erfolgreich abgeschlossen")
            cursor=terminal.log.document().find("Im Endergebnis berücksichtigt:")
            assert not cursor.isNull()
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
            terminal.log.horizontalScrollBar().setValue(0)
            assert terminal.log.cursorRect(cursor).right()<terminal.log.viewport().width(), {"rect":terminal.log.cursorRect(cursor).getRect(),"font":terminal.log.font().toString(),"document_font":terminal.log.document().defaultFont().toString(),"block":cursor.block().text()}
            assert not dialog.grab().isNull()
            terminal.show_run_details(run,{"success":"Erfolgreich"})
            assert "DATENSATZBILANZ - DETAILS" in terminal.log.toPlainText()
            terminal.show_live_session()
            assert terminal.log.toPlainText()==text
        assert not errors
    finally:
        dialog.close();dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents()
        app.setStyle(original_style)
        if font_id >= 0:
            QFontDatabase.removeApplicationFont(font_id)
