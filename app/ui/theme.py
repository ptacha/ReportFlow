from __future__ import annotations

from pathlib import Path

# Calm, application-defined interaction colors.  They intentionally do not
# follow the Windows accent color so that selection cannot be confused with
# validation errors.
SELECTION_BACKGROUND = "#EAF0F6"
SELECTION_TEXT = "#1F2933"
HOVER_BACKGROUND = "#F4F5F6"
FOCUS_BORDER = "#AEB7C2"
TEXT_SELECTION_BACKGROUND = "#DCE6F0"

# The closed text of a combo must use the same inset as a line edit, even
# when the combo gains/loses focus. Its right-hand arrow has a separate slot.
FIELD_HORIZONTAL_PADDING = 8
COMBO_ARROW_RESERVED_WIDTH = 18
COMBO_POPUP_HORIZONTAL_PADDING = 12
# Absolute Qt stylesheet resource paths work from both sources and PyInstaller.
# The PNG files are explicitly bundled into the Windows EXE's _internal tree.
COMBO_ARROW_ICON_URL = (Path(__file__).resolve().parent / "assets" / "combo_arrow.png").as_posix()
COMBO_ARROW_DISABLED_ICON_URL = (Path(__file__).resolve().parent / "assets" / "combo_arrow_disabled.png").as_posix()

ERROR_BACKGROUND = "#FDEBEC"
ERROR_BORDER = "#B54A52"
ERROR_TEXT = "#8F2F36"
WARNING_BACKGROUND = "#FFF6D8"
WARNING_TEXT = "#8A6A00"
SUCCESS_BACKGROUND = "#EAF6ED"
SUCCESS_TEXT = "#3D744A"

# Disabled controls must look inactive even when a form overrides the native
# palette with a white background. Qt also applies this to disabled children
# of a disabled PathPicker, form group or task panel.
DISABLED_FIELD_STYLE = """
QLineEdit:disabled,
QComboBox:disabled,
QSpinBox:disabled,
QDoubleSpinBox:disabled,
QTextEdit:disabled,
QPlainTextEdit:disabled,
QDateEdit:disabled,
QTimeEdit:disabled,
QDateTimeEdit:disabled {
    background-color: #ECECEC;
    color: #777777;
    border: 1px solid palette(mid);
}
"""

INTERACTION_STYLE = f"""
QTableWidget {{
    selection-background-color: transparent;
    selection-color: palette(text);
    outline: 0;
}}
QTableWidget::item:hover {{
    background-color: transparent;
}}
QTableWidget::item:selected {{
    background-color: transparent;
    color: palette(text);
    outline: none;
    border: none;
}}
QTableWidget::item:selected:active,
QTableWidget::item:selected:!active,
QTableWidget::item:focus {{
    background-color: transparent;
    color: palette(text);
    outline: none;
    border: none;
}}
QListWidget::item:hover,
QTreeWidget::item:hover {{
    background-color: {HOVER_BACKGROUND};
}}
QListWidget::item:selected,
QTreeWidget::item:selected {{
    background-color: {SELECTION_BACKGROUND};
    color: {SELECTION_TEXT};
}}
QLineEdit,
QComboBox,
QSpinBox,
QDoubleSpinBox {{
    selection-background-color: {TEXT_SELECTION_BACKGROUND};
    selection-color: {SELECTION_TEXT};
}}
QLineEdit,
QComboBox {{
    background-color: palette(base);
    border: 1px solid palette(mid);
    border-radius: 0px;
    padding-top: 0px;
    padding-bottom: 0px;
    padding-left: {FIELD_HORIZONTAL_PADDING}px;
    padding-right: {FIELD_HORIZONTAL_PADDING}px;
}}
QComboBox {{
    padding-right: {FIELD_HORIZONTAL_PADDING + COMBO_ARROW_RESERVED_WIDTH}px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: {COMBO_ARROW_RESERVED_WIDTH}px;
    border-left: none;
}}
QComboBox::down-arrow {{
    image: url("{COMBO_ARROW_ICON_URL}");
    width: 12px;
    height: 8px;
}}
QComboBox::down-arrow:disabled {{
    image: url("{COMBO_ARROW_DISABLED_ICON_URL}");
}}
/* Embedded editors must not acquire a second border or their own inset. */
QComboBox QLineEdit,
QComboBox QLineEdit:focus,
QSpinBox QLineEdit,
QSpinBox QLineEdit:focus,
QDoubleSpinBox QLineEdit,
QDoubleSpinBox QLineEdit:focus {{
    border: none;
    padding: 0px;
    background-color: transparent;
}}
QLineEdit:focus,
QComboBox:focus,
QSpinBox:focus,
QDoubleSpinBox:focus {{
    background-color: palette(base);
    border: 1px solid {FOCUS_BORDER};
}}
{DISABLED_FIELD_STYLE}
/* The open popup needs real breathing room on both sides.  This does not
   move the selected value or alter the arrow's reserved slot. */
QComboBox QAbstractItemView::item {{
    padding-left: {COMBO_POPUP_HORIZONTAL_PADDING}px;
    padding-right: {COMBO_POPUP_HORIZONTAL_PADDING}px;
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: {HOVER_BACKGROUND};
    color: {SELECTION_TEXT};
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: {SELECTION_BACKGROUND};
    color: {SELECTION_TEXT};
}}
/* A highlighted combo entry needs no separate focus or dotted border. */
QComboBox QAbstractItemView::item:focus {{
    outline: none;
    border: none;
}}
"""
