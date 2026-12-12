from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION
from app.models import new_scenario
from app.task_catalog import STEP_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
EXCEL_RUNTIME = (ROOT / "app" / "tasks" / "excel_runtime.py").read_text(encoding="utf-8")


def test_release_version_and_configuration_marker():
    assert APP_VERSION == "7.5.1.2"
    assert APP_RELEASE_DATE == "28.11.2026"
    scenario = new_scenario("Test")
    assert scenario["reportflow_version"] == APP_VERSION


def test_excel_display_options_are_not_configuration_anymore():
    template = STEP_TEMPLATES["excel_export"]
    for key in ("freeze_header", "auto_filter", "auto_width", "wrap_text"):
        assert key not in template
    start = DIALOGS.index("    def _build_excel_export(self) -> None:")
    end = DIALOGS.index("    def _sync_excel_rename_options", start)
    block = DIALOGS[start:end]
    assert "Excel-Darstellung" not in block
    assert "Fixierung der Kopfzeile" not in block
    assert "Automatische Spaltenbreite" not in block
    assert 'worksheet.freeze_panes = "A2"' in EXCEL_RUNTIME
    assert "_excel_measure_widths" in EXCEL_RUNTIME
    assert "worksheet.auto_filter.ref" in EXCEL_RUNTIME
    assert 'Alignment(wrap_text=True, vertical="center")' in EXCEL_RUNTIME


def test_direct_dialog_forms_use_vertical_control_alignment_standard():
    # Multi-source key editing is inline; the remaining direct
    # form dialogs still use the shared vertical alignment standard.
    assert DIALOGS.count("form = configure_vertical_form(QFormLayout())") >= 1
    export_start = DIALOGS.index("class ExportInputsEditor(QWidget):")
    export_end = DIALOGS.index("\ndef set_combo(", export_start)
    export_block = DIALOGS[export_start:export_end]
    assert "def _control_host(control: QWidget)" in export_block
    assert "TABLE_CONTROL_VERTICAL_MARGIN" in export_block
