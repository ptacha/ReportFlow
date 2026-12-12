"""Excel/MDB/XML settings share responsive structure reading and pure snapshots.

Fake-controller tests exercise UI generations without source access. The final
integration tests use the actual default spawned reader, including a synthetic
MDB with known schema; its preview intentionally contains no business records.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import time
from xml.etree import ElementTree as ET
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.excel_compat import preload_openpyxl
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.task_catalog import STEP_TEMPLATES
from app.ui import dialogs
from app.ui.csv_structure_process import StructureController
from app.ui.theme import ERROR_TEXT
from app.xml_structure import XmlStructure, flatten_xml


# Compressed owned synthetic MDB, pinned by MDB_SHA256.
MDB_FIXTURE_DATA = bytes.fromhex('78daeddd7d6c9d551dc0f1df79eed3dbfbd27b9fee76191386344294a0e036082a62ecb6b264756dd7bdc45592b9beaea56f4bdb4d2684152646f94308c6f8062104a3c1bf5c02912826c6978d8009c46802fe21261a1294114d94185f567fe73ccf73dfdb7550b3b67c3f77bdf7dc739ee7f7bcdec1ef9c733b3122fb66fb2607fba6075b3b86665bdbb78b56c9d39389fec3e99f1d78fdc923d36d9f9447ee79eca1f9fbbfb5e597277e746ef3b3affeead18157fef4f3c776fefb8167bbeee87ee323a7fffac8bfaefbf3b5afcd7b0f1c7ea6f5ae9bdf73e6d5d3df6e6bd971f515a76f7cf9b7276ebfc7dc7ddd137fb8fb9ba9abbef1df8f7dfc3357bff9c417873ffbb57fbef4e56bee3f72e6aa0fb4fffacd1787cecd379eddf9f89d1b9acebd7e7dff6ff627456eba61b300000000009687310d4678bc6b1fc60c0626ba173cf971703ce0330100000000c00a34ff4e78e6f7591be4725fa437299289fb85aa36b26f9d64659d78ae9b40e9a226193665ca168bcb4d36565a125a4c6be4427101d79072312a1b52b6c177dbb50d2d51b854d8d050d550d006df36341643850d976b8c4c78207ed536ce1bb746a8b486dd6ad636e43458f55eb986667758751a023dc4ba0d79ddbdea06b7575e71e3a5bd4adb8664f100b756eeaea9da5d3fdedd267b0daab6e14265f56c556f23611b125527d15e86bcec902999d4c7900cc8ac1e6bbbf4e96b9ff4ebcf8cd6ae8f6a8674c9697d0ecba5da03725406a3724676cab8968fe89a1bb43ce5d618d5f793d2a5f513face975dbabc2fbbe5b86edd3edf2677eadad3dadeecde77ea7a83724c230de951da9a3dda3aa5db4915a364a45b3ee7f67a5ad7daa3b5764b931ac746df207b75295b9e94615d73b73bc623b2b1aa7e9f8cb87d9cd5c8fbe5846e61484e35da936e3c31f3f352f74fb3bbef42f7bae753eeed822be89f75eeb62f5f27beb826fe0cbbabeb9bb8ade2f31db64537803dc28d35c71c9f99b4f8f603137eccec5577b776ca7e1eddbd9cb737aebb799b6c8bbb5b33f6b609ef297b6c49bb51fe6205000000d61acf3c99b7afdd26cc3ad62f94ffdbd4dc2f252c9af89a7465ceef8709aea949574dbde4d3c659301f4f5766bea5943829db340dedd4f467a74be2465c02381a25ac36616cd6c4b05fee88d2599b182535cddba5e9ea8593342f5d3a9a2fc98512b1da2d91340100000000566cfeff979c7dcd7995c96e4dfe9fd2b43c55caffb3fa9aad0a557fb8da8463fe0d75260324c2916fbf628d06f1e2a1fdca86c67868bfd495501ae0ce84d3073c59f2987f7aa1f1f8826cd37c7ed6f52bf4cbb168b8db0e521f7503ae33fa187503caa9e27077f54076a6381cbba5acbcb54e9f811dc89ed657db8f11f5502c32faec67ed206de8dec57a28dc75785fcdd66a8f4c4fb7c64c6419f20500000080359effbfe0f2c9eb1317ccff1b34dfb5397cc2f517e822b9a56d62c17901d1fc7653939afbf567ab47e97f439d2c3f53f9ed81aa86c63adf05c8847d0f89fa0d52a75f20af59f480e6fde39a394f68f69fd1bc7f5af3683bfb20afcfe56dcd32239f7753eb2b6bcaf3f16b5ccd5e7d37ecb27f3b957b409f072bd65b78a9f2589b8a4b8dbba9f861ffc48c8c68e9e852663ee4ec34f0d07deed9aee32fba4e2267279157af935c741d3f67e74d94afb3c034f8625bf11b2775daeaf47bb8b71773ae977e16e91f01000000b0aa19f3f7e2f7f70beef7ff6d09dec87f2fdf9fbf32ff72eeabb9ae5c3af78ba6934db734fd23fb83ec58f6fd59ce19000000de25ffafbc0c31e6388d002cefd207f1cdcedc82115a45daec5f7b73ee7797f96e5baec2e7daad12271fb44fdd1d131dbb3bc67ac6ec7fc2d699b072b4e750c744ef60ffd8a77b87c3062f6cd0650f458bbaf5cdc99ec3c313c7877b06870ff5b8ea74587d78ecf8584767b46843a96e70f7ed3d9d1361b55faa1e99ea19ed8d964e96aa6bf7a3316c2cdb60cad6786ef1eeddae26c1b505000000808bcbffcf2c98ff7b7eaab9b56d4e8c47bebf6af3ff39d76ba369f89cfbe686a6e973ae2b4733f039fb5d0a9b6dcfb9ef586892ad850dc5f43e4effbdb8cb20e1ba081e7271c9bf01000000607531e6caf83bdc9adf85f3ff392b000000000038feca89f2ce82f8663cb7d0506ed9f87f59818bbf9a44e3ff856221174d042898682240c18b0bd96846402111179aa2a90185e6b8b02e9a235028c4859668b240c18f0b0d71211f4d1f28a4a2e90385645c688c0b4134a1a0908e0b19ae1a000000002c3f631e8c7fefbb667ca5dfffc79901000000005c328c3d2f3bdfb4e6f9763f00000000006b1be3ff00000000801598ad2e438cb9e5d891b6b57246edf87f03371600000000006b1af93f0000000000e4ff000000000060f533e63b4d5e54cec8d3c160900d7e9a1fcb6fca9fcd0de7aec89d69e21c010000005849d6d97f89da7e3b3c30f2c2c3c7cedef7e86b6df1ab6dbf4d26e4a8ccca09d9234332a5e5717ded7dfea352fbb8595a252bf336684b31e8ad7f9b75c13e11bddaa095a16e90dac7874aa11a8aa13e38dbfc431b227ed586b94ed9a7fb36237b35d4b8f4e99e8e6ae849ad19d1d2517d3df85cbbd43eb69736e02f69033d724c3731ad41875cd00b9c80c492826e931d7a866db8ad52fbd85c0ae72d295cb7f4cb1dba7f037a1a96b08faa590307dea241db35e8052f921e6ea02b0589baa116bb38b74aede3968a035f2470bb0bdaa77bd8a7c1c20b7393d43eb696029a4503ee77c1c6a3508b1eb4315df944f4295a2fe782df056783a782c783af04770523c181607bf0e16053900edecaff31ff52fe27f9efe7bf9eff02bf1d1000000000f036f8aef766fe7c20079f6f928c26b78d61d5794d727b4b552db54bb5d42e6593f8f9f9d25281efb2e5f215b5ca73f9ae94c76aa8adf26bab6c7743be5e55b27c27c2843f59bd5fa6b6caeefdc1172b76b56a2953bb5438633f5fbe54f88ff85587afaef2aaab3cd36e3b12e429fde94d8ac47301aa7fd36257429b12a5f77a568cfef8769d505af72051bca219db605c20db1087bd366cf0b4daab68784ed7d925ed92921d32258332a43740bb8cca8ceb60eb9313d2a5cf135a3f3fcf270600000000808b63cc6010973df7efff714e00000000005856ad973e8831df0d5a8af9ff2bc133e4ff0000000000ac180937737e73f4d82a9f92b7645c2665a3344b52db1a136ef6bd6ddca2cd374aa7fc479b07644486f4f5bdf1629e39e632fe5312ceff2ff60b546daf2b9cb25f74992e72d9db99ff5f3dcd9fe9fc0000000000fcdf31ff1f0000000080b5ef7f908d644e')
MDB_SHA256 = "e8cf4ed168b26c8d688c72c6836a7780340adb6e21f9dfedc614e5f0ef62d8fb"
KINDS = ("excel_load", "mdb_load", "xml_read")
ALL_KINDS = ("csv_load", "csv_merge", *KINDS)


class FakeStructureController(QObject):
    progress = Signal(str, object)
    completed = Signal(str, object)
    idle = Signal()

    def __init__(self, parent=None, *, source_label="CSV", **_kwargs):
        super().__init__(parent)
        self.source_label = source_label
        self.requests = []
        self.overall_timeouts = []
        self.active = None

    def request(self, token, snapshot, *, overall_timeout_seconds=None):
        self.cancel()
        self.active = token
        self.requests.append((token, copy.deepcopy(snapshot)))
        self.overall_timeouts.append(overall_timeout_seconds)

    def cancel(self):
        previous, self.active = self.active, None
        if previous:
            self.completed.emit(previous, {"status": "cancelled"})

    def shutdown(self):
        self.cancel()

    def is_running(self):
        return self.active is not None

    def finish(self, token, result):
        if token == self.active:
            self.active = None
        self.completed.emit(token, copy.deepcopy(result))


def spin(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    QApplication.processEvents()
    return bool(predicate())


@pytest.fixture(scope="module")
def application():
    preload_openpyxl()
    return QApplication.instance() or QApplication(["shared-import-settings-tests"])


def test_task_type_navigation_restarts_existing_import_and_discards_replaced_one(application, monkeypatch, tmp_path):
    from app.models import new_step

    monkeypatch.setattr(dialogs, "CsvStructureController", FakeStructureController)
    source = str(tmp_path / "input.csv")
    saved = new_step("csv_load", {**STEP_TEMPLATES["csv_load"], "file": source})
    editor = dialogs.StepDialog(saved, base_directory=tmp_path)
    try:
        editor.show()
        page = editor._settings_pages["csv_load"]
        controller = page._csv_structure_controller
        assert spin(lambda: len(controller.requests) == 1)

        editor.back_button.click()
        assert not controller.is_running()
        editor.primary_button.click()
        assert editor._settings_pages["csv_load"] is page
        assert spin(lambda: len(controller.requests) == 2)
        assert controller.requests[-1][1]["settings"]["file"] == source

        editor.back_button.click()
        editor._type_buttons["file_list"].click()
        editor.primary_button.click()
        assert list(editor._settings_pages) == ["file_list"]
        assert editor.value()["inputs"] == {}
    finally:
        editor.close()
        editor.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def page_factory(application, monkeypatch, tmp_path):
    monkeypatch.setattr(dialogs, "StructureController", FakeStructureController)
    monkeypatch.setattr(dialogs, "CsvStructureController", FakeStructureController)
    monkeypatch.setattr(dialogs.PathPicker, "default_directory", tmp_path)
    monkeypatch.setattr(dialogs.PathPicker, "app_paths", None)
    pages = []
    def create(kind, **overrides):
        settings = copy.deepcopy(STEP_TEMPLATES[kind])
        key = "source_directory" if kind in {"xml_read", "csv_merge"} else "file"
        suffix = {"excel_load": "book.xlsx", "mdb_load": "people.mdb", "csv_load": "data.csv"}.get(kind)
        settings[key] = str(tmp_path / suffix if suffix else tmp_path)
        settings.update(overrides)
        page = dialogs.SettingsPage(kind, settings)
        page.resize(1000, 900)
        page.show()
        application.processEvents()
        pages.append(page)
        return page
    def modal(*args, **kwargs):
        pytest.fail("Structure errors must use the status card, not a blocking modal")
    monkeypatch.setattr(QMessageBox, "warning", modal)
    with capture_qt_callback_exceptions() as errors:
        yield create
        for page in pages:
            page.shutdown_csv_structure()
            page.close()
            page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()
    assert not errors


def start(page):
    controller = page._csv_structure_controller
    prior = len(controller.requests)
    page._refresh_structure_automatically()
    assert spin(lambda: len(controller.requests) == prior + 1)
    return controller, controller.requests[-1][0]


def xml_contract():
    root = ET.fromstring("<Home><Order><ID>001</ID><Text>Ä</Text></Order></Home>")
    fields, repeats = flatten_xml(root)
    structure = XmlStructure()
    structure.add(root, fields, repeats)
    return structure.to_contract()


def success(kind):
    result = {"status": "ok", "columns": ["ID", "Text"], "raw_columns": ["ID", "Text"],
              "preview": {"columns": ["ID", "Text"], "rows": [["001", "Ä"]]},
              "files": 1, "records": 1, "folders": 1, "errors": [], "warnings": []}
    if kind == "excel_load":
        result.update(sheet_names=["Daten", "Archiv"], selected_sheet="Archiv", sheets=1)
    elif kind == "mdb_load":
        columns = ["ID", "Code", "DisplayName"]
        result.update(discovered_tables={"EmptyPeople": ["ID", "Code"], "People": columns},
                      selected_table="People", columns=columns, raw_columns=columns, tables=2, column_count=5,
                      records=0, preview={"columns": columns, "rows": []})
    elif kind == "xml_read":
        result.update(xml_structure_contract=xml_contract(), xml_structure_checked=True,
                      columns=["Home.Order.ID", "Home.Order.Text"], raw_columns=["Home.Order.ID", "Home.Order.Text"],
                      discovered_xml_paths=["Home.Order.ID", "Home.Order.Text"],
                      preview={"columns": ["Home.Order.ID", "Home.Order.Text"], "rows": [["001", "Ä"]]})
    return result


def poison_source_io(monkeypatch, root):
    root = str(root).casefold()
    calls = []
    for name in ("open", "stat", "exists", "is_file", "is_dir", "resolve", "read_bytes"):
        original = getattr(Path, name)
        def guarded(path, *args, _name=name, _original=original, **kwargs):
            if str(path).casefold().startswith(root):
                calls.append((_name, str(path)))
                raise AssertionError("Source I/O on GUI thread: " + _name)
            return _original(path, *args, **kwargs)
        monkeypatch.setattr(Path, name, guarded)
    def forbidden(*args, **kwargs):
        raise AssertionError("Synchronous source reader called from settings")
    for name in ("open_excel_snapshot", "read_excel_source_snapshot", "inspect_mdb", "read_xml_source"):
        monkeypatch.setattr(dialogs, name, forbidden)
    return calls


@pytest.mark.parametrize("kind", KINDS)
def test_constructor_typing_value_and_snapshot_never_probe_source(page_factory, monkeypatch, kind):
    network = r"\\QA_ONLY_SERVER\Share"
    calls = poison_source_io(monkeypatch, network)
    key = "source_directory" if kind == "xml_read" else "file"
    path = network + {"excel_load": r"\book.xlsx", "mdb_load": r"\people.mdb", "xml_read": r"\documents"}[kind]
    settings = {key: path}
    if kind == "excel_load":
        settings.update(header_mode="no_header", custom_columns=[], automatic_columns=[])
    page = page_factory(kind, **settings)
    picker = page.widgets[key]
    picker.edit.setText(path + "_changed")
    saved = page.value()
    assert saved[key] == path + "_changed"
    picker.edit.setText(path)
    controller, _token = start(page)
    snapshot = controller.requests[-1][1]
    assert snapshot["step_type"] == kind and snapshot["settings"][key] == path
    json.dumps(snapshot, allow_nan=False)
    assert calls == []
    assert controller.source_label == {"excel_load": "Excel", "mdb_load": "MDB", "xml_read": "XML"}[kind]


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_same_card_and_plain_queued_snapshot_have_format_specific_counters(page_factory, kind):
    page = page_factory(kind)
    controller, token = start(page)
    card = page._csv_structure_panel
    assert card.size().width() == 480 and card.size().height() == 320
    snapshot = controller.requests[-1][1]
    assert json.loads(json.dumps(snapshot))["step_type"] == kind
    controller.progress.emit(token, {"phase": "reading", "path": "active-source", "files": 1, "folders": 4,
                                     "records": 7, "sheets": 3, "tables": 2, "column_count": 5, "xml_nodes": 11})
    card._show_busy()
    text = card.counters_label.text()
    if kind == "excel_load":
        assert "Tabellenblätter: 3" in text and "Datensätze: 7" in text
    elif kind == "mdb_load":
        assert "Tabellen: 2" in text and "Spalten: 5" in text and "Datensätze" not in text
    else:
        assert ("XML Dateien: 1" if kind == "xml_read" else "CSV Dateien: 1") in text
    if kind in KINDS:
        assert "CSV" not in card.title_label.text() and "CSV" not in text
    if kind == "xml_read":
        assert "XML Dateien: 1 (max. 25)" in text
        assert controller.overall_timeouts == [15]
        assert "/ 00:15" in card.elapsed_label.text()
    assert abs(card.geometry().center().x() - page.rect().center().x()) <= 1


@pytest.mark.parametrize("kind", KINDS)
def test_cancel_preserves_inputs_ignores_old_result_and_retry_uses_new_generation(page_factory, kind):
    page = page_factory(kind)
    key = "source_directory" if kind == "xml_read" else "file"
    initial = page.widgets[key].text()
    controller, old = start(page)
    page._csv_structure_panel.cancel_button.click()
    assert page.widgets[key].text() == initial and page.isVisible()
    assert page._csv_structure_panel.state == "cancelled" and not controller.is_running()
    controller.finish(old, success(kind))
    assert not page.structure_ready() and page._discovered_columns == []
    page._csv_structure_panel.retry_button.click()
    assert spin(lambda: len(controller.requests) == 2)
    current = controller.requests[-1][0]
    assert current != old and controller.requests[-1][1]["settings"][key] == initial
    controller.finish(current, success(kind))
    assert page.structure_ready() and page._csv_structure_panel.state == "ok"
    assert not page._csv_structure_panel.isVisible()
    assert not page._csv_structure_panel.progress_bar._busy_timer.isActive()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("status", ["error", "timeout"])
def test_error_or_timeout_is_readable_and_retry_recovers_without_modal(page_factory, kind, status):
    page = page_factory(kind)
    controller, token = start(page)
    reason = f"{kind}: Quelle antwortet nicht"
    controller.finish(token, {"status": status, "message": reason})
    card = page._csv_structure_panel
    assert card.state == status and card.isVisible()
    assert ERROR_TEXT in card.phase_label.styleSheet()
    assert card.reason_text.toPlainText() == reason and card.retry_button.isVisible()
    assert not page.structure_ready()
    extended = kind == "xml_read" and status == "timeout"
    expected_label = "Erneut versuchen (bis zu 5 Minuten)" if extended else "Erneut versuchen"
    assert card.retry_button.text() == expected_label
    if extended:
        assert card.retry_button.width() >= card.retry_button.sizeHint().width()
    card.retry_button.click()
    assert spin(lambda: len(controller.requests) == 2)
    initial_timeout = 15 if kind == "xml_read" else None
    assert controller.overall_timeouts == [initial_timeout, 300 if extended else initial_timeout]
    assert ("/ 05:00" in card.elapsed_label.text()) is extended
    assert not card.cancel_button.isHidden()
    controller.finish(controller.requests[-1][0], success(kind))
    assert page.structure_ready() and card.state == "ok" and not card.isVisible()


def test_excel_result_restores_sheet_names_and_selected_sheet_without_requeue(page_factory):
    page = page_factory("excel_load", sheet="Archiv")
    controller, token = start(page)
    controller.finish(token, success("excel_load"))
    choice = page.widgets["sheet"]
    assert [choice.itemData(index) for index in range(choice.count())] == ["Daten", "Archiv"]
    assert choice.currentData() == "Archiv"
    saved = page.value()
    assert saved["sheet"] == "Archiv" and saved["discovered_columns"] == ["ID", "Text"]
    assert saved["discovered_sheets"] == ["Daten", "Archiv"]
    QTest.qWait(300)
    assert len(controller.requests) == 1


def test_mdb_result_populates_all_table_schemas_and_cached_selection_is_pure(page_factory):
    page = page_factory("mdb_load", table="People", selected_columns=["ID"])
    controller, token = start(page)
    controller.finish(token, success("mdb_load"))
    assert page.widgets["table"].currentData() == "People"
    assert page._discovered_columns == ["ID", "Code", "DisplayName"]
    assert page.value()["discovered_tables"] == {"EmptyPeople": ["ID", "Code"], "People": ["ID", "Code", "DisplayName"]}
    choice = page.widgets["table"]
    choice.setCurrentIndex(choice.findData("EmptyPeople"))
    assert page._discovered_columns == ["ID", "Code"] and page.structure_ready()
    assert page.value()["table"] == "EmptyPeople"
    QTest.qWait(300)
    assert len(controller.requests) == 1


def test_xml_result_restores_full_contract_and_applies_saved_prefix(page_factory):
    page = page_factory("xml_read", prefix_to_remove="Home.Order")
    controller, token = start(page)
    controller.finish(token, success("xml_read"))
    prefix = page.widgets["prefix_to_remove"]
    assert prefix.isEnabled() and prefix.findData("Home.Order") >= 0 and prefix.currentData() == "Home.Order"
    assert page._discovered_columns == ["ID", "Text"]
    saved = page.value()
    assert saved["prefix_to_remove"] == "Home.Order" and saved["xml_structure_checked"] is True
    assert saved["xml_structure_contract"]["root_tag"] == "Home"
    assert len(saved["xml_structure_contract"]["keys"]) == 2
    assert saved["discovered_xml_paths"] == ["ID", "Text"]


def test_xml_timeout_transfers_provisional_columns_and_full_retry_clears_the_marker(page_factory):
    page = page_factory("xml_read", prefix_to_remove="Home.Order")
    controller, token = start(page)
    controller.finish(token, {
        "status": "partial",
        "message": "Die Spalten aus 8 eingelesenen XML-Dateien wurden übernommen.",
        "xml_structure_contract": xml_contract(),
        "files": 8,
        "records": 8,
        "accepted_files": 8,
    })
    card = page._csv_structure_panel
    assert card.state == "partial" and card.phase_label.text() == "Teilweise geprüft"
    assert "8 eingelesenen XML-Dateien" in card.reason_text.toPlainText()
    assert card.retry_button.text() == "Erneut versuchen (bis zu 5 Minuten)"
    assert page.structure_ready()
    saved = page.value()
    assert saved["xml_structure_partial"] is True and saved["xml_structure_checked"] is False
    assert saved["discovered_xml_paths"] == ["ID", "Text"]
    assert page.widgets["prefix_to_remove"].currentData() == "Home.Order"
    reopened = page_factory("xml_read", **saved)
    assert reopened.structure_ready()
    assert reopened.value()["discovered_xml_paths"] == ["ID", "Text"]
    assert reopened.widgets["prefix_to_remove"].currentData() == "Home.Order"
    assert "vorläufig" in reopened.widgets["xml_structure_status"].text()

    card.retry_button.click()
    assert spin(lambda: len(controller.requests) == 2)
    assert controller.overall_timeouts == [15, 300]
    assert "XML Dateien: 0 (max. 25)" in card.counters_label.text()
    controller.finish(controller.requests[-1][0], success("xml_read"))
    assert page.structure_ready() and card.state == "ok"
    saved = page.value()
    assert "xml_structure_partial" not in saved and saved["xml_structure_checked"] is True
    assert saved["discovered_xml_paths"] == ["ID", "Text"]


def test_all_rejected_xml_remains_a_checked_usable_diagnostic(page_factory):
    page = page_factory("xml_read")
    controller, token = start(page)
    result = success("xml_read")
    result.update(columns=[], raw_columns=[], discovered_xml_paths=[], xml_structure_contract=XmlStructure().to_contract(),
                  preview={"columns": [], "rows": []}, records=0, accepted=0, rejected=1, errors=["bad.xml: malformed XML"])
    controller.finish(token, result)
    assert page._discovered_columns == [] and page.structure_ready()
    saved = page.value()
    assert saved["xml_structure_checked"] is True and saved["discovered_xml_paths"] == []
    assert saved["xml_structure_contract"]["keys"] == []


@pytest.fixture
def real_pages(application, tmp_path, monkeypatch):
    monkeypatch.setattr(dialogs.PathPicker, "default_directory", tmp_path)
    monkeypatch.setattr(dialogs.PathPicker, "app_paths", None)
    created = []
    def create(kind, **settings):
        page = dialogs.SettingsPage(kind, {**copy.deepcopy(STEP_TEMPLATES[kind]), **settings})
        created.append(page)
        return page
    with capture_qt_callback_exceptions() as errors:
        yield create
        for page in created:
            page.shutdown_csv_structure()
        assert spin(lambda: all(not page._csv_structure_controller._jobs for page in created), 6)
        for page in created:
            page.close()
            page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()
    assert not errors


def actual_read(page):
    assert isinstance(page._csv_structure_controller, StructureController)
    jobs = []
    def terminal():
        for job in page._csv_structure_controller._jobs.values():
            if job not in jobs:
                jobs.append(job)
        return (not page._csv_structure_token and not page._csv_structure_debounce.isActive()
                and not page._csv_structure_controller._jobs)
    page._refresh_structure_automatically()
    assert spin(terminal, 20)
    assert jobs and all(job.process_pid and job.process_pid != os.getpid() and job.process_exitcode is not None for job in jobs)
    assert page._csv_structure_panel.state == "ok", (page._csv_structure_panel.reason_text.toPlainText(), page._csv_structure_snapshot)
    assert page.structure_ready()
    return page._csv_structure_result


@pytest.mark.parametrize("sheet_name", ["Daten", " Daten "])
def test_actual_default_controller_populates_excel_sheets_and_text_preview(real_pages, tmp_path, sheet_name):
    from openpyxl import Workbook
    path = tmp_path / "book.xlsx"
    book = Workbook()
    book.active.title = "Other"
    book.active.append(["Ignored"])
    sheet = book.create_sheet(sheet_name)
    sheet.append(["ID", "Text"])
    sheet.append(["00123", "A;B"])
    book.save(path)
    book.close()
    before = path.read_bytes()
    page = real_pages("excel_load", file=str(path), sheet=sheet_name, all_sheets=False)
    result = actual_read(page)
    assert result["sheet_names"] == ["Other", sheet_name] and result["selected_sheet"] == sheet_name
    assert page.widgets["sheet"].currentData() == sheet_name and page._discovered_columns == ["ID", "Text"]
    assert result["preview"]["rows"] == [["00123", "A;B"]]
    assert (result["files"], result["records"], result["sheets"]) == (1, 1, 1)
    saved = json.loads(json.dumps(page.value()))
    assert saved["sheet"] == sheet_name and saved["discovered_columns"] == ["ID", "Text"]
    reopened = real_pages("excel_load", **saved)
    assert reopened.value()["sheet"] == sheet_name and reopened.value()["discovered_columns"] == ["ID", "Text"]
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "replace_at_same_path, original_sheet",
    [(True, "Alt"), (False, "Alt"), (True, "1")],
    ids=["same-path", "new-path", "same-path-numeric-name"],
)
def test_actual_excel_workbook_replacement_updates_sheet_choices(real_pages, tmp_path, replace_at_same_path, original_sheet):
    from openpyxl import Workbook

    original = tmp_path / "original.xlsx"
    book = Workbook()
    book.active.title = original_sheet
    book.active.append(["Alte Spalte"])
    book.save(original)
    book.close()
    page = real_pages("excel_load", file=str(original), sheet=original_sheet, discovered_sheets=[original_sheet],
                      discovered_columns=["Alte Spalte"])
    target = original if replace_at_same_path else tmp_path / "replacement.xlsx"
    book = Workbook()
    book.active.title = "Neu"
    book.active.append(["Neue Spalte"])
    book.create_sheet("Weiteres Blatt").append(["Andere Spalte"])
    book.save(target)
    book.close()

    choice = page.widgets["sheet"]
    panel = page._csv_structure_panel
    if replace_at_same_path:
        page._refresh_structure_automatically()
        assert spin(lambda: panel.state == "error", 20)
        assert not page.structure_ready()
        assert not page.value().get("discovered_columns")
        assert choice.currentData() == original_sheet and "nicht verfügbar" in choice.currentText()
        assert page.value()["discovered_sheets"] == ["Neu", "Weiteres Blatt"]
        if original_sheet == "1":
            panel.retry_button.click()
            assert page._csv_structure_token
            assert spin(lambda: panel.state == "error" and not page._csv_structure_token, 20)
            assert not page.structure_ready()
            assert choice.currentData() == original_sheet and "nicht verfügbar" in choice.currentText()
        choice.setCurrentIndex(choice.findData("Neu"))
    else:
        picker = page.widgets["file"]
        picker.edit.setText(str(target))
        assert choice.currentData() == ""
        picker.edit.editingFinished.emit()

    assert spin(lambda: panel.state == "ok" and page.structure_ready(), 20)
    assert [choice.itemData(index) for index in range(choice.count())] == ["Neu", "Weiteres Blatt"]
    saved = page.value()
    assert saved["file"] == str(target) and saved["sheet"] == "Neu"
    assert saved["discovered_columns"] == ["Neue Spalte"]


@pytest.mark.parametrize("table,columns", [("People", ["ID", "Code", "DisplayName"]), ("EmptyPeople", ["ID", "Code"])])
def test_actual_default_controller_reads_synthetic_mdb_schema_only(real_pages, tmp_path, table, columns):
    raw = zlib.decompress(MDB_FIXTURE_DATA)
    assert len(raw) == 98304 and hashlib.sha256(raw).hexdigest() == MDB_SHA256
    path = tmp_path / "people.mdb"
    path.write_bytes(raw)
    page = real_pages("mdb_load", file=str(path), table=table)
    result = actual_read(page)
    assert result["discovered_tables"] == {"EmptyPeople": ["ID", "Code"], "People": ["ID", "Code", "DisplayName"]}
    assert page.widgets["table"].currentData() == table and page._discovered_columns == columns
    assert result["columns"] == columns and (result["files"], result["tables"], result["column_count"]) == (1, 2, 5)
    assert result["records"] == 0 and result["preview"] == {"columns": columns, "rows": []}
    saved = json.loads(json.dumps(page.value()))
    assert saved["table"] == table and saved["discovered_columns"] == columns
    reopened = real_pages("mdb_load", **saved)
    assert reopened.value()["table"] == table and reopened.value()["discovered_tables"] == result["discovered_tables"]
    assert path.read_bytes() == raw


def test_actual_default_controller_reads_xml_contract_and_prefix(real_pages, tmp_path):
    path = tmp_path / "data.xml"
    path.write_text("<Home><Order><ID>00123</ID><Text>Ä</Text></Order></Home>", encoding="utf-8")
    before = path.read_bytes()
    page = real_pages("xml_read", source_directory=str(tmp_path), recursive=False, prefix_to_remove="Home.Order")
    result = actual_read(page)
    assert result["files"] == 1 and result["records"] == 1
    assert page._discovered_columns == ["ID", "Text"]
    assert page.value()["prefix_to_remove"] == "Home.Order"
    assert page.value()["xml_structure_checked"] is True
    assert result["preview"]["rows"] == [["00123", "Ä"]]
    saved = json.loads(json.dumps(page.value()))
    assert saved["discovered_xml_paths"] == ["ID", "Text"]
    reopened = real_pages("xml_read", **saved)
    assert reopened.value()["xml_structure_contract"] == saved["xml_structure_contract"]
    assert reopened.value()["prefix_to_remove"] == "Home.Order" and reopened.value()["xml_structure_checked"] is True
    assert path.read_bytes() == before


def test_actual_saved_file_list_xml_prepares_checkpoint_and_schema_without_legacy_signal(application, tmp_path):
    from app.models import new_step
    from app.paths import AppPaths
    from app.system_columns import FILE_LIST_SCHEMA
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    source = incoming / "one.xml"
    source.write_text("<Root><ID>00123</ID><Text>from saved list</Text></Root>", encoding="utf-8")
    before = source.read_bytes()
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    listing = new_step("file_list", {**copy.deepcopy(STEP_TEMPLATES["file_list"]),
                                    "source_directory": str(incoming), "owner_mode": "never",
                                    "include_extensions": [".xml"]})
    xml = new_step("xml_read", {**copy.deepcopy(STEP_TEMPLATES["xml_read"]), "source_directory": "",
                               "prefix_to_remove": "Root"})
    xml["inputs"] = {"source": listing["output"]}
    scenario = {"id": "saved_xml_ui", "name": "Saved list", "steps": [listing], "options": {"parallel_workers": 1}}
    context = {"scenario": scenario, "paths": {"app_dir": str(paths.app_dir), "data_dir": str(paths.data_dir),
               "scenarios_dir": str(paths.scenarios_dir), "logs_dir": str(paths.logs_dir), "portable_mode": True}}
    option = {"value": listing["output"], "label": "Saved file list", "schema": list(FILE_LIST_SCHEMA),
              "producer_step_id": listing["id"], "producer_step_type": "file_list"}
    editor = dialogs.StepDialog(xml, [option], tmp_path, paths=paths, csv_structure_context=context)
    legacy_requests = []
    editor.sourcePreviewRequested.connect(legacy_requests.append)
    try:
        editor.show()
        page = editor._settings_pages["xml_read"]
        assert editor.source_combo.currentData() == listing["output"], editor._output_options
        result = actual_read(page)
        assert legacy_requests == []
        checkpoint = result["selected_output_checkpoint"]
        assert Path(checkpoint["checkpoint_database"]).is_file() and checkpoint["checkpoint_table"]
        assert checkpoint["checkpoint_limited"] is False
        assert page._discovered_columns == ["ID", "Text"]
        assert result["preview"]["rows"] == [["00123", "from saved list"]]
        saved = editor.value()
        assert saved["inputs"] == {"source": listing["output"]}
        assert saved["settings"]["prefix_to_remove"] == "Root" and saved["schema"][:2] == ["ID", "Text"]
        assert source.read_bytes() == before
    finally:
        editor.shutdown_background_readers()
        assert spin(lambda: not editor._settings_pages["xml_read"]._csv_structure_controller._jobs, 6)
        editor.close()
        editor.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()


def test_xml_editor_refreshes_zip_listing_from_current_scenario_revision(application, tmp_path):
    from zipfile import ZipFile

    from app.models import new_step, now_iso
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow

    original = tmp_path / "original"
    current = tmp_path / "current"
    for folder in (original, current):
        folder.mkdir()
        with ZipFile(folder / "archive.zip", "w") as archive:
            archive.writestr("nested/document.pdf", b"non-XML member")
            if folder == current:
                archive.writestr("nested/document.XML", "<Root><Id>00123</Id></Root>")

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Revision der ZIP-Dateiliste")
    files = new_step("zip_content", {**STEP_TEMPLATES["zip_content"], "source_directory": str(original)})
    xml = new_step("xml_read", {**STEP_TEMPLATES["xml_read"], "prefix_to_remove": "Root"})
    xml["inputs"] = {"source": files["output"]}
    scenario["steps"] = [files, xml]
    repository.save_scenario(scenario)
    old_revision = scenario["scenario_revision"]

    runner = ScenarioRunner(repository, paths, scenario)
    try:
        previous = runner.preview(files["id"], full_file_references=True)
        assert previous["status"] == "success" and previous["rows"] == 1, previous
    finally:
        runner.close()
    repository.save_run(scenario["id"], {
        "id": "previous", "started_at": now_iso(), "status": "success",
        "scenario_revision": old_revision, "pipeline_database": previous["pipeline_database"],
        "steps": [{"step_id": files["id"], "checkpoint_table": previous["checkpoint_table"]}],
    })

    window = MainWindow(repository, paths)
    try:
        window.show()
        window.refresh_scenarios(scenario["id"])
        same_revision = window._available_output_options_before(1)[0]
        assert same_revision["checkpoint_table"] == previous["checkpoint_table"]
        assert same_revision["checkpoint_limited"] is False

        scenario["steps"][0]["settings"]["source_directory"] = str(current)
        repository.save_scenario(scenario)
        assert scenario["scenario_revision"] == old_revision + 1
        window.refresh_scenarios(scenario["id"])
        window.edit_step_by_id(xml["id"])
        editor = window._step_editor
        assert editor is not None and editor.source_combo.currentData() == files["output"]
        page = editor._settings_pages["xml_read"]
        result = actual_read(page)
        assert result["preview"] == {"columns": ["Id"], "rows": [["00123"]]}
        assert result["files"] == result["accepted_files"] == 1
        assert result["selected_output_checkpoint"]["checkpoint_database"] != previous["pipeline_database"]
        assert editor.value()["inputs"] == {"source": files["output"]}
    finally:
        if window._step_editor is not None:
            window._cancel_step_editor()
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        application.processEvents()


@pytest.mark.parametrize("cached_sheets", [["Daten", "Other"], []], ids=["known-sheet-list", "saved-sheet-only"])
def test_actual_offline_excel_preserves_saved_sheet_and_known_schema(real_pages, tmp_path, cached_sheets):
    path = tmp_path / "offline_missing.xlsx"
    assert not path.exists()
    page = real_pages("excel_load", file=str(path), sheet="Daten", all_sheets=False,
                      discovered_sheets=cached_sheets, discovered_columns=["ID", "Code"])
    page.show()
    QApplication.processEvents()
    before = json.loads(json.dumps(page.value()))
    choice = page.widgets["sheet"]
    known_choices = [choice.itemData(index) for index in range(choice.count())]
    assert choice.currentData() == "Daten"
    assert before["file"] == str(path) and before["sheet"] == "Daten"
    assert before["discovered_columns"] == ["ID", "Code"] and before["discovered_sheets"] == cached_sheets
    controller = page._csv_structure_controller
    assert isinstance(controller, StructureController)
    completed, jobs = [], []
    controller.completed.connect(lambda token, result: completed.append((token, copy.deepcopy(result))))

    def terminal_error():
        for job in controller._jobs.values():
            if job not in jobs:
                jobs.append(job)
        return (bool(completed) and not page._csv_structure_token
                and not page._csv_structure_debounce.isActive() and not controller._jobs)

    page._refresh_structure_automatically()
    assert spin(terminal_error, 20), "The actual offline reader must return and reap its child"
    assert jobs and all(job.process_pid and job.process_pid != os.getpid()
                        and job.process_exitcode is not None for job in jobs)
    result = completed[-1][1]
    assert result["status"] == "error" and result["sheet_names"] == []
    assert result["selected_sheet"] == "" and "Excel" in result["message"] and str(path) in result["message"]
    card = page._csv_structure_panel
    assert card.state == "error" and card.isVisible()
    assert ERROR_TEXT in card.phase_label.styleSheet()
    assert card.reason_text.toPlainText() == result["message"] and card.retry_button.isVisible()
    assert page.widgets["file"].text() == str(path) and choice.currentData() == "Daten"
    assert [choice.itemData(index) for index in range(choice.count())] == known_choices
    assert page._discovered_columns == ["ID", "Code"]
    after = json.loads(json.dumps(page.value()))
    assert after == before, "Failed refresh must preserve the saved settings and cached schema"
    reopened = real_pages("excel_load", **after)
    assert json.loads(json.dumps(reopened.value())) == before
    assert reopened.widgets["sheet"].currentData() == "Daten"
    assert not path.exists()
