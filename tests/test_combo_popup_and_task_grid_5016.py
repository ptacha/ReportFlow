from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def test_release_identity_5016():
    assert APP_VERSION == "7.5.1.2"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_combo_popup_rows_use_standard_control_height():
    assert "COMBO_POPUP_ITEM_HEIGHT = FORM_CONTROL_HEIGHT" in DIALOGS
    assert "class ComboPopupItemDelegate(QStyledItemDelegate):" in DIALOGS
    assert "size.setHeight(max(size.height(), COMBO_POPUP_ITEM_HEIGHT))" in DIALOGS
    assert "configure_combo_box(self)" in DIALOGS
    assert "standardize_form_controls(self)" in DIALOGS
    assert "for combo in root.findChildren(QComboBox):" in DIALOGS


def test_task_type_selector_uses_original_three_column_plain_text_buttons():
    block = DIALOGS[DIALOGS.index("class TaskTypeButton"):DIALOGS.index("class EditorPageHeader")]
    assert 'super().__init__(label, parent)' in block
    assert 'self.setMinimumHeight(48)' in block
    assert 'self.grid.setColumnStretch(0, 1)' in block
    assert 'self.grid.setColumnStretch(1, 1)' in block
    assert 'self.grid.setColumnStretch(2, 1)' in block
    assert 'row = index // 3' in block
    assert 'column = index % 3' in block
    assert 'self.grid.addWidget(button, row, column)' in block
    button_class = block.split('class TaskTypeSection')[0]
    assert 'title_label' not in button_class
    assert 'description_label' not in button_class
    assert 'detail_divider' not in button_class
    assert 'setBold(True)' not in button_class


def test_selection_dialog_combos_use_shared_popup_behavior():
    assert DIALOGS.count("combo = QComboBox()") == 0
    assert "combo = DeferredPopupComboBox(360)" in DIALOGS
    assert "combo = DeferredPopupComboBox(420)" in DIALOGS
    assert "def _make_result_combo(self) -> QComboBox:\n        combo = DeferredPopupComboBox(420)" in DIALOGS
