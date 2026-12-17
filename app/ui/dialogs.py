from __future__ import annotations

import copy
import re
import codecs
import io
import csv
import json
import math
import os
import zipfile
from pathlib import Path
from html import escape
from typing import Any, Iterator
from uuid import uuid4

from PySide6.QtCore import QEvent, QLocale, QPoint, QRect, QSize, Qt, Signal, QTimer
from PySide6.QtGui import QBrush, QColor, QIntValidator, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QButtonGroup,
    QRadioButton,
    QListWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QMessageBox,
    QPushButton,
    QToolButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QSpinBox,
    QSlider,
    QStyle,
    QStyleOptionButton,
    QStyleOptionSlider,
    QStylePainter,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QDoubleSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.columns import merge_column_order, merged_join_columns, normalize_column_names, normalize_source_column_names, protect_source_column_names, source_column_references
from app.excel_outputs import configured_excel_sources, ensure_excel_passthrough_specs, unique_excel_sheet_name
from app.excel_column_sync import initial_excel_source_columns
from app.excel_output_names import unique_excel_output_name, validate_excel_output_name
from app.core.output_directories import (
    CSV_DEFAULT_SUBDIRECTORY, normalize_csv_subdirectory, unique_csv_subdirectory_name,
)
from app.excel_snapshot import open_excel_snapshot, read_excel_source_frame, read_excel_source_snapshot
from app.core.diagnostics import log_ignored_exception
from app.core.types import is_missing_scalar, normalize_logical_type
from app.core.filter_comparison import LENGTH_OPERATORS, length_filter_bounds, validate_filter_condition
from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_PARAMETER_RULES, AUDIT_LENGTH_RULES, AUDIT_LITERAL_RULES,
    AUDIT_RESULT_COLUMN_DEFAULT, AUDIT_DATE_FORMAT_PRESETS,
    audit_parameter_text, audit_allowed_list_values, normalize_audit_rule, validate_audit_settings,
)
from app.core.consolidation_settings import (
    LEGACY_DUPLICATE_RECONFIGURE, key_transformations,
    source_named_output_columns, unified_key_output_columns,
)
from app.core.source_preview import SourcePreviewPending
from app.core.csv_header_modes import normalize_csv_header_mode
from app.core.csv_structure_discovery import decode_csv_preview, read_csv_preview_columns
from app.core.xml_structure_discovery import XML_STRUCTURE_MAX_FILES
from app.ui.csv_structure_process import CsvStructureController, StructureController
from app.ui.csv_structure_panel import (
    CsvStructurePanel, XML_STRUCTURE_INITIAL_LIMIT_SECONDS, XML_STRUCTURE_RETRY_LIMIT_SECONDS,
)
from app.core.schema_state import MANUAL_STRUCTURE_TYPES, find_schema_reference_issues, manual_structure_ready
from app.csv_schema import detect_csv_columns, prepare_csv_text
from app.csv_auto_format import CSV_AUTO_SAMPLE_BYTES, detect_auto_csv_format
from app.paths import AppPaths
from app.barcode_pdf import BARCODE_RETRY_ZOOM_PERCENT
from app import ocr_hardware
from app.ocr_options import (
    OCR_DOCUMENT_PROFILES, OCR_PAGE_SIDE_MAX_MM, OCR_PAGE_TEXT_CELL_LIMIT, OCR_PDF_FAST_DPI, OCR_PDF_STANDARD_DPI,
    ocr_custom_page_limits_mm, ocr_document_profile, ocr_page_size, ocr_page_text_mode, ocr_pdf_dpi,
)
from app.ocr_text_margin import (
    OCR_MARGIN_IMAGE_MAX_DPI, OCR_TEXT_MARGIN_DEFAULT_MM, OCR_TEXT_MARGIN_MAX_MM, OCR_TEXT_MARGIN_MIN_MM,
)
from app.ocr_text_search import (
    OCR_CONTEXT_DEFAULT, OCR_CONTEXT_MAX, OCR_PHRASE_LABEL, OCR_REGEX_LABEL,
    ocr_context_length, ocr_result_columns, validate_ocr_settings,
)
from app.pdf_analysis_levels import PDF_DEPTHS, pdf_barcode_result_columns, pdf_depth, pdf_page_checks_error, pdf_result_columns
from app.pdf_barcode_options import BARCODE_PAGE_LIMIT_DEFAULT_KB, BARCODE_PAGE_LIMIT_MAX_KB, BARCODE_TYPE_KEYS
from app.pdf_external_tools import find_pdf_tool
from app.pdf_page_dimensions import (
    ISO_A_SIZES_MM, PDF_PAGE_FORMAT_MAX_TOLERANCE_CM, PDF_PAGE_FORMAT_MIN_TOLERANCE_CM,
    page_format_tolerance_cm,
)
from app.provenance import visible_columns
from app.models import SCENARIO_NAME_MAX_LENGTH, new_step, unique_task_name
from app.source_exclusions import EXCLUDED_SCHEMA, SourceExclusionMatcher, excluded_output, reconcile_exclusion_types, validate_exclusion_rules
from app.source_text import source_frame_as_text
from app.csv_structure_candidates import iter_csv_structure_paths
from app.step_description import TASK_DESCRIPTION_MAX_LENGTH, description_is_important, limit_description
from app.ui.description_edit import DescriptionEdit
from app.ui.results_directory_edit import ResultsSubdirectoryEdit
from app.ui.warning_note import WarningNoteLabel
from app.ui.whitespace_line_edit import WhitespaceHighlightedLineEdit, WhitespaceHighlightedPlainTextEdit
from shiboken6 import isValid as _qt_object_is_valid
from app.mdb_reader import inspect_mdb
from app.checkpoint_sources import checkpoint_file_references, iter_checkpoint_file_references
from app.text_encoding import decode_text_bytes, decode_text_bytes_strict, normalize_encoding
from app.texts_de import (
    VALIDATION_TITLE,
    TASK_DESCRIPTION_LABEL,
    TASK_DESCRIPTION_IMPORTANT,
    TASK_DESCRIPTION_COUNT,
    MSG_TASK_DESCRIPTION_TOO_LONG,
    MSG_COLUMN_DEFINITION_REQUIRED,
    MSG_CONSOLIDATE_KEYS_REQUIRED,
    MSG_CONSOLIDATE_SOURCES_REQUIRED,
    MSG_APPEND_SOURCES_REQUIRED,
    MSG_APPEND_STRICT_SCHEMA,
    MSG_CSV_FILE_REQUIRED,
    MSG_EXCEL_FILE_REQUIRED,
    MSG_EXPORT_INPUT_REQUIRED,
    MSG_FILE_STRUCTURE_REQUIRED,
    MSG_FILTER_RULE_REQUIRED,
    MSG_INPUT_TABLE_REQUIRED,
    MSG_JOIN_KEYS_REQUIRED,
    MSG_JOIN_TABLES_DIFFERENT,
    MSG_JOIN_TABLES_REQUIRED,
    MSG_MDB_FILE_REQUIRED,
    MSG_MDB_STRUCTURE_REQUIRED,
    MSG_MDB_COLUMNS_REQUIRED,
    MSG_MDB_TABLE_REQUIRED,
    MSG_OUTPUT_FILE_REQUIRED,
    MSG_SCENARIO_NAME_REQUIRED,
    MSG_SORT_COLUMN_REQUIRED,
    MSG_SOURCE_DIRECTORY_REQUIRED,
    MSG_TASK_NAME_REQUIRED,
    MSG_XML_STRUCTURE_PARTIAL,
    MSG_ZIP_SOURCE_REQUIRED,
    TERMS,
)
from app.xml_sources import as_xml_source, xml_source, read_xml_source
from app.xml_structure import XmlStructure, flatten_xml, flattened_row
from app.xml_outputs import xml_metadata_columns
from app.ui.theme import (
    ERROR_BACKGROUND,
    ERROR_BORDER,
    ERROR_TEXT,
    INTERACTION_STYLE,
)
from app.ui.task_visuals import (
    install_round_hover_icon,
    group_brush,
    group_icon,
    install_first_row_top_border,
    normalize_group_name,
    configure_action_tool_button,
    configure_table_actions_column,
    configure_preview_table_layout,
    refresh_table_action_icons,
    TABLE_ACTION_ICON_PROPERTY,
)
from app.system_columns import (
    ARCHIVPFAD,
    FILE_LIST_SCHEMA,
    is_file_reference_schema,
    PFAD_IM_ARCHIV,
    PDF_PAGE_COUNT_SCHEMA,
    QUELLBLATT, QUELLDATEI, QUELLPFAD, QUELLTABELLE,
    VOLLSTAENDIGER_PFAD,
    ZIP_CONTENT_SCHEMA,
    service_column_aliases, service_column_name,
    system_source_columns,
)
from app.runner import (
    CREATABLE_TASK_TYPES,
    DEFAULT_PREVIEW_FILES,
    CSV_STRUCTURE_SAMPLE_ROWS,
    FILE_LIST_INPUT_TYPES,
    OPTIONAL_SINGLE_INPUT_TYPES,
    SINGLE_INPUT_TYPES,
    STEP_TEMPLATES,
    TYPE_CATEGORIES,
    TYPE_LABELS,
)


MISSING_ACTION_ITEMS = [
    ("Abbruch der Ausführung", "error"),
    ("Anlage einer leeren Spalte", "fill"),
    ("Überspringen der Datei", "skip"),
]
CSV_STRUCTURE_ITEMS = [
    ("Flexibel", "flexible"),
    ("Streng", "strict"),
]
CSV_COLUMN_NAME_COMPARISON_ITEMS = [
    ("Exakter Vergleich mit Groß-/Kleinschreibung", "exact"),
    ("Vergleich ohne Groß-/Kleinschreibung", "insensitive"),
]


EDITABLE_LIST_VISIBLE_ROWS = 6
CSV_STRUCTURE_SAMPLE_FILES = DEFAULT_PREVIEW_FILES
FLOW_HOVER_BLUE = "#0F6CBD"
ELEMENT_BORDER_COLOR = "palette(mid)"
SETTINGS_SIDE_MARGIN = 20
FORM_CONTROL_HEIGHT = 36
TABLE_CONTROL_VERTICAL_MARGIN = 2
TABLE_CONTROL_ROW_HEIGHT = FORM_CONTROL_HEIGHT + (TABLE_CONTROL_VERTICAL_MARGIN * 2) + 1
# Inline editor cells need an additional reserve for the table grid line and
# native style metrics. Without it, the lower QLineEdit border can be clipped.
EXTENSION_INLINE_ROW_HEIGHT = TABLE_CONTROL_ROW_HEIGHT + 2
TEXT_BUTTON_HEIGHT = FORM_CONTROL_HEIGHT
COMBO_POPUP_ITEM_HEIGHT = FORM_CONTROL_HEIGHT
ROW_CONTROL_SPACING = 10
TABLE_ROW_NUMBER_WIDTH = 38
MODERN_SETTINGS_STYLE = INTERACTION_STYLE


SINGLE_HEADER_ITEMS = [("Vorhanden", "first_row"), ("Nicht vorhanden", "no_header")]
MERGE_HEADER_ITEMS = [("Vorhanden", "each_file"), ("Nicht vorhanden", "no_header")]


def exec_fixed_dialog(dialog: QDialog) -> int:
    standardize_form_controls(dialog)
    standardize_text_buttons(dialog)
    if dialog.minimumSize() != dialog.maximumSize():
        dialog.adjustSize()
        hint = dialog.sizeHint().expandedTo(dialog.minimumSizeHint())
        dialog.setFixedSize(hint)
    dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
    return dialog.exec()

def set_editable_list_minimum_rows(view: QWidget, rows: int = EDITABLE_LIST_VISIBLE_ROWS) -> None:
    visible_rows = max(1, int(rows))
    frame = max(0, int(getattr(view, "frameWidth", lambda: 0)())) * 2
    row_height = max(
        view.fontMetrics().height() + 10,
        24,
    )
    header_height = 0
    if isinstance(view, QTableWidget):
        header = view.horizontalHeader()
        if header.isVisible():
            header_height = max(header.sizeHint().height(), view.fontMetrics().height() + 8)
        row_height = max(row_height, view.verticalHeader().defaultSectionSize())
    elif isinstance(view, QListWidget) and view.count():
        row_height = max(row_height, view.sizeHintForRow(0))

    scrollbar_height = 0
    horizontal_scrollbar = getattr(view, "horizontalScrollBar", lambda: None)()
    if horizontal_scrollbar is not None:
        scrollbar_height = max(0, horizontal_scrollbar.sizeHint().height())

    minimum_height = frame + header_height + visible_rows * row_height + scrollbar_height + 4
    view.setMinimumHeight(minimum_height)


def configure_task_table_row_numbers(table: QTableWidget, *, visible: bool = True) -> None:
    """Единообразно показывает компактную колонку порядковых номеров в таблицах задач."""
    header = table.verticalHeader()
    header.setVisible(bool(visible))
    header.setDefaultSectionSize(TABLE_CONTROL_ROW_HEIGHT)
    header.setMinimumSectionSize(TABLE_CONTROL_ROW_HEIGHT)
    if visible:
        header.setFixedWidth(TABLE_ROW_NUMBER_WIDTH)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)



class VerticalListResizeHandle(QWidget):

    HANDLE_HEIGHT = 9

    def __init__(self, target: QWidget, parent=None) -> None:
        super().__init__(parent)
        self._target = target
        self._base_minimum = max(1, int(target.minimumHeight()))
        self._original_maximum = int(target.maximumHeight())
        self._drag_start_y: float | None = None
        self._drag_start_height = 0
        self.setFixedHeight(self.HANDLE_HEIGHT)
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_y = float(event.globalPosition().y())
            self._drag_start_height = max(self._base_minimum, int(self._target.height()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_start_y is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            super().mouseMoveEvent(event)
            return
        delta = int(round(float(event.globalPosition().y()) - self._drag_start_y))
        height = max(self._base_minimum, self._drag_start_height + delta)
        self._target.setMinimumHeight(height)
        self._target.setMaximumHeight(height)
        self._target.updateGeometry()
        parent = self._target.parentWidget()
        if parent is not None:
            parent.updateGeometry()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_y = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._target.setMinimumHeight(self._base_minimum)
            self._target.setMaximumHeight(self._original_maximum)
            self._target.updateGeometry()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        painter = QPainter(self)
        pen = QPen(self.palette().color(self.foregroundRole()))
        pen.setWidth(1)
        painter.setPen(pen)
        center = self.height() // 2
        width = min(54, max(18, self.width() // 6))
        left = (self.width() - width) // 2
        painter.drawLine(left, center - 2, left + width, center - 2)
        painter.drawLine(left, center + 1, left + width, center + 1)


def add_resizable_view(layout, view: QWidget, *, stretch: int = 1) -> VerticalListResizeHandle:
    layout.addWidget(view, max(0, int(stretch)))
    handle = VerticalListResizeHandle(view, view.parentWidget())
    layout.addWidget(handle, 0)
    return handle
CSV_MISSING_VALUE_ITEMS = [
    ("Leerer Wert", "empty"),
    ('Wert "kein Wert"', "kein_wert"),
    ('Wert "unbekannt"', "unbekannt"),
    ("Benutzerdefiniert", "custom"),
]
def _is_table_or_list_block(widget: QWidget) -> bool:
    table_types = (QTableWidget, QListWidget, QTreeWidget)
    if isinstance(widget, table_types):
        return True
    return any(widget.findChild(kind) is not None for kind in table_types)


class AdaptiveFormLayout(QFormLayout):

    def __init__(self, parent=None, *, full_width_fields: bool = False) -> None:
        super().__init__(parent)
        self.full_width_fields = bool(full_width_fields)

    def addRow(self, *args) -> None:  # type: ignore[override]
        if len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], QWidget):
            label_text, field = args

            if _is_table_or_list_block(field):
                block = QWidget()
                block_layout = QVBoxLayout(block)
                block_layout.setContentsMargins(0, 0, 0, 0)
                block_layout.setSpacing(6)
                if label_text.strip():
                    label = QLabel(label_text.rstrip(":"))
                    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    block_layout.addWidget(label, 0)
                field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                block_layout.addWidget(field, 1)
                super().addRow(block)
                return

            compact = isinstance(field, (QCheckBox, InlineRadioChoice))

            if self.full_width_fields and not compact:
                block = QWidget()
                block_layout = QVBoxLayout(block)
                block_layout.setContentsMargins(0, 0, 0, 0)
                block_layout.setSpacing(4)
                if label_text.strip():
                    label = QLabel(label_text.rstrip(":"))
                    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    label.setBuddy(field)
                    block_layout.addWidget(label, 0)
                field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                block_layout.addWidget(field, 0)
                super().addRow(block)
                return

            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(ROW_CONTROL_SPACING)
            layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

            label = QLabel(label_text)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if not isinstance(field, QCheckBox):
                label.setBuddy(field)
            layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)

            if compact:
                layout.addWidget(field, 0, Qt.AlignmentFlag.AlignVCenter)
                layout.addStretch(1)
            else:
                field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                layout.addWidget(field, 1, Qt.AlignmentFlag.AlignVCenter)
            super().addRow(row)
            return

        if len(args) == 1 and isinstance(args[0], QWidget):
            field = args[0]
            if not isinstance(field, (QCheckBox, InlineRadioChoice)):
                vertical = QSizePolicy.Policy.Preferred if _is_table_or_list_block(field) else QSizePolicy.Policy.Fixed
                field.setSizePolicy(QSizePolicy.Policy.Expanding, vertical)
        super().addRow(*args)


def configure_vertical_form(form: QFormLayout) -> QFormLayout:
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setHorizontalSpacing(0)
    form.setVerticalSpacing(10)
    return form


class WrappingCheckBox(QCheckBox):
    """Use the native checkbox with a label that can wrap to the available width."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _init_option_for_width(self, option: QStyleOptionButton, width: int) -> None:
        super().initStyleOption(option)
        option.rect.setWidth(width)
        available = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxContents, option, self).width()
        measure = option.fontMetrics.horizontalAdvance
        if measure(option.text) <= available:
            return
        lines: list[str] = []
        line = ""
        for word in option.text.split():
            extended = f"{line} {word}" if line else word
            if line and measure(extended) > available:
                lines.append(line)
                line = word
            else:
                line = extended
        lines.append(line)
        option.text = "\n".join(lines)

    def initStyleOption(self, option: QStyleOptionButton) -> None:
        self._init_option_for_width(option, self.width())

    def _style_size(self, option: QStyleOptionButton) -> QSize:
        text_size = option.fontMetrics.size(Qt.TextFlag.TextShowMnemonic.value, option.text)
        return self.style().sizeFromContents(QStyle.ContentsType.CT_CheckBox, option, text_size, self)

    def minimumSizeHint(self) -> QSize:
        option = QStyleOptionButton()
        super().initStyleOption(option)
        option.text = max(option.text.split(), key=option.fontMetrics.horizontalAdvance, default="")
        return self._style_size(option)

    def heightForWidth(self, width: int) -> int:
        option = QStyleOptionButton()
        self._init_option_for_width(option, width)
        return self._style_size(option).height()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        required = self.heightForWidth(event.size().width())
        if self.minimumHeight() != required:
            self.setMinimumHeight(required)


class SettingsGridLayout(QGridLayout):

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setHorizontalSpacing(ROW_CONTROL_SPACING)
        self.setVerticalSpacing(10)
        self.setColumnStretch(0, 0)
        self.setColumnStretch(1, 1)
        self._next_row = 0
        self._labels: dict[QWidget, QLabel] = {}

    @staticmethod
    def _compact(field: QWidget) -> bool:
        return isinstance(field, (QCheckBox, InlineRadioChoice))

    @staticmethod
    def _prepare_full_width(field: QWidget) -> None:
        vertical = QSizePolicy.Policy.Preferred if _is_table_or_list_block(field) else QSizePolicy.Policy.Fixed
        field.setSizePolicy(QSizePolicy.Policy.Expanding, vertical)

    def addRow(self, *args) -> None:
        if len(args) == 2 and isinstance(args[0], str) and isinstance(args[1], QWidget):
            label_text, field = args
            if self._compact(field):
                label = QLabel(label_text)
                label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if not isinstance(field, QCheckBox):
                    label.setBuddy(field)
                self.addWidget(label, self._next_row, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.addWidget(field, self._next_row, 1, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self._labels[field] = label
                self._next_row += 1
                return

            block = QWidget()
            block.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            block_layout = QVBoxLayout(block)
            block_layout.setContentsMargins(0, 0, 0, 0)
            block_layout.setSpacing(4)
            if label_text.strip():
                label = QLabel(label_text.rstrip(":"))
                label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                label.setBuddy(field)
                block_layout.addWidget(label, 0)
                self._labels[field] = label
            self._prepare_full_width(field)
            block_layout.addWidget(field, 1 if _is_table_or_list_block(field) else 0)
            self.addWidget(block, self._next_row, 0, 1, 2)
            self._next_row += 1
            return

        if len(args) == 1 and isinstance(args[0], QWidget):
            field = args[0]
            if isinstance(field, WrappingCheckBox):
                self.addWidget(field, self._next_row, 0, 1, 2)
            elif self._compact(field):
                self.addWidget(field, self._next_row, 0, 1, 2, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            else:
                self._prepare_full_width(field)
                self.addWidget(field, self._next_row, 0, 1, 2)
            self._next_row += 1
            return

        raise TypeError("SettingsGridLayout.addRow expects QWidget or (str, QWidget)")

    def labelForField(self, field: QWidget) -> QLabel | None:
        return self._labels.get(field)

    def addInlineRow(self, label_text: str, field: QWidget) -> None:
        row = QWidget(self.parentWidget())
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(ROW_CONTROL_SPACING)
        label = QLabel(label_text, row)
        label.setBuddy(field)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(field, 1, Qt.AlignmentFlag.AlignVCenter)
        self._labels[field] = label
        self.addRow(row)



ENCODING_ITEMS = [
    ("UTF-8 mit BOM", "utf-8-sig"),
    ("UTF-8", "utf-8"),
    ("Windows-1252", "cp1252"),
    ("Windows-1251", "cp1251"),
    ("Latin-1", "latin-1"),
    ("UTF-16 mit BOM (LE/BE)", "utf-16"),
    ("UTF-16 LE (mit/ohne BOM)", "utf-16-le"),
    ("UTF-16 BE (mit/ohne BOM)", "utf-16-be"),
]
CSV_IMPORT_ENCODING_ITEMS = [
    ("UTF-8 BOM", "utf-8-sig"),
    ("UTF-8", "utf-8"),
    ("CP1252", "cp1252"),
    ("CP1251", "cp1251"),
    ("Latin-1", "latin-1"),
    ("UTF-16 BOM", "utf-16"),
    ("UTF-16 LE", "utf-16-le"),
    ("UTF-16 BE", "utf-16-be"),
]
# The CSV import, CSV merge, and row-export editors share the same visible
# examples; only the stored delimiter values differ between import and export.
DELIMITER_ITEMS = [("Semikolon ( ; )", ";"), ("Komma ( , )", ","), ("Tabulator", "\\t"), ("Senkrechter Strich ( | )", "|")]
CSV_ROW_EXPORT_DELIMITER_ITEMS = [
    (label, mode)
    for (label, _delimiter), mode in zip(DELIMITER_ITEMS, ("semicolon", "comma", "tab", "pipe"))
]
CSV_QUOTE_ITEMS = [
    ('Doppelte Anführungszeichen ( " )', '"'),
    ("Einfache Anführungszeichen ( ' )", "'"),
    ("Keine Anführungszeichen", ""),
]
TRANSFORM_ITEMS = [
    ("Keine", ""),
    ("Textkonvertierung", "to_string"),
    ("Entfernung von Rand-Leerzeichen", "trim"),
    ("In Großbuchstaben umwandeln", "uppercase"),
    ("In Kleinbuchstaben umwandeln", "lowercase"),
    ("Entfernung führender Nullen", "remove_leading_zeros"),
    ("Nur Ziffern", "digits_only"),
]


class ComboPopupItemDelegate(QStyledItemDelegate):
    """Keep popup rows tall and suppress dotted native focus rectangles."""

    def sizeHint(self, option, index) -> QSize:  # type: ignore[override]
        size = super().sizeHint(option, index)
        size.setHeight(max(size.height(), COMBO_POPUP_ITEM_HEIGHT))
        return size

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:  # type: ignore[override]
        # Keep the regular hover/selection background and text padding.
        # Suppress the native focus rectangle; colour alone highlights a row.
        clean_option = QStyleOptionViewItem(option)
        clean_option.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, clean_option, index)


def configure_line_edit(edit: QLineEdit) -> QLineEdit:
    edit.setFixedHeight(FORM_CONTROL_HEIGHT)
    edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return edit


def configure_combo_box(combo: QComboBox) -> QComboBox:
    combo.setFixedHeight(FORM_CONTROL_HEIGHT - 2 if combo.property("reportflowInsetFrame") else FORM_CONTROL_HEIGHT)
    combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    combo.setItemDelegate(ComboPopupItemDelegate(combo))
    combo.view().setMouseTracking(True)
    return combo


def configure_spin_box(spin: QSpinBox | QDoubleSpinBox) -> QSpinBox | QDoubleSpinBox:
    spin.setFixedHeight(FORM_CONTROL_HEIGHT)
    spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return spin


def configure_text_button(button: QPushButton) -> QPushButton:
    """Применяет единый стандарт геометрии и шрифта к обычным текстовым кнопкам."""
    if bool(button.property("reportflowLargeTextButton")):
        return button
    button.setFixedHeight(TEXT_BUTTON_HEIGHT)
    app = QApplication.instance()
    if app is not None:
        button.setFont(app.font())
    return button


def standardize_text_buttons(root: QWidget) -> None:
    for button in root.findChildren(QPushButton):
        configure_text_button(button)


def _has_control_container_parent(widget: QWidget) -> bool:
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, (QComboBox, QSpinBox, QDoubleSpinBox)):
            return True
        parent = parent.parentWidget()
    return False


def standardize_form_controls(root: QWidget) -> None:
    """Применяет высоту поля имени задачи ко всем стандартным полям внутри *root*."""
    for combo in root.findChildren(QComboBox):
        configure_combo_box(combo)
    for spin in root.findChildren(QSpinBox):
        configure_spin_box(spin)
    for spin in root.findChildren(QDoubleSpinBox):
        configure_spin_box(spin)
    for edit in root.findChildren(QLineEdit):
        # Редактируемые ComboBox и счётчики содержат внутренний QLineEdit.
        # Видимую высоту задаёт внешний элемент, поэтому она остаётся определяющей.
        if not _has_control_container_parent(edit):
            configure_line_edit(edit)


class DeferredPopupComboBox(QComboBox):

    def __init__(self, popup_minimum_width: int = 0, parent=None) -> None:
        super().__init__(parent)
        self._popup_minimum_width = max(0, int(popup_minimum_width or 0))
        configure_combo_box(self)

    def showPopup(self) -> None:
        view = self.view()
        view.setMinimumWidth(0)
        popup = view.window()
        if popup is not self.window():
            # Release the previous opening's fixed width before Qt measures
            # changed items, fonts or scrollbar requirements.
            popup.setMinimumWidth(0)
            popup.setMaximumWidth((1 << 24) - 1)
        super().showPopup()
        popup = view.window()
        if popup is not self.window():
            # The styled item hint includes text, icons and row padding. The
            # remaining width includes the real frame and visible scrollbar.
            content_width = view.sizeHintForColumn(self.modelColumn())
            chrome_width = max(0, popup.width() - view.viewport().width())
            width = max(self.width(), content_width + chrome_width)
            if width > self.width():
                width = max(width, self._popup_minimum_width)
            anchor = self.mapToGlobal(QPoint(0, 0))
            screen = QApplication.screenAt(self.mapToGlobal(self.rect().center())) or self.screen()
            x = anchor.x()
            if screen is not None:
                available = screen.availableGeometry()
                frame_width = max(0, popup.frameGeometry().width() - popup.width())
                handle = popup.windowHandle()
                if handle is not None:
                    margins = handle.frameMargins()
                    frame_width = max(frame_width, margins.left() + margins.right())
                width = min(width, max(1, available.width() - frame_width))
                x = max(available.left(), min(x, available.right() - width - frame_width + 1))
            popup.setFixedWidth(width)
            frame_offset = popup.geometry().left() - popup.frameGeometry().left()
            popup.setGeometry(x + frame_offset, popup.y(), width, popup.height())

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        # A closed selector must not change merely because the pointer happens
        # to cross it while the surrounding settings page is being scrolled.
        # Ignore the event so the parent scroll area can handle the wheel.
        if not self.view().isVisible():
            event.ignore()
            return
        super().wheelEvent(event)

class PdfDepthSlider(QSlider):
    """Show a full-width slider with evenly spaced captions above the stops.

    Inset the handle and tick marks to the centers of the caption columns.
    Keep the native groove at the original width.
    """

    def stop_count(self) -> int:
        return self.maximum() - self.minimum() + 1

    def _style_option(self, value: int | None = None) -> QStyleOptionSlider:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        if value is not None:
            option.sliderPosition = int(value)
            option.sliderValue = int(value)
        return option

    def _mark_option(self, value: int | None = None) -> QStyleOptionSlider:
        # Compute the native first handle center using the active Windows/Qt
        # style, rather than guessing its size in pixels.
        start = self._style_option(self.minimum())
        first_handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, start,
            QStyle.SubControl.SC_SliderHandle, self,
        )
        first_caption_center = self.width() / (2 * self.stop_count())
        margin = max(0, round(first_caption_center - first_handle.center().x()))
        option = self._style_option(value)
        option.rect = option.rect.adjusted(margin, 0, -margin, 0)
        return option

    def _tick_x(self, value: int) -> int:
        """Pixel position shared by the painted stop and its handle."""
        option = self._mark_option(value)
        return self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, option,
            QStyle.SubControl.SC_SliderHandle, self,
        ).center().x()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QStylePainter(self)
        # Keep the ORIGINAL full-width groove and native Qt look.
        groove = self._style_option()
        groove.subControls = QStyle.SubControl.SC_SliderGroove
        painter.drawComplexControl(QStyle.ComplexControl.CC_Slider, groove)
        # Inset the stops while keeping the widget and the groove full width.
        marks = self._mark_option()
        marks.subControls = (
            QStyle.SubControl.SC_SliderTickmarks | QStyle.SubControl.SC_SliderHandle
        )
        painter.drawComplexControl(QStyle.ComplexControl.CC_Slider, marks)
        painter.end()

    def _value_at_x(self, x: float) -> int:
        first, last = self._tick_x(self.minimum()), self._tick_x(self.maximum())
        if last <= first:
            return self.value()
        fraction = max(0.0, min(1.0, (x - first) / (last - first)))
        return self.minimum() + round(fraction * (self.maximum() - self.minimum()))

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setSliderDown(True)
            self.setValue(self._value_at_x(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.isSliderDown():
            self.setValue(self._value_at_x(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setValue(self._value_at_x(event.position().x()))
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class PdfDepthLabels(QWidget):
    """Keep captions centered above the actual Qt-painted slider marks.

    Equal-stretch QLabel layouts can still assign unequal widths depending on
    Windows text metrics, font weight and display scaling.  Positioning each
    caption from the slider's measured stop ensures that the captions and
    click positions agree without reducing or moving the original groove.
    """

    def __init__(
        self, slider: PdfDepthSlider, parent=None, *, caption_prefix="pdfInspectionDepthLabel", wrap_captions=False,
    ) -> None:
        super().__init__(parent)
        self._slider = slider
        self._caption_prefix = caption_prefix
        self._wrap_captions = wrap_captions
        self._labels: list[QLabel] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        slider.installEventFilter(self)

    def add_caption(self, title: str, level: int) -> QLabel:
        label = QLabel(title, self)
        label.setObjectName(f"{self._caption_prefix}{level}")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(self._wrap_captions)
        self._labels.append(label)
        self.updateGeometry()
        self._place_captions()
        return label

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        labels = getattr(self, "_labels", ())
        if self._wrap_captions:
            height = max((label.fontMetrics().height() for label in labels), default=20)
            width = max((label.fontMetrics().horizontalAdvance(label.text()) for label in labels), default=0)
            return QSize((width + 8) * self._slider.stop_count(), height + 4)
        height = max((label.sizeHint().height() for label in labels), default=20)
        width = max((label.sizeHint().width() for label in labels), default=0)
        return QSize((width + 8) * self._slider.stop_count(), height + 4)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        hint = self.sizeHint()
        if self._wrap_captions:
            width = max((
                label.fontMetrics().horizontalAdvance(word) for label in self._labels for word in label.text().split()
            ), default=0)
            hint.setWidth((width + 8) * self._slider.stop_count())
        return hint

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._place_captions()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.updateGeometry()
            self._place_captions()

    def _place_captions(self) -> None:
        if not getattr(self, "_labels", None) or not _qt_object_is_valid(self._slider):
            return
        caption_width = max(1, self.width() // self._slider.stop_count())
        if self._wrap_captions:
            height = max(label.heightForWidth(caption_width) for label in self._labels) + 4
            if self.minimumHeight() != height:
                self.setFixedHeight(height)
        for level, label in enumerate(self._labels, start=self._slider.minimum()):
            # Map the *painted* tick, not a separately guessed percentage.
            # Подписи и ползунок - соседние виджеты, не предок и потомок.
            # mapTo(self, ...) здесь нарушал иерархию и давал неверные координаты.
            point = self._slider.mapToGlobal(QPoint(self._slider._tick_x(level), 0))
            center = self.mapFromGlobal(point).x()
            label.setGeometry(center - caption_width // 2, 0, caption_width, self.height())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._place_captions()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        if watched is self._slider and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Move,
            QEvent.Type.Show,
            QEvent.Type.StyleChange,
        ):
            self._place_captions()
        return super().eventFilter(watched, event)


class MaskChipEditor(QFrame):

    changed = Signal()

    def __init__(self, value: str = "", descriptions: dict[str, str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._descriptions = dict(descriptions or {})
        self._parts: list[str] = []
        self._chip_buttons: list[QToolButton] = []
        self.setObjectName("MaskChipEditor")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Sunken)
        self.setMinimumHeight(FORM_CONTROL_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(4, 2, 4, 2)
        self._layout.setSpacing(4)
        self._layout.addStretch(1)

        self._clear_button = QToolButton(self)
        self._clear_button.setText("×")
        self._clear_button.setAutoRaise(True)
        self._clear_button.setFixedSize(24, 24)
        self._clear_button.clicked.connect(self.clear)
        self._layout.addWidget(self._clear_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setText(value)

    @staticmethod
    def _display_text(part: str) -> str:
        return "Leerzeichen" if part == " " else part

    @staticmethod
    def _split_mask(value: str) -> list[str]:
        text = str(value or "")
        parts: list[str] = []
        index = 0
        while index < len(text):
            if text[index] == "%" and index + 1 < len(text):
                parts.append(text[index:index + 2])
                index += 2
            else:
                parts.append(text[index])
                index += 1
        return parts

    def _insert_chip(self, part: str) -> None:
        button = QToolButton(self)
        button.setText(self._display_text(part))
        button.setAutoRaise(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(
            "QToolButton { padding: 2px 6px; border: 1px solid palette(mid); "
            "border-radius: 4px; background: palette(button); }"
        )
        button.clicked.connect(lambda _checked=False, chip=button: self._remove_chip(chip))
        insert_at = max(0, self._layout.count() - 2)
        self._layout.insertWidget(insert_at, button, 0, Qt.AlignmentFlag.AlignVCenter)
        self._chip_buttons.append(button)

    def _remove_chip(self, button: QToolButton) -> None:
        if button not in self._chip_buttons:
            return
        index = self._chip_buttons.index(button)
        self._chip_buttons.pop(index)
        self._parts.pop(index)
        self._layout.removeWidget(button)
        button.deleteLater()
        self._update_clear_button()
        self.changed.emit()

    def _update_clear_button(self) -> None:
        self._clear_button.setEnabled(self.isEnabled() and bool(self._parts))

    def appendPart(self, part: str) -> None:
        value = str(part)
        if not value:
            return
        self._parts.append(value)
        self._insert_chip(value)
        self._update_clear_button()
        self.changed.emit()

    def clear(self) -> None:  # type: ignore[override]
        if not self._parts:
            return
        self._parts.clear()
        buttons = list(self._chip_buttons)
        self._chip_buttons.clear()
        for button in buttons:
            self._layout.removeWidget(button)
            button.deleteLater()
        self._update_clear_button()
        self.changed.emit()

    def setText(self, value: str) -> None:
        current_enabled = self.isEnabled()
        self.setEnabled(False)
        self._parts.clear()
        buttons = list(self._chip_buttons)
        self._chip_buttons.clear()
        for button in buttons:
            self._layout.removeWidget(button)
            button.deleteLater()
        for part in self._split_mask(value):
            self._parts.append(part)
            self._insert_chip(part)
        self.setEnabled(current_enabled)
        self._update_clear_button()

    def text(self) -> str:
        return "".join(self._parts)

    def setEnabled(self, enabled: bool) -> None:  # type: ignore[override]
        super().setEnabled(enabled)
        if hasattr(self, "_clear_button"):
            self._update_clear_button()


class InlineRadioChoice(QWidget):

    currentIndexChanged = Signal(int)

    def __init__(self, items: list[tuple[str, Any]], value: Any = None, parent=None) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._buttons: list[QRadioButton] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        layout = QHBoxLayout(self)
        self._layout = layout
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        for index, (label, _data) in enumerate(self._items):
            button = QRadioButton(label)
            self._group.addButton(button, index)
            self._buttons.append(button)
            layout.addWidget(button, 0)
        layout.addStretch(1)
        self._group.idClicked.connect(self.currentIndexChanged.emit)
        self.setCurrentIndex(max(0, self.findData(value)))

    def count(self) -> int:
        return len(self._items)

    def currentIndex(self) -> int:
        return self._group.checkedId()

    def currentData(self) -> Any:
        index = self.currentIndex()
        return self._items[index][1] if 0 <= index < len(self._items) else None

    def currentText(self) -> str:
        index = self.currentIndex()
        return self._items[index][0] if 0 <= index < len(self._items) else ""

    def findData(self, value: Any) -> int:
        for index, (_label, data) in enumerate(self._items):
            if data == value:
                return index
        return -1

    def findText(self, text: str) -> int:
        wanted = str(text)
        for index, (label, _data) in enumerate(self._items):
            if label == wanted:
                return index
        return -1

    def setCurrentIndex(self, index: int) -> None:
        if not self._buttons:
            return
        normalized = max(0, min(int(index), len(self._buttons) - 1))
        button = self._buttons[normalized]
        changed = self.currentIndex() != normalized
        button.setChecked(True)
        if changed:
            self.currentIndexChanged.emit(normalized)

    def setItemEnabled(self, index: int, enabled: bool) -> None:
        if 0 <= index < len(self._buttons):
            self._buttons[index].setEnabled(enabled)

    def append_inline_widget(self, widget: QWidget) -> None:
        if widget.parent() is None:
            widget.setParent(self)
        index = max(0, self._layout.count() - 1)
        self._layout.insertWidget(index, widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def insert_inline_widget_after(self, option_index: int, widget: QWidget) -> None:
        if widget.parent() is None:
            widget.setParent(self)
        index = max(0, min(int(option_index) + 1, max(0, self._layout.count() - 1)))
        self._layout.insertWidget(index, widget, 0, Qt.AlignmentFlag.AlignVCenter)


class _RadioFlowLayout(QLayout):
    """Keep radio labels intact and wrap them at the available field width."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._items = []
        self._footer = None
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(16)

    def addItem(self, item) -> None:
        self._items.append(item)
        self.invalidate()

    def add_footer(self, widget: QWidget) -> None:
        self.addWidget(widget)
        self._footer = self._items[-1]
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        if not 0 <= index < len(self._items):
            return None
        item = self._items.pop(index)
        if item is self._footer:
            self._footer = None
        return item

    def expandingDirections(self):
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def sizeHint(self) -> QSize:
        sizes = [item.sizeHint() for item in self._items if item is not self._footer]
        margins = self.contentsMargins()
        width = sum(size.width() for size in sizes) + max(0, len(sizes) - 1) * self.spacing()
        width += margins.left() + margins.right()
        return QSize(width, self.heightForWidth(width))

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        left = rect.x() + margins.left()
        top = rect.y() + margins.top()
        right = rect.x() + rect.width() - margins.right()
        x, row_height = left, 0
        row = []
        rows = []
        for item in self._items:
            if item is self._footer:
                continue
            size = item.sizeHint()
            if row and x + size.width() > right:
                rows.append((row_height, row))
                x = left
                row_height = 0
                row = []
            row.append((item, size, x))
            x += size.width() + self.spacing()
            row_height = max(row_height, size.height())
        if row:
            rows.append((row_height, row))

        y = top
        for height, widgets in rows:
            if apply:
                for item, size, x in widgets:
                    item.setGeometry(QRect(QPoint(x, y + (height - size.height()) // 2), size))
            y += height + 6
        if self._footer is not None:
            footer_width = max(0, right - left)
            height = self._footer.heightForWidth(footer_width)
            if height < 0:
                height = self._footer.sizeHint().height()
            if apply:
                self._footer.setGeometry(QRect(left, y, footer_width, height))
            y += height
        elif rows:
            y -= 6
        return y + margins.bottom() - rect.y()


class WrappedRadioChoice(QWidget):
    currentIndexChanged = Signal(int)

    def __init__(
        self, items: list[tuple[str, str]], value: Any = None, first_row_count: int = 5, parent=None, *,
        adaptive: bool = False, inline_widgets: dict[str, QWidget] | None = None, leading_widget: QWidget | None = None,
        footer: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._adaptive = bool(adaptive)
        self._fit_wrapped_height = adaptive and leading_widget is not None
        self._items = list(items)
        self._buttons: list[QRadioButton] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        if adaptive:
            root = _RadioFlowLayout(self)
            rows = (self._items,)
        else:
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(6)
            first_row_count = max(1, min(int(first_row_count), len(self._items)))
            rows = (self._items[:first_row_count], self._items[first_row_count:])
        if leading_widget is not None:
            root.addWidget(leading_widget)
        for row_items in rows:
            if not row_items:
                continue
            row = root if adaptive else QHBoxLayout()
            if not adaptive:
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(16)
                row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            for label, data in row_items:
                index = len(self._buttons)
                button = QRadioButton(label)
                self._group.addButton(button, index)
                self._buttons.append(button)
                inline = (inline_widgets or {}).get(data)
                if inline is None:
                    row.addWidget(button)
                else:
                    group = QWidget(self)
                    group.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
                    group_layout = QHBoxLayout(group)
                    group_layout.setContentsMargins(0, 0, 0, 0)
                    group_layout.setSpacing(ROW_CONTROL_SPACING)
                    group_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
                    group_layout.addWidget(inline, 0, Qt.AlignmentFlag.AlignVCenter)
                    row.addWidget(group)
            if not adaptive:
                row.addStretch(1)
                root.addLayout(row)
        if footer is not None:
            if adaptive:
                root.add_footer(footer)
            else:
                root.addWidget(footer)
        self._group.idClicked.connect(self.currentIndexChanged.emit)
        self.setCurrentIndex(max(0, self.findData(value)))

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self._adaptive:
            hint.setHeight(self.heightForWidth(self.width()))
        return hint

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if self._adaptive and event.oldSize().width() != event.size().width():
            # Form rows use a fixed vertical policy. Refresh their preferred
            # height after wrapping so lower rows remain fully visible.
            self.refresh_adaptive_geometry()

    def refresh_adaptive_geometry(self) -> None:
        if self._fit_wrapped_height:
            height = self.heightForWidth(self.width())
            if height != self.minimumHeight():
                self.setMinimumHeight(height)
        self.updateGeometry()

    def count(self) -> int:
        return len(self._items)

    def currentIndex(self) -> int:
        return self._group.checkedId()

    def currentData(self) -> Any:
        index = self.currentIndex()
        return self._items[index][1] if 0 <= index < len(self._items) else None

    def currentText(self) -> str:
        index = self.currentIndex()
        return self._items[index][0] if 0 <= index < len(self._items) else ""

    def findData(self, value: Any) -> int:
        for index, (_label, data) in enumerate(self._items):
            if data == value:
                return index
        return -1

    def setCurrentIndex(self, index: int) -> None:
        if not self._buttons:
            return
        normalized = max(0, min(int(index), len(self._buttons) - 1))
        changed = self.currentIndex() != normalized
        self._buttons[normalized].setChecked(True)
        if changed:
            self.currentIndexChanged.emit(normalized)


class ConsolidationKeyTransformEditor(QWidget):
    """Combinable key transformations with an exclusive casing choice."""

    def __init__(self, settings: dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        try:
            selected = set(key_transformations(settings))
        except ValueError:
            # Invalid persisted values are reported by Szenario-Check; editing
            # the task allows the user to replace them with a supported choice.
            selected = {"trim"}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        check_grid = QGridLayout()
        check_grid.setContentsMargins(0, 0, 0, 0)
        check_grid.setHorizontalSpacing(16)
        check_grid.setVerticalSpacing(6)
        self._checks: dict[str, QCheckBox] = {}
        check_items = (
            ("Textkonvertierung", "to_string"),
            ("Entfernung von Rand-Leerzeichen", "trim"),
            ("Nur Ziffern", "digits_only"),
            ("Entfernung führender Nullen", "remove_leading_zeros"),
        )
        for index, (label, operation) in enumerate(check_items):
            checkbox = QCheckBox(label, self)
            checkbox.setChecked(operation in selected)
            self._checks[operation] = checkbox
            check_grid.addWidget(checkbox, 0, index)
        check_grid.setColumnStretch(len(check_items), 1)
        layout.addLayout(check_grid)
        case_value = "lowercase" if "lowercase" in selected else ("uppercase" if "uppercase" in selected else "")
        self._case_choice = WrappedRadioChoice(
            [
                ("Keine Änderung", ""),
                ("In Kleinbuchstaben umwandeln", "lowercase"),
                ("In Großbuchstaben umwandeln", "uppercase"),
            ],
            case_value,
            first_row_count=3,
            parent=self,
        )
        case_label = QLabel("Groß-/Kleinschreibung:", self)
        case_row = QHBoxLayout()
        case_row.setContentsMargins(0, 0, 0, 0)
        case_row.setSpacing(12)
        case_row.addWidget(case_label, 0, Qt.AlignmentFlag.AlignVCenter)
        case_row.addWidget(self._case_choice, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(case_row)

    def values(self) -> list[str]:
        selected = [key for key, check in self._checks.items() if check.isChecked()]
        case = str(self._case_choice.currentData() or "")
        if case:
            selected.append(case)
        return key_transformations({"key_transformations": selected})


class SectionTitleDivider(QWidget):

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 6)
        layout.setSpacing(10)

        self.left_line = QFrame(self)
        self.left_line.setFrameShape(QFrame.Shape.HLine)
        self.left_line.setFrameShadow(QFrame.Shadow.Plain)
        self.left_line.setLineWidth(1)
        self.left_line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.left_line.setStyleSheet("QFrame { color: palette(mid); }")
        layout.addWidget(self.left_line, 1, Qt.AlignmentFlag.AlignVCenter)

        self.label = QLabel(str(title).upper(), self)
        font = self.label.font()
        font.setBold(True)
        self.label.setFont(font)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.label, 0, Qt.AlignmentFlag.AlignCenter)

        self.right_line = QFrame(self)
        self.right_line.setFrameShape(QFrame.Shape.HLine)
        self.right_line.setFrameShadow(QFrame.Shadow.Plain)
        self.right_line.setLineWidth(1)
        self.right_line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.right_line.setStyleSheet("QFrame { color: palette(mid); }")
        layout.addWidget(self.right_line, 1, Qt.AlignmentFlag.AlignVCenter)

    def setTitle(self, title: str) -> None:
        self.label.setText(str(title).upper())


class FlowSection(QWidget):

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(4)
        self.title_divider = SectionTitleDivider(title, self)
        self._layout.addWidget(self.title_divider)
        self.content = QWidget(self)
        self._layout.addWidget(self.content)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

    def setTitle(self, title: str) -> None:
        self.title_divider.setTitle(title)


def centered_flow_content(section: FlowSection) -> QWidget:
    outer = QHBoxLayout(section.content)
    outer.setContentsMargins(SETTINGS_SIDE_MARGIN, 0, SETTINGS_SIDE_MARGIN, 6)
    outer.setSpacing(0)
    host = QWidget(section.content)
    host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
    outer.addWidget(host, 1)
    return host


def configure_round_flow_button(
    button: QToolButton,
    icon_name: str,
    *,
    size: int = 42,
    icon_size: int = 20,
) -> None:
    diameter = max(34, int(size))
    pixels = max(16, int(icon_size))
    install_round_hover_icon(button, icon_name, pixels)
    button.setIconSize(QSize(pixels, pixels))
    button.setAutoRaise(False)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFixedSize(diameter, diameter)
    radius = diameter // 2
    button.setStyleSheet(
        "QToolButton {"
        " border: 1px solid palette(mid);"
        f" border-radius: {radius}px;"
        " background: palette(button);"
        " padding: 0px;"
        "}"
        f"QToolButton:hover {{ background: {FLOW_HOVER_BLUE}; border-color: {FLOW_HOVER_BLUE}; }}"
        f"QToolButton:pressed {{ background: {FLOW_HOVER_BLUE}; border-color: {FLOW_HOVER_BLUE}; }}"
        "QToolButton:disabled { background: palette(window); }"
    )


class TaskTypeButton(QPushButton):

    def __init__(self, label: str, parent=None) -> None:
        super().__init__(label, parent)
        self.setCheckable(True)
        self.setProperty("reportflowLargeTextButton", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet("QPushButton { text-align: left; padding: 8px 12px; }")


class TaskTypeSection(QWidget):
    def __init__(self, title: str, icon, brush, parent=None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)
        icon_label = QLabel(header)
        icon_label.setPixmap(icon.pixmap(22, 22))
        header_layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        title_label = QLabel(title, header)
        font = title_label.font()
        font.setBold(True)
        title_label.setFont(font)
        title_label.setStyleSheet(f"color: {brush.color().name()};")
        header_layout.addWidget(title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addStretch(1)
        root.addWidget(header, 0)

        grid_host = QWidget(self)
        self.grid = QGridLayout(grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(8)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(2, 1)
        root.addWidget(grid_host, 0)

    def add_button(self, button: QPushButton, index: int) -> None:
        row = index // 3
        column = index % 3
        self.grid.addWidget(button, row, column)


class EditorPageHeader(QFrame):

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("editorPageHeader")
        self.setStyleSheet(
            "QFrame#editorPageHeader {"
            " background: palette(button);"
            " border: 0;"
            " border-bottom: 1px solid palette(mid);"
            "}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 11, 16, 11)
        layout.setSpacing(0)

        self.title_label = QLabel(title)
        title_font = self.title_label.font()
        title_font.setBold(True)
        self.title_label.setFont(title_font)
        self.title_label.setWordWrap(True)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.title_label)

    def setTitle(self, title: str) -> None:
        self.title_label.setText(title)



class TaskPositionDialog(QDialog):
    """Compact numeric position input without native spin arrows."""

    def __init__(self, current: int, maximum: int, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("TaskPositionDialog")
        self.setWindowTitle("Position ändern")
        self._current = current
        self._maximum = maximum
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)
        position_row = QHBoxLayout()
        position_row.setContentsMargins(0, 0, 0, 0)
        position_row.setSpacing(12)
        position_row.addWidget(QLabel(f"Neue Position (1-{maximum}):", self), 1)
        self.position_edit = configure_line_edit(QLineEdit(str(current), self))
        self.position_edit.setObjectName("TaskPositionInput")
        self.position_edit.setValidator(QIntValidator(1, maximum, self.position_edit))
        self.position_edit.setMaxLength(len(str(maximum)))
        self.position_edit.setFixedWidth(90)
        self.position_edit.setStyleSheet("QLineEdit#TaskPositionInput { padding-left: 9px; padding-right: 9px; }")
        position_row.addWidget(self.position_edit, 0, Qt.AlignmentFlag.AlignRight)
        root.addLayout(position_row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.setObjectName("TaskPositionButtons")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self._accept_valid_position)
        buttons.rejected.connect(self.reject)
        self.position_edit.textChanged.connect(self._refresh_valid_position)
        root.addWidget(buttons)
        standardize_text_buttons(self)
        self._refresh_valid_position()
        self.setMinimumWidth(360)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)

    def _position_value(self) -> int | None:
        text = self.position_edit.text().strip()
        if not text.isdecimal():
            return None
        number = int(text)
        return number if 1 <= number <= self._maximum else None

    def _refresh_valid_position(self, *_args) -> None:
        self._ok_button.setEnabled(self._position_value() is not None)

    def _accept_valid_position(self) -> None:
        if self._position_value() is not None:
            self.accept()

    def chosen_position(self) -> tuple[int, bool]:
        self.position_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.position_edit.selectAll()
        accepted = exec_fixed_dialog(self) == QDialog.DialogCode.Accepted
        return (self._position_value() or self._current), accepted


class NameDialog(QDialog):
    def __init__(self, title: str, name: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedWidth(460)
        layout = QVBoxLayout(self)
        self.name_edit = QLineEdit(name)
        self.name_edit.setMaxLength(SCENARIO_NAME_MAX_LENGTH)
        self.name_edit.setPlaceholderText(f"Szenarioname (max. {SCENARIO_NAME_MAX_LENGTH} Zeichen)")
        configure_line_edit(self.name_edit)
        layout.addWidget(self.name_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Speichern")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        standardize_text_buttons(self)
        self.adjustSize()
        self.setFixedSize(460, self.height())
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)

    def _accept_if_valid(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_SCENARIO_NAME_REQUIRED)
            return
        self.accept()

    def value(self) -> str:
        return self.name_edit.text().strip()


class SourceTablePreviewDialog(QDialog):
    def __init__(self, title: str, frame: Any, source_name: str, encoding: str = "", delimiter: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedSize(1000, 620)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        layout = QVBoxLayout(self)
        details = [f"Quelle: {source_name}", f"Angezeigte Zeilen: {len(frame.index)}"]
        if encoding:
            details.append(f"Kodierung: {encoding}")
        if delimiter:
            delimiter_label = "Tabulator" if delimiter == "\t" else delimiter
            details.append(f"Trennzeichen: {delimiter_label}")
        info = QLabel(" | ".join(details))
        info.setWordWrap(True)
        layout.addWidget(info)

        table = QTableWidget(len(frame.index), len(frame.columns))
        install_first_row_top_border(table)
        table.setHorizontalHeaderLabels([str(column) for column in frame.columns])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        table.setAlternatingRowColors(False)
        for row_index, row in enumerate(frame.itertuples(index=False, name=None)):
            for column_index, value in enumerate(row):
                table.setItem(row_index, column_index, QTableWidgetItem("" if is_missing_scalar(value) else str(value)))
        configure_preview_table_layout(table)
        layout.addWidget(table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Schließen")
        buttons.rejected.connect(self.reject)
        buttons.clicked.connect(self.accept)
        layout.addWidget(buttons)
        standardize_text_buttons(self)


class PathPicker(QWidget):
    pathCommitted = Signal(str)
    default_directory = Path.cwd()
    app_paths: AppPaths | None = None

    @classmethod
    def resolve_path(cls, value: str | Path) -> Path:
        paths = cls.app_paths
        if paths is None:
            base = cls.default_directory
            paths = AppPaths(base, base / "data", base / "data" / "scenarios", base / "data" / "logs", True)
        return paths.resolve_user_path(value)

    def __init__(self, mode: str = "file", file_filter: str = "Alle Dateien (*.*)", parent=None) -> None:
        super().__init__(parent)
        self.mode = mode
        self.file_filter = file_filter
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(ROW_CONTROL_SPACING)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.edit = QLineEdit()
        self.button = QPushButton("Auswählen")
        configure_line_edit(self.edit)
        self.button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        configure_text_button(self.button)
        self.button.clicked.connect(self._browse)
        # A focus change (including a dialog close) must not commit an
        # untouched path.  On Windows Qt can otherwise attempt CSV discovery
        # for an empty field and show an unrelated warning modal.
        self._last_committed_path = ""
        self.edit.editingFinished.connect(self._commit_edited_path)
        layout.addWidget(self.edit, 1)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.setStretch(0, 1)
        layout.setStretch(1, 0)

    def _commit_edited_path(self) -> None:
        value = self.text()
        if value == self._last_committed_path:
            return
        self._last_committed_path = value
        # Clearing the field already invalidates the structure via textChanged;
        # no file should be read and no modal warning shown for an empty path.
        if value:
            self.pathCommitted.emit(value)

    def _browse(self) -> None:
        raw = self.edit.text().strip()
        default_dir = self.default_directory.absolute()
        if raw:
            candidate = self.resolve_path(raw)
            if self.mode == "directory":
                start_value = candidate
            elif self.mode == "save":
                start_value = candidate
            else:
                start_value = candidate.parent if candidate.suffix else candidate
        else:
            start_value = default_dir

        if self.mode == "directory":
            value = QFileDialog.getExistingDirectory(self, "Ordnerauswahl", str(start_value))
        elif self.mode == "save":
            value, _ = QFileDialog.getSaveFileName(self, "Ausgabedateiauswahl", str(start_value), self.file_filter)
        else:
            value, _ = QFileDialog.getOpenFileName(self, "Dateiauswahl", str(start_value), self.file_filter)
        if value:
            self.edit.setText(value)
            self._last_committed_path = self.text()
            self.pathCommitted.emit(self._last_committed_path)

    def text(self) -> str:
        return self.edit.text().strip()

    def setText(self, value: Any) -> None:
        self.edit.setText(str(value or ""))
        self._last_committed_path = self.text()


TABLE_ACTIONS_HEADER = "Aktionen"
TABLE_ACTION_BUTTON_SIZE = 26
TABLE_ACTION_ICON_SIZE = 17
TABLE_ACTION_SPACING = 1


def _table_action_button(icon_name: str, callback, *, enabled: bool = True) -> QToolButton:
    button = QToolButton()
    button.setProperty(TABLE_ACTION_ICON_PROPERTY, icon_name)
    configure_action_tool_button(
        button,
        icon_name,
        button_size=TABLE_ACTION_BUTTON_SIZE,
        icon_pixels=TABLE_ACTION_ICON_SIZE,
    )
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setEnabled(bool(enabled))
    if callback is not None:
        button.clicked.connect(callback)
    return button


def _table_action_cell(
    *,
    edit=None,
    browse=None,
    remove=None,
    move_up=None,
    move_down=None,
    up_enabled: bool = True,
    down_enabled: bool = True,
) -> QWidget:
    cell = QWidget()
    cell.setObjectName("TableActionCell")
    cell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    cell.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    cell.setStyleSheet("QWidget#TableActionCell { background-color: transparent; border: none; }")
    layout = QHBoxLayout(cell)
    layout.setContentsMargins(2, 1, 2, 1)
    layout.setSpacing(TABLE_ACTION_SPACING)
    layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if edit is not None:
        layout.addWidget(_table_action_button("edit", edit))
    if browse is not None:
        button = _table_action_button("folder", browse)
        button.setObjectName("ExclusionBrowseButton")
        button.setAccessibleName("Datei oder Ordner auswählen")
        layout.addWidget(button)
    if remove is not None:
        layout.addWidget(_table_action_button("delete", remove))
    if move_up is not None:
        layout.addWidget(_table_action_button("up", move_up, enabled=up_enabled))
    if move_down is not None:
        layout.addWidget(_table_action_button("down", move_down, enabled=down_enabled))
    return cell


def _readonly_table_item(text: Any = "", value: Any | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem("" if text is None else str(text))
    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    if value is not None:
        item.setData(Qt.ItemDataRole.UserRole, value)
    return item


def _apply_reference_table_background(table: QTableWidget) -> None:
    palette = table.palette()
    palette.setBrush(QPalette.ColorRole.Base, palette.brush(QPalette.ColorRole.Button))
    table.setPalette(palette)


def _table_add_row_cell(callback) -> QWidget:
    cell = QWidget()
    cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    cell.setStyleSheet("QWidget { background: palette(base); border: 0px; }")
    layout = QHBoxLayout(cell)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
    button = QToolButton(cell)
    button.setObjectName("TableAddButton")
    configure_action_tool_button(
        button,
        "add",
        button_size=TABLE_ACTION_BUTTON_SIZE,
        icon_pixels=TABLE_ACTION_ICON_SIZE,
    )
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.clicked.connect(callback)
    layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
    return cell


def _full_width_add_button(table: QTableWidget) -> QToolButton | None:
    """Return the plus button in the synthetic last row, if present."""
    if table.rowCount() <= 0:
        return None
    cell = table.cellWidget(table.rowCount() - 1, 0)
    if cell is None:
        return None
    button = cell.findChild(QToolButton, "TableAddButton")
    return button if isinstance(button, QToolButton) else None


def _set_full_width_add_enabled(table: QTableWidget, enabled: bool) -> None:
    button = _full_width_add_button(table)
    if button is not None:
        button.setEnabled(bool(enabled))


def _refresh_full_width_add_row(table: QTableWidget) -> None:
    if table.rowCount() <= 0:
        return
    row = table.rowCount() - 1
    table.clearSpans()
    if table.columnCount() > 1:
        table.setSpan(row, 0, 1, table.columnCount())
    table.setRowHeight(row, table.verticalHeader().defaultSectionSize())
    cell = table.cellWidget(row, 0)
    if cell is not None:
        cell.setMinimumWidth(0)
        cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        cell.updateGeometry()


def _append_full_width_add_row(table: QTableWidget, callback) -> int:
    row = table.rowCount()
    table.insertRow(row)
    item = QTableWidgetItem("")
    item.setFlags(Qt.ItemFlag.NoItemFlags)
    table.setItem(row, 0, item)
    table.setCellWidget(row, 0, _table_add_row_cell(callback))
    _refresh_full_width_add_row(table)
    return row



class InlineStringLineEdit(QLineEdit):
    cancelRequested = Signal()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.cancelRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class StringListEditor(QWidget):
    changed = Signal()

    def __init__(self, title: str = "Wert", defaults: list[str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.title = title
        self._inline_editor: InlineStringLineEdit | None = None
        self._inline_editor_host: QWidget | None = None
        self._inline_edit_row = -1
        self._inline_original_value = ""
        self._inline_is_new_row = False
        self._closing_inline_editor = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([title, TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(self.table, 1, 4, button_size=TABLE_ACTION_BUTTON_SIZE, spacing=TABLE_ACTION_SPACING, icon_pixels=TABLE_ACTION_ICON_SIZE)
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 1)
        add_resizable_view(layout, self.table, stretch=1)
        self.action_layout = QVBoxLayout()
        self.action_layout.setContentsMargins(0, 0, 0, 0)
        self.action_layout.setSpacing(6)
        layout.addLayout(self.action_layout)
        self._append_add_row()
        self.set_values(defaults or [])

    def _data_row_count(self) -> int:
        return max(0, self.table.rowCount() - 1)

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add)

    def _set_action_cell(self, row: int) -> None:
        count = self._data_row_count()
        self.table.setCellWidget(
            row,
            1,
            _table_action_cell(
                edit=lambda _checked=False, r=row: self._edit_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self._data_row_count()):
            self._set_action_cell(row)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, self.table.columnCount() - 1, icon_pixels=TABLE_ACTION_ICON_SIZE)

    def _detach_inline_editor(self) -> None:
        if self._inline_editor is None or self._closing_inline_editor:
            return
        row = self._inline_edit_row
        host = self._inline_editor_host
        self._closing_inline_editor = True
        self._inline_editor = None
        self._inline_editor_host = None
        self._inline_edit_row = -1
        self._inline_original_value = ""
        self._inline_is_new_row = False
        try:
            if 0 <= row < self.table.rowCount():
                self.table.removeCellWidget(row, 0)
            if host is not None:
                host.deleteLater()
        finally:
            self._closing_inline_editor = False

    def _restore_or_remove_inline_row(self, row: int, original: str, is_new_row: bool) -> None:
        if is_new_row:
            if 0 <= row < self._data_row_count():
                self.table.removeRow(row)
            self._refresh_actions()
        elif 0 <= row < self._data_row_count():
            self.table.setItem(row, 0, _readonly_table_item(original))
            self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _commit_inline_edit(self) -> bool:
        editor = self._inline_editor
        if editor is None or self._closing_inline_editor:
            return True
        row = self._inline_edit_row
        original = self._inline_original_value
        is_new_row = self._inline_is_new_row
        updated = editor.text().strip()
        if row < 0 or row >= self._data_row_count():
            self._detach_inline_editor()
            return False
        duplicate = bool(updated) and any(
            other_row != row
            and (other_item := self.table.item(other_row, 0)) is not None
            and other_item.text().strip().casefold() == updated.casefold()
            for other_row in range(self._data_row_count())
        )
        self._detach_inline_editor()
        if not updated:
            self._restore_or_remove_inline_row(row, original, is_new_row)
            return False
        if duplicate:
            self._restore_or_remove_inline_row(row, original, is_new_row)
            QMessageBox.information(self, self.title, f"{updated} ist bereits vorhanden")
            return False
        self.table.setItem(row, 0, _readonly_table_item(updated))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
        if updated != original or is_new_row:
            self.changed.emit()
        return True

    def _cancel_inline_edit(self) -> None:
        editor = self._inline_editor
        if editor is None or self._closing_inline_editor:
            return
        row = self._inline_edit_row
        original = self._inline_original_value
        is_new_row = self._inline_is_new_row
        self._detach_inline_editor()
        self._restore_or_remove_inline_row(row, original, is_new_row)

    def _begin_inline_edit(self, row: int, *, is_new_row: bool = False) -> None:
        if self._inline_editor is not None:
            if row == self._inline_edit_row:
                self._inline_editor.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            self._commit_inline_edit()
        if row < 0 or row >= self._data_row_count():
            return
        item = self.table.item(row, 0)
        original = item.text().strip() if item is not None else ""
        editor = configure_line_edit(InlineStringLineEdit(self.table))
        editor.setObjectName("StringListInlineEditor")
        editor.setText(original)
        editor.setPlaceholderText(self.title)

        host = QWidget(self.table)
        host_layout = QHBoxLayout(host)
        host_layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        host_layout.setSpacing(0)
        host_layout.addWidget(editor)

        self._inline_editor = editor
        self._inline_editor_host = host
        self._inline_edit_row = row
        self._inline_original_value = original
        self._inline_is_new_row = bool(is_new_row)
        editor.editingFinished.connect(self._commit_inline_edit)
        editor.cancelRequested.connect(self._cancel_inline_edit)

        self.table.setCellWidget(row, 0, host)
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
        self.table.setCurrentCell(row, 0)
        self.table.selectRow(row)
        if item is not None:
            self.table.scrollToItem(item)
        editor.setFocus(Qt.FocusReason.OtherFocusReason)
        editor.setCursorPosition(len(editor.text()))

    def _add(self) -> None:
        self._commit_inline_edit()
        row = self._data_row_count()
        self.table.insertRow(row)
        self.table.setItem(row, 0, _readonly_table_item(""))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
        self._set_action_cell(row)
        self._refresh_actions()
        self._begin_inline_edit(row, is_new_row=True)

    def _edit_row(self, row: int) -> None:
        self._begin_inline_edit(row)

    def _remove_row(self, row: int) -> None:
        self._commit_inline_edit()
        if row < 0 or row >= self._data_row_count():
            return
        self.table.removeRow(row)
        self._refresh_actions()
        self.changed.emit()

    def _move_row(self, row: int, direction: int) -> None:
        self._commit_inline_edit()
        target = row + int(direction)
        count = self._data_row_count()
        if row < 0 or target < 0 or row >= count or target >= count:
            return
        current = self.table.item(row, 0)
        target_item = self.table.item(target, 0)
        current_text = current.text() if current else ""
        target_text = target_item.text() if target_item else ""
        self.table.setItem(row, 0, _readonly_table_item(target_text))
        self.table.setItem(target, 0, _readonly_table_item(current_text))
        self.table.selectRow(target)
        self._refresh_actions()
        self.changed.emit()

    def values(self) -> list[str]:
        self._commit_inline_edit()
        result: list[str] = []
        for row in range(self._data_row_count()):
            item = self.table.item(row, 0)
            text = item.text().strip() if item else ""
            if text:
                result.append(text)
        return result

    def set_values(self, values: list[Any]) -> None:
        self._cancel_inline_edit()
        self.table.setRowCount(0)
        self._append_add_row()
        for value in values or []:
            text = str(value).strip()
            if not text:
                continue
            row = self._data_row_count()
            self.table.insertRow(row)
            self.table.setItem(row, 0, _readonly_table_item(text))
            self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
            self._set_action_cell(row)
        self._refresh_actions()

    def add_action_button(self, label: str, callback) -> None:
        button = QPushButton(label)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.clicked.connect(callback)
        self.action_layout.addWidget(button)



def normalize_extension_text(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("*."):
        text = text[1:]
    if text and not text.startswith("."):
        text = "." + text
    return text


class InlineExtensionLineEdit(QLineEdit):
    cancelRequested = Signal()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.cancelRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ExtensionFilterEditor(QWidget):

    def __init__(self, include: list[str] | None = None, exclude: list[str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._groups: list[QButtonGroup] = []
        self._inline_editor: InlineExtensionLineEdit | None = None
        self._inline_editor_host: QWidget | None = None
        self._inline_edit_row = -1
        self._inline_original_value = ""
        self._inline_is_new_row = False
        self._closing_inline_editor = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Dateiendung", "Ein", "Aus", TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table)
        self.table.verticalHeader().setDefaultSectionSize(EXTENSION_INLINE_ROW_HEIGHT)
        self.table.verticalHeader().setMinimumSectionSize(EXTENSION_INLINE_ROW_HEIGHT)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        configure_table_actions_column(self.table, 3, 4, button_size=TABLE_ACTION_BUTTON_SIZE, spacing=TABLE_ACTION_SPACING, icon_pixels=TABLE_ACTION_ICON_SIZE)
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 1)
        add_resizable_view(layout, self.table, stretch=1)

        excluded = {normalize_extension_text(value) for value in (exclude or []) if normalize_extension_text(value)}
        seen: set[str] = set()
        rows: list[tuple[str, str]] = []
        for value in list(include or []) + list(exclude or []):
            extension = normalize_extension_text(value)
            if not extension or extension in seen:
                continue
            seen.add(extension)
            rows.append((extension, "exclude" if extension in excluded else "include"))
        self._rebuild(rows)

    def _data_row_count(self) -> int:
        return max(0, self.table.rowCount() - 1)

    def _row_mode(self, row: int) -> str:
        if 0 <= row < len(self._groups):
            buttons = self._groups[row].buttons()
            if len(buttons) > 1 and buttons[1].isChecked():
                return "exclude"
        return "include"

    def _rows_data(self) -> list[tuple[str, str]]:
        rows: list[tuple[str, str]] = []
        for row in range(self._data_row_count()):
            item = self.table.item(row, 0)
            extension = normalize_extension_text(item.text()) if item else ""
            rows.append((extension, self._row_mode(row)))
        return rows

    def _remove_data_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.removeRow(row)
        if 0 <= row < len(self._groups):
            group = self._groups.pop(row)
            group.deleteLater()

    def _detach_inline_editor(self) -> None:
        if self._inline_editor is None or self._closing_inline_editor:
            return
        row = self._inline_edit_row
        host = self._inline_editor_host
        self._closing_inline_editor = True
        self._inline_editor = None
        self._inline_editor_host = None
        self._inline_edit_row = -1
        self._inline_original_value = ""
        self._inline_is_new_row = False
        try:
            if row >= 0 and row < self.table.rowCount():
                self.table.removeCellWidget(row, 0)
            if host is not None:
                host.deleteLater()
        finally:
            self._closing_inline_editor = False

    def _restore_or_remove_inline_row(self, row: int, original: str, is_new_row: bool) -> None:
        if is_new_row:
            self._remove_data_row(row)
            self._refresh_actions()
        elif 0 <= row < self._data_row_count():
            self.table.setItem(row, 0, _readonly_table_item(original))
            self.table.setRowHeight(row, max(self.table.rowHeight(row), EXTENSION_INLINE_ROW_HEIGHT))

    def _commit_inline_edit(self) -> bool:
        editor = self._inline_editor
        if editor is None or self._closing_inline_editor:
            return True

        row = self._inline_edit_row
        original = self._inline_original_value
        is_new_row = self._inline_is_new_row
        extension = normalize_extension_text(editor.text())
        if row < 0 or row >= self._data_row_count():
            self._detach_inline_editor()
            return False

        duplicate = bool(extension) and any(
            other_row != row
            and (other_item := self.table.item(other_row, 0)) is not None
            and normalize_extension_text(other_item.text()).casefold() == extension.casefold()
            for other_row in range(self._data_row_count())
        )

        self._detach_inline_editor()
        if not extension:
            self._restore_or_remove_inline_row(row, original, is_new_row)
            return False
        if duplicate:
            self._restore_or_remove_inline_row(row, original, is_new_row)
            QMessageBox.information(self, "Dateiendung", f"{extension} ist bereits vorhanden")
            return False

        self.table.setItem(row, 0, _readonly_table_item(extension))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), EXTENSION_INLINE_ROW_HEIGHT))
        return True

    def _cancel_inline_edit(self) -> None:
        editor = self._inline_editor
        if editor is None or self._closing_inline_editor:
            return
        row = self._inline_edit_row
        original = self._inline_original_value
        is_new_row = self._inline_is_new_row
        self._detach_inline_editor()
        self._restore_or_remove_inline_row(row, original, is_new_row)

    def _begin_inline_edit(self, row: int, *, is_new_row: bool = False) -> None:
        if self._inline_editor is not None:
            if row == self._inline_edit_row:
                self._inline_editor.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            self._commit_inline_edit()
        if row < 0 or row >= self._data_row_count():
            return

        item = self.table.item(row, 0)
        original = normalize_extension_text(item.text()) if item else ""
        editor = configure_line_edit(InlineExtensionLineEdit(self.table))
        editor.setObjectName("ExtensionInlineEditor")
        editor.setText(original)

        host = QWidget(self.table)
        host_layout = QHBoxLayout(host)
        host_layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        host_layout.setSpacing(0)
        host_layout.addWidget(editor)

        self._inline_editor = editor
        self._inline_editor_host = host
        self._inline_edit_row = row
        self._inline_original_value = original
        self._inline_is_new_row = bool(is_new_row)
        editor.editingFinished.connect(self._commit_inline_edit)
        editor.cancelRequested.connect(self._cancel_inline_edit)

        self.table.setCellWidget(row, 0, host)
        self.table.setRowHeight(row, max(self.table.rowHeight(row), EXTENSION_INLINE_ROW_HEIGHT))
        self.table.setCurrentCell(row, 0)
        self.table.selectRow(row)
        self.table.scrollToItem(item)
        editor.setFocus(Qt.FocusReason.OtherFocusReason)
        editor.setCursorPosition(len(editor.text()))

    def _insert_data_row(self, value: str, mode: str = "include") -> None:
        row = self._data_row_count()
        self.table.insertRow(row)
        self.table.setItem(row, 0, _readonly_table_item(normalize_extension_text(value)))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), EXTENSION_INLINE_ROW_HEIGHT))

        group = QButtonGroup(self.table)
        include = QRadioButton()
        exclude = QRadioButton()
        group.addButton(include)
        group.addButton(exclude)
        include.setChecked(mode != "exclude")
        exclude.setChecked(mode == "exclude")
        include_box = QWidget()
        include_layout = QHBoxLayout(include_box)
        include_layout.setContentsMargins(0, 0, 0, 0)
        include_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        include_layout.addWidget(include)
        exclude_box = QWidget()
        exclude_layout = QHBoxLayout(exclude_box)
        exclude_layout.setContentsMargins(0, 0, 0, 0)
        exclude_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        exclude_layout.addWidget(exclude)
        self.table.setCellWidget(row, 1, include_box)
        self.table.setCellWidget(row, 2, exclude_box)
        self._groups.insert(row, group)
        self._set_action_cell(row)

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add)

    def _set_action_cell(self, row: int) -> None:
        count = self._data_row_count()
        previous = self.table.cellWidget(row, 3)
        if previous is not None:
            # Qt defers deleting replaced cell widgets. A nested modal loop
            # can otherwise keep the old actions visible over the value cell.
            previous.hide()
        self.table.setCellWidget(
            row,
            3,
            _table_action_cell(
                edit=lambda _checked=False, r=row: self._edit_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self._data_row_count()):
            self._set_action_cell(row)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, self.table.columnCount() - 1, icon_pixels=TABLE_ACTION_ICON_SIZE)

    def _rebuild(self, rows: list[tuple[str, str]]) -> None:
        self._cancel_inline_edit()
        self.table.setRowCount(0)
        for group in self._groups:
            group.deleteLater()
        self._groups.clear()
        self._append_add_row()
        for value, mode in rows:
            self._insert_data_row(value, mode)
        self._refresh_actions()

    def _add(self) -> None:
        self._commit_inline_edit()
        row = self._data_row_count()
        self._insert_data_row("", "include")
        self._refresh_actions()
        self._begin_inline_edit(row, is_new_row=True)

    def _edit_row(self, row: int) -> None:
        self._begin_inline_edit(row)

    def _remove_row(self, row: int) -> None:
        self._commit_inline_edit()
        if row < 0 or row >= self._data_row_count():
            return
        self._remove_data_row(row)
        self._refresh_actions()

    def _move_row(self, row: int, delta: int) -> None:
        self._commit_inline_edit()
        target = row + delta
        rows = self._rows_data()
        if row < 0 or target < 0 or row >= len(rows) or target >= len(rows):
            return
        rows[row], rows[target] = rows[target], rows[row]
        self._rebuild(rows)
        self.table.selectRow(target)

    def values(self) -> tuple[list[str], list[str]]:
        self._commit_inline_edit()
        include: list[str] = []
        exclude: list[str] = []
        for value, mode in self._rows_data():
            if not value:
                continue
            (exclude if mode == "exclude" else include).append(value)
        return include, exclude


class DiscoveredColumnViewer(QWidget):
    def __init__(self, values: list[str] | None = None, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        set_editable_list_minimum_rows(self.list)
        add_resizable_view(layout, self.list, stretch=1)
        buttons = QHBoxLayout()
        self.buttons_layout = buttons
        layout.addLayout(buttons)
        self.set_values(values or [])

    def values(self) -> list[str]:
        return [self.list.item(index).text() for index in range(self.list.count())]

    def set_values(self, values: list[Any]) -> None:
        self.list.clear()
        for value in values or []:
            text = str(value).strip()
            if text:
                self.list.addItem(text)

    def add_action_button(self, label: str, callback) -> None:
        button = QPushButton(label)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.clicked.connect(callback)
        self.buttons_layout.insertWidget(0, button, 1)


class CheckableColumnEditor(QWidget):

    def __init__(
        self,
        selected: list[str] | None = None,
        order: list[str] | None = None,
        parent=None,
        *,
        show_row_numbers: bool = True,
    ) -> None:
        super().__init__(parent)
        self._selected_seed = [str(value) for value in (selected or [])]
        self._order_seed = [str(value) for value in (order or [])]
        self._available_signature: tuple[str, ...] | None = None
        self._unavailable_columns: set[str] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Spalte", TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table, visible=bool(show_row_numbers))
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(self.table, 1, 2, button_size=TABLE_ACTION_BUTTON_SIZE, spacing=TABLE_ACTION_SPACING, icon_pixels=TABLE_ACTION_ICON_SIZE)
        set_editable_list_minimum_rows(self.table)
        add_resizable_view(layout, self.table, stretch=1)
        self.action_layout = QVBoxLayout()
        self.action_layout.setContentsMargins(0, 0, 0, 0)
        self.action_layout.setSpacing(6)
        layout.addLayout(self.action_layout)
        buttons = QHBoxLayout()
        self.buttons_layout = buttons
        select_all = QPushButton("Alle auswählen")
        select_none = QPushButton("Auswahl aufheben")
        for button in (select_all, select_none):
            button.setStyleSheet("QPushButton { padding-left: 16px; padding-right: 16px; }")
            button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        select_all.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        select_none.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        buttons.addWidget(select_all)
        buttons.addWidget(select_none)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        if self._selected_seed or self._order_seed:
            seed_available = merge_column_order(self._order_seed or self._selected_seed, self._selected_seed)
            self.set_available_columns(seed_available, self._selected_seed, self._order_seed or seed_available)

    def _set_all(self, state: Qt.CheckState) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                raw = str(item.data(Qt.ItemDataRole.UserRole) or item.text()).replace(" (nicht verfügbar)", "")
                if state == Qt.CheckState.Checked and raw in self._unavailable_columns:
                    item.setCheckState(Qt.CheckState.Unchecked)
                else:
                    item.setCheckState(state)

    def _set_action_cell(self, row: int) -> None:
        count = self.table.rowCount()
        self.table.setCellWidget(
            row,
            1,
            _table_action_cell(
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self.table.rowCount()):
            self._set_action_cell(row)
        refresh_table_action_icons(self.table, 1, icon_pixels=TABLE_ACTION_ICON_SIZE)

    def _move_row(self, row: int, delta: int) -> None:
        target = row + delta
        count = self.table.rowCount()
        if row < 0 or target < 0 or row >= count or target >= count:
            return
        current = self.table.item(row, 0)
        target_item = self.table.item(target, 0)
        if current is None or target_item is None:
            return
        current_text = str(current.data(Qt.ItemDataRole.UserRole) or current.text()).replace(" (nicht verfügbar)", "")
        current_state = current.checkState()
        target_text = str(target_item.data(Qt.ItemDataRole.UserRole) or target_item.text()).replace(" (nicht verfügbar)", "")
        target_state = target_item.checkState()
        self.table.setItem(row, 0, self._column_item(target_text, target_state))
        self.table.setItem(target, 0, self._column_item(current_text, current_state))
        self.table.selectRow(target)
        self._refresh_actions()

    def _column_item(self, column: str, state: Qt.CheckState) -> QTableWidgetItem:
        display = f"{column} (nicht verfügbar)" if column in self._unavailable_columns else column
        item = QTableWidgetItem(display)
        item.setData(Qt.ItemDataRole.UserRole, column)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(state)
        if column in self._unavailable_columns:
            item.setBackground(QBrush(QColor(ERROR_BACKGROUND)))
            item.setForeground(QBrush(QColor(ERROR_TEXT)))
        return item

    def set_available_columns(
        self,
        columns: list[str],
        selected: list[str] | None = None,
        order: list[str] | None = None,
    ) -> None:
        normalized = normalize_column_names(columns)
        signature = tuple(normalized)
        if selected is None and order is None and signature == self._available_signature:
            return

        current_order = self.order_values()
        current_states = {
            str(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) or self.table.item(row, 0).text()).replace(" (nicht verfügbar)", ""):
                self.table.item(row, 0).checkState()
            for row in range(self.table.rowCount())
            if self.table.item(row, 0) is not None
        }
        selected_values = normalize_column_names(selected or []) if selected is not None else []
        explicit_order = normalize_column_names(order or []) if order is not None else []
        preferred_order = explicit_order or current_order or self._order_seed or self._selected_seed
        if selected is not None:
            selected_for_missing = set(selected_values)
        elif current_states:
            selected_for_missing = {column for column, state in current_states.items() if state == Qt.CheckState.Checked}
        else:
            selected_for_missing = set(self._selected_seed)
        available_set = set(normalized)
        missing_selected = [
            str(value) for value in preferred_order
            if str(value) in selected_for_missing and str(value) not in available_set
        ]
        for value in selected_for_missing:
            if value not in available_set and value not in missing_selected:
                missing_selected.append(value)
        self._unavailable_columns = set(missing_selected)
        ordered_columns = merge_column_order(normalized, preferred_order) + missing_selected

        explicit_selection = selected is not None and bool(selected_values)
        selected_set = set(selected_values)
        seed_selected = set(self._selected_seed)

        self._available_signature = signature
        self.table.setRowCount(0)
        for column in ordered_columns:
            row = self.table.rowCount()
            self.table.insertRow(row)
            if explicit_selection:
                state = Qt.CheckState.Checked if column in selected_set else Qt.CheckState.Unchecked
            elif column in current_states:
                state = current_states[column]
            elif seed_selected:
                state = Qt.CheckState.Checked if column in seed_selected else Qt.CheckState.Unchecked
            else:
                state = Qt.CheckState.Checked
            self.table.setItem(row, 0, self._column_item(column, state))
            self._set_action_cell(row)
        self._refresh_actions()

    def values(self) -> list[str]:
        result: list[str] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                result.append(str(item.data(Qt.ItemDataRole.UserRole) or item.text()).replace(" (nicht verfügbar)", ""))
        return result

    def order_values(self) -> list[str]:
        result: list[str] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                result.append(str(item.data(Qt.ItemDataRole.UserRole) or item.text()).replace(" (nicht verfügbar)", ""))
        return result

    def add_action_button(self, label: str, callback) -> None:
        button = QPushButton(label)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.clicked.connect(callback)
        self.action_layout.addWidget(button)


class MultiSourceKeyEditor(QWidget):

    changed = Signal()
    MIN_SOURCE_COLUMN_WIDTH = 190

    def __init__(self, keys: list[dict[str, Any]] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._seed_keys = [
            {str(name): str(column) for name, column in item.items() if str(column).strip()}
            for item in (keys or [])
            if isinstance(item, dict)
        ]
        self._sources: list[dict[str, Any]] = []
        self._sources_signature: tuple[Any, ...] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 1)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        configure_task_table_row_numbers(self.table)
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 1)
        add_resizable_view(layout, self.table, stretch=1)
        self._configure_headers()
        self._append_add_row()
        self._refresh_add_button_state()

    @property
    def _action_column(self) -> int:
        return max(1, len(self._sources))

    def _data_row_count(self) -> int:
        return max(0, self.table.rowCount() - 1)

    @staticmethod
    def _control_host(control: QWidget) -> QWidget:
        host = QWidget()
        host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        layout.setSpacing(0)
        layout.addWidget(control)
        return host

    def _configure_headers(self) -> None:
        source_count = len(self._sources)
        data_columns = max(1, source_count)
        self.table.setColumnCount(data_columns + 1)
        source_headers = [source["label"] for source in self._sources] if self._sources else ["Schlüssel"]
        self.table.setHorizontalHeaderLabels([*source_headers, TABLE_ACTIONS_HEADER])
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        for column in range(data_columns):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(column, self.MIN_SOURCE_COLUMN_WIDTH)
        configure_table_actions_column(
            self.table,
            data_columns,
            4,
            button_size=TABLE_ACTION_BUTTON_SIZE,
            spacing=TABLE_ACTION_SPACING,
            icon_pixels=TABLE_ACTION_ICON_SIZE,
        )

    def _source_item(self, source: dict[str, Any], value: str) -> QTableWidgetItem:
        selected = str(value or "").strip()
        columns = normalize_column_names(source.get("columns", []) or [])
        invalid = bool(selected and selected not in columns)
        display = selected or "Nicht ausgewählt"
        if invalid:
            display = f"{selected} (nicht verfügbar)"
        item = _readonly_table_item(display, selected)
        if invalid:
            item.setBackground(QBrush(QColor(ERROR_BACKGROUND)))
            item.setForeground(QBrush(QColor(ERROR_TEXT)))
        return item

    def _combo_at(self, row: int, column: int) -> QComboBox | None:
        host = self.table.cellWidget(row, column)
        if isinstance(host, QComboBox):
            return host
        if isinstance(host, QWidget):
            return host.findChild(QComboBox)
        return None

    def _cell_value(self, row: int, column: int) -> str:
        combo = self._combo_at(row, column)
        if combo is not None:
            return str(combo.currentData() or "").strip()
        item = self.table.item(row, column)
        if item is None:
            return ""
        raw = item.data(Qt.ItemDataRole.UserRole)
        return str(raw if raw is not None else item.text()).strip()

    def _install_source_combo(self, row: int, column_index: int, source: dict[str, Any], value: str) -> None:
        selected = str(value or "").strip()
        columns = normalize_column_names(source.get("columns", []) or [])
        combo = DeferredPopupComboBox(320, self.table)
        combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.addItem("Spalte auswählen", "")
        for column in columns:
            combo.addItem(column, column)
        index = combo.findData(selected)
        if selected and index < 0:
            combo.addItem(f"{selected} (nicht verfügbar)", selected)
            index = combo.findData(selected)
            combo.setStyleSheet(
                f"QComboBox {{ background-color: {ERROR_BACKGROUND}; color: {ERROR_TEXT}; border: 1px solid {ERROR_BORDER}; }}"
            )
        combo.setCurrentIndex(max(0, index))
        combo.currentIndexChanged.connect(
            lambda _index, r=row, c=column_index, control=combo: self._source_changed(r, c, control)
        )
        self.table.setCellWidget(row, column_index, self._control_host(combo))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _set_source_cell(self, row: int, column_index: int, source: dict[str, Any], value: str) -> None:
        self.table.setItem(row, column_index, self._source_item(source, value))
        self._install_source_combo(row, column_index, source, value)

    def _source_changed(self, row: int, column: int, combo: QComboBox) -> None:
        if row < 0 or row >= self._data_row_count() or column < 0 or column >= len(self._sources):
            return
        value = str(combo.currentData() or "").strip()
        source = self._sources[column]
        valid_values = set(normalize_column_names(source.get("columns", []) or []))
        if not value or value in valid_values:
            combo.setStyleSheet("")
        item = self.table.item(row, column)
        if item is None:
            item = self._source_item(source, value)
            self.table.setItem(row, column, item)
        else:
            item.setText(value or "Nicht ausgewählt")
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setBackground(QBrush())
            item.setForeground(QBrush())
        self._refresh_add_button_state()
        self.changed.emit()

    def _current_rows(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for row in range(self._data_row_count()):
            mapping: dict[str, str] = {}
            for column_index, source in enumerate(self._sources):
                value = self._cell_value(row, column_index)
                if value:
                    mapping[str(source["input_name"])] = value
            rows.append(mapping)
        return rows

    def _row_complete(self, row: int) -> bool:
        return bool(self._sources) and all(self._cell_value(row, column) for column in range(len(self._sources)))

    def has_incomplete_rows(self) -> bool:
        return any(not self._row_complete(row) for row in range(self._data_row_count()))

    def is_complete(self) -> bool:
        return len(self._sources) >= 2 and self._data_row_count() > 0 and not self.has_incomplete_rows()

    def _can_add_row(self) -> bool:
        return len(self._sources) >= 2 and not self.has_incomplete_rows()

    def _refresh_add_button_state(self) -> None:
        _set_full_width_add_enabled(self.table, self._can_add_row())

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_inline_row)

    def _set_action_cell(self, row: int) -> None:
        count = self._data_row_count()
        previous = self.table.cellWidget(row, self._action_column)
        if previous is not None:
            # Qt defers deletion past a nested modal loop. Hide the replaced
            # controls now so they cannot reappear at the viewport origin.
            previous.hide()
        self.table.setCellWidget(
            row,
            self._action_column,
            _table_action_cell(
                edit=lambda _checked=False, r=row: self._edit_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self._data_row_count()):
            self._set_action_cell(row)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, self.table.columnCount() - 1, icon_pixels=TABLE_ACTION_ICON_SIZE)
        self._refresh_add_button_state()

    def set_sources(self, sources: list[dict[str, Any]]) -> None:
        normalized_sources = [
            {
                "input_name": str(item.get("input_name", "")),
                "reference": str(item.get("reference", "")),
                "label": str(item.get("label", item.get("reference", ""))),
                "columns": normalize_column_names(item.get("columns", []) or []),
            }
            for item in sources
            if str(item.get("input_name", "")).strip() and str(item.get("reference", "")).strip()
        ]
        signature = tuple(
            (item["input_name"], item["reference"], tuple(item["columns"]))
            for item in normalized_sources
        )
        if signature == self._sources_signature:
            return

        old_sources = list(self._sources)
        current = self._current_rows() if self._sources else []
        current_by_reference: list[dict[str, str]] = []
        for mapping in current:
            by_reference: dict[str, str] = {}
            for source in old_sources:
                value = str(mapping.get(str(source["input_name"]), "") or "").strip()
                if value:
                    by_reference[str(source["reference"])] = value
            current_by_reference.append(by_reference)

        self._sources = normalized_sources
        self._sources_signature = signature
        rows = [
            {
                str(source["input_name"]): by_reference.get(str(source["reference"]), "")
                for source in self._sources
                if by_reference.get(str(source["reference"]), "")
            }
            for by_reference in current_by_reference
        ] if current_by_reference else [dict(item) for item in self._seed_keys]

        self.table.setRowCount(0)
        self._configure_headers()
        self._append_add_row()
        for mapping in rows:
            self.add_row(mapping, emit=False)
        self._refresh_actions()
        self.changed.emit()

    def _add_inline_row(self) -> None:
        if not self._can_add_row():
            return
        row = self._data_row_count()
        self.add_row({}, emit=False)
        self.table.setCurrentCell(row, 0)
        combo = self._combo_at(row, 0)
        if combo is not None:
            combo.setFocus(Qt.FocusReason.OtherFocusReason)
            combo.showPopup()
        self._refresh_add_button_state()
        self.changed.emit()

    def add_row(self, mapping: dict[str, str] | None = None, *, emit: bool = True) -> None:
        mapping = mapping or {}
        row = self._data_row_count()
        self.table.insertRow(row)
        for column_index, source in enumerate(self._sources):
            input_name = str(source["input_name"])
            self._set_source_cell(row, column_index, source, str(mapping.get(input_name, "")))
        self._set_action_cell(row)
        self._refresh_actions()
        if emit:
            self.changed.emit()

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        target_column = next(
            (column for column in range(len(self._sources)) if not self._cell_value(row, column)),
            0,
        )
        self.table.setCurrentCell(row, target_column)
        combo = self._combo_at(row, target_column)
        if combo is not None:
            combo.setFocus(Qt.FocusReason.OtherFocusReason)
            combo.showPopup()

    def _remove_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.removeRow(row)
        self._refresh_actions()
        self.changed.emit()

    def _move_row(self, row: int, direction: int) -> None:
        target = row + int(direction)
        rows = self._current_rows()
        if row < 0 or target < 0 or row >= len(rows) or target >= len(rows):
            return
        rows[row], rows[target] = rows[target], rows[row]
        self.table.setRowCount(0)
        self._configure_headers()
        self._append_add_row()
        for mapping in rows:
            self.add_row(mapping, emit=False)
        self.table.setCurrentCell(target, 0)
        self._refresh_actions()
        self.changed.emit()

    def value(self) -> list[dict[str, str]]:
        return [mapping for mapping in self._current_rows() if any(mapping.values())]


class MultiFileEditor(QWidget):
    default_directory = Path.cwd()

    def __init__(self, file_filter: str, parent=None) -> None:
        super().__init__(parent)
        self.file_filter = file_filter
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        set_editable_list_minimum_rows(self.list)
        add_resizable_view(layout, self.list, stretch=1)
        buttons = QHBoxLayout()
        add = QPushButton("Dateien auswählen…")
        remove = QPushButton("Löschen")
        add.clicked.connect(self._add)
        remove.clicked.connect(self._remove)
        for button in (add, remove):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def _add(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Dateiauswahl", str(self.default_directory.resolve()), self.file_filter)
        existing = set(self.values())
        for path in files:
            if path not in existing:
                self.list.addItem(path)
                existing.add(path)

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def values(self) -> list[str]:
        return [self.list.item(index).text() for index in range(self.list.count())]

    def set_values(self, values: list[Any]) -> None:
        self.list.clear()
        for value in values or []:
            if str(value).strip():
                self.list.addItem(str(value))


class SimpleTableEditor(QWidget):

    def __init__(
        self,
        headers: list[str],
        combo_columns: dict[int, list[tuple[str, str]]] | None = None,
        parent=None,
        *,
        required_columns: set[int] | None = None,
    ) -> None:
        super().__init__(parent)
        self.headers = headers
        self.combo_columns = combo_columns or {}
        self.required_columns = set(required_columns or set())
        self._combo_option_signatures: dict[int, tuple[str, ...]] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(headers) + 1)
        self.table.setHorizontalHeaderLabels([*headers, TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table)
        for column in range(len(headers)):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(self.table, len(headers), 4, button_size=TABLE_ACTION_BUTTON_SIZE, spacing=TABLE_ACTION_SPACING, icon_pixels=TABLE_ACTION_ICON_SIZE)
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 1)
        add_resizable_view(layout, self.table, stretch=1)
        self.action_layout = QVBoxLayout()
        self.action_layout.setContentsMargins(0, 0, 0, 0)
        self.action_layout.setSpacing(6)
        layout.addLayout(self.action_layout)
        self._append_add_row()
        self._refresh_add_button_state()

    @property
    def _action_column(self) -> int:
        return len(self.headers)

    def _data_row_count(self) -> int:
        return max(0, self.table.rowCount() - 1)

    def _combo_label(self, column: int, value: Any) -> str:
        text = "" if value is None else str(value)
        for label, data in self.combo_columns.get(column, []):
            if str(data) == text:
                return str(label)
        if text and column in self.combo_columns:
            return f"{text} (nicht verfügbar)"
        return text

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        raw = "" if value is None else str(value)
        is_invalid_combo = False
        if column in self.combo_columns and raw:
            valid_values = {str(data) for _label, data in self.combo_columns.get(column, [])}
            is_invalid_combo = raw not in valid_values
        display = self._combo_label(column, raw) if column in self.combo_columns else raw
        item = _readonly_table_item(display, raw)
        if is_invalid_combo:
            item.setBackground(QBrush(QColor(ERROR_BACKGROUND)))
            item.setForeground(QBrush(QColor(ERROR_TEXT)))
        self.table.setItem(row, column, item)

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_via_dialog)

    def has_incomplete_required_rows(self) -> bool:
        for row in range(self._data_row_count()):
            if any(not self._cell_value(row, column) for column in self.required_columns):
                return True
        return False

    def _can_add_row(self) -> bool:
        return not self.has_incomplete_required_rows()

    def _refresh_add_button_state(self) -> None:
        _set_full_width_add_enabled(self.table, self._can_add_row())

    def _set_action_cell(self, row: int) -> None:
        count = self._data_row_count()
        self.table.setCellWidget(
            row,
            self._action_column,
            _table_action_cell(
                edit=lambda _checked=False, r=row: self._edit_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self._data_row_count()):
            self._set_action_cell(row)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, self.table.columnCount() - 1, icon_pixels=TABLE_ACTION_ICON_SIZE)
        self._refresh_add_button_state()

    def _edit_values_dialog(self, title: str, values: list[Any]) -> list[str] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        root = QVBoxLayout(dialog)
        form = configure_vertical_form(QFormLayout())
        editors: list[QWidget] = []
        for column, header in enumerate(self.headers):
            current = values[column] if column < len(values) else ""
            if column in self.combo_columns:
                options = self.combo_columns[column]
                current_text = "" if current is None else str(current)
                option_values = {str(data) for _label, data in options}
                use_radio = (
                    2 <= len(options) <= 3
                    and sum(len(label) for label, _data in options) <= 82
                    and (not current_text or current_text in option_values)
                )
                if use_radio:
                    editor = InlineRadioChoice(options, current_text)
                else:
                    editor = DeferredPopupComboBox(340)
                    for label, data in options:
                        editor.addItem(label, data)
                    index = editor.findData(current_text)
                    if index < 0:
                        index = editor.findText(current_text)
                    if index < 0 and current_text:
                        editor.addItem(f"{current_text} (nicht verfügbar)", current_text)
                        index = editor.findData(current_text)
                    editor.setCurrentIndex(max(0, index))
            else:
                editor = QLineEdit("" if current is None else str(current))
            editors.append(editor)
            form.addRow(f"{header}:", editor)
        root.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        save_button = buttons.button(QDialogButtonBox.StandardButton.Ok)

        def editor_value(editor: QWidget) -> str:
            if isinstance(editor, (QComboBox, InlineRadioChoice)):
                data = editor.currentData()
                return str(data if data is not None else editor.currentText()).strip()
            if isinstance(editor, QLineEdit):
                return editor.text().strip()
            return ""

        def refresh_save_state() -> None:
            save_button.setEnabled(
                all(
                    column < len(editors) and bool(editor_value(editors[column]))
                    for column in self.required_columns
                )
            )

        for editor in editors:
            if isinstance(editor, (QComboBox, InlineRadioChoice)):
                editor.currentIndexChanged.connect(lambda _index: refresh_save_state())
            elif isinstance(editor, QLineEdit):
                editor.textChanged.connect(lambda _text: refresh_save_state())
        refresh_save_state()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        root.addWidget(buttons)
        if exec_fixed_dialog(dialog) != QDialog.DialogCode.Accepted:
            return None
        result: list[str] = []
        for editor in editors:
            if isinstance(editor, (QComboBox, InlineRadioChoice)):
                data = editor.currentData()
                result.append(str(data if data is not None else editor.currentText()).strip())
            elif isinstance(editor, QLineEdit):
                result.append(editor.text().strip())
            else:
                result.append("")
        return result

    def _add_via_dialog(self) -> None:
        if not self._can_add_row():
            return
        values = self._edit_values_dialog("Zeile hinzufügen", ["" for _ in self.headers])
        if values is not None:
            self.add_row(values)

    def add_row(self, values: list[Any]) -> None:
        row = self._data_row_count()
        self.table.insertRow(row)
        for column in range(len(self.headers)):
            value = values[column] if column < len(values) else ""
            self._set_data_item(row, column, value)
        self._set_action_cell(row)
        self._refresh_actions()

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        values = self.row_values(row)
        updated = self._edit_values_dialog("Zeile bearbeiten", values)
        if updated is not None:
            self.set_row_values(row, updated)

    def _remove_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.removeRow(row)
        self._refresh_actions()

    def _move_row(self, row: int, delta: int) -> None:
        target = row + delta
        count = self._data_row_count()
        if row < 0 or target < 0 or row >= count or target >= count:
            return
        values = self.row_values(row)
        target_values = self.row_values(target)
        self.set_row_values(row, target_values)
        self.set_row_values(target, values)
        self.table.selectRow(target)
        self._refresh_actions()

    def _cell_value(self, row: int, column: int) -> str:
        item = self.table.item(row, column)
        if item is None:
            return ""
        raw = item.data(Qt.ItemDataRole.UserRole)
        return str(raw if raw is not None else item.text()).strip()

    def row_values(self, row: int) -> list[str]:
        return [self._cell_value(row, column) for column in range(len(self.headers))]

    def set_row_values(self, row: int, values: list[Any]) -> None:
        for column in range(len(self.headers)):
            value = values[column] if column < len(values) else ""
            self._set_data_item(row, column, value)
        self._refresh_add_button_state()

    def set_combo_options(self, column: int, values: list[str]) -> None:
        normalized = tuple(str(value) for value in values)
        if self._combo_option_signatures.get(column) == normalized:
            return
        self._combo_option_signatures[column] = normalized
        current_rows = [self.row_values(row) for row in range(self._data_row_count())]
        self.combo_columns[column] = [("", ""), *[(str(value), str(value)) for value in values]]
        for row, row_values in enumerate(current_rows):
            current = row_values[column] if column < len(row_values) else ""
            self._set_data_item(row, column, current)
        self._refresh_add_button_state()

    def add_action_button(self, label: str, callback) -> None:
        button = QPushButton(label)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.clicked.connect(callback)
        self.action_layout.addWidget(button)

    def rows(self) -> list[list[str]]:
        result: list[list[str]] = []
        for row in range(self._data_row_count()):
            values = self.row_values(row)
            if any(value.strip() for value in values):
                result.append(values)
        return result

    def set_rows(self, rows: list[list[Any]]) -> None:
        self.table.setRowCount(0)
        self._append_add_row()
        for row in rows or []:
            self.add_row(list(row))
        self._refresh_actions()



class ExcludedPathsEditor(SimpleTableEditor):
    """In-cell exclusion editor: narrow type picker, path field and native browse.

    The add button inserts a blank row immediately.  Only the optional path
    selection invokes a system file/folder dialog; editing never opens another
    application dialog.  ZIP members remain outside the exclusion mechanism.
    """

    TYPE_COLUMN_WIDTH = 122

    def __init__(self, entries: list[dict[str, str]] | None = None, parent=None) -> None:
        super().__init__(
            ["Typ", "Pfad"],
            combo_columns={0: [("Datei", "file"), ("Ordner", "folder")]},
            parent=parent,
            required_columns={0, 1},
        )
        self.table.setObjectName("ExcludedPathsTable")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, self.TYPE_COLUMN_WIDTH)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(
            self.table, self._action_column, 2,
            button_size=TABLE_ACTION_BUTTON_SIZE,
            spacing=TABLE_ACTION_SPACING,
            icon_pixels=TABLE_ACTION_ICON_SIZE,
        )
        self.set_rows([
            [str(entry.get("type", "file")), str(entry.get("path", ""))]
            for entry in (entries or []) if isinstance(entry, dict)
        ])

    @staticmethod
    def _control_host(control: QWidget, parent: QWidget) -> QWidget:
        host = QWidget(parent)
        host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(2, TABLE_CONTROL_VERTICAL_MARGIN, 2, TABLE_CONTROL_VERTICAL_MARGIN)
        layout.setSpacing(4)
        layout.addWidget(control, 1)
        return host

    def _row_of_widget(self, control: QWidget, column: int) -> int:
        """Resolve the live row, since removing/reordering rows changes indices."""
        for row in range(self._data_row_count()):
            cell = self.table.cellWidget(row, column)
            if cell is control or (cell is not None and cell.isAncestorOf(control)):
                return row
        return -1

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        raw = "" if value is None else str(value)
        if column == 0:
            combo = DeferredPopupComboBox(150, self.table)
            combo.setObjectName("ExclusionTypeCombo")
            combo.addItem("Datei", "file")
            combo.addItem("Ordner", "folder")
            index = combo.findData(raw)
            if index < 0 and raw:
                combo.addItem(f"{raw} (nicht verfügbar)", raw)
                combo.setStyleSheet(
                    f"QComboBox {{ background-color: {ERROR_BACKGROUND}; "
                    f"color: {ERROR_TEXT}; border: 1px solid {ERROR_BORDER}; }}"
                )
                index = combo.findData(raw)
            combo.setCurrentIndex(max(0, index))
            actual = str(combo.currentData() or "file")
            self.table.setItem(row, 0, _readonly_table_item(self._combo_label(0, actual), actual))
            combo.currentIndexChanged.connect(lambda _index, control=combo: self._type_changed(control))
            self.table.setCellWidget(row, 0, self._control_host(combo, self.table))
        else:
            host = QWidget(self.table)
            host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            layout = QHBoxLayout(host)
            layout.setContentsMargins(2, TABLE_CONTROL_VERTICAL_MARGIN, 2, TABLE_CONTROL_VERTICAL_MARGIN)
            layout.setSpacing(4)
            edit = configure_line_edit(QLineEdit(host))
            edit.setObjectName("ExclusionPathEdit")
            edit.setText(raw)
            layout.addWidget(edit, 1)
            self.table.setItem(row, 1, _readonly_table_item(raw, raw))
            edit.textChanged.connect(lambda text, control=edit: self._path_changed(control, text))
            self.table.setCellWidget(row, 1, host)
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _type_changed(self, combo: QComboBox) -> None:
        row = self._row_of_widget(combo, 0)
        if row < 0:
            return
        value = str(combo.currentData() or "").strip()
        if value in {"file", "folder"}:
            combo.setStyleSheet("")
        item = self.table.item(row, 0)
        if item is not None:
            item.setText(self._combo_label(0, value))
            item.setData(Qt.ItemDataRole.UserRole, value)
        self._refresh_add_button_state()

    def _path_edit(self, row: int) -> QLineEdit | None:
        host = self.table.cellWidget(row, 1)
        return host.findChild(QLineEdit, "ExclusionPathEdit") if host is not None else None

    def _path_changed(self, edit: QLineEdit, text: str) -> None:
        row = self._row_of_widget(edit, 1)
        if row < 0:
            return
        item = self.table.item(row, 1)
        if item is not None:
            item.setText(text)
            item.setData(Qt.ItemDataRole.UserRole, text)
        self._refresh_add_button_state()

    def _browse_row(self, row: int) -> None:
        edit = self._path_edit(row) if 0 <= row < self._data_row_count() else None
        if edit is not None:
            self._browse_path(edit)

    def _browse_path(self, edit: QLineEdit) -> None:
        row = self._row_of_widget(edit, 1)
        if row < 0:
            return
        kind = self._cell_value(row, 0)
        initial = edit.text().strip() or str(PathPicker.default_directory)
        if kind == "folder":
            selected = QFileDialog.getExistingDirectory(self, "Ordner auswählen", initial)
        else:
            selected, _filter = QFileDialog.getOpenFileName(
                self, "Datei auswählen", initial, "Alle Dateien (*)"
            )
        if selected:
            edit.setText(selected)

    def _cell_value(self, row: int, column: int) -> str:
        if column == 0:
            host = self.table.cellWidget(row, column)
            combo = host.findChild(QComboBox, "ExclusionTypeCombo") if host is not None else None
            if combo is not None:
                return str(combo.currentData() or "").strip()
        elif column == 1:
            edit = self._path_edit(row)
            if edit is not None:
                return edit.text().strip()
        return super()._cell_value(row, column)

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_inline_row)

    def _add_inline_row(self) -> None:
        if not self._can_add_row():
            return
        row = self._data_row_count()
        self.add_row(["file", ""])
        self.table.setCurrentCell(row, 1)
        self.table.selectRow(row)
        edit = self._path_edit(row)
        if edit is not None:
            edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh_add_button_state()

    def _set_action_cell(self, row: int) -> None:
        self.table.setCellWidget(
            row, self._action_column,
            _table_action_cell(
                browse=lambda _checked=False, r=row: self._browse_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
            ),
        )

    def _edit_row(self, row: int) -> None:
        """For external callers, focus the in-cell editor instead of opening a dialog."""
        edit = self._path_edit(row) if 0 <= row < self._data_row_count() else None
        if edit is not None:
            edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def definitions(self) -> list[dict[str, str]]:
        return [{"type": kind, "path": path} for kind, path in self.rows()]

    def apply_corrected_types(self, corrected: list[dict[str, str]]) -> None:
        """Update only the affected choice cells, preserving edited paths/rows."""
        for row, item in enumerate(corrected):
            if row >= self._data_row_count():
                break
            actual_type = str(item.get("type", "") or "")
            if self._cell_value(row, 0) == actual_type:
                continue
            host = self.table.cellWidget(row, 0)
            combo = host.findChild(QComboBox, "ExclusionTypeCombo") if host is not None else None
            if combo is not None:
                index = combo.findData(actual_type)
                if index >= 0:
                    combo.setCurrentIndex(index)


class InlineChoiceTableEditor(SimpleTableEditor):
    """Compact table editor whose configured choice columns stay editable in-cell."""

    changed = Signal()

    def __init__(
        self,
        headers: list[str],
        combo_columns: dict[int, list[tuple[str, str]]],
        parent=None,
        *,
        required_combo_columns: set[int] | None = None,
    ) -> None:
        self.required_combo_columns = (
            set(combo_columns.keys()) if required_combo_columns is None else set(required_combo_columns)
        )
        super().__init__(headers, combo_columns, parent)
        self._refresh_add_button_state()

    @staticmethod
    def _control_host(control: QWidget) -> QWidget:
        host = QWidget()
        host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        layout.setSpacing(0)
        layout.addWidget(control)
        return host

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        if column not in self.combo_columns:
            super()._set_data_item(row, column, value)
            return

        raw = "" if value is None else str(value).strip()
        options = list(self.combo_columns.get(column, []))
        option_values = {str(data) for _label, data in options}
        invalid = bool(raw and raw not in option_values)

        combo = DeferredPopupComboBox(340, self.table)
        combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for label, data in options:
            combo.addItem(str(label), str(data))
        if invalid:
            combo.addItem(f"{raw} (nicht verfügbar)", raw)
            combo.setStyleSheet(
                f"QComboBox {{ background-color: {ERROR_BACKGROUND}; color: {ERROR_TEXT}; border: 1px solid {ERROR_BORDER}; }}"
            )
        index = combo.findData(raw)
        if index < 0:
            index = 0 if combo.count() else -1
        if index >= 0:
            combo.setCurrentIndex(index)

        effective = str(combo.currentData() if combo.currentData() is not None else raw).strip()
        item = _readonly_table_item(self._combo_label(column, effective), effective)
        self.table.setItem(row, column, item)
        combo.currentIndexChanged.connect(
            lambda _index, r=row, c=column, control=combo: self._choice_changed(r, c, control)
        )
        self.table.setCellWidget(row, column, self._control_host(combo))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _choice_changed(self, row: int, column: int, combo: QComboBox) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        value = str(combo.currentData() if combo.currentData() is not None else combo.currentText()).strip()
        valid_values = {str(data) for _label, data in self.combo_columns.get(column, [])}
        if not value or value in valid_values:
            combo.setStyleSheet("")
        item = self.table.item(row, column)
        if item is None:
            item = _readonly_table_item("", "")
            self.table.setItem(row, column, item)
        item.setText(self._combo_label(column, value))
        item.setData(Qt.ItemDataRole.UserRole, value)
        self._refresh_add_button_state()
        self.changed.emit()

    def _cell_value(self, row: int, column: int) -> str:
        if column in self.combo_columns:
            host = self.table.cellWidget(row, column)
            combo = host.findChild(QComboBox) if isinstance(host, QWidget) else None
            if isinstance(combo, QComboBox):
                data = combo.currentData()
                return str(data if data is not None else combo.currentText()).strip()
        return super()._cell_value(row, column)

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_inline_row)

    def _required_combo_has_options(self, column: int) -> bool:
        options = self.combo_columns.get(column, [])
        return any(str(data).strip() for _label, data in options)

    def has_incomplete_required_rows(self) -> bool:
        for row in range(self._data_row_count()):
            for column in self.required_combo_columns:
                if not self._cell_value(row, column):
                    return True
        return False

    def is_complete(self) -> bool:
        if self._data_row_count() <= 0:
            return False
        return not self.has_incomplete_required_rows()

    def _can_add_row(self) -> bool:
        if any(not self._required_combo_has_options(column) for column in self.required_combo_columns):
            return False
        return not self.has_incomplete_required_rows()

    def _refresh_add_button_state(self) -> None:
        _set_full_width_add_enabled(self.table, self._can_add_row())

    def _default_row_values(self) -> list[str]:
        values: list[str] = []
        for column in range(len(self.headers)):
            options = list(self.combo_columns.get(column, []))
            if not options:
                values.append("")
                continue
            blank = next((str(data) for _label, data in options if str(data) == ""), None)
            values.append(blank if blank is not None else str(options[0][1]))
        return values

    def _combo_at(self, row: int, column: int) -> QComboBox | None:
        host = self.table.cellWidget(row, column)
        if isinstance(host, QComboBox):
            return host
        if isinstance(host, QWidget):
            return host.findChild(QComboBox)
        return None

    def _add_inline_row(self) -> None:
        if not self._can_add_row():
            return
        row = self._data_row_count()
        self.add_row(self._default_row_values())
        self.table.setCurrentCell(row, 0)
        self.table.selectRow(row)
        first_combo = next(
            (self._combo_at(row, column) for column in range(len(self.headers)) if column in self.combo_columns),
            None,
        )
        if first_combo is not None:
            first_combo.setFocus(Qt.FocusReason.OtherFocusReason)
            first_combo.showPopup()
        self._refresh_add_button_state()
        self.changed.emit()

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.setCurrentCell(row, 0)
        self.table.selectRow(row)
        first_combo = next(
            (self._combo_at(row, column) for column in range(len(self.headers)) if column in self.combo_columns),
            None,
        )
        if first_combo is not None:
            first_combo.setFocus(Qt.FocusReason.OtherFocusReason)
            first_combo.showPopup()

    def add_row(self, values: list[Any]) -> None:
        super().add_row(values)
        self._refresh_add_button_state()

    def set_row_values(self, row: int, values: list[Any]) -> None:
        super().set_row_values(row, values)
        self._refresh_add_button_state()

    def _remove_row(self, row: int) -> None:
        before = self._data_row_count()
        super()._remove_row(row)
        self._refresh_add_button_state()
        if self._data_row_count() != before:
            self.changed.emit()

    def _move_row(self, row: int, delta: int) -> None:
        super()._move_row(row, delta)
        self._refresh_add_button_state()
        self.changed.emit()

    def set_rows(self, rows: list[list[Any]]) -> None:
        super().set_rows(rows)
        self._refresh_add_button_state()

    def set_combo_options(self, column: int, values: list[str]) -> None:
        super().set_combo_options(column, values)
        self._refresh_add_button_state()
        self.changed.emit()


class InlineEntryTableEditor(InlineChoiceTableEditor):
    """Inline table editor combining required dropdowns with direct text entry."""

    entry_type = QLineEdit

    def _normalized_entry_text(self, row: int, column: int, text: str) -> str:
        return text.strip()

    def _entry_type_for_column(self, column: int) -> type[QLineEdit]:
        return self.entry_type

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        if column in self.combo_columns:
            super()._set_data_item(row, column, value)
            return

        raw = "" if value is None else str(value)
        item = _readonly_table_item(raw, raw)
        self.table.setItem(row, column, item)
        editor = configure_line_edit(self._entry_type_for_column(column)(raw, self.table))
        editor.setObjectName("InlineTableTextEditor")
        editor.editingFinished.connect(
            lambda r=row, c=column, control=editor: self._text_finished(r, c, control)
        )
        editor.textChanged.connect(lambda _text: self.changed.emit())
        self.table.setCellWidget(row, column, self._control_host(editor))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _text_finished(self, row: int, column: int, editor: QLineEdit) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        value = self._normalized_entry_text(row, column, editor.text())
        if editor.text() != value:
            editor.setText(value)
        item = self.table.item(row, column)
        if item is None:
            item = _readonly_table_item(value, value)
            self.table.setItem(row, column, item)
        else:
            item.setText(value)
            item.setData(Qt.ItemDataRole.UserRole, value)
        self._refresh_add_button_state()
        self.changed.emit()

    def _cell_value(self, row: int, column: int) -> str:
        if column not in self.combo_columns:
            host = self.table.cellWidget(row, column)
            editor = host.findChild(QLineEdit) if isinstance(host, QWidget) else None
            if isinstance(editor, QLineEdit):
                return self._normalized_entry_text(row, column, editor.text())
        return super()._cell_value(row, column)


class ReplacementRulesEditor(InlineEntryTableEditor):
    """Keep replacement operands literal and make their spaces visible."""

    def _normalized_entry_text(self, row: int, column: int, text: str) -> str:
        if column in {2, 3}:
            return text
        return super()._normalized_entry_text(row, column, text)

    def _entry_type_for_column(self, column: int) -> type[QLineEdit]:
        if column in {2, 3}:
            return WhitespaceHighlightedLineEdit
        return super()._entry_type_for_column(column)


class FilterValueListDialog(QDialog):
    """Edit literal list members without treating punctuation as separators."""

    def __init__(self, values: list[str], parent=None, *, title: str = "Filter: Liste bearbeiten") -> None:
        super().__init__(parent)
        self.setObjectName("FilterValueListDialog")
        self.setWindowTitle(title)
        self._original_values = list(values)
        self._original_text = "\n".join(values)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "Ein Vergleichswert pro Zeile. Kommas, Semikolons und Leerzeichen gehören zum Wert. "
            "Leere Zeilen stehen für einen leeren Vergleichswert.", self,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.values_edit = WhitespaceHighlightedPlainTextEdit(self)
        self.values_edit.setObjectName("FilterListValues")
        self.values_edit.setPlaceholderText("00123\n1,50\nACME; GmbH")
        self.values_edit.setPlainText(self._original_text)
        self.values_edit.setMinimumHeight(190)
        layout.addWidget(self.values_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        self._save_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.values_edit.textChanged.connect(lambda: self._save_button.setEnabled(bool(self.values())))
        self._save_button.setEnabled(bool(self.values()))
        layout.addWidget(buttons)
        self.setMinimumWidth(530)
        standardize_text_buttons(self)

    def sizeHint(self) -> QSize:
        return super().sizeHint().expandedTo(self.minimumSize())

    def values(self) -> list[str]:
        text = self.values_edit.toPlainText().replace("\r\n", "\n").replace("\r", "\n")
        if text == self._original_text:
            return list(self._original_values)
        return text.split("\n") if text else []


class FilterValueEdit(WhitespaceHighlightedLineEdit):
    """A fixed range label inside the border, separate from the editable value."""

    def __init__(self, value: str = "", parent=None) -> None:
        super().__init__(value, parent)
        self._value_margins = self.textMargins()
        self._prefix = QLabel(self)
        self._prefix.setObjectName("FilterRangePrefix")
        self._prefix.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._prefix.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._prefix.setEnabled(False)
        self._prefix.setStyleSheet("border: 0; padding: 0; background: transparent;")
        self._prefix.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.set_prefix("")

    def set_prefix(self, text: str) -> None:
        self._prefix.setText(text)
        self._prefix.setVisible(bool(text))
        self._place_prefix()

    def _place_prefix(self) -> None:
        if not hasattr(self, "_prefix"):
            return
        margins = self._value_margins
        self._prefix.setFont(self.font())
        width = self._prefix.fontMetrics().horizontalAdvance(self._prefix.text())
        self._prefix.setGeometry(9 + margins.left(), 0, width + 1, self.height())
        self.setTextMargins(margins.left() + (width + 9 if self._prefix.text() else 0),
                            margins.top(), margins.right(), margins.bottom())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_prefix()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._place_prefix()


class FilterConditionsEditor(InlineEntryTableEditor):
    """Operator-aware operands for filters; other rule tables keep their behavior."""

    RANGE_OPERATORS = frozenset({"between", "length_between", "date_between"})
    NO_VALUE_OPERATORS = frozenset({"empty", "not_empty"})
    REQUIRED_VALUE_OPERATORS = frozenset({
        "greater", "greater_equal", "less", "less_equal", "date_before", "date_after",
        "length_equals", "length_not_equals", "length_greater", "length_greater_equal",
        "length_less", "length_less_equal",
    })
    LIST_ROLE = int(Qt.ItemDataRole.UserRole) + 31
    TEXT_ROLE = int(Qt.ItemDataRole.UserRole) + 32
    entry_type = FilterValueEdit

    def __init__(self, headers, combo_columns, parent=None, *, required_combo_columns=None) -> None:
        super().__init__(headers, combo_columns, parent, required_combo_columns=required_combo_columns)
        self.table.setObjectName("FilterConditionsTable")
        self._logical_types: dict[str, str] = {}
        self._display_formats: dict[str, str] = {}
        self._sync_operands()

    def set_column_metadata(self, logical_types: dict[str, str], display_formats: dict[str, str]) -> None:
        self._logical_types = {column: kind for column, raw in logical_types.items()
                               if (kind := normalize_logical_type(raw))}
        self._display_formats = dict(display_formats)
        self._refresh_add_button_state()
        self.changed.emit()

    def _normalized_entry_text(self, row: int, column: int, text: str) -> str:
        # Filter operands are literal input; typed parsers normalize numeric
        # and date bounds. Shared editors keep their existing trim behavior.
        return text

    @staticmethod
    def _list_values(value: Any) -> list[str]:
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value]
        # Only legacy string settings use the old comma/semicolon convention.
        # New list edits and stored JSON lists never pass through split_values.
        return split_values(value)

    def _control_row(self, control: QWidget, column: int) -> int:
        for row in range(self._data_row_count()):
            host = self.table.cellWidget(row, column)
            if host is control or (host is not None and host.isAncestorOf(control)):
                return row
        return -1

    def _entry(self, row: int, column: int) -> QLineEdit | None:
        host = self.table.cellWidget(row, column)
        return host.findChild(QLineEdit) if host is not None else None

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        previous = self.table.item(row, column)
        cached_list = previous.data(self.LIST_ROLE) if previous is not None and column == 2 else None
        cached_text = previous.data(self.TEXT_ROLE) if previous is not None and column == 2 else None
        if column == 2 and self._cell_value(row, 1) == "in":
            values = self._list_values(value)
            summary = "; ".join(values)
            item = _readonly_table_item(summary, values)
            item.setData(self.LIST_ROLE, values)
            item.setData(self.TEXT_ROLE, cached_text)
            self.table.setItem(row, column, item)
            button = QPushButton(f"Liste bearbeiten… ({len(values)})", self.table)
            button.setObjectName("FilterListButton")
            button.setFixedHeight(FORM_CONTROL_HEIGHT)
            button.clicked.connect(lambda _checked=False, control=button: self._edit_list(control))
            host = self._control_host(button)
            host.setProperty("filterOperandKind", "list")
            self.table.setCellWidget(row, column, host)
            self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
            return
        if column == 2 and isinstance(value, (list, tuple)):
            cached_list = self._list_values(value)
            value = "; ".join(cached_list)
        super()._set_data_item(row, column, value)
        if column in (2, 3):
            entry = self._entry(row, column)
            if entry is not None:
                entry.setObjectName("FilterValueEditor" if column == 2 else "FilterUpperBoundEditor")
                entry.textChanged.connect(lambda _text: self._refresh_add_button_state())
            host = self.table.cellWidget(row, column)
            if host is not None:
                host.setProperty("filterOperandKind", "text")
        if column == 2:
            item = self.table.item(row, column)
            item.setData(self.LIST_ROLE, cached_list)
            item.setData(self.TEXT_ROLE, "" if value is None else str(value))

    def _cell_value(self, row: int, column: int) -> Any:
        if column == 2 and self._cell_value(row, 1) == "in":
            item = self.table.item(row, column)
            values = item.data(self.LIST_ROLE) if item is not None else []
            return list(values) if isinstance(values, list) else self._list_values(values)
        return super()._cell_value(row, column)

    def _choice_changed(self, row: int, column: int, combo: QComboBox) -> None:
        row = self._control_row(combo, column)
        if row < 0:
            return
        if column == 1:
            item = self.table.item(row, 2)
            host = self.table.cellWidget(row, 2)
            is_list = host is not None and host.property("filterOperandKind") == "list"
            operator = str(combo.currentData() or "")
            if item is not None and operator == "in" and not is_list:
                entry = self._entry(row, 2)
                text = entry.text() if entry is not None else ""
                item.setData(self.TEXT_ROLE, text)
                cached = item.data(self.LIST_ROLE)
                self._set_data_item(row, 2, cached if isinstance(cached, list) else [text] if text else [])
            elif item is not None and operator != "in" and is_list:
                values = item.data(self.LIST_ROLE) or []
                cached = item.data(self.TEXT_ROLE)
                self._set_data_item(row, 2, cached if cached is not None else "; ".join(values))
        super()._choice_changed(row, column, combo)
        self._sync_operands()

    def _text_finished(self, row: int, column: int, editor: QLineEdit) -> None:
        row = self._control_row(editor, column)
        if row < 0:
            return
        super()._text_finished(row, column, editor)
        if column == 2:
            self.table.item(row, column).setData(self.TEXT_ROLE, editor.text())

    def _edit_list(self, button: QPushButton) -> None:
        row = self._control_row(button, 2)
        if row < 0:
            return
        dialog = FilterValueListDialog(self._cell_value(row, 2), self)
        if exec_fixed_dialog(dialog) != QDialog.DialogCode.Accepted:
            return
        self._set_data_item(row, 2, dialog.values())
        self._sync_operands()
        self._refresh_add_button_state()
        self.changed.emit()

    def _sync_operands(self) -> None:
        ranges = False
        for row in range(self._data_row_count()):
            operator = self._cell_value(row, 1)
            is_range = operator in self.RANGE_OPERATORS
            is_length = operator in LENGTH_OPERATORS
            ranges |= is_range
            entry = self._entry(row, 2)
            if entry is not None:
                entry.set_space_markers_enabled(not is_length and operator not in self.NO_VALUE_OPERATORS)
                entry.set_prefix("Von" if is_range else "")
                entry.setEnabled(operator not in self.NO_VALUE_OPERATORS)
                entry.setPlaceholderText(
                    "Kein Wert erforderlich" if operator in self.NO_VALUE_OPERATORS
                    else "Zeichenanzahl, z. B. 10" if is_length else ""
                )
            upper = self._entry(row, 3)
            if upper is not None:
                upper.set_space_markers_enabled(not is_length and is_range)
                upper.set_prefix("Bis" if is_range else "")
                upper.setEnabled(is_range)
                upper.setPlaceholderText(
                    "Zeichenanzahl, z. B. 20" if is_length and is_range
                    else "" if is_range else "Nicht erforderlich"
                )
        self.table.setColumnHidden(3, not ranges)

    def validation_errors(self) -> list[str]:
        errors = []
        for row in range(self._data_row_count()):
            column = self._cell_value(row, 0)
            operator = self._cell_value(row, 1)
            kind = getattr(self, "_logical_types", {}).get(column, "")
            # Unknown source types must not make a date range look numeric.
            # Explicit length and legacy date operators have their own contract.
            if not kind and operator not in LENGTH_OPERATORS and operator not in {"date_before", "date_after", "date_between"}:
                continue
            try:
                validate_filter_condition(
                    {"column": column, "operator": operator, "value": self._cell_value(row, 2),
                     "value2": self._cell_value(row, 3)}, kind,
                )
            except ValueError as exc:
                errors.append(f"Bedingung {row + 1}: {exc}")
        return errors

    def length_validation_errors(self) -> list[str]:
        errors = []
        for row in range(self._data_row_count()):
            operator = self._cell_value(row, 1)
            if operator not in LENGTH_OPERATORS:
                continue
            try:
                length_filter_bounds(operator, self._cell_value(row, 2), self._cell_value(row, 3),
                                     column=self._cell_value(row, 0))
            except ValueError as exc:
                errors.append(f"Bedingung {row + 1}: {exc}")
        return errors

    def has_incomplete_required_rows(self) -> bool:
        if super().has_incomplete_required_rows():
            return True
        for row in range(self._data_row_count()):
            operator = self._cell_value(row, 1)
            value = self._cell_value(row, 2)
            if operator == "in" and not value:
                return True
            if operator in self.RANGE_OPERATORS and (not str(value).strip() or not self._cell_value(row, 3).strip()):
                return True
            if operator in self.REQUIRED_VALUE_OPERATORS and not str(value).strip():
                return True
        return bool(self.validation_errors())

    def rows(self) -> list[list[Any]]:
        rows = [self.row_values(row) for row in range(self._data_row_count())]
        return [values for values in rows if any(bool(value) for value in values)]

    def add_row(self, values: list[Any]) -> None:
        super().add_row(values)
        self._sync_operands()

    def set_row_values(self, row: int, values: list[Any]) -> None:
        super().set_row_values(row, values)
        self._sync_operands()

    def set_rows(self, rows: list[list[Any]]) -> None:
        super().set_rows(rows)
        self._sync_operands()

    def _remove_row(self, row: int) -> None:
        super()._remove_row(row)
        self._sync_operands()

    def _move_row(self, row: int, delta: int) -> None:
        target = row + delta
        if min(row, target) < 0 or max(row, target) >= self._data_row_count():
            return
        states = []
        for index in (row, target):
            item = self.table.item(index, 2)
            states.append((self.row_values(index), item.data(self.LIST_ROLE), item.data(self.TEXT_ROLE)))
        for index, (values, cached_list, cached_text) in zip((target, row), states):
            self.set_row_values(index, values)
            item = self.table.item(index, 2)
            item.setData(self.LIST_ROLE, cached_list)
            item.setData(self.TEXT_ROLE, cached_text)
        self.table.selectRow(target)
        self._refresh_actions()
        self._sync_operands()
        self.changed.emit()

    def definitions(self) -> list[dict[str, Any]]:
        return [{"column": column, "operator": operator, "value": value, "value2": value2}
                for column, operator, value, value2 in self.rows() if column]


class DataAuditRulesEditor(InlineEntryTableEditor):
    """One audit condition per row, using the standard full-width plus and Aktionen."""

    LIST_ROLE = int(Qt.ItemDataRole.UserRole) + 31
    TEXT_ROLE = int(Qt.ItemDataRole.UserRole) + 32

    def __init__(self, rules: list[dict[str, Any]] | None = None, parent=None) -> None:
        super().__init__(
            ["Spalte", "Prüfbedingung", "Wert"],
            {0: [("", "")], 1: [("", ""), *AUDIT_CONDITIONS]},
            parent,
            required_combo_columns={0, 1},
        )
        normalized_rules = [normalize_audit_rule(rule) for rule in (rules or []) if isinstance(rule, dict)]
        self.set_rows([
            [audit_parameter_text(rule.get("column", "")), rule["condition"], rule["value"]]
            for rule in normalized_rules
        ])

    def _normalized_entry_text(self, row: int, column: int, text: str) -> str:
        if column == 2 and self._cell_value(row, 1) in AUDIT_LITERAL_RULES | {"date_format"}:
            return text
        return super()._normalized_entry_text(row, column, text)

    def _entry_type_for_column(self, column: int) -> type[QLineEdit]:
        return WhitespaceHighlightedLineEdit if column == 2 else super()._entry_type_for_column(column)

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        if column == 2 and self._cell_value(row, 1) == "date_format":
            self._set_date_parameter(row, audit_parameter_text(value))
        elif column == 2 and self._cell_value(row, 1) == "allowed_list":
            self._set_list_parameter(row, audit_allowed_list_values(value))
        else:
            super()._set_data_item(row, column, value)
        if column in (1, 2):
            self._sync_parameter(row)

    def _choice_changed(self, row: int, column: int, combo: QComboBox) -> None:
        row = self._audit_control_row(combo, column)
        if row < 0:
            return
        if column == 1:
            self._sync_parameter(row, use_default=True)
        super()._choice_changed(row, column, combo)

    def _audit_control_row(self, control: QWidget, column: int) -> int:
        for row in range(self._data_row_count()):
            host = self.table.cellWidget(row, column)
            if host is control or (host is not None and host.isAncestorOf(control)):
                return row
        return -1

    def _text_finished(self, row: int, column: int, editor: QLineEdit) -> None:
        row = self._audit_control_row(editor, column)
        if row >= 0:
            super()._text_finished(row, column, editor)

    def _set_list_parameter(self, row: int, values: list[str], *, cached_text=None) -> None:
        item = _readonly_table_item("; ".join(values), values)
        item.setData(self.LIST_ROLE, list(values))
        item.setData(self.TEXT_ROLE, cached_text)
        self.table.setItem(row, 2, item)
        button = QPushButton(f"Liste bearbeiten… ({len(values)})", self.table)
        button.setObjectName("AuditListButton")
        button.setFixedHeight(FORM_CONTROL_HEIGHT)
        button.clicked.connect(lambda _checked=False, control=button: self._edit_list(control))
        host = self._control_host(button)
        host.setProperty("auditOperandKind", "list")
        self.table.setCellWidget(row, 2, host)
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _edit_list(self, button: QPushButton) -> None:
        row = self._audit_control_row(button, 2)
        if row < 0:
            return
        item = self.table.item(row, 2)
        cached_text = item.data(self.TEXT_ROLE) if item is not None else None
        dialog = FilterValueListDialog(self._cell_value(row, 2), self, title="Datenaudit: Liste bearbeiten")
        if exec_fixed_dialog(dialog) != QDialog.DialogCode.Accepted:
            return
        self._set_list_parameter(row, dialog.values(), cached_text=cached_text)
        self._refresh_add_button_state()
        self.changed.emit()

    def _set_date_parameter(self, row: int, value: str) -> None:
        previous = self.table.item(row, 2)
        cached_list = previous.data(self.LIST_ROLE) if previous is not None else None
        cached_text = previous.data(self.TEXT_ROLE) if previous is not None else None
        frame = QFrame(self.table)
        frame.setObjectName("AuditDateFormatFrame")
        frame.setFixedHeight(FORM_CONTROL_HEIGHT)
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        frame.setStyleSheet(
            "QFrame#AuditDateFormatFrame { border: 1px solid palette(mid); "
            "background-color: palette(base); border-radius: 0px; }"
            "QComboBox#AuditDateFormatCombo, QComboBox#AuditDateFormatCombo:focus { "
            "border: none; background-color: transparent; }"
        )
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        combo = DeferredPopupComboBox(240, frame)
        combo.setObjectName("AuditDateFormatCombo")
        combo.setProperty("reportflowInsetFrame", True)
        combo.setEditable(False)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setFixedHeight(FORM_CONTROL_HEIGHT - 2)
        combo.addItems(list(AUDIT_DATE_FORMAT_PRESETS))
        combo.setPlaceholderText("Format auswählen")
        combo.setProperty("auditStoredDateFormat", value)
        combo.setCurrentIndex(AUDIT_DATE_FORMAT_PRESETS.index(value) if value in AUDIT_DATE_FORMAT_PRESETS else -1)
        layout.addWidget(combo)
        frame.setFocusProxy(combo)
        item = _readonly_table_item(value, value)
        item.setData(self.LIST_ROLE, cached_list)
        item.setData(self.TEXT_ROLE, cached_text)
        self.table.setItem(row, 2, item)
        self.table.setCellWidget(row, 2, self._control_host(frame))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
        combo.currentIndexChanged.connect(lambda _index, control=combo: self._date_parameter_changed(control))

    @staticmethod
    def _date_parameter_value(combo: QComboBox) -> str:
        if combo.currentIndex() >= 0:
            return combo.currentText()
        return audit_parameter_text(combo.property("auditStoredDateFormat"))

    def _date_parameter_changed(self, combo: QComboBox) -> None:
        row = self._audit_control_row(combo, 2)
        if row < 0:
            return
        value = combo.currentText()
        combo.setProperty("auditStoredDateFormat", value)
        item = self.table.item(row, 2)
        if item is not None:
            item.setText(value)
            item.setData(Qt.ItemDataRole.UserRole, value)
        self._refresh_add_button_state()
        self.changed.emit()

    def _cell_value(self, row: int, column: int) -> Any:
        if column == 2:
            host = self.table.cellWidget(row, column)
            if host is not None and host.property("auditOperandKind") == "list":
                item = self.table.item(row, column)
                return list(item.data(self.LIST_ROLE) or []) if item is not None else []
            combo = host.findChild(QComboBox, "AuditDateFormatCombo") if isinstance(host, QWidget) else None
            if combo is not None:
                return self._normalized_entry_text(row, column, self._date_parameter_value(combo))
        return super()._cell_value(row, column)

    def _sync_parameter(self, row: int, *, use_default: bool = False) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        host = self.table.cellWidget(row, 2)
        combo = host.findChild(QComboBox, "AuditDateFormatCombo") if isinstance(host, QWidget) else None
        editor = host.findChild(QLineEdit) if isinstance(host, QWidget) else None
        condition = self._cell_value(row, 1)
        item = self.table.item(row, 2)
        is_list = host is not None and host.property("auditOperandKind") == "list"
        if condition == "allowed_list":
            if not is_list:
                text = self._date_parameter_value(combo) if combo is not None else editor.text() if editor is not None else ""
                cached = item.data(self.LIST_ROLE) if item is not None else None
                self._set_list_parameter(row, cached if isinstance(cached, list) else [text] if text else [], cached_text=text)
            self._refresh_add_button_state()
            return
        if is_list:
            values = item.data(self.LIST_ROLE) or []
            cached_text = item.data(self.TEXT_ROLE)
            super()._set_data_item(row, 2, cached_text if cached_text is not None else "; ".join(values))
            item = self.table.item(row, 2)
            item.setData(self.LIST_ROLE, values)
            host = self.table.cellWidget(row, 2)
            editor = host.findChild(QLineEdit)
        if editor is None and combo is None:
            return
        if condition == "date_format":
            value = self._date_parameter_value(combo) if combo is not None else editor.text()
            if use_default and value == "":
                value = AUDIT_DATE_FORMAT_PRESETS[0]
            if combo is None:
                self._set_date_parameter(row, value)
            elif self._date_parameter_value(combo) != value:
                combo.setProperty("auditStoredDateFormat", value)
                combo.setCurrentIndex(AUDIT_DATE_FORMAT_PRESETS.index(value) if value in AUDIT_DATE_FORMAT_PRESETS else -1)
            self._refresh_add_button_state()
            return
        if combo is not None:
            cached_list = item.data(self.LIST_ROLE) if item is not None else None
            cached_text = item.data(self.TEXT_ROLE) if item is not None else None
            super()._set_data_item(row, 2, self._date_parameter_value(combo))
            item = self.table.item(row, 2)
            item.setData(self.LIST_ROLE, cached_list)
            item.setData(self.TEXT_ROLE, cached_text)
            host = self.table.cellWidget(row, 2)
            editor = host.findChild(QLineEdit)
        active = condition in AUDIT_PARAMETER_RULES
        editor.setEnabled(active)
        editor.set_space_markers_enabled(condition in AUDIT_LITERAL_RULES)
        editor.setPlaceholderText(
            "Ganze Zahl" if condition in AUDIT_LENGTH_RULES
            else "Text" if condition in {"starts_with", "ends_with"} else "Wert" if condition == "fixed_value" else ""
        )
        editor.setValidator(QIntValidator(0, 1000000000, editor) if condition in AUDIT_LENGTH_RULES else None)
        self._refresh_add_button_state()

    def has_incomplete_required_rows(self) -> bool:
        if super().has_incomplete_required_rows():
            return True
        for row in range(self._data_row_count()):
            condition = self._cell_value(row, 1)
            if condition in AUDIT_PARAMETER_RULES:
                if condition == "allowed_list":
                    if not self._cell_value(row, 2):
                        return True
                    continue
                host = self.table.cellWidget(row, 2)
                if condition == "date_format":
                    combo = host.findChild(QComboBox, "AuditDateFormatCombo") if isinstance(host, QWidget) else None
                    if combo is None or combo.currentIndex() < 0:
                        return True
                    continue
                editor = host.findChild(QLineEdit) if isinstance(host, QWidget) else None
                if editor is None:
                    return True
                value = editor.text() if condition in AUDIT_LITERAL_RULES else editor.text().strip()
                if not value:
                    return True
        return False

    def rows(self) -> list[list[Any]]:
        rows = [self.row_values(row) for row in range(self._data_row_count())]
        return [values for values in rows if any(bool(value) for value in values)]

    def _move_row(self, row: int, delta: int) -> None:
        target = row + delta
        if min(row, target) < 0 or max(row, target) >= self._data_row_count():
            return
        states = []
        for index in (row, target):
            item = self.table.item(index, 2)
            states.append((self.row_values(index), item.data(self.LIST_ROLE), item.data(self.TEXT_ROLE)))
        for index, (values, cached_list, cached_text) in zip((target, row), states):
            self.set_row_values(index, values)
            item = self.table.item(index, 2)
            item.setData(self.LIST_ROLE, cached_list)
            item.setData(self.TEXT_ROLE, cached_text)
        self.table.selectRow(target)
        self._refresh_actions()
        self._refresh_add_button_state()
        self.changed.emit()

    def definitions(self) -> list[dict[str, Any]]:
        return [
            {"column": column, "condition": condition,
             "value": value if condition in AUDIT_PARAMETER_RULES else ""}
            for column, condition, value in self.rows() if column and condition
        ]


class ExcelRenameTableEditor(SimpleTableEditor):
    """Excel rename rules with a read-only source name and an inline target-name field."""

    SOURCE_COLUMN = 0
    TARGET_COLUMN = 1

    def __init__(self, parent=None) -> None:
        self._available_sources: list[str] = []
        super().__init__(["Aktueller Name", "Excel-Spaltenname"], parent=parent)

    @staticmethod
    def _control_host(control: QWidget) -> QWidget:
        host = QWidget()
        host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        layout.setSpacing(0)
        layout.addWidget(control)
        return host

    def _set_data_item(self, row: int, column: int, value: Any) -> None:
        raw = "" if value is None else str(value).strip()
        if column == self.SOURCE_COLUMN:
            item = _readonly_table_item(raw, raw)
            if raw and self._available_sources and raw not in self._available_sources:
                item.setBackground(QBrush(QColor(ERROR_BACKGROUND)))
                item.setForeground(QBrush(QColor(ERROR_TEXT)))
            self.table.setItem(row, column, item)
            return
        if column == self.TARGET_COLUMN:
            item = _readonly_table_item(raw, raw)
            self.table.setItem(row, column, item)
            editor = configure_line_edit(QLineEdit(raw, self.table))
            editor.setObjectName("ExcelRenameInlineEditor")
            editor.setPlaceholderText("Excel-Spaltenname")
            editor.editingFinished.connect(lambda r=row, control=editor: self._target_finished(r, control))
            self.table.setCellWidget(row, column, self._control_host(editor))
            self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
            return
        super()._set_data_item(row, column, value)

    def _target_finished(self, row: int, editor: QLineEdit) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        value = editor.text().strip()
        if editor.text() != value:
            editor.setText(value)
        item = self.table.item(row, self.TARGET_COLUMN)
        if item is None:
            item = _readonly_table_item(value, value)
            self.table.setItem(row, self.TARGET_COLUMN, item)
        else:
            item.setText(value)
            item.setData(Qt.ItemDataRole.UserRole, value)

    def _cell_value(self, row: int, column: int) -> str:
        if column == self.TARGET_COLUMN:
            host = self.table.cellWidget(row, column)
            editor = host.findChild(QLineEdit) if isinstance(host, QWidget) else None
            if isinstance(editor, QLineEdit):
                return editor.text().strip()
        return super()._cell_value(row, column)

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_inline_row)

    def _has_incomplete_source_row(self) -> bool:
        return any(not self._cell_value(row, self.SOURCE_COLUMN) for row in range(self._data_row_count()))

    def _refresh_add_button_state(self) -> None:
        _set_full_width_add_enabled(
            self.table,
            bool(self._unused_sources()) and not self._has_incomplete_source_row(),
        )

    def _refresh_actions(self) -> None:
        super()._refresh_actions()
        self._refresh_add_button_state()

    def _unused_sources(self) -> list[str]:
        used = {
            self._cell_value(row, self.SOURCE_COLUMN)
            for row in range(self._data_row_count())
            if self._cell_value(row, self.SOURCE_COLUMN)
        }
        return [value for value in self._available_sources if value not in used]

    def _source_picker_changed(self, row: int, combo: QComboBox) -> None:
        source = str(combo.currentData() or "").strip()
        if not source or row < 0 or row >= self._data_row_count():
            self._refresh_add_button_state()
            return
        self.table.removeCellWidget(row, self.SOURCE_COLUMN)
        self._set_data_item(row, self.SOURCE_COLUMN, source)
        self.table.setCurrentCell(row, self.TARGET_COLUMN)
        self.table.selectRow(row)
        host = self.table.cellWidget(row, self.TARGET_COLUMN)
        editor = host.findChild(QLineEdit) if isinstance(host, QWidget) else None
        if isinstance(editor, QLineEdit):
            editor.setFocus(Qt.FocusReason.OtherFocusReason)
            editor.setCursorPosition(len(editor.text()))
        self._refresh_add_button_state()

    def _install_source_picker(self, row: int) -> None:
        options = self._unused_sources()
        combo = DeferredPopupComboBox(340, self.table)
        combo.setObjectName("ExcelRenameSourcePicker")
        combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.addItem("Spalte auswählen", "")
        for value in options:
            combo.addItem(value, value)
        combo.currentIndexChanged.connect(
            lambda _index, r=row, control=combo: self._source_picker_changed(r, control)
        )
        self.table.setCellWidget(row, self.SOURCE_COLUMN, self._control_host(combo))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))
        combo.setFocus(Qt.FocusReason.OtherFocusReason)
        combo.showPopup()

    def _add_inline_row(self) -> None:
        if self._has_incomplete_source_row():
            return
        if not self._unused_sources():
            QMessageBox.information(self, "Spaltenumbenennung", "Alle ausgewählten Spalten sind bereits in der Umbenennungsliste vorhanden")
            return
        row = self._data_row_count()
        self.add_row(["", ""])
        self.table.setCurrentCell(row, self.SOURCE_COLUMN)
        self.table.selectRow(row)
        self._install_source_picker(row)
        self._refresh_add_button_state()

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.setCurrentCell(row, self.TARGET_COLUMN)
        self.table.selectRow(row)
        host = self.table.cellWidget(row, self.TARGET_COLUMN)
        editor = host.findChild(QLineEdit) if isinstance(host, QWidget) else None
        if isinstance(editor, QLineEdit):
            editor.setFocus(Qt.FocusReason.OtherFocusReason)
            editor.setCursorPosition(len(editor.text()))

    def set_combo_options(self, column: int, values: list[str]) -> None:
        if column != self.SOURCE_COLUMN:
            return
        self._available_sources = [str(value) for value in values if str(value).strip()]
        for row in range(self._data_row_count()):
            source = super()._cell_value(row, self.SOURCE_COLUMN)
            if source:
                self._set_data_item(row, self.SOURCE_COLUMN, source)
        self._refresh_add_button_state()




class JoinKeyTableEditor(InlineChoiceTableEditor):
    """Inline mapping of main/lookup keys and their optional transformations."""

    LEFT_COLUMN = 0
    RIGHT_COLUMN = 1

    def __init__(self, parent=None) -> None:
        super().__init__(
            [
                "Schlüssel der Haupttabelle",
                "Schlüssel der Hilfstabelle",
                "Transformation des Hauptschlüssels",
                "Transformation des Hilfsschlüssels",
            ],
            {
                self.LEFT_COLUMN: [("", "")],
                self.RIGHT_COLUMN: [("", "")],
                2: TRANSFORM_ITEMS,
                3: TRANSFORM_ITEMS,
            },
            parent,
            required_combo_columns={self.LEFT_COLUMN, self.RIGHT_COLUMN},
        )

    def _default_row_values(self) -> list[str]:
        values = super()._default_row_values()
        values[2] = values[3] = "to_string"
        return values

    def set_combo_options(self, column: int, values: list[str]) -> None:
        if column not in {self.LEFT_COLUMN, self.RIGHT_COLUMN}:
            return
        super().set_combo_options(column, values)

    def has_complete_key(self) -> bool:
        left_values = {
            str(data) for _label, data in self.combo_columns.get(self.LEFT_COLUMN, []) if str(data).strip()
        }
        right_values = {
            str(data) for _label, data in self.combo_columns.get(self.RIGHT_COLUMN, []) if str(data).strip()
        }
        for row in range(self._data_row_count()):
            left = self._cell_value(row, self.LEFT_COLUMN)
            right = self._cell_value(row, self.RIGHT_COLUMN)
            if left and right and left in left_values and right in right_values:
                return True
        return False


class CalculationRowsEditor(QWidget):

    changed = Signal()
    OPERATIONS = [
        ("Kein Operator (letzter Wert)", ""),
        ("+ (Addition)", "add"),
        ("- (Subtraktion)", "sub"),
        ("× (Multiplikation)", "mul"),
        ("÷ (Division)", "div"),
    ]
    OPERATION_SYMBOLS = {"add": "+", "sub": "-", "mul": "×", "div": "÷"}
    INVALID_BACKGROUND = QColor(ERROR_BACKGROUND)

    def __init__(self, columns: list[str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._columns = normalize_column_names(columns or [])
        self._forbidden_names: set[str] = set(self._columns)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(["Wert", "Operator", TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        configure_table_actions_column(
            self.table,
            2,
            4,
            button_size=TABLE_ACTION_BUTTON_SIZE,
            spacing=TABLE_ACTION_SPACING,
            icon_pixels=TABLE_ACTION_ICON_SIZE,
        )
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 2)
        add_resizable_view(layout, self.table, stretch=1)
        self._reset_table()

    @staticmethod
    def _parse_constant(text: str) -> str | None:
        value = str(text or "").strip().replace(" ", "")
        if not value or ("," in value and "." in value):
            return None
        try:
            number = float(value.replace(",", "."))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number):
            return None
        return format(number, ".15g")

    @staticmethod
    def _display_constant(value: Any) -> str:
        return str(value or "").replace(".", ",")

    @classmethod
    def _operation_symbol(cls, operation: str) -> str:
        value = str(operation or "")
        return cls.OPERATION_SYMBOLS.get(value, value)

    def _reset_table(self) -> None:
        self.table.setRowCount(0)
        self.table.insertRow(0)
        self.name_edit = configure_line_edit(QLineEdit(self.table))
        self.name_edit.setPlaceholderText("Neue Spalte")
        self.name_edit.textChanged.connect(lambda _text: self._refresh_validation())
        name_host = QWidget(self.table)
        name_layout = QHBoxLayout(name_host)
        name_layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        name_layout.setSpacing(0)
        name_layout.addWidget(self.name_edit)
        self.table.setCellWidget(0, 0, name_host)
        self.table.setRowHeight(0, max(self.table.rowHeight(0), TABLE_CONTROL_ROW_HEIGHT))
        equal_item = _readonly_table_item("=")
        equal_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setItem(0, 1, equal_item)
        self.table.setItem(0, 2, _readonly_table_item(""))
        _append_full_width_add_row(self.table, self._add_via_dialog)
        self._refresh_validation(emit=False)

    def set_columns(self, columns: list[str]) -> None:
        self._columns = normalize_column_names(columns or [])
        self._refresh_validation(emit=False)

    def set_forbidden_names(self, names: set[str]) -> None:
        self._forbidden_names = {str(value).strip() for value in names if str(value).strip()}
        self._refresh_validation(emit=False)

    def set_name(self, name: str) -> None:
        self.name_edit.setText(str(name or ""))

    def name(self) -> str:
        return self.name_edit.text().strip()

    def _name_is_valid(self) -> bool:
        name = self.name()
        return bool(name) and name not in self._forbidden_names

    def _refresh_add_button_state(self) -> None:
        # A new calculation step is meaningful only after the result column has
        # a name and the current last step already defines the operator leading
        # to the next step. This prevents the former "penultimate row becomes
        # invalid" state entirely.
        rows = self.rows_data()
        allowed_operations = {value for _label, value in self.OPERATIONS if value}
        last_step_ready = not rows or str(rows[-1].get("operation", "")) in allowed_operations
        _set_full_width_add_enabled(self.table, self._name_is_valid() and last_step_ready)

    def _calculation_row_count(self) -> int:
        return max(0, self.table.rowCount() - 2)

    def _table_row(self, calculation_index: int) -> int:
        return 1 + int(calculation_index)

    def _row_data(self, calculation_index: int) -> dict[str, str]:
        row = self._table_row(calculation_index)
        value_item = self.table.item(row, 0)
        operator_item = self.table.item(row, 1)
        raw = value_item.data(Qt.ItemDataRole.UserRole) if value_item is not None else None
        try:
            value_data = json.loads(str(raw or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            value_data = {}
        if not isinstance(value_data, dict):
            value_data = {}
        result = {str(key): str(value) for key, value in value_data.items()}
        operation = operator_item.data(Qt.ItemDataRole.UserRole) if operator_item is not None else ""
        result["operation"] = str(operation or "")
        return result

    def rows_data(self) -> list[dict[str, str]]:
        return [self._row_data(index) for index in range(self._calculation_row_count())]

    def _value_display(self, row_data: dict[str, Any]) -> str:
        if str(row_data.get("kind", "")) == "column":
            return str(row_data.get("column", ""))
        if str(row_data.get("kind", "")) == "constant":
            return self._display_constant(row_data.get("value", ""))
        return ""

    def _set_row(self, calculation_index: int, row_data: dict[str, Any]) -> None:
        row = self._table_row(calculation_index)
        payload = {str(key): str(value) for key, value in row_data.items() if key != "operation"}
        value_item = _readonly_table_item(
            self._value_display(payload),
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        )
        operation = str(row_data.get("operation", ""))
        operator_item = _readonly_table_item(self._operation_symbol(operation), operation)
        operator_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setItem(row, 0, value_item)
        self.table.setItem(row, 1, operator_item)
        self._set_action_cell(calculation_index)

    def _insert_row(self, row_data: dict[str, Any]) -> None:
        index = self._calculation_row_count()
        table_row = self._table_row(index)
        self.table.insertRow(table_row)
        self._set_row(index, row_data)
        self._refresh_actions()
        self._refresh_validation()

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        name = self.name() if hasattr(self, "name_edit") else ""
        self._reset_table()
        self.name_edit.setText(name)
        for raw in rows or []:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind", "")).strip().lower()
            operation = str(raw.get("operation", "")).strip().lower()
            if kind == "column":
                column = str(raw.get("column", "")).strip()
                if not column:
                    continue
                data = {"kind": "column", "column": column, "operation": operation}
            elif kind == "constant":
                constant = self._parse_constant(str(raw.get("value", "")))
                if constant is None:
                    continue
                data = {"kind": "constant", "value": constant, "operation": operation}
            else:
                continue
            self._insert_row(data)
        self._refresh_validation(emit=False)

    def _set_action_cell(self, calculation_index: int) -> None:
        count = self._calculation_row_count()
        row = self._table_row(calculation_index)
        previous = self.table.cellWidget(row, 2)
        if previous is not None:
            # Qt defers deleting the replaced widget. A nested modal event
            # loop can leave it visible at the viewport origin until then.
            previous.hide()
        self.table.setCellWidget(
            row,
            2,
            _table_action_cell(
                edit=lambda _checked=False, r=calculation_index: self._edit_row(r),
                remove=lambda _checked=False, r=calculation_index: self._remove_row(r),
                move_up=lambda _checked=False, r=calculation_index: self._move_row(r, -1),
                move_down=lambda _checked=False, r=calculation_index: self._move_row(r, 1),
                up_enabled=calculation_index > 0,
                down_enabled=calculation_index < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for index in range(self._calculation_row_count()):
            self._set_action_cell(index)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, 2, icon_pixels=TABLE_ACTION_ICON_SIZE)

    def _edit_values_dialog(self, title: str, current: dict[str, Any] | None = None) -> dict[str, str] | None:
        current = current or {}
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        root = QVBoxLayout(dialog)
        form = configure_vertical_form(AdaptiveFormLayout())

        # The editable combo's inner QLineEdit can cover the lower native
        # QComboBox edge on Windows.  Draw one independent outer frame and
        # inset the combo by one pixel so all four borders remain visible.
        value_frame = QFrame(dialog)
        value_frame.setObjectName("CalculationValueFrame")
        value_frame.setFixedHeight(FORM_CONTROL_HEIGHT)
        value_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        value_frame.setStyleSheet(
            "QFrame#CalculationValueFrame { border: 1px solid palette(mid); "
            "background-color: palette(base); border-radius: 0px; }"
            "QComboBox#CalculationValueCombo, QComboBox#CalculationValueCombo:focus { "
            "border: none; background-color: transparent; }"
        )
        value_layout = QHBoxLayout(value_frame)
        # The QFrame stylesheet already reserves one pixel for each border.
        value_layout.setContentsMargins(0, 0, 0, 0)
        value_layout.setSpacing(0)
        value_combo = DeferredPopupComboBox(420, value_frame)
        value_combo.setObjectName("CalculationValueCombo")
        value_combo.setFixedHeight(FORM_CONTROL_HEIGHT - 2)
        value_combo.setEditable(True)
        value_layout.addWidget(value_combo)
        value_frame.setFocusProxy(value_combo)
        value_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        value_combo.addItem("", "")
        for column in self._columns:
            value_combo.addItem(column, f"column:{column}")
        if str(current.get("kind", "")) == "column":
            column = str(current.get("column", ""))
            index = value_combo.findData(f"column:{column}")
            if index < 0 and column:
                value_combo.addItem(f"{column} (nicht verfügbar)", f"column:{column}")
                index = value_combo.findData(f"column:{column}")
            value_combo.setCurrentIndex(max(0, index))
        elif str(current.get("kind", "")) == "constant":
            value_combo.setEditText(self._display_constant(current.get("value", "")))
        form.addRow("Wert:", value_frame)

        operator_choice = WrappedRadioChoice(
            self.OPERATIONS,
            str(current.get("operation", "")),
            first_row_count=3,
        )
        form.addRow("Operator:", operator_choice)
        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        save_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        save_button.setText("Speichern")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")

        def pending_value() -> dict[str, str] | None:
            data = str(value_combo.currentData() or "")
            text = value_combo.currentText().strip()
            if data.startswith("column:"):
                column = data.split(":", 1)[1]
                if column:
                    return {"kind": "column", "column": column}
            if text in self._columns:
                return {"kind": "column", "column": text}
            constant = self._parse_constant(text)
            if constant is not None:
                return {"kind": "constant", "value": constant}
            return None

        def refresh_button() -> None:
            save_button.setEnabled(pending_value() is not None)

        value_combo.currentTextChanged.connect(lambda _text: refresh_button())
        value_combo.currentIndexChanged.connect(lambda _index: refresh_button())
        refresh_button()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        root.addWidget(buttons)
        standardize_form_controls(dialog)
        # Global form standardization restores a 36 px combo.  The outer
        # frame owns those 36 px here, leaving 1 px for each border.
        value_combo.setFixedHeight(FORM_CONTROL_HEIGHT - 2)
        standardize_text_buttons(dialog)
        # Measure the final control sizes before fixing the dialog height;
        # otherwise the form row can clip the frame's lower border.
        dialog.adjustSize()
        dialog.setFixedSize(max(520, dialog.width()), dialog.height())
        dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        result = pending_value()
        if result is None:
            return None
        result["operation"] = str(operator_choice.currentData() or "")
        return result

    def _add_via_dialog(self) -> None:
        if not self._name_is_valid():
            return
        result = self._edit_values_dialog("Berechnungsschritt hinzufügen")
        if result is not None:
            self._insert_row(result)

    def _edit_row(self, calculation_index: int) -> None:
        if calculation_index < 0 or calculation_index >= self._calculation_row_count():
            return
        current = self._row_data(calculation_index)
        result = self._edit_values_dialog("Berechnungsschritt bearbeiten", current)
        if result is None:
            return
        self._set_row(calculation_index, result)
        self._refresh_actions()
        self._refresh_validation()

    def _remove_row(self, calculation_index: int) -> None:
        if calculation_index < 0 or calculation_index >= self._calculation_row_count():
            return
        self.table.removeRow(self._table_row(calculation_index))
        self._refresh_actions()
        self._refresh_validation()

    def _move_row(self, calculation_index: int, delta: int) -> None:
        target = calculation_index + int(delta)
        count = self._calculation_row_count()
        if calculation_index < 0 or target < 0 or calculation_index >= count or target >= count:
            return
        rows = self.rows_data()
        rows[calculation_index], rows[target] = rows[target], rows[calculation_index]
        name = self.name()
        self.set_rows(rows)
        self.name_edit.setText(name)
        self.table.selectRow(self._table_row(target))
        self._refresh_validation()

    def _value_is_valid(self, row_data: dict[str, Any]) -> bool:
        kind = str(row_data.get("kind", ""))
        if kind == "column":
            return str(row_data.get("column", "")) in set(self._columns)
        if kind == "constant":
            return self._parse_constant(str(row_data.get("value", ""))) is not None
        return False

    def invalid_rows(self) -> set[int]:
        rows = self.rows_data()
        invalid: set[int] = set()
        allowed_operations = {value for _label, value in self.OPERATIONS if value}
        for index, row_data in enumerate(rows):
            operation = str(row_data.get("operation", ""))
            if not self._value_is_valid(row_data):
                invalid.add(index)
            if index < len(rows) - 1:
                if operation not in allowed_operations:
                    invalid.add(index)
            elif operation:
                invalid.add(index)
        return invalid

    def is_valid(self) -> bool:
        return self._name_is_valid() and bool(self.rows_data()) and not self.invalid_rows()

    def _refresh_validation(self, *, emit: bool = True) -> None:
        if not hasattr(self, "name_edit"):
            return
        # Keep calculation rows visually neutral. Invalid/incomplete state is
        # communicated through disabled Add/Save actions instead of row colors.
        self.name_edit.setStyleSheet("")
        for index in range(self._calculation_row_count()):
            row = self._table_row(index)
            for column in (0, 1):
                item = self.table.item(row, column)
                if item is not None:
                    item.setBackground(QBrush())
                    item.setForeground(QBrush())
        self._refresh_add_button_state()
        if emit:
            self.changed.emit()


class CalculatedColumnsEditor(SimpleTableEditor):

    def __init__(self, definitions: list[dict[str, Any]] | None = None, parent=None) -> None:
        super().__init__(["Neue Spalte", "Berechnung", "__Berechnung"], parent=parent)
        self.table.setColumnHidden(2, True)
        self._primary_columns: list[str] = []
        self.set_definitions(definitions or [])

    def set_columns(self, columns: list[str]) -> None:
        self._primary_columns = normalize_column_names(columns or [])
        available = set(self._primary_columns)
        for row in range(self._data_row_count()):
            values = self.row_values(row)
            rows = self._decode_rows(values[2] if len(values) > 2 else "")
            values[1] = self._summary(rows)
            self.set_row_values(row, values)
            missing = [
                str(item.get("column", "")).strip()
                for item in rows
                if str(item.get("kind", "")).lower() == "column"
                and str(item.get("column", "")).strip()
                and str(item.get("column", "")).strip() not in available
            ]
            for column in (0, 1):
                item = self.table.item(row, column)
                if item is None:
                    continue
                if missing:
                    item.setBackground(QBrush(QColor(ERROR_BACKGROUND)))
                    item.setForeground(QBrush(QColor(ERROR_TEXT)))
                else:
                    item.setBackground(QBrush())
                    item.setForeground(QBrush())

    @staticmethod
    def _parse_constant(text: str) -> str | None:
        return CalculationRowsEditor._parse_constant(text)

    @staticmethod
    def _decode_rows(raw: Any) -> list[dict[str, str]]:
        try:
            parsed = json.loads(str(raw or "[]"))
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
        if not isinstance(parsed, list):
            return []
        result: list[dict[str, str]] = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            result.append({str(key): str(value) for key, value in item.items()})
        return result

    @staticmethod
    def _summary(rows: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        for row in rows:
            kind = str(row.get("kind", ""))
            if kind == "column":
                parts.append(str(row.get("column", "")))
            elif kind == "constant":
                parts.append(CalculationRowsEditor._display_constant(row.get("value", "")))
            operation = str(row.get("operation", ""))
            if operation:
                parts.append(CalculationRowsEditor._operation_symbol(operation))
        return " ".join(part for part in parts if part)

    def _existing_names(self, exclude_row: int = -1) -> set[str]:
        result: set[str] = set()
        for row in range(self._data_row_count()):
            if row == exclude_row:
                continue
            item = self.table.item(row, 0)
            if item is not None and item.text().strip():
                result.add(item.text().strip())
        return result

    def _edit_values_dialog(self, title: str, values: list[Any], row_index: int = -1) -> list[str] | None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setFixedSize(760, 520)
        root = QVBoxLayout(dialog)

        editor = CalculationRowsEditor(self._primary_columns, dialog)
        editor.set_name(str(values[0] if len(values) > 0 else ""))
        editor.set_forbidden_names(set(self._primary_columns) | self._existing_names(row_index))
        editor.set_rows(self._decode_rows(values[2] if len(values) > 2 else ""))
        editor.set_name(str(values[0] if len(values) > 0 else ""))
        root.addWidget(editor, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        save_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        save_button.setText("Speichern")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")

        def refresh_save_state() -> None:
            save_button.setEnabled(editor.is_valid())

        editor.changed.connect(refresh_save_state)
        refresh_save_state()
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        root.addWidget(buttons)
        if exec_fixed_dialog(dialog) != QDialog.DialogCode.Accepted:
            return None

        rows = editor.rows_data()
        encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        return [editor.name(), self._summary(rows), encoded]

    def _add_via_dialog(self) -> None:
        values = self._edit_values_dialog("Berechnung hinzufügen", ["", "", "[]"], -1)
        if values is not None:
            self.add_row(values)

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        values = self.row_values(row)
        updated = self._edit_values_dialog("Berechnung bearbeiten", values, row)
        if updated is not None:
            self.set_row_values(row, updated)

    def set_definitions(self, definitions: list[dict[str, Any]]) -> None:
        rows: list[list[str]] = []
        for item in definitions or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            calculation_rows = [row for row in (item.get("rows", []) or []) if isinstance(row, dict)]
            if not name or not calculation_rows:
                continue
            rows.append([
                name,
                self._summary(calculation_rows),
                json.dumps(calculation_rows, ensure_ascii=False, separators=(",", ":")),
            ])
        self.set_rows(rows)

    def definitions(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for row_values in self.rows():
            name = str(row_values[0] if row_values else "").strip()
            calculation_rows = self._decode_rows(row_values[2] if len(row_values) > 2 else "")
            if name and calculation_rows:
                result.append({"name": name, "rows": calculation_rows})
        return result


class DeduplicationEditor(QWidget):
    def __init__(self, settings: dict[str, Any] | None = None, force_enabled: bool = False, parent=None) -> None:
        super().__init__(parent)
        settings = settings or {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.enabled = QCheckBox("Duplikatentfernung")
        self.enabled.setChecked(force_enabled or bool(settings.get("enabled", False)))
        self.enabled.setEnabled(not force_enabled)
        self.enabled.setVisible(not force_enabled)
        layout.addWidget(self.enabled)
        form = SettingsGridLayout()
        self.columns_mode = InlineRadioChoice(
            [("Alle Spalten", "all"), ("Ausgewählte Schlüsselspalten", "selected")],
            settings.get("columns_mode", "selected"),
        )
        self.columns = CheckableColumnEditor(
            [str(value) for value in settings.get("columns", [])],
            [str(value) for value in settings.get("columns_order", [])],
            show_row_numbers=True,
        )
        self.columns.setEnabled(str(self.columns_mode.currentData()) == "selected")
        self.columns_mode.currentIndexChanged.connect(
            lambda _index: self.columns.setEnabled(str(self.columns_mode.currentData()) == "selected")
        )
        self.keep = InlineRadioChoice(
            [
                ("Beibehaltung der ersten Zeile", "first"),
                ("Beibehaltung der letzten Zeile", "last"),
                ("Entfernung aller Duplikate", "none"),
            ],
            settings.get("keep", "first"),
        )
        self.trim = QCheckBox("Entfernung von Rand-Leerzeichen in Schlüsseln")
        self.trim.setChecked(bool(settings.get("trim_strings", False)))
        self.case_sensitive = QCheckBox("Groß-/Kleinschreibung berücksichtigen")
        self.case_sensitive.setChecked(bool(settings.get("case_sensitive", True)))
        self.empty_duplicates = QCheckBox("Gleichbehandlung leerer Werte")
        self.empty_duplicates.setChecked(bool(settings.get("empty_values_as_duplicates", True)))
        self.highlight_duplicates = QCheckBox("Duplikatzeilen in bereinigter Tabelle hervorheben")
        self.highlight_duplicates.setChecked(bool(settings.get("highlight_duplicates_in_cleaned", False)))
        self.highlight_duplicates.setEnabled(str(self.keep.currentData()) in {"first", "last"})
        self.keep.currentIndexChanged.connect(
            lambda _index: self.highlight_duplicates.setEnabled(str(self.keep.currentData()) in {"first", "last"})
        )
        self.save_removed = QCheckBox("Separate Ausgabe entfernter Duplikate")
        self.save_removed.setChecked(bool(settings.get("removed_output", "")))
        form.addRow("Spaltenvergleich:", self.columns_mode)
        form.addRow("Schlüsselspalten:", self.columns)
        form.addRow("Bei Duplikaten:", self.keep)
        form.addRow(self.trim)
        form.addRow(self.case_sensitive)
        form.addRow(self.empty_duplicates)
        form.addRow(self.highlight_duplicates)
        form.addRow(self.save_removed)
        layout.addLayout(form)

    def set_available_columns(self, columns: list[str]) -> None:
        self.columns.set_available_columns(columns)

    def value(self) -> dict[str, Any]:
        keep = str(self.keep.currentData())
        return {
            "enabled": self.enabled.isChecked(),
            "columns_mode": str(self.columns_mode.currentData() or "selected"),
            "columns": self.columns.values(),
            "columns_order": self.columns.order_values(),
            "keep": keep,
            "trim_strings": self.trim.isChecked(),
            "case_sensitive": self.case_sensitive.isChecked(),
            "empty_values_as_duplicates": self.empty_duplicates.isChecked(),
            "highlight_duplicates_in_cleaned": self.highlight_duplicates.isChecked(),
            "removed_output": "__AUTO__" if self.save_removed.isChecked() else "",
        }


class SettingsPage(QWidget):
    structureStateChanged = Signal(bool)
    joinKeyStateChanged = Signal(bool)
    configurationStateChanged = Signal(bool)
    STRUCTURE_REQUIRED_TYPES = set(MANUAL_STRUCTURE_TYPES)

    def __init__(self, step_type: str, settings: dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        self.step_type = step_type
        self.original = copy.deepcopy(settings)
        self._structure_required = step_type in self.STRUCTURE_REQUIRED_TYPES
        self._structure_ready = self._initial_structure_ready(settings)
        self.widgets: dict[str, Any] = {}
        self.sections: list[tuple[str, QWidget]] = []
        stored_structure = settings.get("discovered_columns", []) or (
            settings.get("automatic_columns", []) if step_type in {"csv_load", "excel_load"} else []
        )
        self._discovered_columns = [str(value) for value in stored_structure]
        self._mdb_tables = {str(name): [str(column) for column in columns] for name, columns in (settings.get("discovered_tables", {}) or {}).items() for columns in [columns or []]}
        self._available_columns_signature: tuple[Any, ...] | None = None
        self._calculation_sources: list[dict[str, Any]] = []
        self._excel_sources: list[dict[str, Any]] = []
        self._excel_source_configs: dict[str, dict[str, Any]] = {}
        self._excel_current_input_name = ""
        self._automatic_structure_refresh_active = False
        self._csv_structure_token = ""
        self._csv_structure_controller = None
        self._csv_structure_panel = None
        self._csv_structure_debounce = QTimer(self)
        self._csv_structure_debounce.setSingleShot(True)
        self._csv_structure_debounce.setInterval(250)
        self._csv_structure_debounce.timeout.connect(self._start_csv_structure)
        self._csv_structure_show_preview = False
        self._csv_structure_overall_timeout_seconds: int | None = None
        self._csv_structure_snapshot = None
        self._csv_structure_result = None
        self._mdb_auto_reader = None
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 6, 0, 8)
        self.main_layout.setSpacing(0)
        self.main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._flow_block_count = 0
        self.setStyleSheet(MODERN_SETTINGS_STYLE)
        self._build()
        standardize_form_controls(self)
        standardize_text_buttons(self)
        for table in self.findChildren(QTableWidget):
            install_first_row_top_border(table)
        self._apply_consistent_list_borders()
        if self.step_type in self.STRUCTURE_REQUIRED_TYPES:
            if self.step_type in {"csv_load", "csv_merge"}:
                self._csv_structure_controller = CsvStructureController(self)
            else:
                source_label = {"excel_load": "Excel", "mdb_load": "MDB", "xml_read": "XML"}[self.step_type]
                self._csv_structure_controller = StructureController(self, source_label=source_label)
            self._csv_structure_controller.progress.connect(self._csv_structure_progress)
            self._csv_structure_controller.completed.connect(self._csv_structure_completed)
            self._csv_structure_panel = CsvStructurePanel(self)
            self._csv_structure_panel.configure_source(self.step_type)
            configure_text_button(self._csv_structure_panel.cancel_button)
            configure_text_button(self._csv_structure_panel.retry_button)
            self._csv_structure_panel.cancelRequested.connect(self._cancel_csv_structure)
            self._csv_structure_panel.retryRequested.connect(self._retry_csv_structure)
            self.destroyed.connect(self._csv_structure_panel.shutdown)
            self.destroyed.connect(self._csv_structure_panel.deleteLater)

    def _csv_parser_settings(self) -> dict[str, Any]:
        """Read widgets only; filesystem access belongs to the child."""
        settings = copy.deepcopy(self.original)
        for key in ("encoding", "csv_format_mode", "delimiter", "header_mode", "quote_character",
                    "column_structure_mode", "column_name_comparison"):
            widget = self.widgets.get(key)
            if isinstance(widget, (QComboBox, InlineRadioChoice, WrappedRadioChoice)):
                settings[key] = widget.currentData()
        custom = self.widgets.get("custom_columns")
        if isinstance(custom, StringListEditor):
            settings["custom_columns"] = custom.values()
        settings["_step_type"] = self.step_type
        return settings

    def _csv_structure_request_snapshot(self) -> dict[str, Any]:
        # value() is deliberately I/O-free for CSV, including no-header mode.
        settings = self.value()
        if self.step_type == "xml_read" and getattr(self, "_xml_pending_prefix", None) is not None:
            settings["prefix_to_remove"] = str(self._xml_pending_prefix)
        for key in ("file", "source_directory"):
            if str(settings.get(key, "") or "").strip():
                settings[key] = str(PathPicker.resolve_path(settings[key]))
        for rule in settings.get("excluded_paths", []) or []:
            if isinstance(rule, dict) and str(rule.get("path", "") or "").strip():
                rule["path"] = str(PathPicker.resolve_path(rule["path"]))
        selected = copy.deepcopy(self._selected_source_output_option())
        if selected is not None and selected.get("checkpoint_database"):
            selected["checkpoint_database"] = str(PathPicker.resolve_path(selected["checkpoint_database"]))
        snapshot = {"step_type": self.step_type, "settings": settings,
                    "selected_output": selected, "base_directory": str(PathPicker.default_directory)}
        if self.step_type == "excel_load":
            # A vanished numeric sheet remains a name on retries, even after refreshing the saved list.
            snapshot["excel_known_sheet_names"] = sorted(self._excel_known_sheet_names)
        provider = getattr(self, "_csv_upstream_provider", None)
        if selected is not None and callable(provider):
            snapshot["upstream"] = provider(str(selected.get("value", "")))
        return snapshot

    def _queue_csv_structure(self, *, show_preview: bool = False,
                             overall_timeout_seconds: int | None = None) -> None:
        if self._csv_structure_controller is None:
            return
        self._csv_structure_token = ""
        self._csv_structure_controller.cancel()
        self._csv_structure_debounce.stop()
        self._csv_structure_result = None
        self._csv_structure_token = uuid4().hex
        self._csv_structure_show_preview = show_preview
        if self.step_type == "xml_read" and overall_timeout_seconds is None:
            overall_timeout_seconds = XML_STRUCTURE_INITIAL_LIMIT_SECONDS
        self._csv_structure_overall_timeout_seconds = overall_timeout_seconds
        limits = {"csv_merge": (25, 100), "csv_load": (1, 51),
                  "excel_load": (1, 50), "mdb_load": (1, None), "xml_read": (XML_STRUCTURE_MAX_FILES, None)}
        if self.step_type == "excel_load" and self.widgets["sheet_mode"].currentData() == "all":
            limits["excel_load"] = (1, 100)
        max_files, max_records = limits[self.step_type]
        self._csv_structure_panel.begin(max_files=max_files, max_records=max_records,
                                        overall_timeout_seconds=overall_timeout_seconds)
        self._csv_structure_debounce.start()
        self.configurationStateChanged.emit(self.structure_ready())

    def _start_csv_structure(self) -> None:
        if not self._csv_structure_token or self._csv_structure_controller is None:
            return
        token = self._csv_structure_token
        try:
            snapshot = self._csv_structure_request_snapshot()
            self._csv_structure_snapshot = snapshot
            settings = snapshot["settings"]
            source = settings.get("file" if self.step_type in {"csv_load", "excel_load", "mdb_load"}
                                  else "source_directory", "")
            if not source and snapshot["selected_output"] is None:
                self._csv_structure_token = ""
                self._csv_structure_panel.finish("ok")
                return
            timeout = self._csv_structure_overall_timeout_seconds
            if timeout is None:
                self._csv_structure_controller.request(token, snapshot)
            else:
                self._csv_structure_controller.request(token, snapshot, overall_timeout_seconds=timeout)
        except Exception as exc:
            self._csv_structure_completed(token, {"status": "error", "message": str(exc)})

    def _csv_structure_progress(self, token: str, progress: dict) -> None:
        if token == self._csv_structure_token and self._csv_structure_panel is not None:
            self._csv_structure_panel.update_progress(progress)

    def _structure_source_name(self) -> str:
        return {"excel_load": "Excel", "mdb_load": "MDB", "xml_read": "XML"}.get(self.step_type, "CSV")

    def _apply_structure_source_result(self, result: dict[str, Any]) -> None:
        if self.step_type == "mdb_load":
            tables = {str(name): [str(column) for column in columns]
                      for name, columns in result.get("discovered_tables", {}).items()}
            if not tables:
                raise ValueError("Die MDB-Datei enthält keine lesbaren Benutzertabellen")
            self._mdb_tables = tables
            self.original["discovered_tables"] = copy.deepcopy(tables)
            choice = self.widgets.get("table")
            if isinstance(choice, QComboBox):
                requested = str(result.get("selected_table") or choice.currentData() or self.original.get("table", ""))
                blocked = choice.blockSignals(True)
                try:
                    choice.clear()
                    choice.addItem("Nicht ausgewählt", "")
                    for table in sorted(tables, key=str.casefold):
                        choice.addItem(table, table)
                    set_combo(choice, requested if requested in tables else sorted(tables, key=str.casefold)[0])
                finally:
                    choice.blockSignals(blocked)
        elif self.step_type == "xml_read":
            contract = result.get("xml_structure_contract")
            if not isinstance(contract, dict):
                raise ValueError("Die XML-Struktur enthält keinen gültigen Strukturvertrag")
            partial = result.get("status") == "partial" or result.get("xml_structure_partial") is True
            self._xml_structure = XmlStructure.from_contract(contract)
            self.original["xml_structure_contract"] = copy.deepcopy(contract)
            self.original["xml_structure_checked"] = not partial and bool(result.get("xml_structure_checked", True))
            if partial:
                self.original["xml_structure_partial"] = True
            else:
                self.original.pop("xml_structure_partial", None)
            self.original["discovered_xml_paths"] = list(result.get("discovered_xml_paths", result.get("columns", [])))
            if not self._xml_preview_layout():
                raise ValueError(self.widgets["xml_structure_status"].text() or "XML-Struktur nicht verfügbar")

    def _csv_structure_completed(self, token: str, result: dict) -> None:
        if not token or token != self._csv_structure_token:
            return
        self._csv_structure_token = ""
        status = str(result.get("status", "error"))
        message = str(result.get("message") or (result.get("error") or {}).get("message") or "")
        if status == "error":
            details = [str(error) for error in result.get("errors", []) if error and str(error) != message]
            if details:
                message += ("\n" if message else "") + details[0]
        if self._csv_structure_panel is not None:
            self._csv_structure_panel.update_progress(result)
        try:
            if self.step_type == "excel_load" and isinstance(result.get("sheet_names"), list) and result["sheet_names"]:
                selected_sheet = str(result.get("selected_sheet") or "")
                self._set_excel_sheet_options(result["sheet_names"], selected_sheet or None)
                if not selected_sheet:
                    self._clear_discovered_columns()
                    self._set_structure_ready(False)
            if status in {"ok", "partial"}:
                self._apply_structure_source_result(result)
        except Exception as exc:
            status, message = "error", str(exc)
        if status in {"ok", "partial"}:
            self._csv_structure_result = copy.deepcopy(result)
            checkpoint = result.get("selected_output_checkpoint")
            selected = (self._csv_structure_snapshot or {}).get("selected_output")
            if isinstance(checkpoint, dict) and isinstance(selected, dict):
                for option in getattr(self, "_output_options", []):
                    if option.get("value") == selected.get("value"):
                        option.update(checkpoint)
            columns = (list(self._discovered_columns) if self.step_type == "xml_read" else
                       [str(name) for name in result.get("columns", [])])
            self._discovered_columns = columns
            target = self.widgets.get("selected_columns") if self.step_type in {"csv_merge", "mdb_load"} else self.widgets.get("discovered_columns_viewer")
            if isinstance(target, CheckableColumnEditor):
                target.set_available_columns(result.get("raw_columns", columns) if self.step_type == "mdb_load" else columns)
            elif isinstance(target, (StringListEditor, DiscoveredColumnViewer)):
                target.set_values(columns)
            editor = self.widgets.get("excluded_paths")
            if isinstance(editor, ExcludedPathsEditor) and result.get("exclusion_corrections"):
                previous = editor.blockSignals(True)
                try:
                    editor.apply_corrected_types(result["excluded_paths"])
                finally:
                    editor.blockSignals(previous)
            self._set_structure_ready(manual_structure_ready("xml_read", self.original)
                                      if self.step_type == "xml_read" else bool(columns))
            errors = list(result.get("errors", []))
            records = str(result.get("records", 0))
            if errors:
                records = "bis zu " + records
            name = self._structure_source_name()
            detail = (f"Spalten: {len(columns)}. "
                      f"Stichprobe: {result.get('files', 0)} {name}-Datei(en), {records} Datensätze.")
            if errors:
                detail += f" {len(errors)} {name}-Datei(en) konnten nicht gelesen werden."
            if result.get("exclusion_corrections"):
                detail += f" {len(result['exclusion_corrections'])} Ausschlusstyp(en) wurden korrigiert."
            provisional_xml = self.step_type == "xml_read" and self.original.get("xml_structure_partial") is True
            notices = [message or MSG_XML_STRUCTURE_PARTIAL] if provisional_xml else []
            if provisional_xml:
                detail += f" {notices[0]}"
            if errors:
                notices.append(f"{len(errors)} {name}-Datei(en) konnten nicht gelesen werden.")
            if result.get("exclusion_corrections"):
                notices.append(f"{len(result['exclusion_corrections'])} Ausschlusstyp(en) wurden korrigiert.")
            self._set_csv_structure_status(" ".join(notices), error=bool(errors))
            if self._csv_structure_show_preview and status == "ok":
                import pandas as pd
                preview = result.get("preview") or {}
                frame = pd.DataFrame(preview.get("rows", []), columns=preview.get("columns", []))
                if self.step_type == "excel_load":
                    frame = source_frame_as_text(frame)
                SourceTablePreviewDialog(f"Vorschau der {name}-Struktur", frame, detail,
                                         str(result.get("encoding", "")), str(result.get("delimiter", "")), self).show()
        else:
            if status == "cancelled":
                message = f"{self._structure_source_name()}-Strukturerkennung abgebrochen. Die Einstellungen können weiter bearbeitet werden."
            self._set_csv_structure_status(message or f"{self._structure_source_name()}-Struktur konnte nicht ermittelt werden.",
                                           error=status in {"error", "timeout"})
        if self._csv_structure_panel is not None:
            self._csv_structure_panel.finish(status, message)
        self.configurationStateChanged.emit(self.structure_ready())

    def _cancel_csv_structure(self, *, show_panel: bool = True, notify: bool = True) -> None:
        self._csv_structure_debounce.stop()
        self._csv_structure_token = ""
        if self._csv_structure_controller is not None:
            self._csv_structure_controller.cancel()
        if self._csv_structure_panel is not None:
            if show_panel:
                self._csv_structure_panel.finish("cancelled")
                self._set_csv_structure_status(f"{self._structure_source_name()}-Strukturerkennung abgebrochen.")
            else:
                self._csv_structure_panel.shutdown()
        if notify:
            self.configurationStateChanged.emit(self.structure_ready())

    def _retry_csv_structure(self) -> None:
        timeout = (XML_STRUCTURE_RETRY_LIMIT_SECONDS
                   if self.step_type == "xml_read" and self._csv_structure_panel.state in {"timeout", "partial"} else None)
        self._queue_csv_structure(show_preview=self._csv_structure_show_preview, overall_timeout_seconds=timeout)

    def shutdown_csv_structure(self) -> None:
        self._cancel_csv_structure(show_panel=False, notify=False)
        if self._csv_structure_controller is not None:
            self._csv_structure_controller.shutdown()

    def hideEvent(self, event) -> None:
        if getattr(self, "_csv_structure_panel", None) is not None:
            self._cancel_csv_structure(show_panel=False, notify=False)
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self.shutdown_csv_structure()
        super().closeEvent(event)

    def _apply_consistent_list_borders(self) -> None:
        for table in self.findChildren(QTableWidget):
            install_first_row_top_border(table)

    def _initial_structure_ready(self, settings: dict[str, Any]) -> bool:
        return manual_structure_ready(self.step_type, settings)

    def requires_structure(self) -> bool:
        return self._structure_required

    def structure_ready(self) -> bool:
        if self.step_type in self.STRUCTURE_REQUIRED_TYPES and self._csv_structure_token:
            return False
        return (not self._structure_required) or self._structure_ready

    def _set_structure_ready(self, ready: bool) -> None:
        self._refresh_source_info_labels()
        normalized = bool(ready) if self._structure_required else True
        if normalized == self._structure_ready:
            return
        self._structure_ready = normalized
        self.structureStateChanged.emit(self.structure_ready())

    def _clear_discovered_columns(self) -> None:
        self._discovered_columns = []
        self.original.pop("discovered_columns", None)
        self.original.pop("automatic_columns", None)
        viewer = self.widgets.get("discovered_columns_viewer")
        if isinstance(viewer, DiscoveredColumnViewer):
            viewer.set_values([])

    def _invalidate_structure(self) -> None:
        if not self._structure_required:
            return
        if self.step_type in self.STRUCTURE_REQUIRED_TYPES:
            self._cancel_csv_structure(show_panel=False, notify=False)
            self._csv_structure_result = None
        self._clear_discovered_columns()
        if self.step_type == "csv_merge":
            selected = self.widgets.get("selected_columns")
            if isinstance(selected, CheckableColumnEditor):
                selected.set_available_columns([], [])
        if self.step_type == "xml_read":
            self.original.pop("discovered_xml_paths", None)
            self.original.pop("xml_structure_contract", None)
            self.original.pop("xml_structure_checked", None)
            self.original.pop("xml_structure_partial", None)
            self._xml_structure = None
            self._xml_pending_prefix = None
            prefix = self.widgets.get("prefix_to_remove")
            if isinstance(prefix, QComboBox):
                previous = prefix.blockSignals(True)
                prefix.clear()
                prefix.addItem("Nicht kürzen", "")
                prefix.setEnabled(False)
                prefix.blockSignals(previous)
            self._set_xml_structure_status("Spaltenstruktur noch nicht ermittelt")
        if self.step_type in self.STRUCTURE_REQUIRED_TYPES:
            self._set_csv_structure_status("Quelle geändert. Spaltenstruktur wird erneut geprüft.")
        self._set_structure_ready(False)

    def _centered_section_host(self, section: FlowSection) -> QWidget:
        return centered_flow_content(section)

    def _append_flow_block(self, title: str, widget: QWidget) -> FlowSection:
        section = FlowSection(title, self)
        host = self._centered_section_host(section)
        content_layout = QVBoxLayout(host)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(4)
        content_layout.addWidget(widget)
        self.main_layout.addWidget(section)
        self.sections.append((title, section))
        self._flow_block_count += 1
        return section

    def _form_group(self, title: str) -> tuple[FlowSection, SettingsGridLayout]:
        section = FlowSection(title, self)
        host = self._centered_section_host(section)
        form = SettingsGridLayout(host)
        self.main_layout.addWidget(section)
        self.sections.append((title, section))
        self._flow_block_count += 1
        return section, form

    def _add_dedup(self, force_enabled: bool = False) -> None:
        if self.step_type != "deduplicate":
            return
        editor = DeduplicationEditor(self.original.get("deduplication", {}), force_enabled=force_enabled)
        editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.widgets["deduplication"] = editor
        self._append_flow_block("Entfernung von Duplikaten", editor)

    def _combo(self, items: list[tuple[str, str]], value: Any) -> QComboBox:
        combo = DeferredPopupComboBox(320)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for label, data in items:
            combo.addItem(label, data)
        set_combo(combo, value)
        return combo

    def _choice(self, items: list[tuple[str, str]], value: Any) -> QWidget:
        if 2 <= len(items) <= 3 and sum(len(label) for label, _data in items) <= 82:
            return InlineRadioChoice(items, value)
        return self._combo(items, value)

    def _line(self, key: str, placeholder: str = "") -> QLineEdit:
        edit_type = WhitespaceHighlightedLineEdit if self._literal_line_parameter(key) else QLineEdit
        edit = configure_line_edit(edit_type(str(self.original.get(key, "") or "")))
        edit.setPlaceholderText(placeholder)
        self.widgets[key] = edit
        return edit

    def _literal_line_parameter(self, key: str) -> bool:
        fields = {
            "csv_merge": {"missing_value_custom"},
            "concat_column_values": {"custom_separator"},
            "multi_source_consolidate": {"custom_separator"},
            "xml_read": {"separator_custom", "missing_value_custom"},
            "extract_text_parts": {"fixed_value"},
            "data_join": {"right_suffix"},
            "convert_data_type": {
                "source_date_format_custom", "target_date_format_custom",
                "source_time_format_custom", "target_time_format_custom",
            },
        }
        return key in fields.get(self.step_type, set())

    def _check(self, key: str, label: str, default: bool = False, *, full_width: bool = False) -> QCheckBox:
        check = WrappingCheckBox(label) if full_width else QCheckBox(label)
        check.setChecked(bool(self.original.get(key, default)))
        self.widgets[key] = check
        return check

    def _add_directory_source_row(
        self,
        form: QFormLayout,
        *,
        show_folder_label: bool = True,
    ) -> tuple[PathPicker, QCheckBox]:
        path = PathPicker("directory")
        path.setText(self.original.get("source_directory", ""))
        self.widgets["source_directory"] = path
        recursive = self._check("recursive", "Einbeziehung von Unterordnern", True)
        if show_folder_label:
            form.addRow("Ordner:", path)
        else:
            form.addRow(path)
        form.addRow(recursive)
        return path, recursive

    def _add_file_source_row(self, form: QFormLayout, file_filter: str) -> PathPicker:
        picker = PathPicker("file", file_filter)
        picker.setText(self.original.get("file", ""))
        self.widgets["file"] = picker
        form.addRow(picker)
        return picker

    def _add_source_info_row(self, form: QFormLayout, items: list[tuple[str, str, bool]]) -> None:
        for label, key, default in items:
            form.addRow(self._check(key, f"Zusatzspalte {label}", default))
        self._refresh_source_info_labels()

    def _refresh_source_info_labels(self) -> None:
        if self.step_type not in {"csv_load", "csv_merge", "excel_load", "mdb_load", "xml_read"}:
            return
        data_columns = list(self._discovered_columns)
        if self.step_type == "xml_read":
            data_columns = [str(column) for column in self.original.get("discovered_xml_paths", data_columns)]
            aliases = xml_metadata_columns(data_columns, {
                "add_source_file_column": True,
                "add_source_path_column": True,
                "add_archive_columns": True,
            })
        else:
            selected = self.widgets.get("selected_columns")
            selected_columns = (selected.values() if isinstance(selected, CheckableColumnEditor)
                                else self.original.get("selected_columns", []))
            data_columns.extend(str(column) for column in selected_columns)
            header = self.widgets.get("header_mode")
            header_mode = (str(header.currentData()) if isinstance(header, (QComboBox, InlineRadioChoice))
                           else str(self.original.get("header_mode", "")))
            if header_mode in {"no_header", "none", "no"}:
                custom = self.widgets.get("custom_columns")
                custom_columns = (custom.values() if isinstance(custom, StringListEditor)
                                  else self.original.get("custom_columns", []))
                data_columns.extend(str(column) for column in custom_columns)
            aliases = service_column_aliases(
                data_columns, [QUELLDATEI, QUELLPFAD, QUELLBLATT, QUELLTABELLE],
            )
        column_labels = {
            "add_source_file_column": aliases.get(QUELLDATEI, QUELLDATEI),
            "add_source_path_column": aliases.get(QUELLPFAD, QUELLPFAD),
            "add_source_sheet_column": aliases.get(QUELLBLATT, QUELLBLATT),
            "add_source_table_column": aliases.get(QUELLTABELLE, QUELLTABELLE),
            "add_archive_columns": f"{aliases.get(ARCHIVPFAD, ARCHIVPFAD)} / {aliases.get(PFAD_IM_ARCHIV, PFAD_IM_ARCHIV)}",
        }
        for key, label in column_labels.items():
            checkbox = self.widgets.get(key)
            if isinstance(checkbox, QCheckBox):
                checkbox.setText(f"Zusatzspalte {label}")

    @staticmethod
    def _path_is_hidden_or_dot(path: Path) -> bool:
        if path.name.startswith("."):
            return True
        try:
            attributes = getattr(path.stat(), "st_file_attributes", 0)
        except OSError:
            return False
        try:
            import stat as stat_module
            hidden_flag = int(getattr(stat_module, "FILE_ATTRIBUTE_HIDDEN", 0x2))
        except Exception:
            hidden_flag = 0x2
        return bool(int(attributes) & hidden_flag)

    @classmethod
    def _iter_folder_matches(cls, directory: Path, mask: str, recursive: bool, include_hidden: bool):
        if recursive:
            for root, directory_names, file_names in os.walk(directory):
                root_path = Path(root)
                if not include_hidden:
                    directory_names[:] = [
                        name for name in directory_names
                        if not cls._path_is_hidden_or_dot(root_path / name)
                    ]
                for name in file_names:
                    path = root_path / name
                    if not include_hidden and cls._path_is_hidden_or_dot(path):
                        continue
                    if path.match(mask):
                        yield path
        else:
            for path in directory.glob(mask):
                if not path.is_file():
                    continue
                if not include_hidden and cls._path_is_hidden_or_dot(path):
                    continue
                yield path

    def _spin(self, key: str, maximum: int = 2_000_000_000, allow_none: bool = False) -> QSpinBox:
        spin = configure_spin_box(QSpinBox())
        spin.setRange(-1 if allow_none else 0, maximum)
        value = self.original.get(key)
        spin.setValue(-1 if allow_none and value is None else int(value or 0))
        if allow_none:
            spin.setSpecialValueText("Nicht angegeben")
        self.widgets[key] = spin
        return spin

    def _double(self, key: str, maximum: float = 100.0, allow_none: bool = False) -> QDoubleSpinBox:
        spin = configure_spin_box(QDoubleSpinBox())
        spin.setRange(-1.0 if allow_none else 0.0, maximum)
        spin.setDecimals(2)
        value = self.original.get(key)
        spin.setValue(-1.0 if allow_none and value is None else float(value or 0))
        if allow_none:
            spin.setSpecialValueText("Nicht angegeben")
        self.widgets[key] = spin
        return spin

    def _selected_source_output_option(self) -> dict[str, Any] | None:
        combo = getattr(self, "source_combo", None)
        if not isinstance(combo, QComboBox):
            return None
        value = str(combo.currentData() or "").strip()
        if not value:
            return None
        return next((item for item in self._output_options if str(item.get("value", "")) == value), None)

    def _iter_checkpoint_input_file_references(
        self,
        extensions: set[str],
        *,
        allow_zip: bool = False,
        limit: int | None = None,
        require_complete: bool = False,
    ) -> Iterator[dict[str, str]]:
        option = self._selected_source_output_option()
        if option is None:
            return iter(())
        if self.step_type in {"csv_merge", "xml_read"}:
            database = str(option.get("checkpoint_database", "") or "").strip()
            table = str(option.get("checkpoint_table", "") or "").strip()
            request = getattr(self, "_request_source_preview", None)
            needs_complete_list = (self.step_type == "xml_read" or require_complete) and bool(option.get("checkpoint_limited", False))
            if callable(request) and (needs_complete_list or not database or not table or not PathPicker.resolve_path(database).is_file()):
                request(str(option.get("value", "")))
                raise SourcePreviewPending("Automatische Vorschau der Dateiliste wird erstellt")
        return iter_checkpoint_file_references(
            str(option.get("checkpoint_database", "")).strip(),
            str(option.get("checkpoint_table", "")).strip(),
            extensions,
            allow_zip=allow_zip,
            limit=limit,
            resolve_path=PathPicker.resolve_path,
        )

    def _checkpoint_input_file_references(
        self,
        extensions: set[str],
        *,
        allow_zip: bool = False,
        limit: int | None = None,
        require_complete: bool = False,
    ) -> list[dict[str, str]]:
        option = self._selected_source_output_option()
        if option is None:
            return []
        if self.step_type in {"csv_merge", "xml_read"}:
            database = str(option.get("checkpoint_database", "") or "").strip()
            table = str(option.get("checkpoint_table", "") or "").strip()
            request = getattr(self, "_request_source_preview", None)
            needs_complete_list = (self.step_type == "xml_read" or require_complete) and bool(option.get("checkpoint_limited", False))
            if callable(request) and (needs_complete_list or not database or not table or not PathPicker.resolve_path(database).is_file()):
                request(str(option.get("value", "")))
                raise SourcePreviewPending("Automatische Vorschau der Dateiliste wird erstellt")
        return checkpoint_file_references(
            str(option.get("checkpoint_database", "")).strip(),
            str(option.get("checkpoint_table", "")).strip(),
            extensions,
            allow_zip=allow_zip,
            limit=limit,
            resolve_path=PathPicker.resolve_path,
        )

    @staticmethod
    def _source_reference_label(reference: dict[str, str]) -> str:
        if reference.get("kind") == "zip":
            from ..zip_member_identity import zip_member_name

            member = str(reference.get("member_path", ""))
            display_member = zip_member_name(member)
            if display_member != member:
                display_member += " [ZIP-Eintrag]"
            return f"{reference.get('archive_path', '')}::{display_member}"
        return str(reference.get("path", ""))

    def _csv_structure_exclusions(self) -> SourceExclusionMatcher:
        editor = self.widgets.get("excluded_paths")
        entries = editor.definitions() if isinstance(editor, ExcludedPathsEditor) else self.original.get("excluded_paths", [])

        def resolve(path: str) -> Path:
            candidate = PathPicker.resolve_path(path)
            return candidate if candidate.is_absolute() else PathPicker.default_directory / candidate

        return SourceExclusionMatcher({"excluded_paths": entries}, resolve)

    def _iter_candidate_csv_structure_references(self, *, complete: bool = False,
                                                limit: int | None = None) -> Iterator[dict[str, str]]:
        # Complete is retained for callers, but editor structure discovery is
        # always bounded. It must not request a complete upstream checkpoint.
        maximum = CSV_STRUCTURE_SAMPLE_FILES if limit is None else min(CSV_STRUCTURE_SAMPLE_FILES, max(0, int(limit)))
        if not maximum:
            return
        option = self._selected_source_output_option()
        exclusions = self._csv_structure_exclusions()
        if option is not None:
            references = self._iter_checkpoint_input_file_references(
                {".csv"}, allow_zip=True, limit=None, require_complete=False,
            )
            accepted = 0
            try:
                for reference in references:
                    if reference.get("kind") != "zip" and exclusions.reason(Path(str(reference.get("path", "")))):
                        continue
                    accepted += 1
                    yield reference
                    if accepted >= maximum:
                        return
            finally:
                close = getattr(references, "close", None)
                if callable(close):
                    close()
            return

        picker = self.widgets.get("source_directory")
        if not isinstance(picker, PathPicker) or not picker.text():
            return
        directory = PathPicker.resolve_path(picker.text())
        if not directory.is_absolute():
            directory = PathPicker.default_directory / directory
        if not directory.is_dir():
            return
        mask_widget = self.widgets.get("file_mask")
        mask = mask_widget.text().strip() if isinstance(mask_widget, QLineEdit) else "*.csv"
        recursive_widget = self.widgets.get("recursive")
        recursive = recursive_widget.isChecked() if isinstance(recursive_widget, QCheckBox) else True
        hidden_widget = self.widgets.get("include_hidden_files")
        include_hidden = hidden_widget.isChecked() if isinstance(hidden_widget, QCheckBox) else True
        paths = iter_csv_structure_paths(
            directory, recursive=recursive, include_hidden=include_hidden,
            is_hidden_or_dot_path=self._path_is_hidden_or_dot, exclusions=exclusions,
            mask=mask, limit=maximum,
        )
        try:
            for path in paths:
                yield {"kind": "file", "path": str(path)}
        finally:
            paths.close()

    def _candidate_csv_structure_references(self, *, complete: bool = False,
                                            limit: int | None = None) -> list[dict[str, str]]:
        return list(self._iter_candidate_csv_structure_references(complete=complete, limit=limit))

    def _candidate_source_paths(self, source_type: str, limit: int | None = None) -> list[Path]:
        paths: list[Path] = []
        if source_type == "xml_read" and self._selected_source_output_option() is not None:
            references = self._checkpoint_input_file_references({".xml"}, allow_zip=False, limit=limit)
            paths.extend(Path(reference["path"]) for reference in references if reference.get("kind") == "file")
        elif source_type in {"csv_load", "excel_load", "mdb_load"}:
            picker = self.widgets.get("file")
            if isinstance(picker, PathPicker) and picker.text():
                paths.append(PathPicker.resolve_path(picker.text()))
        else:
            picker = self.widgets.get("source_directory")
            if isinstance(picker, PathPicker) and picker.text():
                directory = PathPicker.resolve_path(picker.text())
                if not directory.is_absolute():
                    directory = PathPicker.default_directory / directory
                if directory.exists() and directory.is_dir():
                    mask_widget = self.widgets.get("file_mask")
                    default_masks = {"csv_merge": "*.csv", "xml_read": "*.xml"}
                    default_mask = default_masks.get(source_type, "*")
                    mask = mask_widget.text().strip() if isinstance(mask_widget, QLineEdit) else default_mask
                    recursive_widget = self.widgets.get("recursive")
                    recursive = recursive_widget.isChecked() if isinstance(recursive_widget, QCheckBox) else True
                    hidden_widget = self.widgets.get("include_hidden_files")
                    include_hidden = hidden_widget.isChecked() if isinstance(hidden_widget, QCheckBox) else True
                    matches = self._iter_folder_matches(directory, mask or "*", recursive, include_hidden)
                    if limit is None:
                        paths.extend(sorted(matches))
                    else:
                        for path in matches:
                            paths.append(path)
                            if len(paths) >= max(1, int(limit)):
                                break
        normalized: list[Path] = []
        seen: set[Path] = set()
        for path in paths:
            if not path.is_absolute():
                path = PathPicker.default_directory / path
            path = Path(os.path.abspath(os.fspath(path)))
            if path.is_file() and path not in seen:
                seen.add(path)
                normalized.append(path)
                if limit is not None and len(normalized) >= max(1, int(limit)):
                    break
        return normalized

    def _first_candidate_csv_path(self) -> Path | None:
        if self.step_type == "csv_load":
            candidates: list[str] = []
            picker = self.widgets.get("file")
            if isinstance(picker, PathPicker) and picker.text():
                candidates.append(picker.text())
            for value in candidates:
                path = PathPicker.resolve_path(value)
                if not path.is_absolute():
                    path = PathPicker.default_directory / path
                path = path.resolve()
                if path.is_file() and path.suffix.lower() == ".csv":
                    return path
            return None

        if self.step_type != "csv_merge":
            return None
        references = self._iter_candidate_csv_structure_references()
        try:
            for reference in references:
                if reference.get("kind") == "file":
                    return Path(str(reference["path"]))
        finally:
            references.close()
        return None

    def _infer_automatic_no_header_columns(self) -> list[str]:
        existing = normalize_source_column_names(self.original.get("automatic_columns", []))
        try:
            if self.step_type == "excel_load":
                paths = self._candidate_source_paths("excel_load")
                if not paths:
                    return existing
                import pandas as pd
                sheet_widget = self.widgets.get("sheet")
                if isinstance(sheet_widget, QComboBox):
                    sheet_value = str(sheet_widget.currentData() or sheet_widget.currentText()).strip()
                else:
                    sheet_value = sheet_widget.text().strip() if isinstance(sheet_widget, QLineEdit) else ""
                sheet: str | int = int(sheet_value) if sheet_value.isdigit() else (sheet_value or 0)
                frame = read_excel_source_snapshot(paths[0], sheet_name=sheet, header=None, nrows=1)
                return normalize_source_column_names([""] * len(frame.columns))
            path = self._first_candidate_csv_path()
            if path is None:
                return existing
            columns, _encoding, _delimiter, _frame = self._read_csv_preview_columns(path, source_row_limit=1)
            return normalize_source_column_names(columns)
        except Exception:
            return existing

    @staticmethod
    def _sample_paths(paths: list[Any], maximum: int) -> list[Any]:
        if maximum <= 0 or len(paths) <= maximum:
            return list(paths)
        if maximum == 1:
            return [paths[0]]
        indexes = {round(position * (len(paths) - 1) / (maximum - 1)) for position in range(maximum)}
        return [paths[index] for index in sorted(indexes)]

    @classmethod
    def _sample_paths_with_row_budget(cls, paths: list[Any], maximum_rows: int) -> list[tuple[Any, int]]:
        if not paths:
            return []
        row_budget = max(1, int(maximum_rows or 1))
        sampled_paths = cls._sample_paths(paths, min(len(paths), DEFAULT_PREVIEW_FILES, row_budget))
        rows_per_file, remainder = divmod(row_budget, len(sampled_paths))
        return [
            (path, rows_per_file + (1 if index < remainder else 0))
            for index, path in enumerate(sampled_paths)
        ]

    def _decode_csv_preview(self, source: Path | dict[str, str], *, source_row_limit: int | None = None) -> tuple[str, str, Any]:
        return decode_csv_preview(source, self._csv_parser_settings(), source_row_limit=source_row_limit)

    def _apply_csv_column_name_comparison(
        self, columns: list[str], common_columns: list[str] | None, source_label: str
    ) -> list[str]:
        widget = self.widgets.get("column_name_comparison")
        mode = str(
            widget.currentData()
            if isinstance(widget, (QComboBox, InlineRadioChoice))
            else self.original.get("column_name_comparison", "exact")
        )
        if mode == "exact":
            return list(columns)

        seen: dict[str, str] = {}
        conflicts: list[tuple[str, str]] = []
        for column in columns:
            key = str(column).casefold()
            previous = seen.get(key)
            if previous is not None and previous != column:
                conflicts.append((previous, column))
            else:
                seen[key] = column
        if conflicts:
            pairs = ", ".join(f'"{left}" / "{right}"' for left, right in conflicts[:6])
            raise ValueError(
                f"{source_label}: Spaltennamen unterscheiden sich nur durch Groß-/Kleinschreibung: {pairs}. "
                'Für getrennte Spalten die Option "Exakter Vergleich mit Groß-/Kleinschreibung" verwenden'
            )

        if common_columns:
            canonical = {str(value).casefold(): str(value) for value in common_columns}
            return [canonical.get(str(column).casefold(), str(column)) for column in columns]
        return list(columns)

    def _read_csv_preview_columns(
        self, path: Path | dict[str, str], file_index: int = 0,
        common_columns: list[str] | None = None, source_row_limit: int = 51,
    ) -> tuple[list[str], str, str, Any]:
        return read_csv_preview_columns(path, self._csv_parser_settings(), file_index=file_index,
                                        common_columns=common_columns, source_row_limit=source_row_limit)

    def _set_csv_structure_status(self, message: str, *, error: bool = False) -> None:
        status = self.widgets.get({"excel_load": "source_structure_status", "mdb_load": "source_structure_status",
                                   "xml_read": "xml_structure_status"}.get(self.step_type, "csv_structure_status"))
        if isinstance(status, QLabel):
            status.setTextFormat(Qt.TextFormat.PlainText)
            status.setText(message)
            status.setVisible(bool(message.strip()))
            status.setProperty("csvStructureError", bool(error))
            status.setProperty("sourceStructureError", bool(error))
            if self.step_type == "xml_read":
                status.setProperty("xmlStructureError", bool(error))
            if isinstance(status, WarningNoteLabel):
                status.set_warning(error)

    def _set_xml_structure_status(self, message: str, *, error: bool = False) -> None:
        status = self.widgets.get("xml_structure_status")
        if isinstance(status, QLabel):
            status.setText(message)
            status.setVisible(bool(message.strip()))
            status.setProperty("xmlStructureError", bool(error))
            status.setProperty("sourceStructureError", bool(error))
            status.setProperty("csvStructureError", bool(error))
            if isinstance(status, WarningNoteLabel):
                status.set_warning(error)

    def _discover_columns(self, source_type: str, target: QWidget, *, show_preview: bool = True, show_messages: bool = True) -> bool:
        import pandas as pd

        header_widget = self.widgets.get("header_mode")

        def warn(title: str, message: str) -> None:
            if source_type in {"csv_load", "csv_merge"}:
                reason = message.splitlines()[-1].strip()[-200:]
                self._set_csv_structure_status(
                    "Spaltenstruktur nicht erkannt. CSV prüfen oder Manuell wählen. " + reason,
                    error=True,
                )
                if show_messages:
                    text = escape(message).replace("\n", "<br>")
                    QMessageBox.warning(
                        self, title, '<p style="color: #C00000; font-weight: 700"><b>' + text + '</b></p>',
                    )
            elif show_messages:
                QMessageBox.warning(self, title, message)

        try:
            if source_type == "csv_merge":
                csv_references = self._iter_candidate_csv_structure_references()
                paths = []
            else:
                csv_references = []
                paths = self._candidate_source_paths(source_type)
        except SourcePreviewPending:
            self._set_structure_ready(False)
            self._set_csv_structure_status("Vorschau der ausgewählten Dateiliste wird automatisch erstellt…")
            return False
        except Exception as exc:
            warn("Spalten", str(exc))
            return False
        if source_type != "csv_merge" and not paths:
            warn("Spalten", 'Datei oder Ordner fehlt. Vorhandene Datei oder Ordner auswählen')
            return False

        if source_type == "csv_merge":
            sample_size = CSV_STRUCTURE_SAMPLE_ROWS
            checked_paths: list[dict[str, str]] = []
            source_records_read = 0
            errors: list[str] = []
            union_columns: list[str] = []
            preview_frames: list[pd.DataFrame] = []
            common_columns: list[str] | None = None
            detected_encoding = ""
            detected_delimiter = ""
            format_widget = self.widgets.get("csv_format_mode")
            automatic_format = isinstance(format_widget, InlineRadioChoice) and str(format_widget.currentData()) == "automatic"
            try:
                # Fetch one candidate only when there is still a file AND record
                # budget. Reading it before requesting the next path also stops
                # directory enumeration as soon as either limit is reached.
                while len(checked_paths) < CSV_STRUCTURE_SAMPLE_FILES and source_records_read < sample_size:
                    if automatic_format and sample_size - source_records_read < 2:
                        # Header inference needs two records. A one-record
                        # remainder must not trigger an extra detection sample.
                        break
                    try:
                        reference = next(csv_references)
                    except StopIteration:
                        break
                    index = len(checked_paths)
                    checked_paths.append(reference)
                    source_row_limit = sample_size - source_records_read
                    records_before = source_records_read
                    try:
                        columns, current_encoding, current_delimiter, frame = self._read_csv_preview_columns(
                            reference,
                            file_index=index,
                            common_columns=common_columns,
                            source_row_limit=source_row_limit,
                        )
                        records_used = frame.attrs.get("source_records_read", source_row_limit)
                        source_records_read = records_before + min(source_row_limit, max(0, int(records_used)))
                        if common_columns is None:
                            common_columns = list(frame.attrs.get("source_raw_columns", columns))
                        for column in frame.attrs.get("source_raw_columns", columns):
                            if column not in union_columns:
                                union_columns.append(column)
                        if not frame.empty:
                            preview_frames.append(frame.head(10))
                        detected_encoding = detected_encoding or current_encoding
                        detected_delimiter = detected_delimiter or current_delimiter
                    except Exception as exc:
                        records_used = getattr(exc, "source_records_read", source_row_limit)
                        source_records_read = records_before + min(source_row_limit, max(0, int(records_used)))
                        errors.append(f"{self._source_reference_label(reference)}: {exc}")
            except SourcePreviewPending:
                self._set_structure_ready(False)
                self._set_csv_structure_status("Vorschau der ausgewählten Dateiliste wird automatisch erstellt…")
                return False
            except Exception as exc:
                warn("Spalten", str(exc))
                return False
            finally:
                close = getattr(csv_references, "close", None)
                if callable(close):
                    close()

            if not checked_paths:
                warn("Spalten", 'Keine CSV-Dateien in der ausgewählten Dateiliste oder Ordnersuche gefunden')
                return False

            if not union_columns:
                details = "\n".join(errors[:8])
                warn(
                    "Spalten",
                    "Die Struktur konnte aus keiner passenden CSV-Datei gelesen werden"
                    + (f"\n\n{details}" if details else ""),
                )
                return False

            raw_union = list(union_columns)
            # A structure preview uses only this bounded sample, including for
            # private-looking headers. Full import validates the complete source.
            union_columns = protect_source_column_names(raw_union)
            for preview_frame in preview_frames:
                preview_frame.columns = protect_source_column_names(
                    preview_frame.attrs.get("source_raw_columns", preview_frame.columns), source_columns=raw_union,
                )
            self._discovered_columns = union_columns
            if isinstance(target, CheckableColumnEditor):
                target.set_available_columns(union_columns)
            elif isinstance(target, (StringListEditor, DiscoveredColumnViewer)):
                target.set_values(union_columns)

            record_summary = f"bis zu {source_records_read}" if errors else str(source_records_read)

            if show_preview and preview_frames:
                preview_frame = pd.concat(preview_frames, ignore_index=True, sort=False).reindex(columns=union_columns)
                missing_widget = self.widgets.get("missing_value_mode")
                missing_mode = str(missing_widget.currentData()) if isinstance(missing_widget, (QComboBox, InlineRadioChoice)) else "empty"
                if missing_mode == "kein_wert":
                    fill_value = "kein Wert"
                elif missing_mode == "unbekannt":
                    fill_value = "unbekannt"
                elif missing_mode == "custom":
                    custom_widget = self.widgets.get("missing_value_custom")
                    fill_value = custom_widget.text() if isinstance(custom_widget, QLineEdit) else ""
                else:
                    fill_value = ""
                preview_frame = preview_frame.fillna(fill_value)
                SourceTablePreviewDialog(
                    "Vorschau der gemeinsamen CSV-Struktur",
                    preview_frame,
                    (
                        f"{len(checked_paths) - len(errors)} von {len(checked_paths)} Stichprobendatei(en) geprüft; "
                        f"{record_summary} von maximal {sample_size} CSV-Datensätzen einschließlich Kopfzeilen; "
                        f"höchstens {CSV_STRUCTURE_SAMPLE_FILES} Dateien, danach wird die Suche beendet"
                    ),
                    detected_encoding,
                    detected_delimiter,
                    self,
                ).exec()

            if errors:
                details = "\n".join(errors[:8])
                if len(errors) > 8:
                    details += f"\nWeitere geprüfte Dateien mit Fehlern: {len(errors) - 8}"
                warn(
                    "CSV-Struktur",
                    "Einige Dateien konnten nicht gelesen werden\n\n" + details,
                )
            self._discovered_columns = list(union_columns)
            if isinstance(target, CheckableColumnEditor):
                target.set_available_columns(union_columns)
            elif isinstance(target, (StringListEditor, DiscoveredColumnViewer)):
                target.set_values(union_columns)
            self._set_structure_ready(bool(union_columns))
            self._set_csv_structure_status(
                f"{len(errors)} CSV-Datei(en) konnten nicht gelesen werden." if errors else "",
                error=bool(errors),
            )
            return True

        errors: list[str] = []
        for path in paths:
            try:
                suffix = path.suffix.lower()
                detected_encoding = ""
                detected_delimiter = ""
                if suffix in {".xlsx", ".xls"}:
                    sheet_widget = self.widgets.get("sheet")
                    if isinstance(sheet_widget, QComboBox):
                        sheet_value = str(sheet_widget.currentData() or sheet_widget.currentText()).strip()
                    else:
                        sheet_value = sheet_widget.text().strip() if isinstance(sheet_widget, QLineEdit) else ""
                    sheet: str | int = int(sheet_value) if sheet_value.isdigit() else (sheet_value or 0)
                    header_widget = self.widgets.get("header_mode")
                    no_header = isinstance(header_widget, (QComboBox, InlineRadioChoice)) and str(header_widget.currentData()) == "no_header"
                    custom_widget = self.widgets.get("custom_columns")
                    custom_names = custom_widget.values() if isinstance(custom_widget, StringListEditor) else []
                    sheet_mode = self.widgets.get("sheet_mode")
                    all_sheets = isinstance(sheet_mode, InlineRadioChoice) and str(sheet_mode.currentData()) == "all"
                    if all_sheets:
                        excel_file = open_excel_snapshot(path)
                        sheet_limits = self._sample_paths_with_row_budget(
                            list(excel_file.sheet_names), CSV_STRUCTURE_SAMPLE_ROWS
                        )
                        mode_widget = self.widgets.get("all_sheets_structure_mode")
                        structure_mode = str(mode_widget.currentData()) if isinstance(mode_widget, InlineRadioChoice) else "strict"
                        union_columns: list[str] = []
                        expected_columns: list[str] | None = None
                        first_frame = None
                        for sheet_name, sheet_row_limit in sheet_limits:
                            current_frame = read_excel_source_frame(
                                excel_file,
                                sheet_name=sheet_name,
                                header=None if no_header else 0,
                                names=custom_names or None if no_header else None,
                                nrows=max(1, int(sheet_row_limit)),
                            )
                            if no_header and not custom_names:
                                current_frame.columns = normalize_column_names([""] * len(current_frame.columns))
                            else:
                                current_frame.columns = normalize_column_names(current_frame.columns)
                            current_columns = [str(column) for column in current_frame.columns]
                            if expected_columns is None:
                                expected_columns = current_columns
                                first_frame = current_frame
                            elif structure_mode == "strict" and current_columns != expected_columns:
                                raise ValueError(f"Tabellenblatt '{sheet_name}' besitzt eine abweichende Spaltenstruktur")
                            for column in current_columns:
                                if column not in union_columns:
                                    union_columns.append(column)
                        if any(protect_source_column_names([name])[0] != name for name in union_columns):
                            sampled_sheets = {name for name, _limit in sheet_limits}
                            for sheet_name in excel_file.sheet_names:
                                if sheet_name in sampled_sheets:
                                    continue
                                header_frame = read_excel_source_frame(excel_file, sheet_name=sheet_name,
                                    header=None if no_header else 0, names=custom_names or None if no_header else None,
                                    nrows=1)
                                raw_header = normalize_column_names(
                                    [""] * len(header_frame.columns) if no_header and not custom_names else header_frame.columns,
                                )
                                union_columns.extend(name for name in raw_header if name not in union_columns)
                        raw_columns = list(expected_columns or []) if structure_mode == "strict" else union_columns
                        columns = protect_source_column_names(raw_columns, source_columns=union_columns)
                        frame = first_frame if first_frame is not None else pd.DataFrame(columns=raw_columns)
                        frame.columns = protect_source_column_names(frame.columns, source_columns=union_columns)
                    else:
                        frame = read_excel_source_snapshot(
                            path,
                            sheet_name=sheet,
                            header=None if no_header else 0,
                            names=custom_names or None if no_header else None,
                            nrows=50,
                        )
                        if no_header and not custom_names:
                            frame.columns = normalize_source_column_names([""] * len(frame.columns))
                        else:
                            frame.columns = normalize_source_column_names(frame.columns)
                        columns = [str(column) for column in frame.columns]
                else:
                    columns, detected_encoding, detected_delimiter, frame = self._read_csv_preview_columns(path)
                if not columns:
                    raise ValueError("Spalten wurden nicht gefunden")
                self._discovered_columns = columns
                if isinstance(target, CheckableColumnEditor):
                    target.set_available_columns(columns)
                elif isinstance(target, (StringListEditor, DiscoveredColumnViewer)):
                    target.set_values(columns)
                self._set_structure_ready(bool(columns))
                if source_type == "csv_load":
                    self._set_csv_structure_status("")
                if show_preview:
                    if suffix in {".xlsx", ".xls"}:
                        frame = source_frame_as_text(frame)
                    preview = SourceTablePreviewDialog(
                        "Vorschau der Quelldaten",
                        frame,
                        path.name,
                        detected_encoding,
                        detected_delimiter,
                        self,
                    )
                    preview.exec()
                return True
            except Exception as exc:
                errors.append(f"{path}: {exc}")

        details = "\n".join(errors[:5])
        if len(errors) > 5:
            details += f"\nWeitere Dateien mit Fehlern: {len(errors) - 5}"
        message = 'Die Struktur konnte aus keiner passenden Datei gelesen werden\n\n'
        warn("Spalten", message + details)
        return False

    def _candidate_xml_structure_references(self) -> list[dict[str, str]]:
        if self._selected_source_output_option() is not None:
            return self._checkpoint_input_file_references(
                {".xml"}, allow_zip=True, limit=None,
            )
        # Schema discovery must see every input, even though the data preview
        # below only displays five rows. Match the execution order for Streng.
        paths = sorted(self._candidate_source_paths("xml_read"), key=lambda path: str(path).casefold())
        return [{"kind": "file", "path": str(path)} for path in paths]

    def _xml_preview_layout(self) -> bool:
        structure = getattr(self, "_xml_structure", None)
        if not isinstance(structure, XmlStructure):
            return False
        choice = self.widgets.get("prefix_to_remove")
        mode_choice = self.widgets.get("multiple_mode")
        mode = str(mode_choice.currentData() or "separate") if isinstance(mode_choice, InlineRadioChoice) else "separate"
        prefix = str(choice.currentData() or "") if isinstance(choice, QComboBox) else ""
        pending = getattr(self, "_xml_pending_prefix", None)
        if pending is not None:
            prefix = str(pending)
            self._xml_pending_prefix = None
        try:
            structure.path_labels(mode=mode)
        except ValueError as exc:
            self._set_xml_structure_status(f"XML-Struktur nicht verfügbar: {exc}", error=True)
            self.original.pop("discovered_xml_paths", None)
            self._set_structure_ready(False)
            return False
        if isinstance(choice, QComboBox):
            allowed = structure.common_prefix_options(mode=mode)
            if prefix not in allowed:
                prefix = ""
            previous = choice.blockSignals(True)
            try:
                choice.clear()
                choice.addItem("Nicht kürzen", "")
                for item in allowed:
                    choice.addItem(item, item)
                set_combo(choice, prefix)
                choice.setEnabled(bool(allowed))
            finally:
                choice.blockSignals(previous)
        # The unshortened and shortened layouts share the same column count;
        # either may still fail if the structure changes during source refresh.
        try:
            columns, _ = structure.layout(mode=mode, prefix=prefix)
        except ValueError as exc:
            self._set_xml_structure_status(f"XML-Struktur nicht verfügbar: {exc}", error=True)
            self.original.pop("discovered_xml_paths", None)
            self._set_structure_ready(False)
            return False
        self._set_xml_structure_status(MSG_XML_STRUCTURE_PARTIAL if self.original.get("xml_structure_partial") is True else "")
        self.original["discovered_xml_paths"] = columns
        metadata_settings = dict(self.original)
        for key in ("add_source_file_column", "add_source_path_column", "add_archive_columns"):
            widget = self.widgets.get(key)
            if isinstance(widget, QCheckBox):
                metadata_settings[key] = widget.isChecked()
        structure.reserved_names.update(xml_metadata_columns(columns, metadata_settings).values())
        self.original["xml_structure_contract"] = structure.to_contract()
        self._discovered_columns = list(columns)
        # A valid layout restores readiness after a rejected display mode.
        # A checked source with only rejected files remains a usable diagnostic.
        self._set_structure_ready(manual_structure_ready("xml_read", self.original))
        return True

    def _discover_xml_structure(self, *, show_preview: bool = True, show_messages: bool = True) -> bool:
        def warn(message: str) -> None:
            if show_messages:
                QMessageBox.warning(self, "XML", message)

        try:
            references = self._candidate_xml_structure_references()
        except SourcePreviewPending:
            return False
        except Exception as exc:
            warn(str(exc))
            return False
        if not references:
            warn("Keine passenden XML-Dateien gefunden. Quelle und Dateiliste prüfen")
            return False
        saved_contract = self.original.get("xml_structure_contract")
        try:
            structure = (XmlStructure.from_contract(saved_contract)
                         if isinstance(saved_contract, dict) else XmlStructure())
        except ValueError:
            structure = XmlStructure()
        # Retain qualified field identities on an automatic reopen, including
        # a batch whose current documents are all malformed. Explicit source
        # and structure changes invalidate the saved baseline beforehand.
        saved_columns = self.original.get("discovered_xml_paths", [])
        if saved_columns:
            structure.reserved_names.update(xml_metadata_columns(saved_columns, self.original).values())
        first_rows: list[dict] = []
        errors: list[str] = []
        attributes_widget = self.widgets.get("include_attributes")
        attributes = attributes_widget.isChecked() if isinstance(attributes_widget, QCheckBox) else False
        strict_widget = self.widgets.get("structure_mode")
        strict = str(strict_widget.currentData() or "strict") == "strict" if isinstance(strict_widget, InlineRadioChoice) else True
        for ref in references:
            try:
                xml_ref = as_xml_source(ref)
                root = read_xml_source(xml_ref)
                fields, repeated = flatten_xml(root, attributes=attributes)
                reason = structure.accepts(root, fields, strict=strict)
                if reason:
                    errors.append(f"{xml_ref.name}: {reason}")
                    continue
                structure.add(root, fields, repeated)
                if len(first_rows) < 5:
                    first_rows.append(fields)
            except Exception as exc:
                errors.append(f"{self._source_reference_label(ref)}: {exc}")
        self._xml_structure = structure
        if not self._xml_preview_layout():
            return False
        # An inspected source containing only rejected XML still has a useful
        # diagnostic output. Keep it distinct from an uninspected/empty source.
        self.original["xml_structure_checked"] = True
        if self.original.pop("xml_structure_partial", None) is True:
            self._set_xml_structure_status("")
        mode_widget = self.widgets.get("multiple_mode")
        mode = str(mode_widget.currentData() or "separate") if isinstance(mode_widget, InlineRadioChoice) else "separate"
        prefix_widget = self.widgets.get("prefix_to_remove")
        prefix = str(prefix_widget.currentData() or "") if isinstance(prefix_widget, QComboBox) else ""
        if show_preview and first_rows:
            import pandas as pd
            sep_widget = self.widgets.get("separator_mode")
            sep_choice = str(sep_widget.currentData() or '; ') if isinstance(sep_widget, (QComboBox, InlineRadioChoice)) else '; '
            sep_custom = self.widgets.get("separator_custom")
            separator = sep_custom.text() if sep_choice == "custom" and isinstance(sep_custom, QLineEdit) else sep_choice
            missing_widget = self.widgets.get("missing_value_mode")
            missing_choice = str(missing_widget.currentData() or "empty") if isinstance(missing_widget, (QComboBox, InlineRadioChoice)) else "empty"
            missing_custom_widget = self.widgets.get("missing_value_custom")
            missing = {
                "empty": "", "kein_wert": "kein Wert", "unbekannt": "unbekannt",
                "custom": missing_custom_widget.text() if isinstance(missing_custom_widget, QLineEdit) else "",
            }.get(missing_choice, "")
            rows = [flattened_row(fields, structure, mode=mode, prefix=prefix, separator=separator, missing=missing)
                    for fields in first_rows]
            SourceTablePreviewDialog("Vorschau der XML-Daten", pd.DataFrame(rows), "XML", parent=self).exec()
        self._set_structure_ready(True)
        if errors and show_messages:
            QMessageBox.information(self, "XML", f"Nicht passende Dateien: {len(errors)}\n" + "\n".join(errors[:5]))
        return True

    def _refresh_structure_automatically(self, *, show_messages: bool = False) -> bool:
        if self._automatic_structure_refresh_active:
            return False
        self._automatic_structure_refresh_active = True
        try:
            if self.step_type in self.STRUCTURE_REQUIRED_TYPES:
                self._queue_csv_structure()
                return self.structure_ready()
            return False
        finally:
            self._automatic_structure_refresh_active = False

    def _structure_parameter_changed(self, *_args: Any) -> None:
        prefix = self.widgets.get("prefix_to_remove") if self.step_type == "xml_read" else None
        saved_prefix = str(prefix.currentData() or "") if isinstance(prefix, QComboBox) else ""
        contract = self.original.get("xml_structure_contract") if self.step_type == "xml_read" else None
        try:
            contract = XmlStructure.from_contract(contract).to_contract() if isinstance(contract, dict) else None
        except ValueError:
            contract = None
        attrs = self.widgets.get("include_attributes")
        if isinstance(contract, dict) and isinstance(attrs, QCheckBox) and not attrs.isChecked():
            # Dropping attributes must remove their fields while retaining the
            # identities of ordinary XML fields and reserved metadata labels.
            contract["keys"] = [key for key in contract.get("keys", [])
                                if not any(str(part[0]).startswith("@") for part in key)]
            contract["base_fields"] = [path for path in contract.get("base_fields", [])
                                       if not any(str(name).startswith("@") for name in path)]
        self._invalidate_structure()
        if self.step_type == "xml_read":
            # Format options rebuild the XML field set, but keep an existing
            # common prefix whenever it is still valid for that same source.
            self._xml_pending_prefix = saved_prefix
            if isinstance(contract, dict):
                self.original["xml_structure_contract"] = contract
        self._refresh_structure_automatically()

    def _build_file_list(self) -> None:
        _, source = self._form_group("Ordner")
        self._add_directory_source_row(source, show_folder_label=True)
        owner_mode = InlineRadioChoice(
            [("Nicht ermitteln", "never"), ("Automatisch", "auto"), ("Immer", "always")],
            self.original.get("owner_mode", "never"),
        )
        self.widgets["owner_mode"] = owner_mode
        source.addRow("Besitzer ermitteln:", owner_mode)

        _, filters = self._form_group("Dateiendungen")
        extension_filter = ExtensionFilterEditor(
            self.original.get("include_extensions", []),
            self.original.get("exclude_extensions", []),
        )
        self.widgets["extension_filter"] = extension_filter
        filters.addRow(extension_filter)
        self._build_exclusions_group()

    def _build_exclusions_group(self) -> None:
        _, form = self._form_group("Auszuschließende Dateien und Ordner (optional)")
        editor = ExcludedPathsEditor(self.original.get("excluded_paths", []))
        self.widgets["excluded_paths"] = editor
        form.addRow(editor)
        checkbox = self._check("save_excluded_output", "Ausgeschlossene Einträge separat ausgeben", bool(self.original.get("excluded_output")))
        form.addRow(checkbox)

    def _build_zip_content(self) -> None:
        self._zip_folder_group, source = self._form_group("Ordner mit ZIP-Archiven")
        self._add_directory_source_row(source, show_folder_label=True)
        self._build_path_column()
        self._build_exclusions_group()

    def _create_csv_format_mode(self, format_form: QFormLayout) -> None:
        mode = InlineRadioChoice(
            [("Automatisch", "automatic"), ("Manuell", "manual")],
            self.original.get("csv_format_mode", "manual"),
        )
        self.widgets["csv_format_mode"] = mode
        format_form.addRow("Formaterkennung:", mode)

    def _connect_csv_format_mode(
        self, format_form: SettingsGridLayout, columns_form: SettingsGridLayout | None = None,
    ) -> None:
        """Disable manual CSV settings only, never their shared layout parent.

        SettingsGridLayout adds compact radio controls directly to its shared
        form host. Disabling ``field.parentWidget()`` would disable the entire
        CSV section, including the Automatisch/Manuell selector itself.
        """
        mode = self.widgets["csv_format_mode"]

        def set_row_enabled(field: QWidget, enabled: bool, form: SettingsGridLayout) -> None:
            field.setEnabled(enabled)
            label = form.labelForField(field)
            if label is not None:
                label.setEnabled(enabled)

        def update_enabled() -> None:
            manual = str(mode.currentData()) == "manual"
            for key in ("encoding", "delimiter", "quote_character", "header_mode"):
                widget = self.widgets.get(key)
                if isinstance(widget, QWidget):
                    set_row_enabled(widget, manual, format_form)
            header = self.widgets.get("header_mode")
            custom_columns = self.widgets.get("custom_columns")
            if isinstance(custom_columns, StringListEditor):
                custom_form = columns_form if columns_form is not None else format_form
                set_row_enabled(
                    custom_columns,
                    manual and isinstance(header, (QComboBox, InlineRadioChoice))
                    and str(header.currentData()) == "no_header",
                    custom_form,
                )

        mode.currentIndexChanged.connect(lambda _index: (update_enabled(), self._structure_parameter_changed()))
        for key in ("delimiter", "header_mode"):
            widget = self.widgets.get(key)
            if isinstance(widget, (QComboBox, InlineRadioChoice)):
                widget.currentIndexChanged.connect(lambda _index: update_enabled())
        update_enabled()

    def _csv_delimiter_selector(self, format_form: QFormLayout) -> InlineRadioChoice:
        """Show the same four manual CSV separators in both import tasks."""
        previous = str(self.original.get("delimiter", ";") or ";")
        supported = {";", ",", "\\t", "|"}
        choice = InlineRadioChoice(DELIMITER_ITEMS, previous if previous in supported else ";")
        self.widgets["delimiter"] = choice
        format_form.addRow("Trennzeichen:", choice)
        if previous not in supported and self.original.get("csv_format_mode", "manual") != "automatic":
            # Untouched legacy scenarios can still execute using their old
            # separator. When edited, do not replace it silently by a preset.
            notice = QLabel(
                f"Bisheriges Trennzeichen {previous!r} wird nicht mehr angeboten. "
                "Beim Speichern wird das oben ausgewählte Standardzeichen verwendet."
            )
            notice.setWordWrap(True)
            format_form.addRow(notice)
        return choice

    def _csv_common(self, format_form: QFormLayout, columns_form: QFormLayout, merge: bool) -> None:
        self._create_csv_format_mode(format_form)
        encoding = WrappedRadioChoice(
            CSV_IMPORT_ENCODING_ITEMS, normalize_encoding(self.original.get("encoding", "utf-8-sig")),
            adaptive=True,
        )
        self.widgets["encoding"] = encoding
        quote = InlineRadioChoice(CSV_QUOTE_ITEMS, self.original.get("quote_character", '"'))
        self.widgets["quote_character"] = quote
        header = InlineRadioChoice(
            MERGE_HEADER_ITEMS if merge else SINGLE_HEADER_ITEMS,
            normalize_csv_header_mode(
                self.original.get("header_mode", "each_file" if merge else "first_row"),
                multiple_files=merge,
            ),
        )
        self.widgets["header_mode"] = header

        format_form.addRow("Kodierung:", encoding)
        delimiter = self._csv_delimiter_selector(format_form)
        format_form.addRow("Anführungszeichen:", quote)
        format_form.addRow("Kopfzeile:", header)

        custom = StringListEditor("Spaltenname", self.original.get("custom_columns", []))
        selected = CheckableColumnEditor(
            self.original.get("selected_columns", []),
            self.original.get("selected_columns_order", []),
        )
        if self._discovered_columns:
            selected.set_available_columns(
                self._discovered_columns,
                self.original.get("selected_columns", []),
                self.original.get("selected_columns_order", []),
            )
        self.widgets["custom_columns"] = custom
        self.widgets["selected_columns"] = selected
        missing = self._choice(MISSING_ACTION_ITEMS, self.original.get("missing_column_action", "fill" if merge else "error"))
        self.widgets["missing_column_action"] = missing
        columns_form.addRow("Eigene Spaltennamen:", custom)
        custom_label = columns_form.labelForField(custom)

        columns_form.addRow("Zu ladende Spalten:", selected)
        selected_label = columns_form.labelForField(selected)
        columns_form.addRow("Wenn eine Spalte fehlt:", missing)
        missing_label = columns_form.labelForField(missing)
        if merge:
            structure_status = WarningNoteLabel("CSV-Ordner auswählen, um die Spaltenstruktur zu erkennen.")
            structure_status.setWordWrap(True)
            self.widgets["csv_structure_status"] = structure_status
            columns_form.addRow(structure_status)

        def sync_custom_columns_state() -> None:
            no_header = str(header.currentData()) == "no_header"
            custom.setEnabled(no_header)
            if custom_label is not None:
                custom_label.setEnabled(no_header)
            selected.setEnabled(True)
            missing.setEnabled(True)
            if selected_label is not None:
                selected_label.setEnabled(True)
            if missing_label is not None:
                missing_label.setEnabled(True)

        header.currentIndexChanged.connect(lambda _index: sync_custom_columns_state())
        sync_custom_columns_state()
        self._connect_csv_format_mode(format_form, columns_form)

    def _file_loader_source(self, title: str, file_filter: str) -> PathPicker:
        _, source = self._form_group(title)
        return self._add_file_source_row(source, file_filter)

    def _schema_viewer(self, source_type: str, title: str = "Erkannte Struktur") -> None:
        _, form = self._form_group(title)
        viewer = DiscoveredColumnViewer(self._discovered_columns)
        self.widgets["discovered_columns_viewer"] = viewer
        form.addRow(viewer)
        if source_type in {"csv_load", "excel_load"}:
            status = WarningNoteLabel("CSV-Datei auswählen, um die Spaltenstruktur zu erkennen." if source_type == "csv_load" else "")
            status.setWordWrap(True)
            self.widgets["csv_structure_status" if source_type == "csv_load" else "source_structure_status"] = status
            form.addRow(status)
            if source_type == "excel_load":
                status.hide()

    def _build_csv_load(self) -> None:
        picker = self._file_loader_source("CSV-Datei", "CSV (*.csv)")
        _, format_form = self._form_group("CSV-Format")
        self._create_csv_format_mode(format_form)
        encoding = WrappedRadioChoice(
            CSV_IMPORT_ENCODING_ITEMS, normalize_encoding(self.original.get("encoding", "utf-8-sig")),
            adaptive=True,
        )
        quote = InlineRadioChoice(CSV_QUOTE_ITEMS, self.original.get("quote_character", '"'))
        header = InlineRadioChoice(
            SINGLE_HEADER_ITEMS,
            normalize_csv_header_mode(self.original.get("header_mode", "first_row"), multiple_files=False),
        )
        self.widgets.update({"encoding": encoding, "quote_character": quote, "header_mode": header})
        format_form.addRow("Kodierung:", encoding)
        delimiter = self._csv_delimiter_selector(format_form)
        format_form.addRow("Anführungszeichen:", quote)
        format_form.addRow("Kopfzeile:", header)

        custom = StringListEditor("Spaltenname", self.original.get("custom_columns", []))
        self.widgets["custom_columns"] = custom
        format_form.addRow("Eigene Spaltennamen:", custom)
        custom_label = format_form.labelForField(custom)
        def sync_custom() -> None:
            enabled = str(header.currentData()) == "no_header"
            custom.setEnabled(enabled)
            if custom_label is not None:
                custom_label.setEnabled(enabled)
        header.currentIndexChanged.connect(lambda _index: sync_custom())
        sync_custom()
        self._connect_csv_format_mode(format_form)

        self._schema_viewer("csv_load", "Spaltenstruktur")
        picker.edit.textChanged.connect(lambda _text: self._invalidate_structure())
        picker.pathCommitted.connect(lambda _path: self._refresh_structure_automatically(show_messages=True))
        for combo in (encoding, delimiter, quote, header):
            combo.currentIndexChanged.connect(self._structure_parameter_changed)
        custom.changed.connect(self._structure_parameter_changed)
        _, options = self._form_group("Zusätzliche Spalten")
        self._add_source_info_row(options, [("Dateiname", "add_source_file_column", False), ("Dateipfad", "add_source_path_column", False)])

    def _set_excel_sheet_options(self, names: list[str], selected: str | None = None) -> None:
        choice = self.widgets.get("sheet")
        if not isinstance(choice, QComboBox):
            return
        requested = (str(selected) if selected is not None else
                     str(choice.currentData() or self.original.get("sheet", "") or ""))
        names = [str(name) for name in names]
        self._excel_known_sheet_names.update(names)
        self.original["discovered_sheets"] = list(names)
        blocked = choice.blockSignals(True)
        try:
            choice.clear()
            if names:
                for name in names:
                    choice.addItem(name, name)
                if (selected is None and requested not in self._excel_known_sheet_names and requested.isdecimal()
                        and 0 <= int(requested) < len(names)):
                    requested = names[int(requested)]
            else:
                choice.addItem("Keine Tabellenblätter verfügbar", "")
            if requested and requested not in names:
                choice.addItem(f"{requested} (nicht verfügbar)", requested)
            choice.setCurrentIndex(choice.findData(requested) if requested else 0)
        finally:
            choice.blockSignals(blocked)

    def _build_excel_load(self) -> None:
        self._excel_known_sheet_names: set[str] = set()
        picker = self._file_loader_source("Excel-Datei", "Excel-Dateien (*.xlsx *.xls)")
        _, structure = self._form_group("Excel-Struktur")
        sheet_mode = InlineRadioChoice([("Einzelnes Tabellenblatt", "single"), ("Alle Tabellenblätter", "all")], "all" if self.original.get("all_sheets", False) else "single")
        self.widgets["sheet_mode"] = sheet_mode
        sheet_edit = DeferredPopupComboBox(360)
        sheet_edit.setFixedHeight(FORM_CONTROL_HEIGHT)
        sheet_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.widgets["sheet"] = sheet_edit
        sheet_mode.insert_inline_widget_after(0, sheet_edit)
        structure.addRow("Tabellenblätter:", sheet_mode)

        self._set_excel_sheet_options(list(self.original.get("discovered_sheets", [])))
        header = InlineRadioChoice(SINGLE_HEADER_ITEMS, self.original.get("header_mode", "first_row"))
        self.widgets["header_mode"] = header
        structure.addRow("Kopfzeile:", header)
        all_sheet_structure = InlineRadioChoice([( "Streng", "strict"), ("Flexibel", "flexible")], self.original.get("all_sheets_structure_mode", "strict"))
        self.widgets["all_sheets_structure_mode"] = all_sheet_structure
        structure.addRow("Spaltenstruktur bei allen Blättern:", all_sheet_structure)

        custom = StringListEditor("Spaltenname", self.original.get("custom_columns", []))
        self.widgets["custom_columns"] = custom
        structure.addRow("Eigene Spaltennamen:", custom)
        custom_label = structure.labelForField(custom)
        def sync_state() -> None:
            no_header = str(header.currentData()) == "no_header"
            all_sheets = str(sheet_mode.currentData()) == "all"
            custom.setEnabled(no_header)
            if custom_label is not None:
                custom_label.setEnabled(no_header)
            sheet_edit.setEnabled(not all_sheets)
            all_sheet_structure.setEnabled(all_sheets)
        header.currentIndexChanged.connect(lambda _index: sync_state())
        sheet_mode.currentIndexChanged.connect(lambda _index: sync_state())
        sync_state()

        self._schema_viewer("excel_load", "Spaltenstruktur")
        def source_changed() -> None:
            self._invalidate_structure()
            self._excel_known_sheet_names.clear()
            self._set_excel_sheet_options([], "")

        picker.edit.textChanged.connect(lambda _text: source_changed())
        picker.pathCommitted.connect(lambda _path: self._refresh_structure_automatically())
        sheet_edit.currentIndexChanged.connect(self._structure_parameter_changed)
        sheet_mode.currentIndexChanged.connect(self._structure_parameter_changed)
        header.currentIndexChanged.connect(self._structure_parameter_changed)
        all_sheet_structure.currentIndexChanged.connect(self._structure_parameter_changed)
        custom.changed.connect(self._structure_parameter_changed)
        _, options = self._form_group("Zusätzliche Spalten")
        self._add_source_info_row(options, [
            ("Dateiname", "add_source_file_column", False),
            ("Dateipfad", "add_source_path_column", False),
            ("Tabellenblatt", "add_source_sheet_column", bool(self.original.get("all_sheets", False))),
        ])

    def _build_mdb_load(self) -> None:
        _, source = self._form_group("MDB-Datei")
        picker = self._add_file_source_row(source, "Microsoft Access MDB (*.mdb)")

        _, table_form = self._form_group("Tabelle")
        table_combo = DeferredPopupComboBox(360)
        table_combo.addItem("Nicht ausgewählt", "")
        for table_name in sorted(self._mdb_tables, key=str.casefold):
            table_combo.addItem(table_name, table_name)
        saved_table = str(self.original.get("table", "") or "")
        if saved_table and table_combo.findData(saved_table) < 0:
            table_combo.addItem(f"{saved_table} (nicht verfügbar)", saved_table)
        set_combo(table_combo, self.original.get("table", ""))
        self.widgets["table"] = table_combo
        table_form.addRow(table_combo)

        _, structure = self._form_group("Spalten")
        column_selector = CheckableColumnEditor(
            self.original.get("selected_columns", []),
            self.original.get("selected_columns_order", []),
        )
        self.widgets["selected_columns"] = column_selector
        structure.addRow(column_selector)
        status = WarningNoteLabel("")
        status.hide()
        self.widgets["source_structure_status"] = status
        structure.addRow(status)

        def sync_columns() -> None:
            selected_table_name = str(table_combo.currentData() or table_combo.currentText()).strip()
            columns = [str(value) for value in self._mdb_tables.get(selected_table_name, [])]
            column_selector.set_available_columns(columns)
            self._discovered_columns = protect_source_column_names(columns)
            self._set_structure_ready(bool(selected_table_name and columns))

        def reset_mdb_source() -> None:
            self._invalidate_structure()
            self._mdb_tables = {}
            self.original["discovered_tables"] = {}
            self.original.pop("discovered_columns", None)
            self._discovered_columns = []
            table_combo.blockSignals(True)
            table_combo.clear()
            table_combo.addItem("Nicht ausgewählt", "")
            table_combo.blockSignals(False)
            column_selector.set_available_columns([], [])
            self._set_structure_ready(False)

        def read_structure(*, show_messages: bool = True) -> bool:
            self._queue_csv_structure()
            return self.structure_ready()

        self._mdb_auto_reader = read_structure
        def table_changed() -> None:
            sync_columns()
            if self._csv_structure_token:
                self._queue_csv_structure()

        table_combo.currentIndexChanged.connect(lambda _index: table_changed())
        picker.edit.textChanged.connect(lambda _text: reset_mdb_source())
        picker.pathCommitted.connect(lambda _path: read_structure(show_messages=True))
        if table_combo.currentData():
            sync_columns()

        _, options = self._form_group("Zusätzliche Spalten")
        self._add_source_info_row(options, [
            ("Dateiname", "add_source_file_column", False),
            ("Dateipfad", "add_source_path_column", False),
            ("Tabellenname", "add_source_table_column", True),
        ])

    def _build_csv_merge(self) -> None:
        source_group, source_form = self._form_group("CSV-Quelle")
        self._csv_folder_group = source_group
        source_picker, recursive = self._add_directory_source_row(source_form, show_folder_label=True)
        source_picker.edit.textChanged.connect(lambda _text: self._invalidate_structure())
        source_picker.pathCommitted.connect(lambda _path: self._refresh_structure_automatically(show_messages=True))
        recursive.toggled.connect(self._structure_parameter_changed)
        _, csv_format = self._form_group("CSV-Format")
        _, columns = self._form_group("Spaltenstruktur")
        self._csv_common(csv_format, columns, True)
        for key in ("encoding", "delimiter", "quote_character", "header_mode"):
            widget = self.widgets.get(key)
            if isinstance(widget, (QComboBox, InlineRadioChoice, WrappedRadioChoice)):
                widget.currentIndexChanged.connect(self._structure_parameter_changed)
        custom_columns = self.widgets.get("custom_columns")
        if isinstance(custom_columns, StringListEditor):
            custom_columns.changed.connect(self._structure_parameter_changed)

        _, flexible = self._form_group("Strukturbehandlung")
        structure_mode = InlineRadioChoice(CSV_STRUCTURE_ITEMS, self.original.get("column_structure_mode", "flexible"))
        self.widgets["column_structure_mode"] = structure_mode
        flexible.addRow("Spaltenstruktur:", structure_mode)
        structure_mode.currentIndexChanged.connect(self._structure_parameter_changed)
        name_comparison = InlineRadioChoice(
            CSV_COLUMN_NAME_COMPARISON_ITEMS,
            self.original.get("column_name_comparison", "exact"),
        )
        self.widgets["column_name_comparison"] = name_comparison
        flexible.addRow("Vergleich der Spaltennamen:", name_comparison)
        name_comparison.currentIndexChanged.connect(self._structure_parameter_changed)
        missing_action = InlineRadioChoice(MISSING_ACTION_ITEMS, self.original.get("missing_column_action", "fill"))
        self.widgets["missing_column_action"] = missing_action
        flexible.addRow("Wenn eine Spalte fehlt:", missing_action)
        missing_mode = InlineRadioChoice(
            CSV_MISSING_VALUE_ITEMS,
            self.original.get("missing_value_mode", "empty"),
        )
        self.widgets["missing_value_mode"] = missing_mode
        missing_custom = self._line("missing_value_custom", "Benutzerdefiniert")
        missing_custom.setFixedWidth(220)
        missing_custom.setEnabled(str(missing_mode.currentData()) == "custom")
        missing_mode.append_inline_widget(missing_custom)
        missing_mode.currentIndexChanged.connect(
            lambda _index: missing_custom.setEnabled(str(missing_mode.currentData()) == "custom")
        )
        flexible.addRow("Ersatzwert:", missing_mode)

        _, options = self._form_group("Zusätzliche Spalten")
        self._add_source_info_row(options, [("Dateiname", "add_source_file_column", False), ("Dateipfad", "add_source_path_column", False)])
        self._build_exclusions_group()

    def set_external_input_selected(self, selected: bool) -> None:
        if self.step_type == "calculated_or_conditional_column":
            group = getattr(self, "_column_creation_group", None)
            if isinstance(group, QWidget):
                group.setEnabled(bool(selected))
        elif self.step_type in {"zip_content", "csv_merge", "xml_read", "pdf_page_count", "pdf_barcode_scan", "ocr_text_search"}:
            group_name = {
                "zip_content": "_zip_folder_group",
                "csv_merge": "_csv_folder_group",
                "xml_read": "_xml_folder_group",
                "pdf_page_count": "_pdf_folder_group",
                "pdf_barcode_scan": "_pdf_barcode_folder_group",
                "ocr_text_search": "_ocr_folder_group",
            }[self.step_type]
            group = getattr(self, group_name, None)
            if isinstance(group, QWidget):
                group.setEnabled(not bool(selected))
            path_row = getattr(self, "_path_column_row", None)
            if isinstance(path_row, QWidget):
                path_row.setEnabled(bool(selected))
            if selected and self.step_type in {"csv_merge", "xml_read"}:
                self._refresh_structure_automatically()


    def _build_path_column(self) -> None:
        row = QWidget(self)
        is_zip = self.step_type == "zip_content"
        row.setObjectName("zipPathColumnRow" if is_zip else "pdfPathColumnRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(ROW_CONTROL_SPACING)
        selector = DeferredPopupComboBox(360)
        selector.setFixedHeight(FORM_CONTROL_HEIGHT)
        selector.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._automatic_path_column_label = (
            "Automatisch (Archivpfad oder vollständiger Pfad)"
            if is_zip else f"Automatisch ({VOLLSTAENDIGER_PFAD})"
        )
        selector.addItem(self._automatic_path_column_label, "")
        stored = str(self.original.get("path_column", "") or "")
        if stored:
            selector.addItem(stored, stored)
            selector.setCurrentIndex(1)
        label = QLabel("Pfadspalte:", row)
        label.setBuddy(selector)
        layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(selector, 1, Qt.AlignmentFlag.AlignVCenter)
        self.widgets["path_column"] = selector
        self._path_column_row = row
        row.hide()
        row.setEnabled(False)

    def _pdf_format_tolerance_row(self, object_name: str) -> QWidget:
        row = QWidget(self)
        row.setObjectName(object_name)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(ROW_CONTROL_SPACING)
        minimum = round(PDF_PAGE_FORMAT_MIN_TOLERANCE_CM * 10)
        maximum = round(PDF_PAGE_FORMAT_MAX_TOLERANCE_CM * 10)
        label = QLabel(f"Toleranz für das Seitenformat ({minimum} bis {maximum} mm):", row)
        label.setWordWrap(True)
        tolerance = configure_spin_box(QSpinBox(row))
        tolerance.setRange(minimum, maximum)
        tolerance.setValue(round(page_format_tolerance_cm(self.original.get("pdf_page_format_tolerance_cm")) * 10))
        tolerance.setPrefix("± ")
        tolerance.setSuffix(" mm")
        tolerance.setFixedWidth(120)
        label.setBuddy(tolerance)
        self.widgets["pdf_page_format_tolerance_cm"] = tolerance
        layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(tolerance, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)
        return row

    def _build_pdf_page_count(self) -> None:
        source_group, source_form = self._form_group("PDF-Quelle")
        self._pdf_folder_group = source_group
        self._add_directory_source_row(source_form, show_folder_label=True)
        self._build_path_column()

        _, depth_form = self._form_group("Prüftiefe")
        depth_host = QWidget(self)
        depth_host.setObjectName("pdfInspectionDepthHost")
        depth_layout = QVBoxLayout(depth_host)
        depth_layout.setContentsMargins(0, 0, 0, 0)
        depth_layout.setSpacing(7)
        current_depth = pdf_depth(self.original)
        slider = PdfDepthSlider(Qt.Orientation.Horizontal, depth_host)
        slider.setObjectName("pdfAnalysisDepthSlider")
        slider.setRange(PDF_DEPTHS[0][0], PDF_DEPTHS[-1][0])
        slider.setSingleStep(1)
        slider.setPageStep(1)
        slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        slider.setTickInterval(1)
        slider.setValue(current_depth)
        slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.widgets["pdf_analysis_depth"] = slider
        level_header = PdfDepthLabels(slider, depth_host, wrap_captions=True)
        level_header.setObjectName("pdfInspectionDepthLabels")
        level_labels = [
            level_header.add_caption(title, level)
            for level, title, _description in PDF_DEPTHS
        ]
        depth_layout.addWidget(level_header)
        # Do not shrink the slider with extra left/right layout margins.
        depth_layout.addWidget(slider)
        summary = QLabel(depth_host)
        summary.setObjectName("pdfInspectionDepthDescription")
        summary.setWordWrap(True)
        summary.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        depth_layout.addWidget(summary)
        depth_form.addRow(depth_host)

        tools_group, tools_form = self._form_group("Zusätzliche PDF-Prüfwerkzeuge")
        tools_group.setObjectName("pdfInspectionToolsGroup")
        tools_form_host = QWidget(self)
        tools_layout = QVBoxLayout(tools_form_host)
        tools_layout.setContentsMargins(0, 0, 0, 0)
        tools_layout.setSpacing(8)
        tool_rows: dict[str, tuple[QComboBox, PathPicker, QLabel]] = {}
        tool_labels: list[QLabel] = []
        for name, title, chooser_mode, selected_name in (
            ("qpdf", "qpdf:", "file", "qpdf"),
            ("poppler", "Poppler:", "directory", "pdfinfo"),
        ):
            row = QWidget(tools_form_host)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(ROW_CONTROL_SPACING)
            label = QLabel(title, row)
            tool_labels.append(label)
            mode = DeferredPopupComboBox(170)
            mode.addItem("Automatisch erkennen", "auto")
            mode.addItem("Manuell auswählen", "manual")
            set_combo(mode, str(self.original.get(f"{name}_mode", "auto") or "auto"))
            picker = PathPicker(chooser_mode, "Programme (*.exe)" if name == "qpdf" else "Alle Dateien (*.*)")
            picker.setText(str(self.original.get(f"{name}_path", "") or ""))
            picker.setEnabled(str(mode.currentData()) == "manual")
            row_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(mode, 0, Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(picker, 1, Qt.AlignmentFlag.AlignVCenter)
            self.widgets[f"{name}_mode"] = mode
            self.widgets[f"{name}_path"] = picker
            status = QLabel(row)
            status.setWordWrap(True)
            status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            tools_layout.addWidget(row)
            tools_layout.addWidget(status)
            tool_rows[name] = mode, picker, status

            def update_tool(*_args, name=name, command=selected_name) -> None:
                tool_mode, path_picker, state_label = tool_rows[name]
                choice = str(tool_mode.currentData() or "auto")
                path_picker.setEnabled(choice == "manual")
                found = find_pdf_tool(command, choice, path_picker.text())
                if found:
                    path = str(found)
                    visible_path = re.sub(r"(?<!:)[\\/]", lambda separator: separator.group() + "\u200b", path)
                    state_label.setText(f"Erkannt: {visible_path}")
                else:
                    state_label.setText("Nicht verfügbar - Grundanalyse bleibt möglich")

            mode.currentIndexChanged.connect(update_tool)
            picker.pathCommitted.connect(update_tool)
            update_tool()
        label_width = max(label.sizeHint().width() for label in tool_labels)
        for label in tool_labels:
            label.setFixedWidth(label_width)
        tools_form.addRow(tools_form_host)

        def sync_pdf_depth(value: int) -> None:
            _level, _title, details = PDF_DEPTHS[value - slider.minimum()]
            summary.setText(f"Hinweis: {details}")
            for (level, _title, _details), label in zip(PDF_DEPTHS, level_labels):
                font = label.font()
                font.setBold(level == value)
                label.setFont(font)
            level_header.updateGeometry()
            level_header._place_captions()
            tools_group.setVisible(value > 0)
            for name, minimum in (("qpdf", 2), ("poppler", 3)):
                mode, picker, status = tool_rows[name]
                mode.setEnabled(value >= minimum)
                picker.setEnabled(value >= minimum and str(mode.currentData()) == "manual")
                status.setEnabled(value >= minimum)

        slider.valueChanged.connect(sync_pdf_depth)
        sync_pdf_depth(slider.value())

        _, overview_form = self._form_group("Seitenübersicht und Prüfungen")
        overview = self._check("pdf_include_page_overview", "Ausgabe einer Seitenübersicht", full_width=True)
        blank_pages = self._check("pdf_check_blank_pages", "Prüfung auf leere Seiten", full_width=True)
        frame_check = self._check("pdf_check_black_frame", "Prüfung auf schwarze Rahmen, Winkel und Randstreifen")
        frame_checkbox_row = QWidget(self)
        frame_checkbox_row.setMinimumHeight(FORM_CONTROL_HEIGHT)
        frame_checkbox_layout = QHBoxLayout(frame_checkbox_row)
        frame_checkbox_layout.setContentsMargins(0, 0, 0, 0)
        frame_checkbox_layout.addWidget(frame_check, 0, Qt.AlignmentFlag.AlignVCenter)

        frame_range = QWidget(self)
        frame_range.setObjectName("pdfFramePageRangeControls")
        range_layout = QHBoxLayout(frame_range)
        range_layout.setContentsMargins(0, 0, 0, 0)
        range_layout.setSpacing(ROW_CONTROL_SPACING)
        page_start = configure_spin_box(QSpinBox(frame_range))
        page_end = configure_spin_box(QSpinBox(frame_range))
        maximum = 2_000_000_000
        for field, key in ((page_start, "pdf_frame_page_start"), (page_end, "pdf_frame_page_end")):
            minimum = page_start.value() if field is page_end else 1
            default = STEP_TEMPLATES["pdf_page_count"][key]
            try:
                saved = int(self.original.get(key, default))
            except (TypeError, ValueError, OverflowError):
                saved = default
            field.setRange(minimum, maximum)
            field.setValue(max(minimum, min(maximum, saved)))
            self.widgets[key] = field
        for title, field in (("Von", page_start), ("Bis", page_end)):
            field.setFixedWidth(82)
            label = QLabel(title, frame_range)
            label.setBuddy(field)
            range_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            range_layout.addWidget(field, 0, Qt.AlignmentFlag.AlignVCenter)

        frame_rules = QLabel(
            "Geprüft werden äußere 20 mm der Seite: "
            "<b>Rahmen</b> - vier dunkle Streifen mit je mindestens 80 % sichtbarer Abdeckung der gesamten Seitenkante, "
            "<b>Winkel</b> - zwei dunkle Streifen mit Verbindung in einer Ecke, "
            "<b>Randstreifen</b> - ein einzelner dunkler Streifen entlang einer Seitenkante",
            self,
        )
        frame_rules.setObjectName("pdfFrameCheckRules")
        frame_rules.setTextFormat(Qt.TextFormat.RichText)
        frame_rules.setWordWrap(True)
        frame_style = frame_check.style()
        label_indent = frame_style.pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth, None, frame_check)
        label_indent += frame_style.pixelMetric(QStyle.PixelMetric.PM_CheckBoxLabelSpacing, None, frame_check)
        frame_rules.setContentsMargins(label_indent, 0, 0, 0)

        saved_scope = str(self.original.get("pdf_frame_scan_scope", "range")).strip().lower()
        frame_scope = WrappedRadioChoice(
            [("Nur erste Seite", "first"), ("Alle Seiten", "all"), ("Bereich", "range")],
            saved_scope if saved_scope in {"first", "all", "range"} else "range",
            adaptive=True, inline_widgets={"range": frame_range}, leading_widget=frame_checkbox_row, footer=frame_rules,
        )
        frame_scope.setObjectName("pdfFrameScanScope")
        frame_scope.setAccessibleName("Seiten für die Randprüfung")
        self.widgets["pdf_frame_scan_scope"] = frame_scope

        checks_row = QWidget(self)
        checks_layout = QVBoxLayout(checks_row)
        checks_layout.setContentsMargins(0, 0, 0, 0)
        checks_layout.setSpacing(0)
        checks_layout.addWidget(overview)
        checks_layout.addSpacing(ROW_CONTROL_SPACING)
        checks_layout.addWidget(blank_pages)
        # Center the taller row on the same vertical step as the checkboxes above it.
        frame_spacing = ROW_CONTROL_SPACING - (FORM_CONTROL_HEIGHT - blank_pages.sizeHint().height()) // 2
        checks_layout.addSpacing(max(0, frame_spacing))
        checks_layout.addWidget(frame_scope)
        overview_form.addRow(checks_row)

        tolerance_row = self._pdf_format_tolerance_row("pdfAnalysisFormatToleranceRow")
        overview_form.addRow(tolerance_row)
        checks_message = QLabel(self)
        checks_message.setObjectName("pdfPageChecksMessage")
        checks_message.setWordWrap(True)
        overview_form.addRow(checks_message)

        def sync_page_checks() -> None:
            tolerance_row.setVisible(overview.isChecked() or blank_pages.isChecked())
            message = pdf_page_checks_error(self.value())
            checks_message.setText(message)
            checks_message.setVisible(bool(message))
            self.configurationStateChanged.emit(not message)

        def sync_frame_options() -> None:
            enabled = frame_check.isChecked()
            for button in frame_scope.findChildren(QRadioButton):
                button.setEnabled(enabled)
            frame_range.setEnabled(enabled)
            frame_range.setVisible(frame_scope.currentData() == "range")
            frame_range.parentWidget().layout().activate()
            frame_scope.refresh_adaptive_geometry()
            sync_page_checks()

        slider.valueChanged.connect(sync_page_checks)
        overview.toggled.connect(sync_page_checks)
        blank_pages.toggled.connect(sync_page_checks)
        frame_check.toggled.connect(sync_frame_options)
        frame_scope.currentIndexChanged.connect(sync_frame_options)
        page_start.valueChanged.connect(page_end.setMinimum)
        page_start.valueChanged.connect(sync_page_checks)
        page_end.valueChanged.connect(sync_page_checks)
        sync_frame_options()

    def _build_ocr_text_search(self) -> None:
        def saved_option(read):
            try:
                return read(self.original)
            except ValueError:
                return read({})

        self._ocr_folder_group, source_form = self._form_group("PDF- und Bildquelle")
        self._add_directory_source_row(source_form, show_folder_label=True)
        self._build_path_column()

        _, page_form = self._form_group("Seiten")
        scope = InlineRadioChoice(
            [("Alle Seiten", "all"), ("Nur erste Seite", "first"), ("Bereich", "range")],
            self.original.get("scan_scope", "all"),
        )
        self.widgets["scan_scope"] = scope
        scope.setAccessibleName("Zu prüfende Seiten")
        page_form.addRow(scope)
        range_row = QWidget(scope)
        range_row.setObjectName("ocrPageRangeControls")
        range_layout = QHBoxLayout(range_row)
        range_layout.setContentsMargins(0, 0, 0, 0)
        range_layout.setSpacing(ROW_CONTROL_SPACING)
        start = self._spin("page_start")
        end = self._spin("page_end")
        start.setMinimum(1)
        end.setMinimum(1)
        for title, spin in (("Von:", start), ("Bis:", end)):
            spin.setFixedWidth(120)
            label = QLabel(title, range_row)
            label.setBuddy(spin)
            range_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            range_layout.addWidget(spin, 0, Qt.AlignmentFlag.AlignVCenter)
        scope.insert_inline_widget_after(scope.findData("range"), range_row)
        start.valueChanged.connect(end.setMinimum)
        end.setMinimum(start.value())
        scope.currentIndexChanged.connect(lambda: range_row.setVisible(scope.currentData() == "range"))
        range_row.setVisible(scope.currentData() == "range")

        _, size_form = self._form_group("Seitengröße für OCR")
        size_limits = QWidget(self)
        size_limits.setObjectName("ocrPageSizeControls")
        size_layout = QHBoxLayout(size_limits)
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.setSpacing(ROW_CONTROL_SPACING)
        short_mm, long_mm = saved_option(ocr_custom_page_limits_mm)
        for key, title, value in (
            ("ocr_page_short_mm", "Kurze Seite bis:", short_mm),
            ("ocr_page_long_mm", "Lange Seite bis:", long_mm),
        ):
            field = configure_spin_box(QSpinBox(size_limits))
            field.setRange(1, OCR_PAGE_SIDE_MAX_MM)
            field.setValue(value)
            field.setSuffix(" mm")
            field.setFixedWidth(120)
            self.widgets[key] = field
            label = QLabel(title, size_limits)
            label.setBuddy(field)
            size_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            size_layout.addWidget(field, 0, Qt.AlignmentFlag.AlignVCenter)
        size_choice = WrappedRadioChoice([
            ("Alle Seitengrößen", "all"), ("Bis DIN A4", "a4"), ("Bis DIN A3", "a3"),
            ("Benutzerdefiniert", "custom"),
        ], saved_option(ocr_page_size), adaptive=True, inline_widgets={"custom": size_limits})
        size_choice.setAccessibleName("Seitengröße für OCR")
        self.widgets["ocr_page_size"] = size_choice
        size_form.addRow(size_choice)

        def sync_size_limits() -> None:
            size_limits.setVisible(size_choice.currentData() == "custom")
            size_choice.updateGeometry()

        size_choice.currentIndexChanged.connect(sync_size_limits)
        sync_size_limits()

        _, search_form = self._form_group("Suchbegriffe")
        rules_host = QWidget(self)
        self._ocr_rules_layout = QHBoxLayout(rules_host)
        self._ocr_rules_layout.setContentsMargins(0, 0, 0, 0)
        search_form.addInlineRow("Suchbegriffstabelle:", rules_host)
        self._ocr_rules_label = search_form.labelForField(rules_host)
        search_terms = QPlainTextEdit(self)
        search_terms.setPlaceholderText("Ein Suchbegriff pro Zeile")
        search_terms.setAccessibleName("Suchbegriffe, ein Begriff pro Zeile")
        search_terms.setPlainText(str(self.original.get("ocr_search_terms") or ""))
        search_terms.setFixedHeight(FORM_CONTROL_HEIGHT * 3)
        self.widgets["ocr_search_terms"] = search_terms
        search_form.addRow(search_terms)
        search_mode = WrappedRadioChoice([
            ("Ganzes Wort", "word"), ("Teilzeichenfolge", "substring"),
            (OCR_PHRASE_LABEL, "phrase"), (OCR_REGEX_LABEL, "regex"),
        ], self.original.get("ocr_search_mode", "word"), adaptive=True)
        search_mode.layout().setSpacing(8)
        self.widgets["ocr_search_mode"] = search_mode
        search_form.addInlineRow("Suchart:", search_mode)
        self._ocr_search_mode_label = search_form.labelForField(search_mode)
        search_form.addRow(self._check("ocr_case_sensitive", "Berücksichtigung der Groß- und Kleinschreibung", full_width=True))

        examples = self._ocr_regex_example_table()
        search_form.addRow("Beispiele für reguläre Ausdrücke:", examples)
        _apply_reference_table_background(examples)
        self._ocr_regex_example_row = examples.parentWidget()
        search_mode.currentIndexChanged.connect(self._sync_ocr_search_mode)
        self._sync_ocr_search_mode()

        _, ocr_form = self._form_group("Texterkennung")
        raster_available = ocr_hardware.raster_ocr_available()
        self._ocr_raster_available = raster_available
        self._ocr_native_check = None
        original_mode = self.original.get("ocr_text_mode", "auto")
        choices = (
            ("Digitale PDFs",
             "OCR bei fehlendem Text, Zeichenfehlern oder unvollständig erfassten Bildbereichen"),
            ("Gemischter Bestand", "OCR bei Bedarf auch bei einzelnen fehlerhaften Zeichen in Wörtern"),
            ("Archivscans", "OCR bei Bedarf mit strengerer Prüfung der eingebetteten Textschicht"),
            ("Vollständige OCR", "OCR auf allen ausgewählten Seiten innerhalb der festgelegten Seitengröße"),
        )
        mode_host = QWidget(self)
        mode_host.setObjectName("ocrModeHost")
        mode_layout = QVBoxLayout(mode_host)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.setSpacing(7)
        text_mode = PdfDepthSlider(Qt.Orientation.Horizontal, mode_host)
        text_mode.setObjectName("ocrModeSlider")
        text_mode.setAccessibleName("OCR-Modus")
        text_mode.setRange(1, len(choices))
        text_mode.setSingleStep(1)
        text_mode.setPageStep(1)
        text_mode.setTickPosition(QSlider.TickPosition.TicksBelow)
        text_mode.setTickInterval(1)
        profile = saved_option(ocr_document_profile)
        text_mode.setValue(len(choices) if original_mode == "always" else OCR_DOCUMENT_PROFILES.index(profile) + 1)
        text_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.widgets["ocr_text_mode"] = text_mode
        mode_header = PdfDepthLabels(text_mode, mode_host, caption_prefix="ocrModeLabel")
        mode_header.setObjectName("ocrModeLabels")
        mode_labels = [
            mode_header.add_caption(title, level)
            for level, (title, _description) in enumerate(choices, start=1)
        ]
        mode_layout.addWidget(mode_header)
        mode_layout.addWidget(text_mode)
        mode_description = QLabel(mode_host)
        mode_description.setObjectName("ocrModeDescription")
        mode_description.setWordWrap(True)
        mode_layout.addWidget(mode_description)
        ocr_form.addRow(mode_host)
        if raster_available and original_mode == "native":
            self._ocr_native_check = QCheckBox("Nur PDF-Textschicht", self)
            self._ocr_native_check.setObjectName("ocrLegacyNativeOnly")
            self._ocr_native_check.setChecked(True)
            ocr_form.addRow(self._ocr_native_check)
        resolution = InlineRadioChoice([
            (f"Standard ({OCR_PDF_STANDARD_DPI} DPI)", OCR_PDF_STANDARD_DPI),
            (f"Schnell ({OCR_PDF_FAST_DPI} DPI)", OCR_PDF_FAST_DPI),
        ], saved_option(ocr_pdf_dpi))
        self.widgets["ocr_pdf_dpi"] = resolution
        ocr_form.addRow("OCR-Auflösung für PDF:", resolution)
        if not raster_available:
            requirement = ocr_hardware.RASTER_OCR_REQUIREMENTS
            native_label = QLabel("Nur PDF-Textschicht", self)
            native_label.setObjectName("ocrNativeOnlyLabel")
            ocr_form.addRow(native_label)
            hardware_note = QLabel(requirement, self)
            hardware_note.setObjectName("ocrHardwareNote")
            hardware_note.setWordWrap(True)
            ocr_form.addRow(hardware_note)
            text_mode.setAccessibleDescription(requirement)

        _, result_form = self._form_group("Trefferausgabe")
        result_mode = InlineRadioChoice(
            [("Eine Zeile je Seite und Suchbegriff", "page"), ("Eine Zeile je Treffer", "occurrence")],
            self.original.get("ocr_result_mode", "page"),
        )
        self.widgets["ocr_result_mode"] = result_mode
        result_form.addRow(result_mode)

        context_row = QWidget(self)
        context_row.setObjectName("ocrHitContextRow")
        context_layout = QHBoxLayout(context_row)
        context_layout.setContentsMargins(0, 0, 0, 0)
        context_layout.setSpacing(ROW_CONTROL_SPACING)
        for key, title in (
            ("ocr_context_before", "Zeichen vor dem Treffer"),
            ("ocr_context_after", "Zeichen nach dem Treffer"),
        ):
            spin = configure_spin_box(QSpinBox(context_row))
            spin.setRange(0, OCR_CONTEXT_MAX)
            try:
                value = ocr_context_length(self.original.get(key, OCR_CONTEXT_DEFAULT))
            except ValueError:
                value = OCR_CONTEXT_DEFAULT
            spin.setValue(value)
            spin.setFixedWidth(100)
            self.widgets[key] = spin
            label = QLabel(f"{title}:", context_row)
            label.setBuddy(spin)
            context_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            context_layout.addWidget(spin, 0, Qt.AlignmentFlag.AlignVCenter)
        context_layout.addStretch(1)
        result_form.addRow(context_row)
        cell_limit = QLocale(QLocale.Language.German).toString(OCR_PAGE_TEXT_CELL_LIMIT)
        page_text_mode = InlineRadioChoice([
            ("Aus", "off"), (f"Tabelle (ggf. Kürzung auf {cell_limit} Zeichen pro Seite)", "table"),
            ("TXT-Dateien", "txt"),
        ], saved_option(ocr_page_text_mode))
        self.widgets["ocr_page_text_mode"] = page_text_mode
        result_form.addRow("Seitentext:", page_text_mode)

        runtime_note = "zusätzliche OCR-Durchläufe können die Laufzeit erhöhen"
        layer_note = "PDF-Textschicht ggf. ungenau"
        if raster_available:
            layer_note += ". OCR empfohlen, längere Laufzeit möglich"
        dark_background = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        warning_color = "#F08080" if dark_background else ERROR_TEXT

        def add_check_with_note(form, key: str, title: str, object_name: str) -> tuple[QCheckBox, QLabel]:
            row = QWidget(self)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(ROW_CONTROL_SPACING)
            check = self._check(key, title)
            note = QLabel(row)
            note.setObjectName(object_name)
            note.setWordWrap(True)
            note.setStyleSheet(f"color: {warning_color}; font-weight: bold;")
            layout.addWidget(check, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(note, 1, Qt.AlignmentFlag.AlignVCenter)
            form.addRow(row)
            return check, note

        _, orientation_form = self._form_group("Textausrichtung")
        orientation_check, orientation_note = add_check_with_note(
            orientation_form, "ocr_check_text_orientation", "Prüfung der Textausrichtung", "ocrOrientationRuntimeNote",
        )
        _, margin_form = self._form_group("Randprüfung")
        margin_check, margin_note = add_check_with_note(
            margin_form, "ocr_check_text_margins", "Prüfung auf Text am Seiten- und Bildrand", "ocrMarginTextLayerNote",
        )
        margin_note.setText(f"({layer_note})")

        def sync_raster_options() -> None:
            raster = self._ocr_raster_selected()
            level = text_mode.value()
            text_mode.setEnabled(raster)
            mode_header.setEnabled(raster)
            title, description = choices[level - 1]
            mode_description.setText(description)
            mode_description.setVisible(raster)
            if raster_available:
                text_mode.setAccessibleDescription(f"{title}. {description}" if raster else "Nur PDF-Textschicht")
            for stop, label in enumerate(mode_labels, start=1):
                font = label.font()
                font.setBold(raster and stop == level)
                label.setFont(font)
            mode_header.updateGeometry()
            mode_header._place_captions()
            resolution.setEnabled(raster)
            size_choice.setEnabled(raster)
            orientation_description = runtime_note if raster else layer_note
            orientation_note.setText(f"({orientation_description})")
            orientation_check.setAccessibleDescription(orientation_description)
            margin_note.setVisible(not raster)
            margin_check.setAccessibleDescription("" if raster else layer_note)

        text_mode.valueChanged.connect(sync_raster_options)
        if self._ocr_native_check is not None:
            self._ocr_native_check.toggled.connect(sync_raster_options)
        sync_raster_options()

        width = configure_spin_box(QDoubleSpinBox())
        german = QLocale(QLocale.Language.German)
        width.setLocale(german)
        width.setDecimals(1)
        width.setSingleStep(0.1)
        width.setRange(OCR_TEXT_MARGIN_MIN_MM, OCR_TEXT_MARGIN_MAX_MM)
        width.setValue(float(self.original.get("ocr_text_margin_mm", OCR_TEXT_MARGIN_DEFAULT_MM)))
        width.setSuffix(" mm")
        width.setFixedWidth(120)
        self.widgets["ocr_text_margin_mm"] = width
        minimum = german.toString(OCR_TEXT_MARGIN_MIN_MM, "g")
        maximum = german.toString(OCR_TEXT_MARGIN_MAX_MM, "g")
        dpi = self._spin("ocr_margin_image_dpi", OCR_MARGIN_IMAGE_MAX_DPI)
        dpi.setSpecialValueText("Aus Metadaten")
        dpi.setSuffix(" DPI")
        dpi.setFixedWidth(160)

        margin_row = QWidget(self)
        margin_row.setObjectName("ocrMarginSettingsRow")
        margin_layout = QHBoxLayout(margin_row)
        margin_layout.setContentsMargins(0, 0, 0, 0)
        margin_layout.setSpacing(ROW_CONTROL_SPACING)
        for title, field in ((f"Randbreite ({minimum} bis {maximum} mm)", width), ("Bildauflösung", dpi)):
            label = QLabel(title, margin_row)
            label.setBuddy(field)
            margin_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            margin_layout.addWidget(field, 0, Qt.AlignmentFlag.AlignVCenter)
        margin_layout.addStretch(1)
        margin_form.addRow(margin_row)
        margin_check.toggled.connect(margin_row.setVisible)
        margin_row.setVisible(margin_check.isChecked())

    @staticmethod
    def _ocr_regex_example_table() -> QTableWidget:
        examples = (
            (r"\bRechnung\b", "Ganzes Wort", "Rechnung"),
            (r"\bRE-\d{5}\b", "RE- und genau fünf Ziffern", "RE-00123"),
            (r"\b\d{2}\.\d{2}\.\d{4}\b", "Datum als TT.MM.JJJJ", "28.11.2026"),
            (r"\b(Rechnung|Gutschrift)\b", "Eines von zwei Wörtern", "Gutschrift"),
            (r"Zahlung\s+innerhalb", "Wörter mit Leerraum dazwischen", "Zahlung innerhalb"),
            (r"\bNr\.?\s*\d+\b", "Punkt und Leerraum optional", "Nr. 27"),
        )
        table = QTableWidget(len(examples), 3)
        table.setObjectName("ocrRegexReference")
        table.setHorizontalHeaderLabels(["Muster", "Beschreibung", "Beispiel"])
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for row, values in enumerate(examples):
            for column, value in enumerate(values):
                table.setItem(row, column, _readonly_table_item(value))
            table.setRowHeight(row, 25)
        table.setFixedHeight(28 + len(examples) * 25 + 2)
        return table

    def _ocr_raster_selected(self) -> bool:
        return self._ocr_raster_available and (
            self._ocr_native_check is None or not self._ocr_native_check.isChecked()
        )

    def _sync_ocr_search_mode(self) -> None:
        terms = self.widgets["ocr_search_terms"]
        regex = self.widgets["ocr_search_mode"].currentData() == "regex"
        if not terms.isEnabledTo(self):
            placeholder = "Suchbegriffe aus der ausgewählten Tabelle"
        elif regex:
            placeholder = "Regulären Ausdruck eingeben, ein Muster pro Zeile"
        else:
            placeholder = "Ein Suchbegriff pro Zeile"
        terms.setPlaceholderText(placeholder)
        self._ocr_regex_example_row.setVisible(regex)

    def set_ocr_rules_table_selected(self, selected: bool, *, combined: bool) -> None:
        terms = self.widgets["ocr_search_terms"]
        terms.setEnabled(not selected or combined)
        self._ocr_search_mode_label.setText("Standard-Suchart:" if selected else "Suchart:")
        self._sync_ocr_search_mode()

    def _build_pdf_barcode_scan(self) -> None:
        source_group, source_form = self._form_group("PDF-Quelle")
        self._pdf_barcode_folder_group = source_group
        self._add_directory_source_row(source_form, show_folder_label=True)
        self._build_path_column()

        _, barcode_form = self._form_group("Barcode-Typen")
        barcode_row = QWidget(self)
        barcode_row.setObjectName("pdfBarcodeTypesRow")
        barcode_layout = QHBoxLayout(barcode_row)
        barcode_layout.setContentsMargins(0, 0, 0, 0)
        barcode_layout.setSpacing(20)
        for key, label in (("barcode_code39", "Code 39 (3 of 9)"),
                           ("barcode_code128", "Code 128"), ("barcode_qr", "QR Code")):
            barcode_layout.addWidget(self._check(key, label, True), 0, Qt.AlignmentFlag.AlignVCenter)
        barcode_layout.addStretch(1)
        barcode_form.addRow(barcode_row)
        barcode_form.addRow(self._check(
            "barcode_damaged_code128",
            "Suche nach beschädigten Code-128-Barcodes (Code 39 ohne Start- und Stoppzeichen)",
            full_width=True,
        ))

        _, scan_form = self._form_group("Seiten")
        scope = InlineRadioChoice(
            [
                ("Nur erste Seite", "first"),
                ("Alle Seiten", "all"),
                ("Bereich", "range"),
            ],
            self.original.get("scan_scope", "first"),
        )
        self.widgets["scan_scope"] = scope
        scope.setAccessibleName("Zu prüfende Seiten")
        scan_form.addRow(scope)

        range_host = QWidget(scope)
        range_host.setObjectName("barcodePageRangeControls")
        range_layout = QHBoxLayout(range_host)
        range_layout.setContentsMargins(0, 0, 0, 0)
        range_layout.setSpacing(ROW_CONTROL_SPACING)
        page_start = configure_spin_box(QSpinBox(range_host))
        page_start.setRange(1, 2_000_000_000)
        page_start.setValue(max(1, int(self.original.get("page_start", 1) or 1)))
        page_start.setFixedWidth(120)
        self.widgets["page_start"] = page_start
        page_end = configure_spin_box(QSpinBox(range_host))
        page_end.setRange(1, 2_000_000_000)
        page_end.setValue(max(1, int(self.original.get("page_end", 1) or 1)))
        page_end.setFixedWidth(120)
        self.widgets["page_end"] = page_end
        for title, spin in (("Von:", page_start), ("Bis:", page_end)):
            label = QLabel(title, range_host)
            label.setBuddy(spin)
            range_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            range_layout.addWidget(spin, 0, Qt.AlignmentFlag.AlignVCenter)
        scope.insert_inline_widget_after(scope.findData("range"), range_host)

        def sync_page_range() -> None:
            range_host.setVisible(str(scope.currentData() or "first") == "range")

        scope.currentIndexChanged.connect(lambda _index: sync_page_range())
        page_start.valueChanged.connect(lambda value: page_end.setMinimum(max(1, int(value))))
        page_end.setMinimum(page_start.value())
        sync_page_range()

        size_limit_row = QWidget(self)
        size_limit_layout = QHBoxLayout(size_limit_row)
        size_limit_layout.setContentsMargins(0, 0, 0, 0)
        size_limit_layout.setSpacing(ROW_CONTROL_SPACING)
        size_limit = self._check("pdf_limit_page_size", "Suche auf Seiten bis")
        max_page_kb = configure_spin_box(QSpinBox(size_limit_row))
        max_page_kb.setRange(1, BARCODE_PAGE_LIMIT_MAX_KB)
        max_page_kb.setValue(int(self.original.get("pdf_max_page_kb") or BARCODE_PAGE_LIMIT_DEFAULT_KB))
        max_page_kb.setSuffix(" KB")
        max_page_kb.setAccessibleName("Maximale Seitengröße in KB")
        max_page_kb.setEnabled(size_limit.isChecked())
        size_limit.toggled.connect(max_page_kb.setEnabled)
        self.widgets["pdf_max_page_kb"] = max_page_kb
        size_limit_layout.addWidget(size_limit)
        size_limit_layout.addWidget(max_page_kb)
        size_limit_layout.addStretch(1)
        scan_form.addRow(size_limit_row)

        rescan = self._check(
            "pdf_rescan_after_detection",
            f"Erneute Suche bei Barcode-Treffern mit Bildvergrößerung auf {BARCODE_RETRY_ZOOM_PERCENT} % "
            "zur besseren Erkennung weiterer Barcodes auf derselben Seite",
            full_width=True,
        )
        scan_form.addRow(rescan)

        _, columns_form = self._form_group("Zusätzliche Spalten")
        page_sizes = self._check(
            "pdf_include_page_sizes", "Ausgabe von Pixelmaßen, Seitenformat und DPI", True, full_width=True,
        )
        columns_form.addRow(page_sizes)

        tolerance_row = self._pdf_format_tolerance_row("barcodeFormatToleranceRow")
        columns_form.addRow(tolerance_row)

        format_reference = QWidget(self)
        reference_layout = QVBoxLayout(format_reference)
        reference_layout.setContentsMargins(0, 0, 0, 0)
        reference_layout.setSpacing(ROW_CONTROL_SPACING)
        reference_label = QLabel("ISO-A-Seitenformate (Breite × Höhe in cm, Hochformat)", format_reference)
        reference_label.setWordWrap(True)
        reference_layout.addWidget(reference_label)

        group_count = 3
        row_count = (len(ISO_A_SIZES_MM) + group_count - 1) // group_count
        formats = QTableWidget(row_count, group_count * 2, format_reference)
        _apply_reference_table_background(formats)
        formats.horizontalHeader().hide()
        formats.verticalHeader().hide()
        formats.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        formats.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        formats.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = formats.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        format_width = formats.fontMetrics().horizontalAdvance(f"A{len(ISO_A_SIZES_MM) - 1}") + 16
        for column in range(0, formats.columnCount(), 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            formats.setColumnWidth(column, format_width)
        formats.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        formats.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        german = QLocale(QLocale.Language.German)
        for number, (width_mm, height_mm) in enumerate(ISO_A_SIZES_MM):
            width = german.toString(width_mm / 10, "f", 1)
            height = german.toString(height_mm / 10, "f", 1)
            group, row = divmod(number, row_count)
            format_name = _readonly_table_item(f"A{number}")
            format_name.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            formats.setItem(row, group * 2, format_name)
            dimensions = _readonly_table_item(f"{width} × {height}")
            dimensions.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            formats.setItem(row, group * 2 + 1, dimensions)
        for row in range(row_count):
            formats.setRowHeight(row, 25)
        formats.setFixedHeight(row_count * 25 + 2)
        reference_layout.addWidget(formats)
        columns_form.addRow(format_reference)

        for row in (tolerance_row, format_reference):
            page_sizes.toggled.connect(row.setVisible)
            row.setVisible(page_sizes.isChecked())

    def _build_xml_read(self) -> None:
        source_group, source_form = self._form_group("XML-Quelle")
        self._xml_folder_group = source_group
        source_picker, recursive = self._add_directory_source_row(source_form, show_folder_label=True)
        source_picker.edit.textChanged.connect(lambda _text: self._invalidate_structure())
        source_picker.pathCommitted.connect(lambda _path: self._refresh_structure_automatically())
        recursive.toggled.connect(self._structure_parameter_changed)

        _, layout = self._form_group("XML-Struktur")
        strict = InlineRadioChoice([("Streng", "strict"), ("Flexibel", "flexible")],
                                   self.original.get("structure_mode", "strict"))
        self.widgets["structure_mode"] = strict
        layout.addRow("Strukturprüfung:", strict)
        multiple = InlineRadioChoice([("Eigene Spalten", "separate"), ("Werte zusammenfassen", "join")],
                                     self.original.get("multiple_mode", "separate"))
        self.widgets["multiple_mode"] = multiple
        layout.addRow("Mehrfache Elemente:", multiple)
        separator = InlineRadioChoice([
            ("Semikolon ( ; )", "; "), ("Komma ( , )", ", "),
            ("Senkrechter Strich ( | )", " | "), ("Benutzerdefiniert", "custom"),
        ], self.original.get("separator_mode", "; "))
        self.widgets["separator_mode"] = separator
        custom = self._line("separator_custom", "Benutzerdefiniert")
        custom.setFixedWidth(220)
        custom.setMaxLength(60)
        separator.append_inline_widget(custom)
        layout.addRow("Trennzeichen:", separator)
        def sync_separators() -> None:
            joined = str(multiple.currentData()) == "join"
            separator.setEnabled(joined)
            custom.setEnabled(joined and str(separator.currentData()) == "custom")
        separator.currentIndexChanged.connect(lambda _index: sync_separators())
        multiple.currentIndexChanged.connect(lambda _index: (sync_separators(), self._xml_preview_layout()))
        sync_separators()

        attrs = self._check("include_attributes", "Attribute berücksichtigen", False)
        layout.addRow(attrs)
        attrs.toggled.connect(self._structure_parameter_changed)
        strict.currentIndexChanged.connect(self._structure_parameter_changed)

        saved_prefix = str(self.original.get("prefix_to_remove", "") or "")
        prefix_options = [("Nicht kürzen", "")]
        if saved_prefix:
            # Keep a saved setting visible when its source is temporarily
            # unavailable. Successful discovery replaces this placeholder.
            prefix_options.append((f"{saved_prefix} (nicht verfügbar)", saved_prefix))
        prefix = self._combo(prefix_options, saved_prefix)
        # The available prefix choices are only known after XML discovery.
        # Reapply a saved choice once, but allow a deliberate "Nicht kürzen"
        # selection afterward without restoring the old value.
        self._xml_pending_prefix = saved_prefix
        prefix.setEnabled(False)
        self.widgets["prefix_to_remove"] = prefix
        layout.addInlineRow("Gemeinsame Struktur kürzen:", prefix)
        prefix.currentIndexChanged.connect(lambda _index: self._xml_preview_layout())
        xml_status = WarningNoteLabel("Spaltenstruktur noch nicht ermittelt")
        self.widgets["xml_structure_status"] = xml_status
        layout.addRow(xml_status)

        _, missing_form = self._form_group("Fehlende Werte")
        missing_mode = InlineRadioChoice([
            ("Leer", "empty"), ("kein Wert", "kein_wert"),
            ("unbekannt", "unbekannt"), ("Benutzerdefiniert", "custom"),
        ], self.original.get("missing_value_mode", "empty"))
        self.widgets["missing_value_mode"] = missing_mode
        missing_custom = self._line("missing_value_custom", "Benutzerdefiniert")
        missing_custom.setFixedWidth(220)
        missing_custom.setEnabled(str(missing_mode.currentData()) == "custom")
        missing_mode.append_inline_widget(missing_custom)
        missing_mode.currentIndexChanged.connect(
            lambda _index: missing_custom.setEnabled(str(missing_mode.currentData()) == "custom")
        )
        missing_form.addRow("Fehlender Wert:", missing_mode)

        _, options = self._form_group("Zusätzliche Spalten")
        self._add_source_info_row(options, [
            ("Dateiname", "add_source_file_column", True),
            ("Dateipfad", "add_source_path_column", True),
            ("Archivpfad / Pfad im Archiv", "add_archive_columns", True),
        ])
        if self.original.get("xml_structure_partial") is True:
            try:
                self._xml_structure = XmlStructure.from_contract(self.original.get("xml_structure_contract"))
            except ValueError as exc:
                self._set_xml_structure_status(str(exc), error=True)
                self._set_structure_ready(False)
            else:
                self._xml_preview_layout()

    def _build_calculated_or_conditional_column(self) -> None:
        group, form = self._form_group("Berechnungen in Spalten")
        self._column_creation_group = group
        editor = CalculatedColumnsEditor(self.original.get("calculations", []), self)
        self.widgets["calculations"] = editor
        form.addRow(editor)

    def _build_extract_text_parts(self) -> None:
        from app.core.text_extraction import normalize_extraction_rules
        from app.ui.text_extraction_editor import ERROR_ITEMS, TextExtractionEditor
        _, form = self._form_group("Extraktionen")
        selected_mode = self.original.get("error_mode", "empty")
        editor = TextExtractionEditor(self.original.get("extractions", []), parent=self,
            error_mode=selected_mode, fixed_value=self.original.get("fixed_value", ""))
        self.widgets["extractions"] = editor
        editor.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(editor)
        _, policy_form = self._form_group("Fehlerbehandlung")
        policy_items = list(ERROR_ITEMS)
        if not any(data == selected_mode for _label, data in policy_items):
            policy_items.append((f"{selected_mode} (nicht verfügbar)", selected_mode))
        mode = InlineRadioChoice(policy_items, selected_mode)
        mode.setObjectName("ExtractionGlobalErrorMode")
        mode.setAccessibleName("Fehlerbehandlung für alle Extraktionen")
        self.widgets["error_mode"] = mode
        value = self._line("fixed_value", "Fester Wert")
        value.setObjectName("ExtractionGlobalFixedValue")
        value.setAccessibleName("Fester Wert für alle Extraktionen")
        value.setFixedWidth(220)
        mode.insert_inline_widget_after(1, value)
        policy_form.addRow("Bei einem Fehler:", mode)

        def sync_policy() -> None:
            selected = mode.currentData()
            fixed = selected == "fixed"
            value.setEnabled(fixed)
            editor.set_error_policy(selected, value.text())
            try:
                normalize_extraction_rules([{"name": "Prüfziel", "column": "Quelle", "function": "left", "count": 1}],
                    error_mode=selected, fixed_value=value.text())
            except ValueError:
                mode.setProperty("extractionInvalid", True)
                mode.setStyleSheet(f"QRadioButton {{ color: {ERROR_TEXT}; }}")
            else:
                mode.setProperty("extractionInvalid", False)
                mode.setStyleSheet("")

        mode.currentIndexChanged.connect(lambda _index: sync_policy())
        value.textChanged.connect(lambda _text: sync_policy())
        sync_policy()






    def _build_concat_column_values(self) -> None:
        _, form = self._form_group("Spalten in Reihenfolge Zusammenführen")
        table = InlineChoiceTableEditor(["Quellspalte"], {0: [("", "")]})
        table.set_rows([[column] for column in self.original.get("columns", []) or []])
        self.widgets["concat_sources"] = table
        table.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(table)
        target = self._line("target_column", "Name der Ergebnisspalte")
        if not target.text():
            target.setText("Zusammengeführter Wert")
        target.textChanged.connect(lambda _text: self.configurationStateChanged.emit(self.configuration_ready()))
        target_row = QWidget(self)
        target_row.setObjectName("concatTargetColumnRow")
        target_layout = QHBoxLayout(target_row)
        target_layout.setContentsMargins(0, 0, 0, 0)
        target_layout.setSpacing(ROW_CONTROL_SPACING)
        target_label = QLabel("Zielspalte:", target_row)
        target_label.setBuddy(target)
        target.setMaximumWidth(440)
        target_layout.addWidget(target_label, 0, Qt.AlignmentFlag.AlignVCenter)
        target_layout.addWidget(target, 1, Qt.AlignmentFlag.AlignVCenter)
        target_layout.addStretch(1)
        form.addRow(target_row)

        _, separator_form = self._form_group("Verbindung der Werte")
        modes = [
            ("Backslash \\", "backslash"), ("Schrägstrich /", "slash"),
            ("Unterstrich _", "underscore"), ("Bindestrich -", "hyphen"),
            ("Leerzeichen", "space"), ("Ohne Trennzeichen", "none"),
            ("Benutzerdefiniert", "custom"),
        ]
        separator = self._choice(modes, self.original.get("separator_mode", "backslash"))
        self.widgets["separator_mode"] = separator
        custom = self._line("custom_separator", "Benutzerdefiniert")
        custom.setMaxLength(60)
        custom.setMaximumWidth(220)
        custom.setEnabled(str(separator.currentData()) == "custom")
        separator_row = QWidget(self)
        separator_row.setObjectName("concatSeparatorRow")
        separator_layout = QHBoxLayout(separator_row)
        separator_layout.setContentsMargins(0, 0, 0, 0)
        separator_layout.setSpacing(ROW_CONTROL_SPACING)
        separator_label = QLabel("Trennzeichen:", separator_row)
        separator_label.setBuddy(separator)
        separator.setMaximumWidth(240)
        custom_label = QLabel("Benutzerdefiniert:", separator_row)
        custom_label.setBuddy(custom)
        separator_layout.addWidget(separator_label, 0, Qt.AlignmentFlag.AlignVCenter)
        separator_layout.addWidget(separator, 1, Qt.AlignmentFlag.AlignVCenter)
        separator_layout.addWidget(custom_label, 0, Qt.AlignmentFlag.AlignVCenter)
        separator_layout.addWidget(custom, 1, Qt.AlignmentFlag.AlignVCenter)
        separator_layout.addStretch(1)
        separator_form.addRow(separator_row)
        separator.currentIndexChanged.connect(lambda _index: custom.setEnabled(str(separator.currentData()) == "custom"))
        empty = InlineRadioChoice([
            ("Leere Werte überspringen", "skip"), ("Leere Stellen beibehalten", "keep"),
        ], self.original.get("empty_value_mode", "skip"))
        self.widgets["empty_value_mode"] = empty
        separator_form.addRow("Leere Werte:", empty)
        separator_form.addRow(self._check("keep_source_columns", "Quellspalten beibehalten", True))

    def _build_replace_column_values(self) -> None:
        _, form = self._form_group("Werte ersetzen")
        match_modes = [("Gesamter Wert", "whole"), ("Textstelle", "substring")]
        table = ReplacementRulesEditor(
            ["Quellspalte", "Suchmodus", "Alter Wert", "Neuer Wert", "Zielspalte (optional)"],
            {0: [("", "")], 1: match_modes},
            required_combo_columns={0, 1},
        )
        table.set_rows([
            [
                rule.get("column", ""),
                rule.get("match_mode", "whole") or "whole",
                rule.get("old_value", ""),
                rule.get("new_value", ""),
                rule.get("target_column", ""),
            ]
            for rule in self.original.get("rules", []) if isinstance(rule, dict)
        ])
        self.widgets["rules"] = table
        table.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(table)

        _, comparison = self._form_group("Vergleich")
        case = InlineRadioChoice(
            [("Berücksichtigung", "sensitive"), ("Keine Berücksichtigung", "insensitive")],
            "sensitive" if self.original.get("case_sensitive", True) else "insensitive",
        )
        self.widgets["replacement_case_mode"] = case
        comparison.addRow("Groß-/Kleinschreibung:", case)

    def _build_convert_data_type(self) -> None:
        _, form = self._form_group("Typkonvertierungen")
        operations = [("Text", "to_string"), ("Ganzzahl", "to_integer"), ("Dezimalzahl", "to_float"), ("Ja/Nein (Boolean)", "to_boolean"), ("Datum", "to_date"), ("Datum und Uhrzeit", "to_datetime")]
        table = InlineChoiceTableEditor(["Spalte", "Zieltyp"], {0: [("", "")], 1: operations})
        rows = [[rule.get("column", ""), op] for rule in self.original.get("rules", []) for op in (rule.get("operations", []) or [""]) if op in {value for _, value in operations}]
        table.set_rows(rows)
        self.widgets["rules"] = table
        table.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(table)

        _, numbers = self._form_group("Zahlenformat")
        decimal = InlineRadioChoice([("Komma ,", ","), ("Punkt .", ".")], self.original.get("decimal_separator", ","))
        self.widgets["decimal_separator"] = decimal
        numbers.addRow("Dezimaltrennzeichen:", decimal)
        thousands = InlineRadioChoice([("Keines", ""), ("Punkt .", "."), ("Komma ,", ","), ("Leerzeichen", " ")], self.original.get("thousands_separator", ""))
        self.widgets["thousands_separator"] = thousands
        numbers.addRow("Tausendertrennzeichen:", thousands)
        integer_action = InlineRadioChoice([
            ("Abbruch der Ausführung", "error"),
            ("Abrunden (1,9 -> 1)", "floor"),
            ("Aufrunden (1,1 -> 2)", "ceil"),
            ("Mathematisches Runden (1,5 -> 2; 1,4 -> 1)", "round"),
        ], self.original.get("integer_decimal_action", "error"))
        self.widgets["integer_decimal_action"] = integer_action
        numbers.addRow("Dezimalwerte bei Ganzzahl:", integer_action)

        _, dates = self._form_group("Datums- und Zeitformat")
        date_formats = [
            ("TT.MM.JJJJ", "%d.%m.%Y"),
            ("TT/MM/JJJJ", "%d/%m/%Y"),
            ("TT-MM-JJJJ", "%d-%m-%Y"),
            ("MM/TT/JJJJ", "%m/%d/%Y"),
            ("MM-TT-JJJJ", "%m-%d-%Y"),
            ("JJJJ-MM-TT", "%Y-%m-%d"),
            ("JJJJ/MM/TT", "%Y/%m/%d"),
            ("JJJJ.MM.TT", "%Y.%m.%d"),
            ("Benutzerdefiniert", "__custom__"),
        ]
        time_formats = [
            ("hh:mm", "%H:%M"),
            ("hh:mm:ss", "%H:%M:%S"),
            ("hh:mm:ss,fff", "%H:%M:%S,%f"),
            ("Benutzerdefiniert", "__custom__"),
        ]

        format_reference_rows = [
            ("%Y", "Jahr, vierstellig", "2026"),
            ("%y", "Jahr, zweistellig", "26"),
            ("%m", "Monat, zweistellig", "06"),
            ("%d", "Tag, zweistellig", "02"),
            ("%H", "Stunde 00-23, mit führender Null", "04"),
            ("%#H", "Stunde 0-23, ohne führende Null", "4"),
            ("%M", "Minute, mit führender Null", "07"),
            ("%#M", "Minute, ohne führende Null", "7"),
            ("%S", "Sekunde, mit führender Null", "05"),
            ("%#S", "Sekunde, ohne führende Null", "5"),
            ("%f", "Mikrosekunden", "123456"),
            ("%I", "Stunde 01-12, mit führender Null", "02"),
            ("%#I", "Stunde 1-12, ohne führende Null; mit %p verwenden", "2"),
            ("%p", "AM/PM-Kennung", "AM"),
            ("%%", "Prozentzeichen", "%"),
        ]

        def format_field(
            key: str,
            custom_key: str,
            items: list[tuple[str, str]],
            default: str,
        ) -> QWidget:
            available = {data for _label, data in items if data != "__custom__"}
            configured = str(self.original.get(key, default) or default)
            custom_value = str(self.original.get(custom_key, "") or "")
            if configured not in available:
                custom_value = custom_value or configured
                selected = "__custom__"
            else:
                selected = configured

            combo = self._combo(items, selected)
            self.widgets[key] = combo

            custom = self._line(custom_key)
            custom.setText(custom_value)
            custom.setPlaceholderText("z. B. %d.%m.%Y")
            custom.setFixedWidth(220)
            self.widgets[custom_key] = custom

            def update_custom_state(_index: int = -1, c=combo, edit=custom) -> None:
                edit.setEnabled(str(c.currentData()) == "__custom__")

            combo.currentIndexChanged.connect(update_custom_state)
            update_custom_state()

            row = QWidget()
            row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            row_layout.addWidget(combo, 1)
            row_layout.addWidget(custom, 0)
            return row

        source_date = format_field(
            "source_date_format", "source_date_format_custom",
            date_formats, str(self.original.get("date_format_mode", "%d.%m.%Y") or "%d.%m.%Y"),
        )
        target_date = format_field("target_date_format", "target_date_format_custom", date_formats, "%d.%m.%Y")
        source_time = format_field(
            "source_time_format", "source_time_format_custom",
            time_formats, str(self.original.get("time_format", "%H:%M:%S") or "%H:%M:%S"),
        )
        target_time = format_field("target_time_format", "target_time_format_custom", time_formats, "%H:%M:%S")

        format_rows = QWidget()
        paired_layout = QGridLayout(format_rows)
        paired_layout.setContentsMargins(0, 0, 0, 0)
        paired_layout.setHorizontalSpacing(6)
        paired_layout.setVerticalSpacing(10)
        paired_layout.setColumnStretch(2, 1)
        paired_layout.setColumnStretch(5, 1)
        for row_index, (title, source, target) in enumerate((
            ("Datum:", source_date, target_date),
            ("Zeit:", source_time, target_time),
        )):
            paired_layout.addWidget(QLabel(title), row_index, 0)
            source_label = QLabel("Quelle:")
            source_label.setBuddy(source.findChild(QComboBox))
            paired_layout.addWidget(source_label, row_index, 1)
            paired_layout.addWidget(source, row_index, 2)
            arrow = QLabel("→")
            arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
            arrow.setFixedWidth(20)
            paired_layout.addWidget(arrow, row_index, 3)
            target_label = QLabel("Ziel:")
            target_label.setBuddy(target.findChild(QComboBox))
            paired_layout.addWidget(target_label, row_index, 4)
            paired_layout.addWidget(target, row_index, 5)
        dates.addRow(format_rows)

        reference_row_count = (len(format_reference_rows) + 1) // 2
        reference_table = QTableWidget(reference_row_count, 6)
        reference_table.setHorizontalHeaderLabels([
            "Bausteinelement", "Beschreibung", "Beispiel",
            "Bausteinelement", "Beschreibung", "Beispiel",
        ])
        reference_table.verticalHeader().setVisible(False)
        reference_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        reference_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        reference_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        reference_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        reference_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        reference_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for item_index, (element, description, example) in enumerate(format_reference_rows):
            row_index = item_index % reference_row_count
            column_offset = 0 if item_index < reference_row_count else 3
            reference_table.setItem(row_index, column_offset, _readonly_table_item(element))
            reference_table.setItem(row_index, column_offset + 1, _readonly_table_item(description))
            reference_table.setItem(row_index, column_offset + 2, _readonly_table_item(example))
        for row_index in range(reference_row_count):
            reference_table.setRowHeight(row_index, 25)
        reference_table.setFixedHeight(28 + reference_row_count * 25 + 2)
        dates.addRow("Bausteine:", reference_table)
        _apply_reference_table_background(reference_table)

        _, errors = self._form_group("Fehlerbehandlung")
        error_mode = InlineRadioChoice([
            ("Abbruch der Ausführung", "error"),
            ("Leerer Wert", "empty"),
            ("Fehlerhafte Zeilen aussondern", "separate"),
        ], self.original.get("conversion_error_mode", "error"))
        self.widgets["conversion_error_mode"] = error_mode
        errors.addRow("Konvertierungsfehler:", error_mode)

    def _build_filter_rows(self) -> None:
        _, form = self._form_group("Filterbedingungen")
        type_warning = WarningNoteLabel(
            "Die Filterung ist von Datentyp, Werteformat und Leerzeichen abhängig. "
            "Wir empfehlen, die Spalten vorher mit der Aufgabe "
            f"\"{TYPE_LABELS['convert_data_type']}\" in den gewünschten Datentyp umzuwandeln.",
            parent=self,
        )
        type_warning.setObjectName("FilterTypeWarning")
        type_warning.set_warning(True)
        self.widgets["filter_type_warning"] = type_warning
        form.addRow(type_warning)
        operators = [
            ("Gleich", "equals"), ("Ungleich", "not_equals"),
            ("Größer als", "greater"), ("Größer oder gleich", "greater_equal"),
            ("Kleiner als", "less"), ("Kleiner oder gleich", "less_equal"),
            ("Zwischen (einschließlich)", "between"), ("In Liste (einer der Werte)", "in"),
            ("Leer", "empty"), ("Nicht leer", "not_empty"), ("Enthält", "contains"),
            ("Enthält nicht", "not_contains"), ("Beginnt mit", "starts_with"), ("Endet mit", "ends_with"),
            ("Zeichenanzahl gleich", "length_equals"), ("Zeichenanzahl ungleich", "length_not_equals"),
            ("Zeichenanzahl größer als", "length_greater"), ("Zeichenanzahl größer oder gleich", "length_greater_equal"),
            ("Zeichenanzahl kleiner als", "length_less"), ("Zeichenanzahl kleiner oder gleich", "length_less_equal"),
            ("Zeichenanzahl zwischen", "length_between"),
        ]
        table = FilterConditionsEditor(
            ["Spalte", "Bedingung", "Wert", "Zweiter Wert"],
            {0: [("", "")], 1: operators},
            required_combo_columns={0, 1},
        )
        table.set_rows([[item.get("column", ""), item.get("operator", "equals"), item.get("value", ""), item.get("value2", "")] for item in self.original.get("conditions", [])])
        self.widgets["conditions"] = table
        table.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(table)
        hint = WarningNoteLabel(parent=self)
        hint.setObjectName("FilterConditionHint")
        hint.set_warning(True)
        form.addRow(hint)

        def sync_filter_hint() -> None:
            active = {operator for _column, operator, _value, _value2 in table.rows()}
            notes = []
            if active & {"between", "date_between"}:
                notes.append(
                    "Zwischen schließt Von und Bis ein. Bei Datumswerten: TT.MM.JJJJ oder JJJJ-MM-TT, "
                    "optional mit Uhrzeit. Eine obere Datumsgrenze ohne Uhrzeit enthält den ganzen Tag."
                )
            if "length_between" in active:
                notes.append("Zeichenanzahl zwischen: Ganze Zeichenanzahlen für Von und Bis angeben; beide Grenzen sind eingeschlossen.")
            if "in" in active:
                notes.append("In Liste: Über \"Liste bearbeiten…\" ein Wert pro Zeile; Kommas und Semikolons gehören zum Wert.")
            errors = table.validation_errors()
            hint.setText(" ".join(errors or notes))
            hint.setVisible(bool(errors or notes))

        table.changed.connect(sync_filter_hint)
        sync_filter_hint()

        _, behavior = self._form_group("Filterverhalten")
        logic = InlineRadioChoice([("Erfüllung aller Bedingungen (UND)", "and"), ("Erfüllung mindestens einer Bedingung (ODER)", "or")], self.original.get("logic", "and"))
        self.widgets["logic"] = logic
        behavior.addRow("Verknüpfung:", logic)
        keep = InlineRadioChoice([("Beibehaltung passender Zeilen", "keep"), ("Entfernung passender Zeilen", "remove")], "keep" if self.original.get("keep_matches", True) else "remove")
        self.widgets["filter_result_mode"] = keep
        behavior.addRow("Zeilen:", keep)
        case = InlineRadioChoice([("Berücksichtigung", "sensitive"), ("Keine Berücksichtigung", "insensitive")], "sensitive" if self.original.get("case_sensitive", False) else "insensitive")
        self.widgets["filter_case_mode"] = case
        behavior.addRow("Groß-/Kleinschreibung:", case)

    def _build_data_audit(self) -> None:
        _, form = self._form_group("Prüfregeln")
        table = DataAuditRulesEditor(self.original.get("rules", []))
        self.widgets["rules"] = table
        notice = WarningNoteLabel(
            'Hinweis: Datumszellen aus Excel werden beim Import in Text umgewandelt, '
            'zum Beispiel "2026-01-10 00:00:00". Datumsangaben aus CSV und Excel-Textzellen '
            'bleiben unverändert. Bei Bedarf können Sie die Spalte vor der Prüfung mit der '
            'Aufgabe zur Typkonvertierung in ein Datum umwandeln und das gewünschte Anzeigeformat einstellen.'
        )
        notice.setObjectName("AuditDateFormatNotice")
        notice.set_warning(True)
        self.widgets["date_format_notice"] = notice
        form.addRow(notice)

        def sync_date_format_notice() -> None:
            notice.setVisible(any(condition == "date_format" for _column, condition, _value in table.rows()))

        table.changed.connect(sync_date_format_notice)
        table.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(table)
        sync_date_format_notice()

        _, result_form = self._form_group("Audit-Ergebnis")
        name_row = QWidget(self)
        name_row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        name_layout = QHBoxLayout(name_row)
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(10)
        name_label = QLabel("Spaltenname:", name_row)
        name_layout.addWidget(name_label)
        name_edit = self._line("result_column")
        name_edit.setText(str(self.original.get("result_column", AUDIT_RESULT_COLUMN_DEFAULT) or ""))
        name_layout.addWidget(name_edit, 1)
        name_label.setBuddy(name_edit)
        name_edit.textChanged.connect(lambda _text: self.configurationStateChanged.emit(self.configuration_ready()))
        result_form.addRow(name_row)
        result_form.addRow(self._check("highlight_success", "Fehlerfreie Zeilen grün hervorheben", False))
        result_form.addRow(self._check("highlight_errors", "Fehlerhafte Zeilen hellrot hervorheben", True))

    def _build_sort_rows(self) -> None:
        _, form = self._form_group("Sortierreihenfolge")
        table = InlineChoiceTableEditor(["Spalte", "Richtung"], {0: [("", "")], 1: [("Aufsteigend", "asc"), ("Absteigend", "desc")]})
        table.set_rows([[item.get("column", ""), "asc" if item.get("ascending", True) else "desc"] for item in self.original.get("columns", [])])
        self.widgets["columns"] = table
        table.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        form.addRow(table)
        _, behavior = self._form_group("Sortierverhalten")
        na = InlineRadioChoice([("Am Ende", "last"), ("Am Anfang", "first")], self.original.get("na_position", "last"))
        self.widgets["na_position"] = na
        behavior.addRow("Leere Werte:", na)
        case = InlineRadioChoice([("Berücksichtigung", "sensitive"), ("Keine Berücksichtigung", "insensitive")], "sensitive" if self.original.get("case_sensitive", False) else "insensitive")
        self.widgets["sort_case_mode"] = case
        behavior.addRow("Groß-/Kleinschreibung:", case)

    def _build_table_group(self) -> None:
        from app.tasks.table_aggregation_runtime import TABLE_GROUP_OPERATIONS

        _, groups_form = self._form_group("Gruppierungsspalten (optional)")
        groups = InlineChoiceTableEditor(["Spalte"], {0: [("", "")]})
        groups.set_rows([[column] for column in self.original.get("group_columns", [])])
        set_editable_list_minimum_rows(groups.table, 3)
        self.widgets["group_columns"] = groups
        groups_form.addRow(groups)

        _, aggregates_form = self._form_group("Aggregationen")
        operations = [("", ""), *((label, key) for key, label in TABLE_GROUP_OPERATIONS.items())]
        aggregates = InlineEntryTableEditor(
            ["Operation", "Eingabespalte", "Ergebnisspalte"],
            {0: operations, 1: [("", "")]},
            required_combo_columns={0},
        )
        aggregates.set_rows([
            [item.get("operation", ""), item.get("column", ""), item.get("output", "")]
            for item in self.original.get("aggregations", []) if isinstance(item, dict)
        ])
        set_editable_list_minimum_rows(aggregates.table, 3)
        self.widgets["aggregations"] = aggregates
        aggregates_form.addRow(aggregates)
        for editor in (groups, aggregates):
            editor.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))

    def _build_csv_table_export(self) -> None:
        _, format_form = self._form_group("CSV-Datei")
        filename = self._line("output_file_name")
        format_form.addInlineRow("Dateiname:", filename)
        encoding = InlineRadioChoice(
            [("UTF-8 mit BOM (Excel)", "utf-8-sig"), ("UTF-8", "utf-8")],
            self.original.get("encoding", "utf-8-sig"),
        )
        self.widgets["encoding"] = encoding
        format_form.addInlineRow("Kodierung:", encoding)
        delimiter = WrappedRadioChoice([
            ("Semikolon", "semicolon"), ("Komma", "comma"), ("Tabulator", "tab"),
            ("Senkrechter Strich", "pipe"), ("Benutzerdefiniert", "custom"),
        ], self.original.get("delimiter_mode", "semicolon"), adaptive=True)
        self.widgets["delimiter_mode"] = delimiter
        custom = self._line("custom_delimiter")
        custom.setMaxLength(1)
        custom.setFixedWidth(48)
        custom.setAccessibleName("Benutzerdefiniertes Trennzeichen")
        for button in delimiter.findChildren(QRadioButton):
            button.setFixedHeight(FORM_CONTROL_HEIGHT)
        options_layout = delimiter.layout()
        custom_button = options_layout.takeAt(delimiter.findData("custom")).widget()
        custom_option = QWidget(delimiter)
        custom_layout = QHBoxLayout(custom_option)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        custom_layout.setSpacing(ROW_CONTROL_SPACING)
        custom_layout.addWidget(custom_button, 0, Qt.AlignmentFlag.AlignVCenter)
        custom_layout.addWidget(custom, 0, Qt.AlignmentFlag.AlignVCenter)
        options_layout.addWidget(custom_option)

        def sync_custom_delimiter() -> None:
            custom.setVisible(delimiter.currentData() == "custom")
            custom_option.updateGeometry()
            options_layout.invalidate()
            delimiter.updateGeometry()

        delimiter.currentIndexChanged.connect(sync_custom_delimiter)
        sync_custom_delimiter()
        format_form.addInlineRow("Trennzeichen:", delimiter)
        delimiter_label = format_form.labelForField(delimiter)
        delimiter_label.setFixedHeight(FORM_CONTROL_HEIGHT)
        delimiter_label.parentWidget().layout().setAlignment(delimiter_label, Qt.AlignmentFlag.AlignTop)
        format_labels = [format_form.labelForField(filename), format_form.labelForField(encoding), delimiter_label]
        label_width = max(label.sizeHint().width() for label in format_labels)
        for label in format_labels:
            label.setFixedWidth(label_width)
        format_form.addRow(self._check("include_header", "Ausgabe der Spaltennamen in der ersten Zeile", True, full_width=True))
        format_form.addRow(self._check("overwrite", "Überschreiben einer vorhandenen Datei", full_width=True))

        _, columns_form = self._form_group("Ausgabespalten")
        mode = InlineRadioChoice([("Alle Spalten", "all"), ("Ausgewählte Spalten", "selected")],
                                 "selected" if self.original.get("selected_columns") else "all")
        self.widgets["csv_table_columns_mode"] = mode
        columns_form.addRow(mode)
        columns = CheckableColumnEditor(self.original.get("selected_columns", []),
                                        self.original.get("selected_columns_order", []))
        self.widgets["selected_columns"] = columns
        columns_form.addRow(columns)
        mode.currentIndexChanged.connect(lambda _index: columns.setEnabled(mode.currentData() == "selected"))
        columns.setEnabled(mode.currentData() == "selected")

    def _build_deduplicate(self) -> None:
        self._add_dedup(force_enabled=True)



    def _build_data_join(self) -> None:
        _, relation = self._form_group("Verknüpfung")
        join_type = InlineRadioChoice(
            [
                ("Haupttabelle vollständig", "left"),
                ("Nur Treffer", "inner"),
                ("Hilfstabelle vollständig", "right"),
                ("Beide Tabellen vollständig", "outer"),
            ],
            self.original.get("join_type", "left"),
        )
        self.widgets["join_type"] = join_type
        relation.addRow("Verknüpfungsart:", join_type)

        _, key_form = self._form_group("Schlüssel")
        keys = JoinKeyTableEditor()
        key_rows = []
        for item in self.original.get("keys", []):
            left_trans = (item.get("left_transformations") or [""])[0]
            right_trans = (item.get("right_transformations") or [""])[0]
            key_rows.append([item.get("left_column", ""), item.get("right_column", ""), left_trans, right_trans])
        keys.set_rows(key_rows)
        keys.changed.connect(lambda: self.joinKeyStateChanged.emit(keys.has_complete_key()))
        keys.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        self.widgets["keys"] = keys
        key_form.addRow(keys)

        key_form.addRow(self._check(
            "trim_strings", "Entfernung von Rand-Leerzeichen in Schlüsseln", False,
        ))

        _, left_columns_form = self._form_group("Spalten aus der Haupttabelle")
        left_columns_mode = InlineRadioChoice(
            [("Alle Spalten", "all"), ("Ausgewählte Spalten", "selected")],
            self.original.get("left_columns_mode") or ("selected" if self.original.get("left_columns") else "all"),
        )
        self.widgets["left_columns_mode"] = left_columns_mode
        left_columns = CheckableColumnEditor(
            self.original.get("left_columns", []),
            self.original.get("left_columns_order", []),
        )
        self.widgets["left_columns"] = left_columns
        left_columns.setEnabled(str(left_columns_mode.currentData()) == "selected")
        left_columns_mode.currentIndexChanged.connect(
            lambda _index: left_columns.setEnabled(str(left_columns_mode.currentData()) == "selected")
        )
        left_columns_form.addRow("Auswahl:", left_columns_mode)
        left_columns_form.addRow(left_columns)

        _, columns_form = self._form_group("Spalten aus der Hilfstabelle")
        right_columns_mode = InlineRadioChoice(
            [("Alle Spalten", "all"), ("Ausgewählte Spalten", "selected")],
            self.original.get("right_columns_mode") or ("selected" if self.original.get("right_columns") else "all"),
        )
        self.widgets["right_columns_mode"] = right_columns_mode
        right_columns = CheckableColumnEditor(
            self.original.get("right_columns", []),
            self.original.get("right_columns_order", []),
        )
        self.widgets["right_columns"] = right_columns
        right_columns.setEnabled(str(right_columns_mode.currentData()) == "selected")
        right_columns_mode.currentIndexChanged.connect(
            lambda _index: right_columns.setEnabled(str(right_columns_mode.currentData()) == "selected")
        )
        multiple = InlineRadioChoice(
            [
                ("Alle Treffer", "expand"),
                ("Erster Treffer", "first"),
                ("Letzter Treffer", "last"),
                ("Abbruch bei mehreren Treffern", "error"),
            ],
            self.original.get("multiple_matches", "expand"),
        )
        self.widgets["multiple_matches"] = multiple
        columns_form.addRow("Auswahl:", right_columns_mode)
        columns_form.addRow(right_columns)
        if not str(self.original.get("right_suffix", "") or ""):
            self.original["right_suffix"] = "_right"
        right_suffix = self._line("right_suffix", "_right")
        conflict_action = InlineRadioChoice([("Suffix", "suffix"), ("Abbruch der Ausführung", "error")], self.original.get("name_conflict_action", "suffix"))
        self.widgets["name_conflict_action"] = conflict_action
        right_suffix.setEnabled(str(conflict_action.currentData()) == "suffix")
        conflict_action.currentIndexChanged.connect(lambda _index: right_suffix.setEnabled(str(conflict_action.currentData()) == "suffix"))
        right_suffix.setFixedWidth(220)
        conflict_action.insert_inline_widget_after(conflict_action.findData("suffix"), right_suffix)
        columns_form.addRow("Namenskonflikt:", conflict_action)
        columns_form.addRow("Mehrere Treffer:", multiple)

        _, control = self._form_group("Nicht zugeordnete Zeilen")
        save_unmatched = QCheckBox("Separate Ausgabe nicht zugeordneter Zeilen der Haupttabelle")
        save_unmatched.setChecked(bool(self.original.get("unmatched_output", "")))
        self.widgets["save_unmatched"] = save_unmatched
        save_right_unmatched = QCheckBox("Separate Ausgabe nicht zugeordneter Zeilen der Hilfstabelle")
        save_right_unmatched.setChecked(bool(self.original.get("right_unmatched_output", "")))
        self.widgets["save_right_unmatched"] = save_right_unmatched
        control.addRow(save_unmatched)
        control.addRow(save_right_unmatched)
        self._add_dedup()

    def _build_multi_source_consolidate(self) -> None:
        _, keys_form = self._form_group("Schlüsselzuordnung")
        keys = MultiSourceKeyEditor(self.original.get("keys", []))
        self.widgets["keys"] = keys
        keys.changed.connect(lambda: self.configurationStateChanged.emit(self.configuration_ready()))
        keys_form.addRow(keys)
        # Old scenarios with no setting retain their original output columns;
        # new scenarios receive merge_key_columns=True from STEP_TEMPLATES.
        keys_form.addRow(self._check(
            "merge_key_columns",
            "Schlüsselspalten im Ergebnis nur einmal ausgeben (Namen aus der ersten Tabelle)",
            False,
        ))
        source_names = self._check(
            "prefix_source_columns", "Alle Spalten mit Quellnamen ausgeben", False,
        )
        keys_form.addRow(source_names)
        if str(self.original.get("duplicate_key_action", "error") or "error").lower() in {"first", "last"}:
            legacy_note = QLabel(LEGACY_DUPLICATE_RECONFIGURE, self)
            legacy_note.setWordWrap(True)
            keys_form.addRow(legacy_note)

        _, treatment_form = self._form_group("Schlüsselvergleich")
        treatment = ConsolidationKeyTransformEditor(self.original, self)
        self.widgets["key_transformations"] = treatment
        treatment_form.addRow(treatment)

        values_section, values_form = self._form_group("Umgang mit Werten in gleichnamigen Spalten")
        conflict = InlineRadioChoice(
            [
                ("Erster nicht leerer Wert", "first"),
                ("Letzter nicht leerer Wert", "last"),
                ("Zusammenführung eindeutiger Werte", "join_unique"),
                ("Abbruch bei Wertekonflikt", "error"),
            ],
            self.original.get("value_conflict", "first"),
        )
        self.widgets["value_conflict"] = conflict
        values_form.addRow(conflict)

        separator_section, separator_form = self._form_group("Trennzeichen für zusammengeführte Werte")
        separator_mode = InlineRadioChoice(
            [("Zeilenumbruch", "linebreak"), ("Semikolon + Leerzeichen", "semicolon"),
             ("Komma + Leerzeichen", "comma"), ("Senkrechter Strich", "pipe"),
             ("Benutzerdefiniert", "custom")],
            self.original.get("separator_mode", "linebreak"),
        )
        self.widgets["separator_mode"] = separator_mode
        custom_separator = self._line("custom_separator", "Beispiel: / ")
        custom_separator.setFixedWidth(220)
        separator_mode.append_inline_widget(custom_separator)
        separator_form.addRow(separator_mode)

        def update_conflict_access(*_args) -> None:
            separated = source_names.isChecked()
            values_section.setEnabled(not separated)
            is_merging = not separated and str(conflict.currentData()) == "join_unique"
            separator_section.setEnabled(is_merging)
            custom_separator.setEnabled(is_merging and str(separator_mode.currentData()) == "custom")

        source_names.toggled.connect(update_conflict_access)
        conflict.currentIndexChanged.connect(update_conflict_access)
        separator_mode.currentIndexChanged.connect(update_conflict_access)
        update_conflict_access()

        _, result_form = self._form_group("Ergebnisumfang")
        scope = InlineRadioChoice(
            [("Schlüssel in mindestens einer Datenquelle vorhanden", "all"),
             ("Schlüssel in jeder Datenquelle vorhanden", "common")],
            self.original.get("key_scope", "all"),
        )
        self.widgets["key_scope"] = scope
        result_form.addRow(scope)

        _, proof = self._form_group("Quellennachweis")
        proof.addRow(self._check("add_source_proof_column", f"Quellennachweis als Zusatzspalte {service_column_name('Datenquellen')}", False))

    def _build_append_tables(self) -> None:
        # У короткой формы одна общая секция выглядит плотнее и сохраняет стандартные интервалы между строками.
        _, form = self._form_group("Zusammenführung")
        mode = InlineRadioChoice([("Streng", "strict"), ("Flexibel", "flexible")], self.original.get("column_structure_mode", "flexible"))
        self.widgets["column_structure_mode"] = mode
        form.addRow("Spaltenstruktur:", mode)
        form.addRow(self._check("add_source_table_column", f"Quellennachweis als Zusatzspalte {QUELLTABELLE}", False))
        empty_mode = InlineRadioChoice([("Überspringen leerer Tabellen", "skip"), ("Abbruch der Ausführung", "error")], self.original.get("empty_table_action", "skip"))
        self.widgets["empty_table_action"] = empty_mode
        form.addRow("Leere Tabellen:", empty_mode)







    def _build_csv_row_export(self) -> None:
        _, destination = self._form_group("Ausgabeverzeichnis")
        # Пользователь меняет имя, но не корневую папку результатов сценария.
        configured = str(self.original.get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY))
        # Префикс нарисован внутри поля, но не является редактируемым текстом.
        # Поэтому Backspace, Ctrl+A/Delete, вырезание и вставка не удаляют results\.
        subdir = configure_line_edit(ResultsSubdirectoryEdit(configured, self))
        subdir.setObjectName("csvOutputSubdirectory")
        subdir.setPlaceholderText("CSV-Export_{datetime}")
        subdir.setFixedHeight(FORM_CONTROL_HEIGHT)
        self.widgets["output_subdirectory"] = subdir
        destination.addInlineRow("Unterordner:", subdir)

        _, filenames = self._form_group("Dateinamen")
        filename = DeferredPopupComboBox(420)
        filename.addItem("Nicht ausgewählt", "")
        self.widgets["filename_column"] = filename
        filenames.addInlineRow("Dateiname aus Spalte:", filename)
        path_labels = [destination.labelForField(subdir), filenames.labelForField(filename)]
        label_width = max(label.sizeHint().width() for label in path_labels)
        for label in path_labels:
            label.setFixedWidth(label_width)
        conflict = InlineRadioChoice([
            ("Automatisch nummerieren", "number"),
            ("Vorhandene Datei überschreiben", "overwrite"),
            ("Bei Namenskonflikt abbrechen", "abort"),
        ], self.original.get("duplicate_names", "number"))
        self.widgets["duplicate_names"] = conflict
        filenames.addRow("Doppelte Namen:", conflict)

        _, cols = self._form_group("Zu exportierende Spalten")
        chosen = CheckableColumnEditor(
            self.original.get("selected_columns", []),
            self.original.get("selected_columns_order", []), show_row_numbers=True,
        )
        self.widgets["selected_columns"] = chosen
        cols.addRow(chosen)

        _, fmt = self._form_group("CSV-Format")
        # Общий порядок и подписи с импортом/объединением CSV. Экспорт всегда ручной.
        encoding = InlineRadioChoice(ENCODING_ITEMS[:1], "utf-8-sig")
        encoding.setObjectName("csvFixedEncoding")
        self.widgets["encoding"] = encoding
        fmt.addRow("Kodierung:", encoding)
        encoding.setEnabled(False)
        encoding_label = fmt.labelForField(encoding)
        if encoding_label is not None:
            encoding_label.setEnabled(False)

        previous_mode = str(self.original.get("delimiter_mode", "semicolon"))
        if previous_mode == "custom":
            previous_mode = {";": "semicolon", ",": "comma", "\t": "tab", "|": "pipe"}.get(
                str(self.original.get("custom_delimiter", "")), "semicolon"
            )
        delimiter = InlineRadioChoice(CSV_ROW_EXPORT_DELIMITER_ITEMS, previous_mode)
        self.widgets["delimiter_mode"] = delimiter
        fmt.addRow("Trennzeichen:", delimiter)

        quote = InlineRadioChoice(CSV_QUOTE_ITEMS, self.original.get("quote_character", '"'))
        self.widgets["quote_character"] = quote
        fmt.addRow("Anführungszeichen:", quote)

        header = InlineRadioChoice(SINGLE_HEADER_ITEMS[:1], "first_row")
        header.setObjectName("csvFixedHeader")
        self.widgets["header_mode"] = header
        fmt.addRow("Kopfzeile:", header)
        header.setEnabled(False)
        header_label = fmt.labelForField(header)
        if header_label is not None:
            header_label.setEnabled(False)

    def _build_excel_export(self) -> None:
        _, destination = self._form_group("Ausgabedatei")
        output_file = QLineEdit()
        output_file.setText(self.original.get("output_file_name", "ergebnis_{datetime}.xlsx") or "ergebnis_{datetime}.xlsx")
        output_file.setPlaceholderText("ergebnis_{datetime}.xlsx")
        output_file.setFixedHeight(FORM_CONTROL_HEIGHT)
        self.widgets["output_file_name"] = output_file
        destination.addRow(output_file)

        _, columns_form = self._form_group("Spalten je Tabelle")
        source_selector = DeferredPopupComboBox(420)
        source_selector.addItem("Nicht ausgewählt", "")
        selected = CheckableColumnEditor(show_row_numbers=True)
        rename = ExcelRenameTableEditor()
        missing = InlineRadioChoice([("Abbruch der Ausführung", "error"), ("Ignorieren fehlender Spalten", "ignore")], self.original.get("missing_column_action", "ignore"))
        self.widgets.update({
            "excel_source_selector": source_selector,
            "excel_selected_columns": selected,
            "excel_rename_columns": rename,
            "missing_column_action": missing,
        })
        source_selector.currentIndexChanged.connect(self._excel_source_changed)
        selected.table.itemChanged.connect(lambda _item: self._sync_excel_rename_options())
        columns_form.addRow(source_selector)
        columns_form.addRow("Zu exportierende Spalten:", selected)
        columns_form.addRow("Spaltenumbenennung:", rename)
        columns_form.addRow("Fehlende Spalten:", missing)

        _, run_info = self._form_group("SysInfo")
        run_info.addRow(self._check("include_run_info", "SysInfo-Blatt erstellen", True))
        _, existing = self._form_group("Vorhandene Datei")
        existing_mode = InlineRadioChoice([("Überschreiben der Datei", "overwrite"), ("Abbruch der Ausführung", "error")], "overwrite" if self.original.get("overwrite", False) else "error")
        self.widgets["existing_file_action"] = existing_mode
        existing.addRow(existing_mode)

    def _sync_excel_rename_options(self) -> None:
        if self.step_type != "excel_export":
            return
        selected = self.widgets.get("excel_selected_columns")
        rename = self.widgets.get("excel_rename_columns")
        if not isinstance(selected, CheckableColumnEditor) or not isinstance(rename, SimpleTableEditor):
            return
        rename.set_combo_options(0, selected.values())

    def _save_excel_source_config(self) -> None:
        if self.step_type != "excel_export" or not self._excel_current_input_name:
            return
        selected = self.widgets.get("excel_selected_columns")
        rename = self.widgets.get("excel_rename_columns")
        if not isinstance(selected, CheckableColumnEditor) or not isinstance(rename, SimpleTableEditor):
            return
        source = next(
            (item for item in self._excel_sources if str(item.get("input_name", "")) == self._excel_current_input_name),
            {},
        )
        if source and not (source.get("columns", []) or []):
            # Keep the saved choices if columns are temporarily unknown,
            # e.g. because the source file or network share is inaccessible.
            return
        self._excel_source_configs[self._excel_current_input_name] = {
            "reference": str(source.get("reference", "")).strip(),
            "selected_columns": selected.values(),
            "selected_columns_order": selected.order_values(),
            "rename_columns": {old: new for old, new in rename.rows() if old and new},
        }

    def _load_excel_source_config(self, input_name: str) -> None:
        selected = self.widgets.get("excel_selected_columns")
        rename = self.widgets.get("excel_rename_columns")
        if not isinstance(selected, CheckableColumnEditor) or not isinstance(rename, SimpleTableEditor):
            return
        source = next((item for item in self._excel_sources if str(item.get("input_name", "")) == input_name), {})
        reference = str(source.get("reference", "")).strip()
        columns = [str(value) for value in (source.get("columns", []) or [])]
        config = self._excel_source_configs.get(input_name, {})

        if str(config.get("reference", "")).strip() != reference:
            config = {
                "reference": reference,
                "selected_columns": list(columns),
                "selected_columns_order": list(columns),
                "rename_columns": {},
            }
            self._excel_source_configs[input_name] = config

        # Disappeared upstream columns must not remain checked or visible in Excel.
        # If the user had explicitly selected only deleted columns, preserve
        # the empty choice so validation asks for a new selection.
        available_set = set(columns)
        if not columns:
            # No selectable columns, but do not destroy stored selections
            # until an actual new schema can be established.
            selected.set_available_columns([], [], [])
            selected._set_all(Qt.CheckState.Unchecked)
            rename.set_rows([])
            self._excel_current_input_name = input_name
            self._sync_excel_rename_options()
            return
        selected_values = [str(value) for value in (config.get("selected_columns", []) or []) if str(value) in available_set]
        order_values = [str(value) for value in (config.get("selected_columns_order", []) or []) if str(value) in available_set]
        config["selected_columns"] = selected_values
        config["selected_columns_order"] = order_values
        renames = {str(key): str(value) for key, value in (config.get("rename_columns", {}) or {}).items() if str(key) in available_set}
        config["rename_columns"] = renames
        selected.set_available_columns(columns, selected_values, order_values or columns)
        # An explicit empty Excel selection is not an instruction to select all.
        if not selected_values:
            selected._set_all(Qt.CheckState.Unchecked)
        rename_rows = [[str(key), str(value)] for key, value in renames.items()]
        rename.set_rows(rename_rows)
        self._excel_current_input_name = input_name
        self._sync_excel_rename_options()

    def _excel_source_changed(self, *_args: Any) -> None:
        if self.step_type != "excel_export":
            return
        selector = self.widgets.get("excel_source_selector")
        if not isinstance(selector, QComboBox):
            return
        new_input_name = str(selector.currentData() or "").strip()
        if new_input_name == self._excel_current_input_name:
            return
        self._save_excel_source_config()
        self._load_excel_source_config(new_input_name)

    def _set_excel_sources(self, sources: list[dict[str, Any]]) -> None:
        if self.step_type != "excel_export":
            return
        selector = self.widgets.get("excel_source_selector")
        if not isinstance(selector, QComboBox):
            return
        self._save_excel_source_config()
        normalized = [
            dict(item) for item in sources
            if str(item.get("input_name", "")).strip() and str(item.get("reference", "")).strip()
        ]
        self._excel_sources = normalized

        original_sheets = [item for item in (self.original.get("sheets", []) or []) if isinstance(item, dict)]
        sheet_by_input = {str(item.get("input", "")): item for item in original_sheets}
        for source in normalized:
            input_name = str(source.get("input_name", "")).strip()
            reference = str(source.get("reference", "")).strip()
            columns = [str(value) for value in (source.get("columns", []) or [])]
            existing = self._excel_source_configs.get(input_name)
            if existing is not None:
                if str(existing.get("reference", "")).strip() == reference:
                    continue
                self._excel_source_configs[input_name] = {
                    "reference": reference,
                    "selected_columns": list(columns),
                    "selected_columns_order": list(columns),
                    "rename_columns": {},
                }
                continue
            seed = sheet_by_input.get(input_name, {})
            selected_columns, selected_order = initial_excel_source_columns(seed, columns)
            available = set(columns)
            self._excel_source_configs[input_name] = {
                "reference": reference,
                "selected_columns": [column for column in selected_columns if column in available] if columns else selected_columns,
                "selected_columns_order": [column for column in selected_order if column in available] if columns else selected_order,
                "rename_columns": {str(key): str(value) for key, value in (seed.get("rename_columns", {}) or {}).items() if not columns or str(key) in available},
            }

        current = self._excel_current_input_name
        available_inputs = {str(item.get("input_name", "")).strip() for item in normalized}
        if current not in available_inputs:
            current = str(normalized[0].get("input_name", "")).strip() if normalized else ""

        selector.blockSignals(True)
        selector.clear()
        if not normalized:
            selector.addItem("Nicht ausgewählt", "")
        else:
            for source in normalized:
                input_name = str(source.get("input_name", "")).strip()
                selector.addItem(str(source.get("label", source.get("reference", ""))), input_name)
        index = selector.findData(current)
        selector.setCurrentIndex(max(0, index))
        selector.blockSignals(False)
        self._excel_current_input_name = ""
        self._load_excel_source_config(current)

    def excel_source_configs(self) -> dict[str, dict[str, Any]]:
        self._save_excel_source_config()
        return copy.deepcopy(self._excel_source_configs)

    def _build(self) -> None:
        builder = getattr(self, f"_build_{self.step_type}", None)
        if builder is None:
            fallback = QLabel("Für diesen Aufgabentyp ist kein Formular verfügbar")
            self._append_flow_block("Einstellungen", fallback)
            return
        builder()

    def set_available_columns(
        self,
        columns: list[str],
        right_columns: list[str] | None = None,
        multi_source_sources: list[dict[str, Any]] | None = None,
        calculation_sources: list[dict[str, Any]] | None = None,
        excel_sources: list[dict[str, Any]] | None = None,
        *,
        logical_types: dict[str, str] | None = None,
        display_formats: dict[str, str] | None = None,
    ) -> None:
        multi_signature = tuple(
            (
                str(item.get("input_name", "")),
                str(item.get("reference", "")),
                tuple(str(value) for value in (item.get("columns", []) or [])),
            )
            for item in (multi_source_sources or [])
        )
        calculation_signature = tuple(
            (
                str(item.get("reference", "")),
                str(item.get("label", "")),
                tuple(str(value) for value in (item.get("columns", []) or [])),
            )
            for item in (calculation_sources or [])
        )
        excel_signature = tuple(
            (
                str(item.get("input_name", "")),
                str(item.get("reference", "")),
                tuple(str(value) for value in (item.get("columns", []) or [])),
            )
            for item in (excel_sources or [])
        )
        signature = (
            tuple(str(value) for value in columns),
            tuple(str(value) for value in (right_columns or [])),
            multi_signature,
            calculation_signature,
            excel_signature,
            tuple(sorted((logical_types or {}).items())),
            tuple(sorted((display_formats or {}).items())),
        )
        if signature == self._available_columns_signature:
            return
        self._available_columns_signature = signature
        if self.step_type == "extract_text_parts":
            self.widgets["extractions"].set_columns(columns)
        if self.step_type == "filter_rows":
            self.widgets["conditions"].set_column_metadata(logical_types or {}, display_formats or {})
        self._calculation_sources = [dict(item) for item in (calculation_sources or [])]
        for key in ("selected_columns", "columns", "group_by"):
            if key == "selected_columns" and self.step_type in {"csv_load", "excel_load", "mdb_load", "csv_merge"}:
                continue
            widget = self.widgets.get(key)
            if isinstance(widget, CheckableColumnEditor):
                widget.set_available_columns(columns)
        multi_key_selector = self.widgets.get("keys")
        if isinstance(multi_key_selector, MultiSourceKeyEditor):
            multi_key_selector.set_sources(multi_source_sources or [])
        dedup = self.widgets.get("deduplication")
        if isinstance(dedup, DeduplicationEditor):
            dedup.set_available_columns(columns)
        left_selector = self.widgets.get("left_columns")
        if isinstance(left_selector, CheckableColumnEditor):
            left_selector.set_available_columns(columns)
        right_selector = self.widgets.get("right_columns")
        if isinstance(right_selector, CheckableColumnEditor):
            right_selector.set_available_columns(right_columns or [])

        table_column_map: dict[str, list[int]] = {}
        if self.step_type == "excel_export":
            self._set_excel_sources(excel_sources or [])
        if self.step_type == "concat_column_values":
            table_column_map["concat_sources"] = [0]
        elif self.step_type == "convert_data_type":
            table_column_map["rules"] = [0]
        elif self.step_type == "replace_column_values":
            table_column_map["rules"] = [0]
        elif self.step_type == "filter_rows":
            table_column_map["conditions"] = [0]
        elif self.step_type == "data_audit":
            table_column_map["rules"] = [0]
        elif self.step_type == "sort_rows":
            table_column_map["columns"] = [0]
        elif self.step_type == "table_group":
            table_column_map["group_columns"] = [0]
            table_column_map["aggregations"] = [1]
        for key, table_columns in table_column_map.items():
            table = self.widgets.get(key)
            if isinstance(table, SimpleTableEditor):
                for table_column in table_columns:
                    table.set_combo_options(table_column, columns)

        if self.step_type == "csv_row_export":
            filename = self.widgets.get("filename_column")
            if isinstance(filename, QComboBox):
                previous = str(filename.currentData() or self.original.get("filename_column", ""))
                filename.blockSignals(True)
                filename.clear()
                filename.addItem("Nicht ausgewählt", "")
                for column in columns:
                    filename.addItem(column, column)
                if previous in columns:
                    set_combo(filename, previous)
                filename.blockSignals(False)

        path_column = self.widgets.get("path_column")
        if isinstance(path_column, QComboBox):
            previous = str(path_column.currentData() or "")
            path_column.blockSignals(True)
            path_column.clear()
            path_column.addItem(self._automatic_path_column_label, "")
            for column in columns:
                path_column.addItem(column, column)
            if previous and previous not in columns:
                path_column.addItem(f"{previous} (nicht verfügbar)", previous)
            path_column.setCurrentIndex(max(0, path_column.findData(previous)))
            path_column.blockSignals(False)

        if self.step_type == "calculated_or_conditional_column":
            calculation_editor = self.widgets.get("calculations")
            if isinstance(calculation_editor, CalculatedColumnsEditor):
                calculation_editor.set_columns(columns)

        if self.step_type == "data_join":
            keys = self.widgets.get("keys")
            if isinstance(keys, SimpleTableEditor):
                keys.set_combo_options(0, columns)
                keys.set_combo_options(1, right_columns or [])



    def has_complete_join_key(self) -> bool:
        if self.step_type != "data_join":
            return True
        editor = self.widgets.get("keys")
        return isinstance(editor, JoinKeyTableEditor) and editor.has_complete_key()

    def configuration_ready(self) -> bool:
        """Return whether required settings are complete."""
        if self.step_type == "pdf_page_count":
            return not pdf_page_checks_error(self.value())
        if self.step_type == "extract_text_parts":
            return self.widgets["extractions"].is_complete()
        if self.step_type == "data_audit":
            editor = self.widgets.get("rules")
            result_column = self.widgets.get("result_column")
            if not isinstance(editor, DataAuditRulesEditor) or not isinstance(result_column, QLineEdit):
                return False
            settings = {"result_column": result_column.text(), "rules": editor.definitions()}
            return editor.is_complete() and not validate_audit_settings(settings)
        if self.step_type == "table_group":
            from app.tasks.table_aggregation_runtime import table_group_options

            try:
                table_group_options(self.value())
            except ValueError:
                return False
        if self.step_type == "concat_column_values":
            editor = self.widgets.get("concat_sources")
            selected = [row[0] for row in editor.rows()] if isinstance(editor, SimpleTableEditor) else []
            target = self.widgets.get("target_column")
            destination = target.text().strip() if isinstance(target, QLineEdit) else ""
            return len(selected) >= 2 and len(set(selected)) == len(selected) and bool(destination) and destination not in selected
        if self.step_type in {"replace_column_values", "filter_rows", "convert_data_type", "sort_rows"}:
            key = "conditions" if self.step_type == "filter_rows" else ("columns" if self.step_type == "sort_rows" else "rules")
            editor = self.widgets.get(key)
            if isinstance(editor, InlineChoiceTableEditor):
                return editor.is_complete()
        if self.step_type == "data_join":
            editor = self.widgets.get("keys")
            if isinstance(editor, JoinKeyTableEditor):
                return editor.has_complete_key() and not editor.has_incomplete_required_rows()
        if self.step_type == "multi_source_consolidate":
            editor = self.widgets.get("keys")
            if isinstance(editor, MultiSourceKeyEditor):
                return editor.is_complete()
        return True

    def value(self) -> dict[str, Any]:
        result = copy.deepcopy(STEP_TEMPLATES[self.step_type])
        result.update(copy.deepcopy(self.original))
        for key, widget in self.widgets.items():
            if key in {"excel_source_selector", "excel_selected_columns", "excel_rename_columns"}:
                continue
            if key == "deduplication":
                result[key] = widget.value()
            elif key == "excluded_paths" and isinstance(widget, ExcludedPathsEditor):
                result[key] = widget.definitions()
            elif key == "extension_filter" and isinstance(widget, ExtensionFilterEditor):
                include_extensions, exclude_extensions = widget.values()
                result["include_extensions"] = include_extensions
                result["exclude_extensions"] = exclude_extensions
            elif isinstance(widget, MultiSourceKeyEditor):
                result[key] = widget.value()
            elif isinstance(widget, ConsolidationKeyTransformEditor):
                result[key] = widget.values()
            elif isinstance(widget, PathPicker):
                result[key] = widget.text()
            elif isinstance(widget, MultiFileEditor):
                result[key] = widget.values()
            elif isinstance(widget, CheckableColumnEditor):
                result[key] = widget.values()
                result[f"{key}_order"] = widget.order_values()
            elif isinstance(widget, StringListEditor):
                result[key] = widget.values()
            elif isinstance(widget, MaskChipEditor):
                result[key] = widget.text()
            elif isinstance(widget, ResultsSubdirectoryEdit):
                result[key] = widget.subdirectory_name().strip()
            elif isinstance(widget, QLineEdit):
                preserve_spaces = self._literal_line_parameter(key)
                result[key] = (widget.text() if preserve_spaces
                               else widget.text().strip())
            elif isinstance(widget, QPlainTextEdit):
                result[key] = "" if key == "ocr_search_terms" and not widget.isEnabledTo(self) else widget.toPlainText()
            elif isinstance(widget, QCheckBox):
                result[key] = widget.isChecked()
            elif key == "ocr_text_mode" and isinstance(widget, PdfDepthSlider):
                result.pop("ocr_document_profile", None)
                if not self._ocr_raster_selected():
                    result[key] = "native"
                elif widget.value() == widget.maximum():
                    result[key] = "always"
                else:
                    result[key] = "auto"
                    result["ocr_document_profile"] = OCR_DOCUMENT_PROFILES[widget.value() - 1]
            elif isinstance(widget, QSlider):
                result[key] = widget.value()
            elif key == "pdf_page_format_tolerance_cm" and isinstance(widget, QSpinBox):
                original_cm = page_format_tolerance_cm(self.original.get(key))
                value_mm = widget.value()
                result[key] = original_cm if value_mm == round(original_cm * 10) else value_mm / 10
            elif isinstance(widget, QSpinBox):
                result[key] = None if widget.minimum() < 0 and widget.value() < 0 else widget.value()
            elif isinstance(widget, QDoubleSpinBox):
                result[key] = None if widget.minimum() < 0 and widget.value() < 0 else widget.value()
            elif isinstance(widget, (QComboBox, InlineRadioChoice, WrappedRadioChoice)):
                result[key] = widget.currentData() if widget.currentData() is not None else widget.currentText()

        if self.step_type in {"file_list", "zip_content"}:
            result["include_hidden_files"] = True

        if self.step_type == "csv_row_export":
            # CSV output always lives in the scenario's results directory.
            # Discard previously saved external paths when editing an old task.
            result.pop("destination_directory", None)
            result.pop("custom_delimiter", None)
            # Не бросать исключение из textChanged/value: сохранение отдельно валидирует имя.
            try:
                result["output_subdirectory"] = normalize_csv_subdirectory(result["output_subdirectory"])
            except ValueError:
                pass
            result["encoding"] = "utf-8-sig"
            result["header_mode"] = "first_row"

        if self.step_type in {"file_list", "zip_content", "csv_merge"}:
            if result.pop("save_excluded_output", False):
                result["excluded_output"] = str(result.get("excluded_output", "") or "").strip() or "__AUTO__"
            else:
                result["excluded_output"] = ""

        if self.step_type == "pdf_barcode_scan":
            # Older scenarios may still contain this setting; the automatic 200/300-dpi
            # process is now used for every barcode scan.
            result.pop("scan_quality", None)

        if self.step_type == "ocr_text_search":
            result["ocr_engine"] = "windows"
            result.pop("ocr_language", None)
            result.pop("ocr_include_page_text", None)

        if self.step_type == "table_group":
            result["group_columns"] = [row[0] for row in self.widgets["group_columns"].rows() if row[0]]
            result["aggregations"] = [
                {"operation": operation, "column": column if operation != "count_rows" else "", "output": output}
                for operation, column, output in self.widgets["aggregations"].rows()
            ]
        if self.step_type == "csv_table_export":
            if result.pop("csv_table_columns_mode", "all") == "all":
                result["selected_columns"] = []
                result.pop("selected_columns_order", None)

        if self.step_type in {"csv_load", "csv_merge"}:
            result["header_mode"] = normalize_csv_header_mode(
                result.get("header_mode", "each_file" if self.step_type == "csv_merge" else "first_row"),
                multiple_files=self.step_type == "csv_merge",
            )
            # Obsolete text input is never written into a newly saved task.
            # The execution path still accepts legacy separators in untouched scenarios.
            result.pop("delimiter_custom", None)

        if self.step_type == "file_list":
            for obsolete_key in (
                "minimum_size_value", "minimum_size_unit", "maximum_size_value", "maximum_size_unit",
                "minimum_size_bytes", "maximum_size_bytes",
            ):
                result.pop(obsolete_key, None)

        if self.step_type == "excel_load":
            result["all_sheets"] = str(result.pop("sheet_mode", "single")) == "all"

        if self.step_type == "csv_merge":
            result["include_new_columns"] = True

        if self.step_type == "filter_rows":
            result["keep_matches"] = str(result.pop("filter_result_mode", "keep")) == "keep"
            result["case_sensitive"] = str(result.pop("filter_case_mode", "insensitive")) == "sensitive"

        if self.step_type == "sort_rows":
            result["case_sensitive"] = str(result.pop("sort_case_mode", "insensitive")) == "sensitive"

        if self.step_type == "multi_source_consolidate":
            # Old first/last duplicate rules must not keep silently deleting rows.
            # Saving the edited task acknowledges their removal; duplicates will
            # subsequently be rejected by the dedicated runtime validation.
            result.pop("key_transformation", None)
            result.pop("duplicate_key_action", None)

        if self.step_type == "replace_column_values":
            result["case_sensitive"] = str(result.pop("replacement_case_mode", "sensitive")) == "sensitive"

        if self.step_type == "excel_export":
            result["overwrite"] = str(result.pop("existing_file_action", "error")) == "overwrite"
            for internal_key in ("freeze_header", "auto_filter", "auto_width", "wrap_text"):
                result.pop(internal_key, None)

        if self.step_type == "calculated_or_conditional_column":
            editor = self.widgets.get("calculations")
            result["calculations"] = editor.definitions() if isinstance(editor, CalculatedColumnsEditor) else []
            result.pop("columns", None)


        elif self.step_type == "extract_text_parts":
            result["extractions"] = self.widgets["extractions"].definitions()
            if result.get("error_mode") != "fixed":
                result["fixed_value"] = ""

        elif self.step_type == "concat_column_values":
            editor = self.widgets.get("concat_sources")
            result["columns"] = [row[0] for row in editor.rows() if row[0]] if isinstance(editor, SimpleTableEditor) else []

        elif self.step_type == "replace_column_values":
            result["rules"] = [
                {
                    "column": column,
                    "match_mode": match_mode or "whole",
                    "old_value": old_value,
                    "new_value": new_value,
                    "target_column": target_column,
                }
                for column, match_mode, old_value, new_value, target_column in self.widgets["rules"].rows()
                if column
            ]

        elif self.step_type == "convert_data_type":
            for format_key, custom_key in (
                ("source_date_format", "source_date_format_custom"),
                ("target_date_format", "target_date_format_custom"),
                ("source_time_format", "source_time_format_custom"),
                ("target_time_format", "target_time_format_custom"),
            ):
                if str(result.get(format_key, "")) == "__custom__":
                    custom_format = str(result.get(custom_key, "") or "")
                    if not custom_format.strip():
                        raise ValueError("Für Benutzerdefiniert muss eine Datums-/Zeitmaske angegeben werden")
                    result[format_key] = custom_format
            grouped: dict[str, dict[str, Any]] = {}
            for column, operation in self.widgets["rules"].rows():
                if column and operation:
                    grouped[column] = {"column": column, "operations": [operation]}
            result["rules"] = list(grouped.values())
            if str(result.get("conversion_error_mode", "error") or "error") == "separate":
                result["conversion_error_output"] = str(result.get("conversion_error_output", "") or "").strip() or "__AUTO__"
            else:
                result["conversion_error_output"] = ""

        elif self.step_type == "filter_rows":
            # The filter editor owns typed JSON lists; no string repr or
            # delimiter parsing is applied to their literal members on save.
            result["conditions"] = self.widgets["conditions"].definitions()

        elif self.step_type == "data_audit":
            editor = self.widgets.get("rules")
            result["rules"] = editor.definitions() if isinstance(editor, DataAuditRulesEditor) else []

        elif self.step_type == "sort_rows":
            result["columns"] = [
                {"column": column, "ascending": direction == "asc"}
                for column, direction in self.widgets["columns"].rows() if column
            ]

        elif self.step_type == "data_join":
            keys = []
            for left, right, left_transform, right_transform in self.widgets["keys"].rows():
                if not left or not right:
                    continue
                keys.append({
                    "left_column": left,
                    "right_column": right,
                    "left_transformations": [left_transform] if left_transform else [],
                    "right_transformations": [right_transform] if right_transform else [],
                })
            result["keys"] = keys
            result["unmatched_output"] = "__AUTO__" if result.pop("save_unmatched", False) else ""
            result["right_unmatched_output"] = "__AUTO__" if result.pop("save_right_unmatched", False) else ""

        elif self.step_type == "xml_read":
            missing_mode = str(result.get("missing_value_mode", "empty") or "empty")
            result["missing_value"] = {
                "empty": "", "kein_wert": "kein Wert", "unbekannt": "unbekannt",
                "custom": str(result.get("missing_value_custom", "") or ""),
            }.get(missing_mode, "")
            result["discovered_xml_paths"] = list(self.original.get("discovered_xml_paths", []))
            contract = self.original.get("xml_structure_contract")
            if isinstance(contract, dict):
                result["xml_structure_contract"] = copy.deepcopy(contract)
            else:
                result.pop("xml_structure_contract", None)
            result["rejected_output"] = result.get("rejected_output") or "__AUTO__"
            result.pop("mappings", None)

        viewer = self.widgets.get("discovered_columns_viewer")
        if isinstance(viewer, DiscoveredColumnViewer) and viewer.values():
            self._discovered_columns = viewer.values()

        if self.step_type in {"csv_load", "excel_load", "csv_merge"} and str(result.get("header_mode", "")).lower() in {"no_header", "none", "no"}:
            if "selected_columns" in result:
                result["selected_columns"] = []
            result.pop("discovered_columns", None)
            custom_columns = normalize_column_names(result.get("custom_columns", []))
            result["automatic_columns"] = [] if custom_columns else (
                list(self._discovered_columns) or normalize_source_column_names(self.original.get("automatic_columns", []))
            )
        elif self._discovered_columns and self.step_type != "xml_read":
            result["discovered_columns"] = list(self._discovered_columns)
            result.pop("automatic_columns", None)

        if self.step_type == "mdb_load":
            result["discovered_tables"] = copy.deepcopy(self._mdb_tables)
        if self.step_type in {"csv_load", "excel_load"}:
            result.pop("skip_rows", None)

        for obsolete_key in ("name_mask", "archive_mask", "member_name_mask", "file_mask", "add_source_relative_path_column"):
            result.pop(obsolete_key, None)
        if self.step_type == "csv_merge":
            result.pop("structure_sample_size", None)
            result.pop("structure_scan_mode", None)

        return result


class MultiSourceInputsEditor(QWidget):
    changed = Signal()

    def __init__(self, available_outputs: list[dict[str, str]], inputs: dict[str, str], parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([TERMS["data_source"], TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(self.table, 1, 4, button_size=TABLE_ACTION_BUTTON_SIZE, spacing=TABLE_ACTION_SPACING, icon_pixels=TABLE_ACTION_ICON_SIZE)
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 1)
        add_resizable_view(layout, self.table, stretch=1)

        self.available_outputs = [
            (str(item.get("label", item.get("value", ""))), str(item.get("value", "")))
            for item in available_outputs
            if str(item.get("value", ""))
        ]
        self._append_add_row()
        configured = [str(value) for value in inputs.values() if str(value).strip()]
        if configured:
            for reference in configured:
                self.add_row(reference, emit=False)
        self._refresh_actions()
        self._refresh_add_button_state()

    def _data_row_count(self) -> int:
        return max(0, self.table.rowCount() - 1)

    @staticmethod
    def _control_host(control: QWidget) -> QWidget:
        host = QWidget()
        host_layout = QHBoxLayout(host)
        host_layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        host_layout.setSpacing(0)
        host_layout.addWidget(control)
        return host

    def _reference_label(self, reference: str) -> str:
        selected = str(reference or "").strip()
        if not selected:
            return "Nicht ausgewählt"
        for label, value in self.available_outputs:
            if value == selected:
                return label
        return f"{selected} (nicht verfügbar)"

    def _reference_item(self, reference: str) -> QTableWidgetItem:
        selected = str(reference or "").strip()
        return _readonly_table_item(self._reference_label(selected), selected)

    def _reference_combo_at(self, row: int) -> QComboBox | None:
        host = self.table.cellWidget(row, 0)
        if isinstance(host, QComboBox):
            return host
        if isinstance(host, QWidget):
            return host.findChild(QComboBox)
        return None

    def _reference_at(self, row: int) -> str:
        combo = self._reference_combo_at(row)
        if combo is not None:
            return str(combo.currentData() or "").strip()
        item = self.table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "").strip() if item is not None else ""

    def _row_for_control(self, control: QWidget) -> int:
        for row in range(self._data_row_count()):
            host = self.table.cellWidget(row, 0)
            if host is control:
                return row
            if isinstance(host, QWidget) and (control.isAncestorOf(host) or host.isAncestorOf(control)):
                return row
        return -1

    def _reference_changed(self, *_args: Any) -> None:
        control = self.sender()
        if not isinstance(control, QComboBox):
            return
        row = self._row_for_control(control)
        if row < 0:
            return
        reference = str(control.currentData() or "").strip()
        item = self.table.item(row, 0)
        if item is None:
            item = self._reference_item(reference)
            self.table.setItem(row, 0, item)
        else:
            item.setText(self._reference_label(reference))
            item.setData(Qt.ItemDataRole.UserRole, reference)
        self._refresh_add_button_state()
        self.changed.emit()

    def _install_reference_combo(self, row: int, reference: str) -> None:
        combo = DeferredPopupComboBox(420, self.table)
        combo.setEditable(False)
        combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.addItem("Nicht ausgewählt", "")
        for label, value in self.available_outputs:
            combo.addItem(label, value)
        selected = str(reference or "").strip()
        index = combo.findData(selected)
        if selected and index < 0:
            combo.addItem(f"{selected} (nicht verfügbar)", selected)
            index = combo.findData(selected)
        combo.setCurrentIndex(max(0, index))
        combo.currentIndexChanged.connect(self._reference_changed)
        self.table.setCellWidget(row, 0, self._control_host(combo))
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_inline_row)

    def has_incomplete_rows(self) -> bool:
        return any(not self._reference_at(row) for row in range(self._data_row_count()))

    def _can_add_row(self) -> bool:
        return bool(self.available_outputs) and not self.has_incomplete_rows()

    def _refresh_add_button_state(self) -> None:
        _set_full_width_add_enabled(self.table, self._can_add_row())

    def _set_action_cell(self, row: int) -> None:
        count = self._data_row_count()
        self.table.setCellWidget(
            row,
            1,
            _table_action_cell(
                edit=lambda _checked=False, r=row: self._edit_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self._data_row_count()):
            self._set_action_cell(row)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, self.table.columnCount() - 1, icon_pixels=TABLE_ACTION_ICON_SIZE)
        self._refresh_add_button_state()

    def _add_inline_row(self) -> None:
        if not self._can_add_row():
            return
        self.add_row("")
        row = self._data_row_count() - 1
        combo = self._reference_combo_at(row)
        if combo is not None:
            self.table.setCurrentCell(row, 0)
            self.table.selectRow(row)
            combo.setFocus(Qt.FocusReason.OtherFocusReason)
            combo.showPopup()

    def add_row(self, reference: str, *, emit: bool = True) -> None:
        row = self._data_row_count()
        self.table.insertRow(row)
        self.table.setItem(row, 0, self._reference_item(reference))
        self._install_reference_combo(row, reference)
        self._set_action_cell(row)
        self._refresh_actions()
        if emit:
            self.changed.emit()

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        combo = self._reference_combo_at(row)
        if combo is None:
            self._install_reference_combo(row, self._reference_at(row))
            combo = self._reference_combo_at(row)
        if combo is not None:
            self.table.setCurrentCell(row, 0)
            self.table.selectRow(row)
            combo.setFocus(Qt.FocusReason.OtherFocusReason)
            combo.showPopup()

    def _remove_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.removeRow(row)
        self._refresh_actions()
        self.changed.emit()

    def _move_row(self, row: int, direction: int) -> None:
        target = row + int(direction)
        count = self._data_row_count()
        if row < 0 or target < 0 or row >= count or target >= count:
            return
        current_value = self._reference_at(row)
        target_value = self._reference_at(target)
        self.table.removeCellWidget(row, 0)
        self.table.removeCellWidget(target, 0)
        self.table.setItem(row, 0, self._reference_item(target_value))
        self.table.setItem(target, 0, self._reference_item(current_value))
        self._install_reference_combo(row, target_value)
        self._install_reference_combo(target, current_value)
        self.table.setCurrentCell(target, 0)
        self.table.selectRow(target)
        self._refresh_actions()
        self.changed.emit()

    def set_default_reference(self, reference: str) -> None:
        if not reference:
            return
        existing = self.values()
        if reference in existing:
            return
        for row in range(self._data_row_count()):
            if not self._reference_at(row):
                combo = self._reference_combo_at(row)
                if combo is not None:
                    index = combo.findData(reference)
                    if index < 0:
                        combo.addItem(f"{reference} (nicht verfügbar)", reference)
                        index = combo.findData(reference)
                    combo.setCurrentIndex(max(0, index))
                else:
                    self.table.setItem(row, 0, self._reference_item(reference))
                    self._install_reference_combo(row, reference)
                    self.changed.emit()
                return
        self.add_row(reference)

    def values(self) -> list[str]:
        result: list[str] = []
        for row in range(self._data_row_count()):
            reference = self._reference_at(row)
            if reference:
                result.append(reference)
        return result

    def value(self) -> dict[str, str]:
        return {f"source_{index}": reference for index, reference in enumerate(self.values(), start=1)}


class ExportInputsEditor(QWidget):
    changed = Signal()
    _INPUT_NAME_ROLE = int(Qt.ItemDataRole.UserRole) + 1

    def __init__(self, available_outputs: list[dict[str, str]], inputs: dict[str, str], settings: dict[str, Any], parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([TERMS["export_table"], "Name des Tabellenblatts", TABLE_ACTIONS_HEADER])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_task_table_row_numbers(self.table)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(
            self.table,
            2,
            4,
            button_size=TABLE_ACTION_BUTTON_SIZE,
            spacing=TABLE_ACTION_SPACING,
            icon_pixels=TABLE_ACTION_ICON_SIZE,
        )
        set_editable_list_minimum_rows(self.table, EDITABLE_LIST_VISIBLE_ROWS + 1)
        add_resizable_view(layout, self.table, stretch=1)

        self.available_output_items = [
            dict(item) for item in available_outputs if str(item.get("value", ""))
        ]
        self.available_outputs = [
            (str(item.get("label", item.get("value", ""))), str(item.get("value", "")))
            for item in self.available_output_items
        ]
        self._output_item_by_value = {
            str(item.get("value", "")): item for item in self.available_output_items
        }
        self._append_add_row()

        configured = settings.get("sheets", [])
        if configured:
            for item in configured:
                input_name = str(item.get("input", "source"))
                self.add_row(
                    str(inputs.get(input_name, "")),
                    str(item.get("sheet_name", input_name)),
                    input_name=input_name,
                    emit=False,
                )
        elif inputs:
            for input_name, reference in inputs.items():
                self.add_row(
                    str(reference),
                    str(settings.get("sheet_name", input_name if input_name != "source" else "Ergebnis")),
                    input_name=str(input_name),
                    emit=False,
                )
        self._refresh_actions()
        self._refresh_add_button_state()

    def _data_row_count(self) -> int:
        return max(0, self.table.rowCount() - 1)

    @staticmethod
    def _control_host(control: QWidget) -> QWidget:
        host = QWidget()
        host_layout = QHBoxLayout(host)
        host_layout.setContentsMargins(
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
            TABLE_CONTROL_VERTICAL_MARGIN,
        )
        host_layout.setSpacing(0)
        host_layout.addWidget(control)
        return host

    def _reference_label(self, reference: str) -> str:
        selected = str(reference or "").strip()
        if not selected:
            return "Nicht ausgewählt"
        for label, value in self.available_outputs:
            if value == selected:
                return label
        return f"{selected} (nicht verfügbar)"

    def _reference_item(self, reference: str, input_name: str = "") -> QTableWidgetItem:
        selected = str(reference or "").strip()
        item = _readonly_table_item(self._reference_label(selected), selected)
        if input_name:
            item.setData(self._INPUT_NAME_ROLE, str(input_name))
        return item

    def _reference_combo_at(self, row: int) -> QComboBox | None:
        host = self.table.cellWidget(row, 0)
        if isinstance(host, QComboBox):
            return host
        if isinstance(host, QWidget):
            return host.findChild(QComboBox)
        return None

    def _sheet_editor_at(self, row: int) -> QLineEdit | None:
        host = self.table.cellWidget(row, 1)
        if isinstance(host, QLineEdit):
            return host
        if isinstance(host, QWidget):
            return host.findChild(QLineEdit)
        return None

    def _reference_at(self, row: int) -> str:
        combo = self._reference_combo_at(row)
        if combo is not None:
            return str(combo.currentData() or "").strip()
        item = self.table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "").strip() if item is not None else ""

    def _sheet_name_at(self, row: int) -> str:
        editor = self._sheet_editor_at(row)
        if editor is not None:
            return editor.text().strip()
        item = self.table.item(row, 1)
        return item.text().strip() if item is not None else ""

    def _input_name_at(self, row: int) -> str:
        item = self.table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(self._INPUT_NAME_ROLE) or "").strip()

    def _next_input_name(self) -> str:
        used = {self._input_name_at(row) for row in range(self._data_row_count())}
        if "source" not in used:
            return "source"
        index = 2
        while f"sheet_{index}" in used:
            index += 1
        return f"sheet_{index}"

    def _unique_sheet_name_for_row(self, name: str, *, exclude_row: int | None = None) -> str:
        used: set[str] = set()
        for row in range(self._data_row_count()):
            if exclude_row is not None and row == exclude_row:
                continue
            existing = self._sheet_name_at(row)
            if existing:
                unique_excel_sheet_name(existing, used)
        return unique_excel_sheet_name(name or "Ergebnis", used)

    def _group_values(self, reference: str) -> list[str]:
        selected = str(reference or "").strip()
        return [selected] if selected else []

    def _suggested_sheet_name(self, reference: str, fallback: str = "Ergebnis") -> str:
        item = self._output_item_by_value.get(str(reference or "").strip(), {})
        return str(item.get("suggested_sheet_name", "")).strip() or fallback

    def _existing_references(self) -> set[str]:
        return {
            reference
            for row in range(self._data_row_count())
            if (reference := self._reference_at(row))
        }

    def _row_for_control(self, control: QWidget, column: int) -> int:
        for row in range(self._data_row_count()):
            host = self.table.cellWidget(row, column)
            if host is control:
                return row
            if isinstance(host, QWidget) and control.isAncestorOf(host):
                return row
            if isinstance(host, QWidget) and host.isAncestorOf(control):
                return row
        return -1

    def _reference_changed(self, *_args: Any) -> None:
        control = self.sender()
        if not isinstance(control, QComboBox):
            return
        row = self._row_for_control(control, 0)
        if row < 0:
            return
        reference = str(control.currentData() or "").strip()
        item = self.table.item(row, 0)
        if item is None:
            item = self._reference_item(reference, self._input_name_at(row))
            self.table.setItem(row, 0, item)
        item.setText(self._reference_label(reference))
        item.setData(Qt.ItemDataRole.UserRole, reference)
        self._refresh_add_button_state()
        self.changed.emit()

    def _sheet_name_finished(self) -> None:
        control = self.sender()
        if not isinstance(control, QLineEdit):
            return
        row = self._row_for_control(control, 1)
        if row < 0:
            return
        normalized = self._unique_sheet_name_for_row(control.text() or "Ergebnis", exclude_row=row)
        if control.text() != normalized:
            control.setText(normalized)
        item = self.table.item(row, 1)
        if item is None:
            item = _readonly_table_item(normalized)
            self.table.setItem(row, 1, item)
        else:
            item.setText(normalized)
        self.changed.emit()

    def _install_reference_combo(self, row: int, reference: str) -> None:
        combo = DeferredPopupComboBox(420, self.table)
        combo.setEditable(False)
        combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.addItem("Nicht ausgewählt", "")
        for label, value in self.available_outputs:
            combo.addItem(label, value)
        selected = str(reference or "").strip()
        index = combo.findData(selected)
        if selected and index < 0:
            combo.addItem(f"{selected} (nicht verfügbar)", selected)
            index = combo.findData(selected)
        combo.setCurrentIndex(max(0, index))
        combo.currentIndexChanged.connect(self._reference_changed)
        self.table.setCellWidget(row, 0, self._control_host(combo))

    def _install_sheet_editor(self, row: int, sheet_name: str) -> None:
        editor = configure_line_edit(QLineEdit(str(sheet_name or "Ergebnis"), self.table))
        editor.setPlaceholderText("Ergebnis")
        editor.editingFinished.connect(self._sheet_name_finished)
        self.table.setCellWidget(row, 1, self._control_host(editor))

    def _add_reference_group(
        self, reference: str, *, default_primary_name: str = "Ergebnis", emit: bool = True
    ) -> None:
        values = self._group_values(reference)
        if not values:
            values = [str(reference or "").strip()] if str(reference or "").strip() else []
        existing = self._existing_references()
        changed = False
        for value in values:
            if not value or value in existing:
                continue
            item = self._output_item_by_value.get(value, {})
            kind = str(item.get("output_kind", "")).strip()
            if len(values) == 1:
                sheet_name = default_primary_name
            elif kind == "primary":
                sheet_name = self._suggested_sheet_name(value, default_primary_name)
            else:
                sheet_name = self._suggested_sheet_name(value, "Entfernte Duplikate")
            self.add_row(value, sheet_name, emit=False)
            existing.add(value)
            changed = True
        if emit and changed:
            self.changed.emit()

    def _ensure_all_output_groups(self, *, emit: bool = True) -> None:
        current_rows: list[tuple[str, str, str]] = []
        for row in range(self._data_row_count()):
            reference = self._reference_at(row)
            input_name = self._input_name_at(row)
            sheet_name = self._sheet_name_at(row)
            if reference:
                current_rows.append((reference, sheet_name, input_name))

        names_by_reference = {reference: name for reference, name, _input_name in current_rows}
        input_by_reference = {reference: input_name for reference, _name, input_name in current_rows}
        expanded_rows: list[tuple[str, str, str]] = []
        handled: set[str] = set()
        for reference, sheet_name, input_name in current_rows:
            group = self._group_values(reference)
            values = group if len(group) > 1 else [reference]
            for value in values:
                if not value or value in handled:
                    continue
                if value in names_by_reference:
                    name = names_by_reference[value]
                    stable_input = input_by_reference.get(value, "")
                else:
                    item = self._output_item_by_value.get(value, {})
                    kind = str(item.get("output_kind", "")).strip()
                    name = self._suggested_sheet_name(
                        value, "Bereinigte Daten" if kind == "primary" else "Entfernte Duplikate"
                    )
                    stable_input = ""
                expanded_rows.append((value, name, stable_input))
                handled.add(value)

        if expanded_rows == current_rows:
            return
        self.table.setRowCount(0)
        self._append_add_row()
        for reference, sheet_name, input_name in expanded_rows:
            self.add_row(reference, sheet_name, input_name=input_name, emit=False)
        self._refresh_actions()
        if emit:
            self.changed.emit()

    def _append_add_row(self) -> None:
        _append_full_width_add_row(self.table, self._add_inline_row)

    def has_incomplete_rows(self) -> bool:
        return any(not self._reference_at(row) for row in range(self._data_row_count()))

    def _can_add_row(self) -> bool:
        return bool(self.available_outputs) and not self.has_incomplete_rows()

    def _refresh_add_button_state(self) -> None:
        _set_full_width_add_enabled(self.table, self._can_add_row())

    def _set_action_cell(self, row: int) -> None:
        count = self._data_row_count()
        self.table.setCellWidget(
            row,
            2,
            _table_action_cell(
                edit=lambda _checked=False, r=row: self._edit_row(r),
                remove=lambda _checked=False, r=row: self._remove_row(r),
                move_up=lambda _checked=False, r=row: self._move_row(r, -1),
                move_down=lambda _checked=False, r=row: self._move_row(r, 1),
                up_enabled=row > 0,
                down_enabled=row < count - 1,
            ),
        )

    def _refresh_actions(self) -> None:
        for row in range(self._data_row_count()):
            self._set_action_cell(row)
        _refresh_full_width_add_row(self.table)
        refresh_table_action_icons(self.table, self.table.columnCount() - 1, icon_pixels=TABLE_ACTION_ICON_SIZE)
        self._refresh_add_button_state()

    def _add_inline_row(self) -> None:
        if not self._can_add_row():
            return
        row = self._data_row_count()
        self.add_row("", "Ergebnis", emit=False)
        self.table.setCurrentCell(row, 0)
        self.table.selectRow(row)
        combo = self._reference_combo_at(row)
        if combo is not None:
            combo.setFocus(Qt.FocusReason.OtherFocusReason)
        self.changed.emit()

    def add_row(self, reference: str, sheet_name: str, *, input_name: str = "", emit: bool = True) -> None:
        row = self._data_row_count()
        stable_input_name = str(input_name or "").strip() or self._next_input_name()
        self.table.insertRow(row)

        selected = str(reference or "").strip()
        self.table.setItem(row, 0, self._reference_item(selected, stable_input_name))
        self._install_reference_combo(row, selected)

        unique_sheet_name = self._unique_sheet_name_for_row(sheet_name or "Ergebnis", exclude_row=row)
        self.table.setItem(row, 1, _readonly_table_item(unique_sheet_name))
        self._install_sheet_editor(row, unique_sheet_name)
        self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))

        self._set_action_cell(row)
        self._refresh_actions()
        if emit:
            self.changed.emit()

    def _edit_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.setCurrentCell(row, 1)
        self.table.selectRow(row)
        editor = self._sheet_editor_at(row)
        if editor is not None:
            editor.setFocus(Qt.FocusReason.OtherFocusReason)
            editor.setCursorPosition(len(editor.text()))
            return
        combo = self._reference_combo_at(row)
        if combo is not None:
            combo.setFocus(Qt.FocusReason.OtherFocusReason)

    def _remove_row(self, row: int) -> None:
        if row < 0 or row >= self._data_row_count():
            return
        self.table.removeRow(row)
        self._refresh_actions()
        self.changed.emit()

    def _move_row(self, row: int, direction: int) -> None:
        target = row + int(direction)
        count = self._data_row_count()
        if row < 0 or target < 0 or row >= count or target >= count:
            return
        values: list[tuple[str, str, str]] = []
        for current_row in range(count):
            values.append((
                self._reference_at(current_row),
                self._sheet_name_at(current_row),
                self._input_name_at(current_row),
            ))
        values[row], values[target] = values[target], values[row]
        self.table.setRowCount(0)
        self._append_add_row()
        for reference, name, input_name in values:
            self.add_row(reference, name, input_name=input_name, emit=False)
        self.table.setCurrentCell(target, 1)
        self.table.selectRow(target)
        self._refresh_actions()
        self.changed.emit()

    def set_default_reference(self, reference: str) -> None:
        selected = str(reference or "").strip()
        if not selected:
            return
        if self._data_row_count() == 0:
            self._add_reference_group(selected)
            return
        current = self._reference_at(0)
        if not current:
            combo = self._reference_combo_at(0)
            if combo is not None:
                index = combo.findData(selected)
                if index < 0:
                    combo.addItem(f"{selected} (nicht verfügbar)", selected)
                    index = combo.findData(selected)
                combo.setCurrentIndex(max(0, index))
            else:
                input_name = self._input_name_at(0) or self._next_input_name()
                self.table.setItem(0, 0, self._reference_item(selected, input_name))
                self.changed.emit()

    def value(self) -> tuple[dict[str, str], list[dict[str, str]]]:
        inputs: dict[str, str] = {}
        sheets: list[dict[str, str]] = []
        used: set[str] = set()
        used_sheet_names: set[str] = set()
        for row in range(self._data_row_count()):
            reference = self._reference_at(row)
            if not reference:
                continue
            input_name = self._input_name_at(row)
            if not input_name or input_name in used:
                input_name = "source" if "source" not in used else ""
                index = 2
                while not input_name or input_name in used:
                    candidate = f"sheet_{index}"
                    if candidate not in used:
                        input_name = candidate
                    index += 1
                source_item = self.table.item(row, 0)
                if source_item is not None:
                    source_item.setData(self._INPUT_NAME_ROLE, input_name)
            used.add(input_name)
            inputs[input_name] = reference

            raw_name = self._sheet_name_at(row) or f"Blatt{row + 1}"
            normalized_sheet_name = unique_excel_sheet_name(raw_name, used_sheet_names)
            editor = self._sheet_editor_at(row)
            if editor is not None and editor.text() != normalized_sheet_name:
                editor.setText(normalized_sheet_name)
            name_item = self.table.item(row, 1)
            if name_item is not None and name_item.text() != normalized_sheet_name:
                name_item.setText(normalized_sheet_name)
            sheets.append({"input": input_name, "sheet_name": normalized_sheet_name})
        return inputs, sheets


def set_combo(combo: QComboBox | InlineRadioChoice, value: Any) -> None:
    index = combo.findData(value)
    if index < 0:
        index = combo.findText(str(value))
    combo.setCurrentIndex(max(0, index))


def split_values(value: Any) -> list[str]:
    text = str(value or "")
    return [part.strip() for part in text.replace(",", ";").split(";") if part.strip()]


def parse_scalar(value: str) -> Any:
    text = str(value).strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in {"true", "ja"}:
        return True
    if lowered in {"false", "nein"}:
        return False
    try:
        if "." in text or "," in text:
            return float(text.replace(",", "."))
        return int(text)
    except ValueError:
        return text


class StepDialog(QWidget):

    sourcePreviewRequested = Signal(str)
    sourcePreviewCancelled = Signal()
    accepted = Signal()
    rejected = Signal()
    PAGE_TYPE = 0
    PAGE_SETTINGS = 1

    def __init__(
        self,
        step: dict[str, Any] | None = None,
        available_outputs: list[Any] | None = None,
        base_directory: str | Path | None = None,
        parent=None,
        existing_names: list[str] | None = None,
        paths: AppPaths | None = None,
        existing_excel_output_names: list[str] | None = None,
        excel_output_results_dir: str | Path | None = None,
        existing_csv_output_names: list[str] | None = None,
        csv_structure_context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._pages_by_id: dict[int, QWidget] = {}
        self._current_page_id = self.PAGE_TYPE
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(0)
        self.setAutoFillBackground(True)
        self._page_stack = QStackedWidget()
        self._page_stack.setAutoFillBackground(True)
        self._root_layout.addWidget(self._page_stack, 1)

        base = Path(os.path.abspath(os.fspath(base_directory or Path.cwd())))
        PathPicker.default_directory = base
        PathPicker.app_paths = paths
        MultiFileEditor.default_directory = base

        self._source_preview_ref = ""
        self._csv_upstream_context = copy.deepcopy(csv_structure_context or {})
        self._source_preview_failure = {}
        self._source_preview_timer = QTimer(self)
        self._source_preview_timer.setSingleShot(True)
        self._source_preview_timer.timeout.connect(self._emit_source_preview_request)
        self._is_new = step is None
        self.configuration_was_reset = False
        self._existing_excel_output_names = list(existing_excel_output_names or [])
        self._existing_csv_output_names = list(existing_csv_output_names or [])
        self._excel_output_paths = paths
        self._excel_output_results_dir = Path(excel_output_results_dir) if excel_output_results_dir is not None else None
        self._existing_names = {str(value).strip().casefold() for value in (existing_names or []) if str(value).strip()}
        self._original = copy.deepcopy(step or new_step())
        original_type = str(self._original.get("type", "file_list"))
        if original_type not in TYPE_LABELS:
            original_type = "file_list"
        if not self._original.get("settings"):
            self._original["settings"] = copy.deepcopy(STEP_TEMPLATES[original_type])
            if original_type == "ocr_text_search" and not self._is_new:
                self._original["settings"].pop("ocr_page_size", None)

        self._output_options: list[dict[str, Any]] = []
        for item in available_outputs or []:
            if isinstance(item, dict):
                label = str(item.get("label", item.get("value", "")))
                value = str(item.get("value", ""))
                schema = [str(column) for column in item.get("schema", [])]
                checkpoint_database = str(item.get("checkpoint_database", "")).strip()
                checkpoint_table = str(item.get("checkpoint_table", "")).strip()
                checkpoint_limited = bool(item.get("checkpoint_limited", False))
                producer_step_id = str(item.get("producer_step_id", "")).strip()
                producer_step_type = str(item.get("producer_step_type", "")).strip()
                output_kind = str(item.get("output_kind", "")).strip()
                output_group = str(item.get("output_group", "")).strip()
                suggested_sheet_name = str(item.get("suggested_sheet_name", "")).strip()
                excel_sheet_name = str(item.get("excel_sheet_name", "")).strip()
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                label, value = str(item[0]), str(item[1])
                schema = [str(column) for column in (item[2] if len(item) >= 3 else [])]
                checkpoint_database = ""
                checkpoint_table = ""
                checkpoint_limited = False
                producer_step_id = ""
                producer_step_type = ""
                output_kind = ""
                output_group = ""
                suggested_sheet_name = ""
                excel_sheet_name = ""
            else:
                label = value = str(item)
                schema = []
                checkpoint_database = ""
                checkpoint_table = ""
                checkpoint_limited = False
                producer_step_id = ""
                producer_step_type = ""
                output_kind = ""
                output_group = ""
                suggested_sheet_name = ""
                excel_sheet_name = ""
            if value:
                self._output_options.append({
                    "label": label,
                    "value": value,
                    "schema": schema,
                    "checkpoint_database": checkpoint_database,
                    "checkpoint_table": checkpoint_table,
                    "checkpoint_limited": checkpoint_limited,
                    "producer_step_id": producer_step_id,
                    "producer_step_type": producer_step_type,
                    "output_kind": output_kind,
                    "output_group": output_group,
                    "suggested_sheet_name": suggested_sheet_name,
                    "excel_sheet_name": excel_sheet_name,
                    "logical_types": dict(item.get("logical_types", {}) or {}) if isinstance(item, dict) else {},
                    "display_formats": dict(item.get("display_formats", {}) or {}) if isinstance(item, dict) else {},
                })
        self._schema_by_output = {item["value"]: item["schema"] for item in self._output_options}
        self._logical_types_by_output = {item["value"]: item["logical_types"] for item in self._output_options}
        self._display_formats_by_output = {item["value"]: item["display_formats"] for item in self._output_options}
        self._type_keys = list(CREATABLE_TASK_TYPES)
        if original_type not in self._type_keys:
            raise ValueError(f"Nicht unterstützter Aufgabentyp: {original_type}")
        self._settings_pages: dict[str, SettingsPage] = {}
        self._schema_refresh_signature: tuple[Any, ...] | None = None
        self._input_group: FlowSection | None = None
        self._settings_bottom_spacer: QSpacerItem | None = None

        self._build_type_page(original_type)
        self._build_navigation_bar()
        if self._is_new:
            self._show_page(self.PAGE_TYPE)
        else:
            self._activate_settings(original_type)
            self._show_page(self.PAGE_SETTINGS)

    def _apply_ui_change(self, callback) -> None:
        callback()
        self._page_stack.update()

    def accept(self) -> None:
        self.accepted.emit()

    def reject(self) -> None:
        self.shutdown_background_readers()
        self.rejected.emit()

    def shutdown_background_readers(self) -> None:
        for page in self._settings_pages.values():
            page.shutdown_csv_structure()

    def closeEvent(self, event) -> None:
        self.shutdown_background_readers()
        super().closeEvent(event)

    def _csv_upstream_context_for(self, reference: str) -> dict[str, Any]:
        context = copy.deepcopy(self._csv_upstream_context)
        context["reference"] = reference
        return context

    def setPage(self, page_id: int, page: QWidget) -> None:
        self._pages_by_id[page_id] = page
        self._page_stack.addWidget(page)

    def page(self, page_id: int) -> QWidget | None:
        return self._pages_by_id.get(page_id)

    def currentId(self) -> int:
        return self._current_page_id

    def _build_navigation_bar(self) -> None:
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Plain)
        separator.setLineWidth(1)
        separator.setStyleSheet(f"QFrame {{ color: {ELEMENT_BORDER_COLOR}; }}")
        self._root_layout.addWidget(separator)

        navigation = QWidget()
        self._navigation_widget = navigation
        layout = QHBoxLayout(navigation)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(18)
        layout.addStretch(1)

        self.back_button = QToolButton(navigation)
        configure_round_flow_button(self.back_button, "back", size=44, icon_size=21)
        self.back_button.clicked.connect(self._go_back)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignCenter)

        self.primary_button = QToolButton(navigation)
        configure_round_flow_button(self.primary_button, "forward", size=44, icon_size=21)
        self.primary_button.clicked.connect(self._primary_action)
        self.next_button = self.primary_button
        self.finish_button = self.primary_button
        layout.addWidget(self.primary_button, 0, Qt.AlignmentFlag.AlignCenter)

        self.cancel_button = QToolButton(navigation)
        configure_round_flow_button(self.cancel_button, "cancel", size=44, icon_size=21)
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)
        self._root_layout.addWidget(navigation)

        self.settings_back_button = self.back_button
        self.settings_save_button = self.primary_button
        self.settings_cancel_button = self.cancel_button

    def _primary_action(self) -> None:
        if self._is_final_page():
            self._finish()
        else:
            self._go_next()

    def _show_page(self, page_id: int) -> None:
        page = self.page(page_id)
        if page is None:
            return

        def switch_page() -> None:
            self._current_page_id = page_id
            self._page_stack.setCurrentWidget(page)
            if hasattr(self, "_navigation_widget"):
                self._navigation_widget.setVisible(True)
            self._update_navigation_buttons()

        self._apply_ui_change(switch_page)

    def _update_navigation_buttons(self) -> None:
        current = self.currentId()
        self.back_button.setEnabled(current != self.PAGE_TYPE)
        is_final = self._is_final_page(current)
        configure_round_flow_button(
            self.primary_button,
            "save" if is_final else "forward",
            size=44,
            icon_size=21,
        )
        self.primary_button.setEnabled(True)
        save_enabled = True
        if is_final:
            settings_page = self._settings_pages.get(self._current_type())
            if settings_page is not None and settings_page.requires_structure() and not settings_page.structure_ready():
                save_enabled = False
                self.primary_button.setEnabled(False)
            if settings_page is not None:
                save_enabled = save_enabled and settings_page.configuration_ready()
            if self._current_type() == "data_join" and settings_page is not None:
                inputs = self._build_inputs()
                tables_ready = bool(inputs.get("left") and inputs.get("right") and inputs.get("left") != inputs.get("right"))
                save_enabled = save_enabled and tables_ready and settings_page.has_complete_join_key()
            if self._current_type() in {"multi_source_consolidate", "append_tables"}:
                save_enabled = save_enabled and not self.multi_source_inputs_editor.has_incomplete_rows()
            if self._current_type() == "excel_export":
                save_enabled = save_enabled and not self.export_inputs_editor.has_incomplete_rows()
        if hasattr(self, "settings_save_button"):
            self.settings_save_button.setEnabled(save_enabled)

    def _uses_input_selection(self, step_type: str | None = None) -> bool:
        selected_type = str(step_type or self._current_type())
        if selected_type in OPTIONAL_SINGLE_INPUT_TYPES:
            original_inputs = self._original.get("inputs", {}) or {}
            return bool(self._output_options or str(original_inputs.get("source", "")).strip())
        return selected_type in SINGLE_INPUT_TYPES or selected_type in {"data_join", "multi_source_consolidate", "append_tables", "excel_export"}


    def _is_final_page(self, page_id: int | None = None) -> bool:
        current = self.currentId() if page_id is None else int(page_id)
        return current == self.PAGE_SETTINGS

    def _go_back(self) -> None:
        self._show_page(self.PAGE_TYPE)

    def _go_next(self) -> None:
        if not self.validateCurrentPage():
            return
        if self.currentId() != self.PAGE_TYPE:
            return
        step_type = self._current_type()
        existing_settings = self._settings_pages.get(step_type)
        self._activate_settings(step_type)
        self._show_page(self.PAGE_SETTINGS)
        if existing_settings is not None and existing_settings.requires_structure():
            existing_settings._refresh_structure_automatically()

    def _ensure_base_pages(self) -> None:
        if self.page(self.PAGE_SETTINGS) is None:
            self._build_settings_page(self._current_type())

    def _finish(self) -> None:
        if not self.validateCurrentPage():
            return
        if not self._validate_all_settings():
            return
        self.accept()

    @staticmethod
    def _page_layout(title: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        page.setAutoFillBackground(True)

        root_layout = QVBoxLayout(page)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        header = EditorPageHeader(title)
        root_layout.addWidget(header)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        root_layout.addWidget(content, 1)

        page._heading_label = header.title_label
        page._header_widget = header
        return page, layout


    def _build_type_page(self, original_type: str) -> None:
        page, layout = self._page_layout(
            "Aufgabe auswählen",
        )

        self._selected_type_key = original_type if original_type in self._type_keys else self._type_keys[0]
        self._type_buttons: dict[str, TaskTypeButton] = {}
        self._type_button_group = QButtonGroup(page)
        self._type_button_group.setExclusive(True)

        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        content = QWidget(scroll)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(14)

        category_sections: dict[str, TaskTypeSection] = {}
        category_counts: dict[str, int] = {}
        for key in self._type_keys:
            label = TYPE_LABELS[key]
            category = TYPE_CATEGORIES[key]
            section = category_sections.get(category)
            if section is None:
                visual_category = normalize_group_name(category)
                section = TaskTypeSection(
                    visual_category,
                    group_icon(visual_category, 22),
                    group_brush(visual_category),
                    content,
                )
                content_layout.addWidget(section, 0)
                category_sections[category] = section
                category_counts[category] = 0
            button = TaskTypeButton(label, content)
            button.clicked.connect(lambda checked=False, value=key: self._select_type(value))
            self._type_button_group.addButton(button)
            section.add_button(button, category_counts[category])
            category_counts[category] += 1
            self._type_buttons[key] = button

        content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.type_list = scroll

        self._apply_type_selection(self._selected_type_key)

        self.setPage(self.PAGE_TYPE, page)

    def _create_name_editor(self, original_type: str) -> QLineEdit:
        initial_name = (
            self._unique_default_name(TYPE_LABELS[original_type])
            if self._is_new
            else str(self._original.get("name", "") or TYPE_LABELS[original_type])
        )
        self.name_edit = QLineEdit(initial_name)
        self.name_edit.setPlaceholderText(TYPE_LABELS[original_type])
        self.name_edit.setFixedHeight(FORM_CONTROL_HEIGHT)
        return self.name_edit

    def _create_input_stack(self, parent: QWidget | None = None) -> QStackedWidget:
        self.input_stack = QStackedWidget(parent)
        self.input_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.input_stack.setMinimumHeight(0)

        no_input = QWidget()
        no_input_layout = QVBoxLayout(no_input)
        no_input_layout.setContentsMargins(0, 0, 0, 0)
        no_input_layout.addStretch(1)
        self.input_stack.addWidget(no_input)

        single = QWidget()
        single_layout = QVBoxLayout(single)
        single_layout.setContentsMargins(0, 0, 0, 0)
        single_layout.setSpacing(ROW_CONTROL_SPACING)
        source_row = QWidget(single)
        source_layout = QHBoxLayout(source_row)
        source_layout.setContentsMargins(0, 0, 0, 0)
        source_layout.setSpacing(ROW_CONTROL_SPACING)
        self.source_combo = self._make_result_combo()
        self.source_combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        self.source_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        source_layout.addWidget(self.source_combo, 1)
        single_layout.addWidget(source_row)
        self.ocr_rules_combo = self._make_result_combo()
        self.ocr_rules_combo.setParent(single)
        self.ocr_rules_combo.hide()
        self.ocr_rules_combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        self.ocr_rules_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ocr_rules_combo.setAccessibleDescription("Spalte Suchbegriff; optionale Spalte Suchart überschreibt die Standard-Suchart")
        self.input_stack.addWidget(single)

        join = QWidget()
        join_layout = QVBoxLayout(join)
        join_layout.setContentsMargins(0, 0, 0, 0)
        join_layout.setSpacing(10)
        self.left_combo = self._make_result_combo()
        self.right_combo = self._make_result_combo()
        join_labels: list[QLabel] = []
        for label_text, combo in ((f'{TERMS["main_table"]}:', self.left_combo), (f'{TERMS["lookup_table"]}:', self.right_combo)):
            row = QWidget(join)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(ROW_CONTROL_SPACING)
            label = QLabel(label_text, row)
            join_labels.append(label)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            label.setBuddy(combo)
            combo.setFixedHeight(FORM_CONTROL_HEIGHT)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(combo, 1, Qt.AlignmentFlag.AlignVCenter)
            join_layout.addWidget(row)
        label_width = max(label.sizeHint().width() for label in join_labels)
        for label in join_labels:
            label.setFixedWidth(label_width)
        self.input_stack.addWidget(join)

        consolidate = QWidget()
        consolidate_layout = QVBoxLayout(consolidate)
        consolidate_layout.setContentsMargins(0, 0, 0, 0)
        self.multi_source_inputs_editor = MultiSourceInputsEditor(
            self._output_options,
            self._original.get("inputs", {}) or {},
            consolidate,
        )
        consolidate_layout.addWidget(self.multi_source_inputs_editor)
        self.input_stack.addWidget(consolidate)

        export = QWidget()
        export_layout = QVBoxLayout(export)
        export_layout.setContentsMargins(0, 0, 0, 0)
        self.export_inputs_editor = ExportInputsEditor(
            self._output_options,
            self._original.get("inputs", {}) or {},
            self._original.get("settings", {}) or {},
            export,
        )
        export_layout.addWidget(self.export_inputs_editor)
        self.input_stack.addWidget(export)

        inputs = self._original.get("inputs", {}) or {}
        self._set_combo_data(self.source_combo, str(inputs.get("source", "")))
        self._set_combo_data(self.ocr_rules_combo, str(inputs.get("rules", "")))
        self._set_combo_data(self.left_combo, str(inputs.get("left", "")))
        self._set_combo_data(self.right_combo, str(inputs.get("right", "")))
        self.source_combo.currentIndexChanged.connect(self._source_input_changed)
        self.ocr_rules_combo.currentIndexChanged.connect(self._source_input_changed)
        for combo in (self.left_combo, self.right_combo):
            combo.currentIndexChanged.connect(self._source_input_changed)
        self.multi_source_inputs_editor.changed.connect(self._source_input_changed)
        self.export_inputs_editor.changed.connect(self._source_input_changed)
        return self.input_stack

    def _sync_input_stack_height(self) -> None:
        if not hasattr(self, "input_stack"):
            return
        current = self.input_stack.currentWidget()
        if current is None:
            return
        index = self.input_stack.currentIndex()
        if index in {0, 1, 2}:
            height = max(1, current.sizeHint().height())
            self.input_stack.setMinimumHeight(height)
            self.input_stack.setMaximumHeight(height)
            self.input_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if self._input_group is not None:
                self._input_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        elif index == 3:
            self.input_stack.setMinimumHeight(0)
            self.input_stack.setMaximumHeight(16_777_215)
            self.input_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            if self._input_group is not None:
                self._input_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        else:
            self.input_stack.setMinimumHeight(0)
            self.input_stack.setMaximumHeight(16_777_215)
            self.input_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            if self._input_group is not None:
                self._input_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.input_stack.updateGeometry()
        if self._input_group is not None:
            self._input_group.updateGeometry()

    def _connect_settings_page_signals(self, settings_page: SettingsPage) -> None:
        settings_page.structureStateChanged.connect(lambda _ready: self._update_navigation_buttons())
        settings_page.joinKeyStateChanged.connect(lambda _ready: self._update_navigation_buttons())
        settings_page.configurationStateChanged.connect(lambda _ready: self._update_navigation_buttons())

    def _build_settings_page(self, original_type: str) -> None:
        page, layout = self._page_layout("Einstellungen")
        scroll = QScrollArea(page)
        self._settings_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(scroll)
        content.setStyleSheet(MODERN_SETTINGS_STYLE)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(18, 10, 18, 14)
        content_layout.setSpacing(0)
        # Keep all sections in the normal top-to-bottom document flow.
        # A tall viewport must not distribute surplus space between the fields.
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        general = FlowSection("Aufgabenname", content)
        general_host = centered_flow_content(general)
        general_layout = SettingsGridLayout(general_host)
        name_editor = self._create_name_editor(original_type)
        general_layout.addRow(name_editor)
        content_layout.addWidget(general)

        self._input_group = FlowSection("Eingabedaten", content)
        input_host = centered_flow_content(self._input_group)
        input_layout = QVBoxLayout(input_host)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.setSpacing(8)
        self._source_input_host = input_host
        self._source_input_layout = input_layout
        input_layout.addWidget(self._create_input_stack(input_host))
        content_layout.addWidget(self._input_group)

        self._settings_host = QWidget(content)
        self._settings_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._settings_layout = QVBoxLayout(self._settings_host)
        self._settings_layout.setContentsMargins(0, 0, 0, 0)
        self._settings_layout.setSpacing(0)
        self._settings_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        content_layout.addWidget(self._settings_host, 0, Qt.AlignmentFlag.AlignTop)

        self._description_section = FlowSection(TASK_DESCRIPTION_LABEL, content)
        self._description_section.title_divider.label.setWordWrap(True)
        description_host = centered_flow_content(self._description_section)
        description_layout = QVBoxLayout(description_host)
        description_layout.setContentsMargins(0, 0, 0, 0)
        self.description_edit = DescriptionEdit(description_host)
        self.description_edit.setObjectName("taskDescriptionEdit")
        self.description_edit.setAccessibleName(TASK_DESCRIPTION_LABEL)
        self.description_edit.load_description(str(self._original.get("description", "") or ""))
        self.description_edit.setTabChangesFocus(True)
        self.description_edit.setFixedHeight(max(100, self.description_edit.fontMetrics().lineSpacing() * 4 + 24))
        description_layout.addWidget(self.description_edit)
        description_options = QHBoxLayout()
        description_options.setContentsMargins(0, 0, 0, 0)
        self.description_important_check = QCheckBox(TASK_DESCRIPTION_IMPORTANT, description_host)
        self.description_important_check.setObjectName("taskDescriptionImportantCheck")
        self.description_important_check.setChecked(description_is_important(self._original.get("description_important")))
        description_options.addWidget(self.description_important_check)
        description_options.addStretch(1)
        self.description_count_label = WarningNoteLabel(parent=description_host, color=ERROR_TEXT, bold=False)
        self.description_count_label.setWordWrap(False)
        self.description_count_label.setObjectName("taskDescriptionCount")
        description_options.addWidget(self.description_count_label)
        description_layout.addLayout(description_options)
        self.description_edit.textChanged.connect(self._update_description_count)
        self._update_description_count()
        content_layout.addWidget(self._description_section, 0, Qt.AlignmentFlag.AlignTop)

        self._settings_bottom_spacer = QSpacerItem(
            0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        content_layout.addItem(self._settings_bottom_spacer)

        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.setPage(self.PAGE_SETTINGS, page)

    def _update_description_count(self) -> None:
        count = len(self.description_edit.toPlainText())
        self.description_count_label.setText(TASK_DESCRIPTION_COUNT.format(count=count, limit=TASK_DESCRIPTION_MAX_LENGTH))
        self.description_count_label.set_warning(count > TASK_DESCRIPTION_MAX_LENGTH)

    def _activate_settings(self, step_type: str) -> None:
        if step_type in self._settings_pages:
            return
        self._ensure_base_pages()
        settings = copy.deepcopy(self._original.get("settings") or STEP_TEMPLATES[step_type])
        settings_page = SettingsPage(step_type, settings, self._settings_host)
        self._settings_pages[step_type] = settings_page
        settings_page._output_options = self._output_options
        settings_page.source_combo = self.source_combo
        if step_type == "ocr_text_search":
            settings_page._ocr_rules_layout.addWidget(self.ocr_rules_combo)
            settings_page._ocr_rules_label.setBuddy(self.ocr_rules_combo)
            self.ocr_rules_combo.show()
        settings_page._request_source_preview = self._queue_source_preview
        settings_page._csv_upstream_provider = self._csv_upstream_context_for
        if settings_page._csv_structure_panel is not None:
            settings_page._csv_structure_panel.set_host(self._settings_scroll.viewport())
        self._connect_settings_page_signals(settings_page)
        if step_type == "excel_export":
            output_edit = settings_page.widgets.get("output_file_name")
            if isinstance(output_edit, QLineEdit):
                output_edit.editingFinished.connect(self._fix_duplicate_excel_filename)
            self._fix_duplicate_excel_filename()
        elif step_type == "csv_row_export":
            output_edit = settings_page.widgets.get("output_subdirectory")
            if isinstance(output_edit, QLineEdit):
                output_edit.editingFinished.connect(self._fix_duplicate_csv_subdirectory)
            self._fix_duplicate_csv_subdirectory()
        self._settings_layout.addWidget(settings_page, 0, Qt.AlignmentFlag.AlignTop)
        settings_page.show()
        path_row = getattr(settings_page, "_path_column_row", None)
        if isinstance(path_row, QWidget):
            path_row.setParent(self._source_input_host)
            self._source_input_layout.addWidget(path_row)

        if self._settings_bottom_spacer is not None:
            self._settings_bottom_spacer.changeSize(
                0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
            )
            self._settings_host.parentWidget().layout().invalidate()

        if self._input_group is not None:
            uses_input = self._uses_input_selection(step_type)
            self._input_group.setVisible(uses_input)
        self._update_for_type(step_type)
        self._refresh_schema_selectors(force=True)
        if settings_page.requires_structure():
            settings_page._refresh_structure_automatically()

    def _fix_duplicate_excel_filename(self) -> None:
        settings_page = self._settings_pages.get("excel_export")
        if settings_page is None:
            return
        output_edit = settings_page.widgets.get("output_file_name")
        if not isinstance(output_edit, QLineEdit):
            return
        current = output_edit.text()
        unique = unique_excel_output_name(
            current,
            self._existing_excel_output_names,
            paths=self._excel_output_paths,
            results_dir=self._excel_output_results_dir,
        )
        if unique != current.strip():
            output_edit.setText(unique)

    def _fix_duplicate_csv_subdirectory(self) -> None:
        settings_page = self._settings_pages.get("csv_row_export")
        if settings_page is None:
            return
        field = settings_page.widgets.get("output_subdirectory")
        if not isinstance(field, QLineEdit):
            return
        try:
            unique = unique_csv_subdirectory_name(
                field.text(), self._existing_csv_output_names,
                results_dir=self._excel_output_results_dir,
            )
        except ValueError:
            return  # Понятное сообщение выводит валидация при сохранении.
        display = "results\\" + unique
        if display != field.text():
            field.setText(display)

    def _apply_type_selection(self, step_type: str) -> None:
        for key, button in getattr(self, "_type_buttons", {}).items():
            button.blockSignals(True)
            button.setChecked(key == step_type)
            button.blockSignals(False)

    def _select_type(self, step_type: str) -> None:
        if not step_type:
            return
        if self._source_preview_ref:
            self._source_preview_timer.stop()
            self._source_preview_ref = ""
            self.sourcePreviewCancelled.emit()
        self._source_preview_failure.clear()
        self._invalidate_schema_refresh()

        page = self._pages_by_id.pop(self.PAGE_SETTINGS, None)
        if page is not None:
            self.shutdown_background_readers()
            self._settings_pages.clear()
            self._page_stack.removeWidget(page)
            page.deleteLater()

        fresh = new_step(step_type)
        fresh["id"] = self._original.get("id") or fresh["id"]
        fresh["output"] = self._original.get("output", "")
        fresh["name"] = self._unique_default_name(TYPE_LABELS[step_type])
        self._original = fresh
        self.configuration_was_reset = True
        self._selected_type_key = step_type
        self._apply_type_selection(step_type)
        self._show_page(self.PAGE_TYPE)

    def _type_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        return

    def _unique_default_name(self, base: str) -> str:
        return unique_task_name(base, self._existing_names)

    def _resolved_name(self) -> str:
        return unique_task_name(
            self.name_edit.text().strip() or TYPE_LABELS[self._current_type()],
            self._existing_names,
        )

    def _current_type(self) -> str:
        return str(getattr(self, "_selected_type_key", None) or self._type_keys[0])

    def _make_result_combo(self) -> QComboBox:
        combo = DeferredPopupComboBox(420)
        combo.addItem("Nicht ausgewählt", "")
        for item in self._output_options:
            combo.addItem(item["label"], item["value"])
        return combo

    @staticmethod
    def _is_file_reference_option(item: dict[str, Any]) -> bool:
        return is_file_reference_schema(item.get("schema", []) or [])

    def _refresh_source_combo_options(self, step_type: str) -> None:
        selected = str(self.source_combo.currentData() or "")
        if step_type in FILE_LIST_INPUT_TYPES:
            options = [item for item in self._output_options if self._is_file_reference_option(item)]
        else:
            options = list(self._output_options)
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        self.source_combo.addItem("Nicht ausgewählt", "")
        for item in options:
            self.source_combo.addItem(item["label"], item["value"])
        if selected:
            index = self.source_combo.findData(selected)
            if index < 0:
                self.source_combo.addItem(f"{selected} (nicht als Dateiliste geeignet)", selected)
                index = self.source_combo.findData(selected)
            self.source_combo.setCurrentIndex(max(0, index))
        self.source_combo.blockSignals(False)

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(max(0, index))

    def _invalidate_schema_refresh(self, *_args: Any) -> None:
        self._schema_refresh_signature = None

    def _source_input_changed(self, *_args: Any) -> None:
        self._invalidate_schema_refresh()
        step_type = self._current_type()
        selected = str(self.source_combo.currentData() or "")
        if self._source_preview_ref and (step_type not in {"csv_merge", "xml_read"} or selected != self._source_preview_ref):
            self._source_preview_timer.stop()
            self._source_preview_ref = ""
            self.sourcePreviewCancelled.emit()
        self._source_preview_failure.clear()
        settings_page = self._settings_pages.get(step_type)
        if settings_page is not None and settings_page.requires_structure() and step_type in OPTIONAL_SINGLE_INPUT_TYPES:
            settings_page._invalidate_structure()
        self._sync_optional_source_controls()
        if self.currentId() == self.PAGE_SETTINGS:
            self._refresh_schema_selectors(force=True)
            if settings_page is not None and settings_page.requires_structure():
                settings_page._refresh_structure_automatically()
        self._update_navigation_buttons()

    def _queue_source_preview(self, reference: str) -> None:
        if reference in self._source_preview_failure:
            raise ValueError(self._source_preview_failure[reference])
        if self._current_type() not in {"csv_merge", "xml_read"} or reference != str(self.source_combo.currentData() or ""):
            return
        if self._source_preview_ref == reference:
            return
        self._source_preview_ref = reference
        self._source_preview_timer.start(0)

    def _emit_source_preview_request(self) -> None:
        reference = self._source_preview_ref
        if reference and self._current_type() in {"csv_merge", "xml_read"} and reference == str(self.source_combo.currentData() or ""):
            self.sourcePreviewRequested.emit(reference)

    def apply_source_preview_result(self, reference: str, checkpoint: dict[str, Any] | None,
                                    error: str = "") -> bool:
        # Не применять поздний результат к другой выбранной таблице или типу задачи.
        if (self._current_type() not in {"csv_merge", "xml_read"} or reference != self._source_preview_ref
                or reference != str(self.source_combo.currentData() or "")):
            return False
        self._source_preview_ref = ""
        page = self._settings_pages.get(self._current_type())
        if page is None:
            return False
        if error or not checkpoint:
            message = error or "Die automatische Vorschau hat kein Ergebnis geliefert"
            self._source_preview_failure[reference] = message
            page._set_structure_ready(False)
            if self._current_type() == "csv_merge":
                page._set_csv_structure_status("Vorschau der Dateiliste fehlgeschlagen. " + message, error=True)
        else:
            for option in self._output_options:
                if str(option.get("value", "")) == reference:
                    option.update(checkpoint)
            self._source_preview_failure.pop(reference, None)
            page._invalidate_structure()
            page._refresh_structure_automatically(show_messages=False)
        self._update_navigation_buttons()
        return True

    def _sync_optional_source_controls(self) -> None:
        step_type = self._current_type()
        has_optional_file_input = step_type in OPTIONAL_SINGLE_INPUT_TYPES
        if self._input_group is not None:
            if step_type == "zip_content":
                self._input_group.setTitle("Vorherige Ergebnistabelle (optional)")
            elif has_optional_file_input and step_type in FILE_LIST_INPUT_TYPES:
                self._input_group.setTitle("Vorherige Dateiliste (optional)")
            elif step_type in FILE_LIST_INPUT_TYPES:
                self._input_group.setTitle("Dateiliste")
            elif step_type in SINGLE_INPUT_TYPES:
                self._input_group.setTitle(TERMS["input_table"])
            elif has_optional_file_input:
                self._input_group.setTitle("Vorherige Dateiliste (optional)")
            elif step_type == "data_join":
                self._input_group.setTitle("Haupt- und Hilfstabelle")
            elif step_type in {"multi_source_consolidate", "append_tables"}:
                self._input_group.setTitle("Datenquellen")
            elif step_type == "excel_export":
                self._input_group.setTitle("Zu exportierende Tabellen")
            else:
                self._input_group.setTitle("Eingabedaten")
        settings_page = self._settings_pages.get(step_type)
        if settings_page is not None:
            has_single_source = step_type in SINGLE_INPUT_TYPES or has_optional_file_input
            selected = bool(self.source_combo.currentData()) if has_single_source else False
            settings_page.set_external_input_selected(selected)
            if step_type == "ocr_text_search":
                table = self.ocr_rules_combo.currentData()
                original_table = (self._original.get("inputs") or {}).get("rules")
                original_terms = str((self._original.get("settings") or {}).get("ocr_search_terms") or "").strip()
                # An existing task can intentionally combine a saved table with manual terms.
                combined = bool(table and table == original_table and original_terms)
                settings_page.set_ocr_rules_table_selected(bool(table), combined=combined)
            path_row = getattr(settings_page, "_path_column_row", None)
            if isinstance(path_row, QWidget):
                path_row.setVisible(selected)

    def _update_for_type(self, step_type: str) -> None:
        self._refresh_source_combo_options(step_type)
        if step_type == "data_join":
            self.input_stack.setCurrentIndex(2)
        elif step_type in {"multi_source_consolidate", "append_tables"}:
            self.input_stack.setCurrentIndex(3)
        elif step_type == "excel_export":
            self.input_stack.setCurrentIndex(4)
        elif step_type in SINGLE_INPUT_TYPES or step_type in OPTIONAL_SINGLE_INPUT_TYPES:
            self.input_stack.setCurrentIndex(1)
        else:
            self.input_stack.setCurrentIndex(0)
        self._sync_optional_source_controls()
        self._sync_input_stack_height()

    def _build_inputs(self) -> dict[str, str]:
        step_type = self._current_type()
        if step_type == "data_join":
            return {"left": str(self.left_combo.currentData() or ""), "right": str(self.right_combo.currentData() or "")}
        if step_type in {"multi_source_consolidate", "append_tables"}:
            return self.multi_source_inputs_editor.value()
        if step_type == "excel_export":
            inputs, _sheets = self.export_inputs_editor.value()
            return inputs
        if step_type in SINGLE_INPUT_TYPES or step_type in OPTIONAL_SINGLE_INPUT_TYPES:
            value = str(self.source_combo.currentData() or "")
            inputs = {"source": value} if value else {}
            if step_type == "ocr_text_search" and self.ocr_rules_combo.currentData():
                inputs["rules"] = str(self.ocr_rules_combo.currentData())
            return inputs
        return {}

    def _refresh_schema_selectors(self, force: bool = False) -> None:
        step_type = self._current_type()
        if step_type not in self._settings_pages:
            return
        inputs = self._build_inputs()
        source_columns = tuple(self._schema_by_output.get(inputs.get("source", ""), []))
        source_types = self._logical_types_by_output.get(inputs.get("source", ""), {})
        source_formats = self._display_formats_by_output.get(inputs.get("source", ""), {})
        left_columns = tuple(self._schema_by_output.get(inputs.get("left", ""), source_columns))
        right_columns = tuple(self._schema_by_output.get(inputs.get("right", ""), []))
        multi_source_sources: list[dict[str, Any]] = []
        if step_type == "multi_source_consolidate":
            labels_by_value = {
                str(item.get("value", "")): str(item.get("label", item.get("value", "")))
                for item in self._output_options
            }
            for input_name, reference in inputs.items():
                if not reference:
                    continue
                multi_source_sources.append({
                    "input_name": str(input_name),
                    "reference": str(reference),
                    "label": labels_by_value.get(str(reference), str(reference)),
                    "columns": [str(column) for column in self._schema_by_output.get(reference, [])],
                })
        multi_signature = tuple(
            (
                item["input_name"],
                item["reference"],
                tuple(item["columns"]),
            )
            for item in multi_source_sources
        )
        calculation_sources: list[dict[str, Any]] = []
        calculation_signature: tuple[Any, ...] = ()
        excel_sources: list[dict[str, Any]] = []
        if step_type == "excel_export":
            labels_by_value = {
                str(item.get("value", "")): str(item.get("label", item.get("value", "")))
                for item in self._output_options
            }
            for input_name, reference in inputs.items():
                reference = str(reference or "").strip()
                if not reference:
                    continue
                excel_sources.append({
                    "input_name": str(input_name),
                    "reference": reference,
                    "label": labels_by_value.get(reference, reference),
                    "columns": [str(column) for column in self._schema_by_output.get(reference, [])],
                })
        excel_signature = tuple(
            (item["input_name"], item["reference"], tuple(item["columns"]))
            for item in excel_sources
        )
        signature = (
            step_type, tuple(sorted(inputs.items())), source_columns, left_columns, right_columns,
            multi_signature, calculation_signature, excel_signature,
            tuple(sorted(source_types.items())), tuple(sorted(source_formats.items())),
        )
        if not force and signature == self._schema_refresh_signature:
            return
        self._schema_refresh_signature = signature
        self._settings_pages[step_type].set_available_columns(
            list(left_columns or source_columns),
            list(right_columns),
            multi_source_sources,
            calculation_sources,
            excel_sources,
            logical_types=source_types,
            display_formats=source_formats,
        )

    def _validate_all_settings(self) -> bool:
        if not self.description_edit.has_valid_length():
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_TASK_DESCRIPTION_TOO_LONG.format(limit=TASK_DESCRIPTION_MAX_LENGTH))
            self.description_edit.setFocus()
            return False
        step_type = self._current_type()
        self._activate_settings(step_type)
        inputs = self._build_inputs()
        settings_page = self._settings_pages[step_type]
        if settings_page.requires_structure() and not settings_page.structure_ready():
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_FILE_STRUCTURE_REQUIRED)
            return False
        if not settings_page.configuration_ready():
            message = "Mindestens eine Tabellenzeile ist noch unvollständig. Pflichtfelder in der aktuellen Zeile auswählen oder die Zeile löschen"
            if step_type == "extract_text_parts":
                message = "\n".join(settings_page.widgets["extractions"].validation_errors())
            elif step_type == "pdf_page_count":
                message = pdf_page_checks_error(settings_page.value())
            QMessageBox.warning(
                self,
                VALIDATION_TITLE,
                message,
            )
            return False
        if step_type in {"multi_source_consolidate", "append_tables"} and self.multi_source_inputs_editor.has_incomplete_rows():
            QMessageBox.warning(self, VALIDATION_TITLE, "Eine Datenquelle ist noch nicht ausgewählt. Zeile vervollständigen oder löschen")
            return False
        if step_type == "excel_export" and self.export_inputs_editor.has_incomplete_rows():
            QMessageBox.warning(self, VALIDATION_TITLE, "Eine Exporttabelle ist noch nicht ausgewählt. Zeile vervollständigen oder löschen")
            return False
        settings = settings_page.value()
        if step_type == "excel_export":
            current_inputs, current_sheets = self.export_inputs_editor.value()
            inputs = current_inputs
            source_configs = settings_page.excel_source_configs()
            configured_sheets: list[dict[str, Any]] = []
            for item in current_sheets:
                sheet = dict(item)
                input_name = str(sheet.get("input", "")).strip()
                config = source_configs.get(input_name, {})
                sheet["selected_columns"] = [str(value) for value in (config.get("selected_columns", []) or [])]
                sheet["selected_columns_order"] = [str(value) for value in (config.get("selected_columns_order", []) or [])]
                sheet["rename_columns"] = {str(key): str(value) for key, value in (config.get("rename_columns", {}) or {}).items()}
                configured_sheets.append(sheet)
            settings["sheets"] = configured_sheets
        schema_issues = find_schema_reference_issues(step_type, settings, inputs, self._schema_by_output)
        if schema_issues:
            if step_type == "zip_content":
                QMessageBox.warning(self, VALIDATION_TITLE, schema_issues[0].message())
                return False
            details = "\n".join(f"- {issue.message()}" for issue in schema_issues[:8])
            if len(schema_issues) > 8:
                details += f"\n- Weitere ungültige Spaltenverweise: {len(schema_issues) - 8}"
            QMessageBox.warning(
                self,
                VALIDATION_TITLE,
                "Die Eingabetabelle wurde geändert. Einige gespeicherte Spaltenverweise sind nicht mehr gültig:\n\n" + details +
                "\n\nSpaltenauswahl an die aktuelle Tabelle anpassen",
            )
            return False
        if step_type == "concat_column_values":
            from app.tasks.column_concat_runtime import concat_columns_options
            try:
                concat_columns_options(settings)
            except ValueError as exc:
                QMessageBox.warning(self, VALIDATION_TITLE, str(exc))
                return False
            target = str(settings.get("target_column", "") or "").strip()
            existing = self._schema_by_output.get(str(inputs.get("source", "")), [])
            if target in existing:
                QMessageBox.warning(self, VALIDATION_TITLE, f'Zielspalte "{target}" ist bereits in der Eingabetabelle vorhanden')
                return False
        if step_type in SINGLE_INPUT_TYPES and not inputs.get("source"):
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_INPUT_TABLE_REQUIRED)
            return False
        if step_type == "data_join":
            if not inputs.get("left") or not inputs.get("right"):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_JOIN_TABLES_REQUIRED)
                return False
            if inputs.get("left") == inputs.get("right"):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_JOIN_TABLES_DIFFERENT)
                return False
            if not settings.get("keys"):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_JOIN_KEYS_REQUIRED)
                return False
        if step_type == "multi_source_consolidate":
            references = [str(value).strip() for value in inputs.values() if str(value).strip()]
            if len(references) < 2 or len(set(references)) != len(references):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_CONSOLIDATE_SOURCES_REQUIRED)
                return False
            input_names = [str(name) for name, value in inputs.items() if str(value).strip()]
            keys = [item for item in (settings.get("keys", []) or []) if isinstance(item, dict)]
            if not keys or any(
                not all(str(item.get(input_name, "")).strip() for input_name in input_names)
                for item in keys
            ):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_CONSOLIDATE_KEYS_REQUIRED)
                return False
        if step_type == "append_tables":
            references = [str(value).strip() for value in inputs.values() if str(value).strip()]
            if len(references) < 2 or len(set(references)) != len(references):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_APPEND_SOURCES_REQUIRED)
                return False
            if str(settings.get("column_structure_mode", "flexible")) == "strict":
                schemas = [list(self._schema_by_output.get(reference, [])) for reference in references]
                if schemas and any(schema != schemas[0] for schema in schemas[1:]):
                    QMessageBox.warning(self, VALIDATION_TITLE, MSG_APPEND_STRICT_SCHEMA)
                    return False
        if step_type == "csv_row_export":
            self._fix_duplicate_csv_subdirectory()
            settings = settings_page.value()
            from app.tasks.csv_row_export_runtime import csv_row_export_options
            try:
                csv_row_export_options(settings)
            except ValueError as exc:
                QMessageBox.warning(self, VALIDATION_TITLE, str(exc))
                return False
        if step_type == "csv_table_export":
            from app.tasks.table_aggregation_runtime import csv_table_export_options

            try:
                csv_table_export_options(settings)
                columns_mode = settings_page.widgets["csv_table_columns_mode"]
                if columns_mode.currentData() == "selected" and not settings.get("selected_columns"):
                    raise ValueError("Mindestens eine Ausgabespalte auswählen")
            except ValueError as exc:
                QMessageBox.warning(self, VALIDATION_TITLE, str(exc))
                return False
        if step_type == "table_group":
            from app.tasks.table_aggregation_runtime import table_group_options

            try:
                table_group_options(settings)
            except ValueError as exc:
                QMessageBox.warning(self, VALIDATION_TITLE, str(exc))
                return False

        if step_type == "excel_export" and not any(str(value).strip() for value in inputs.values()):
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_EXPORT_INPUT_REQUIRED)
            return False
        if step_type == "file_list":
            if not str(settings.get("source_directory", "")).strip():
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_SOURCE_DIRECTORY_REQUIRED)
                return False
        if step_type in OPTIONAL_SINGLE_INPUT_TYPES and not inputs.get("source") and not str(settings.get("source_directory", "")).strip():
            if step_type == "zip_content":
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_ZIP_SOURCE_REQUIRED)
                return False
            source_label = {
                "csv_merge": "CSV-Quelle",
                "xml_read": "XML-Quelle",
                "pdf_page_count": "PDF-Quelle",
                "pdf_barcode_scan": "PDF-Barcode-Quelle",
                "ocr_text_search": "PDF- und Bildquelle",
            }[step_type]
            QMessageBox.warning(
                self,
                VALIDATION_TITLE,
                f"{source_label} fehlt. Vorherige Dateiliste auswählen oder einen Ordner angeben",
            )
            return False
        if step_type == "ocr_text_search":
            try:
                validate_ocr_settings(settings, rules_selected=bool(inputs.get("rules")))
            except ValueError as exc:
                QMessageBox.warning(self, VALIDATION_TITLE, str(exc))
                return False
        if step_type == "pdf_barcode_scan" and not any(settings.get(key, False) for key in BARCODE_TYPE_KEYS):
            QMessageBox.warning(self, VALIDATION_TITLE, "Mindestens einen Barcode-Typ auswählen")
            return False
        if step_type == "pdf_barcode_scan" and str(settings.get("scan_scope", "first") or "first") == "range":
            page_start = max(1, int(settings.get("page_start", 1) or 1))
            page_end = max(1, int(settings.get("page_end", page_start) or page_start))
            if page_end < page_start:
                QMessageBox.warning(self, VALIDATION_TITLE, "Beim Seitenbereich muss die letzte Seite größer oder gleich der ersten Seite sein")
                return False
        if step_type in FILE_LIST_INPUT_TYPES and step_type not in OPTIONAL_SINGLE_INPUT_TYPES and not inputs.get("source"):
            QMessageBox.warning(self, VALIDATION_TITLE, "Dateiliste fehlt. Vorherige Aufgabe mit Dateiliste auswählen")
            return False
        if step_type in {"csv_load", "excel_load"}:
            if not str(settings.get("file", "")).strip():
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_CSV_FILE_REQUIRED if step_type == "csv_load" else MSG_EXCEL_FILE_REQUIRED)
                return False
        if step_type == "mdb_load":
            if not str(settings.get("file", "")).strip():
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_MDB_FILE_REQUIRED)
                return False
            if not str(settings.get("table", "")).strip():
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_MDB_TABLE_REQUIRED)
                return False
            if not settings.get("discovered_columns"):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_MDB_STRUCTURE_REQUIRED)
                return False
            if not settings.get("selected_columns"):
                QMessageBox.warning(self, VALIDATION_TITLE, MSG_MDB_COLUMNS_REQUIRED)
                return False
        if step_type in {"csv_load", "excel_load"} and not inputs.get("source"):
            no_header = str(settings.get("header_mode", "")).lower() in {"no_header", "none", "no"}
            has_automatic_schema = bool(settings.get("custom_columns") or settings.get("automatic_columns"))
            if not settings.get("discovered_columns") and not (step_type in {"csv_load", "excel_load"} and no_header and has_automatic_schema):
                QMessageBox.warning(
                    self,
                    "Prüfung",
                    MSG_FILE_STRUCTURE_REQUIRED,
                )
                return False
        if step_type == "xml_read" and not manual_structure_ready(step_type, settings):
            QMessageBox.warning(self, VALIDATION_TITLE, "XML-Struktur konnte noch nicht ermittelt werden")
            return False
        if step_type == "calculated_or_conditional_column" and not settings.get("calculations"):
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_COLUMN_DEFINITION_REQUIRED)
            return False
        if step_type == "convert_data_type" and not settings.get("rules"):
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_FILTER_RULE_REQUIRED)
            return False
        if step_type == "replace_column_values" and not settings.get("rules"):
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_REPLACEMENT_RULE_REQUIRED)
            return False
        if step_type == "replace_column_values":
            source_schema = list(self._schema_by_output.get(inputs.get("source", ""), []))
            target_sources: dict[str, str] = {}
            for rule in settings.get("rules", []) or []:
                if not isinstance(rule, dict):
                    continue
                match_mode = str(rule.get("match_mode", "whole") or "whole").strip().lower()
                if match_mode == "substring" and not str(rule.get("old_value", "")):
                    QMessageBox.warning(
                        self,
                        VALIDATION_TITLE,
                        "Bei Suchmodus Textstelle darf der alte Wert nicht leer sein",
                    )
                    return False
                source_column = str(rule.get("column", "")).strip()
                target_column = str(rule.get("target_column", "")).strip()
                if not target_column or target_column == source_column:
                    continue
                if target_column in source_schema:
                    QMessageBox.warning(
                        self,
                        VALIDATION_TITLE,
                        f'Zielspalte "{target_column}" ist bereits vorhanden. Für eine neue Spalte einen anderen Namen verwenden',
                    )
                    return False
                previous_source = target_sources.get(target_column)
                if previous_source and previous_source != source_column:
                    QMessageBox.warning(
                        self,
                        VALIDATION_TITLE,
                        f'Zielspalte "{target_column}" wird aus mehreren Quellspalten befüllt. Für jede Quellspalte eine eigene Zielspalte verwenden',
                    )
                    return False
                target_sources[target_column] = source_column
        if step_type == "sort_rows" and not settings.get("columns"):
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_SORT_COLUMN_REQUIRED)
            return False
        if step_type == "deduplicate":
            dedup_config = settings.get("deduplication", {}) or {}
            dedup_mode = str(dedup_config.get("columns_mode", "selected") or "selected")
            dedup_columns = [str(value) for value in (dedup_config.get("columns", []) or []) if str(value)]
            if dedup_mode == "selected" and not dedup_columns:
                QMessageBox.warning(
                    self, VALIDATION_TITLE,
                    "Für die Duplikatentfernung mindestens eine aktuelle Schlüsselspalte auswählen",
                )
                return False
        if step_type == "data_join":
            left_mode = str(settings.get("left_columns_mode") or ("selected" if settings.get("left_columns") else "all"))
            right_mode = str(settings.get("right_columns_mode") or ("selected" if settings.get("right_columns") else "all"))
            left_columns = [str(value) for value in (settings.get("left_columns", []) or []) if str(value)]
            right_columns = [str(value) for value in (settings.get("right_columns", []) or []) if str(value)]
            if left_mode == "selected" and not left_columns:
                QMessageBox.warning(self, VALIDATION_TITLE, "Für die Haupttabelle mindestens eine Ausgabespalte auswählen")
                return False
            if right_mode == "selected" and not right_columns:
                QMessageBox.warning(self, VALIDATION_TITLE, "Für die Hilfstabelle mindestens eine Ausgabespalte auswählen")
                return False
        if step_type in {"file_list", "zip_content", "csv_merge"}:
            exclusion_errors = validate_exclusion_rules(settings)
            if exclusion_errors:
                QMessageBox.warning(self, VALIDATION_TITLE, "\n".join(exclusion_errors))
                return False
        if step_type == "excel_export":
            empty_sheets = [
                str(item.get("sheet_name", item.get("input", "Tabelle")))
                for item in (settings.get("sheets", []) or [])
                if isinstance(item, dict) and not [str(value) for value in (item.get("selected_columns", []) or []) if str(value)]
            ]
            if empty_sheets:
                QMessageBox.warning(
                    self, VALIDATION_TITLE,
                    "Für jedes Tabellenblatt mindestens eine Spalte auswählen. Ohne Auswahl wird keine implizite Auswahl aller Spalten gespeichert.\n\n"
                    + "Betroffen: " + ", ".join(empty_sheets),
                )
                return False
        if step_type == "excel_export":
            self._fix_duplicate_excel_filename()
            settings = settings_page.value()
        if step_type == "excel_export" and not str(settings.get("output_file_name", "")).strip():
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_OUTPUT_FILE_REQUIRED)
            return False
        if step_type == "excel_export":
            export_name = str(settings.get("output_file_name", "")).strip()
            try:
                validate_excel_output_name(export_name)
            except ValueError as exc:
                QMessageBox.warning(self, VALIDATION_TITLE, str(exc))
                return False
        if step_type in {"file_list", "zip_content"}:
            editor = settings_page.widgets.get("excluded_paths")
            if isinstance(editor, ExcludedPathsEditor):
                corrected, changes = reconcile_exclusion_types(editor.definitions(), PathPicker.resolve_path)
                if changes:
                    names = {"file": "Datei", "folder": "Ordner"}
                    lines = [
                        f"{row + 1}. {path}\n   {names[old]} → {names[new]}"
                        for row, old, new, path in changes[:12]
                    ]
                    if len(changes) > 12:
                        lines.append(f"Weitere korrigierte Einträge: {len(changes) - 12}")
                    QMessageBox.information(
                        self,
                        "Ausschlusstyp korrigiert",
                        "Der ausgewählte Typ entspricht nicht dem tatsächlich vorhandenen Pfad. "
                        "Nach dieser Meldung wird der Typ automatisch korrigiert:\n\n"
                        + "\n".join(lines),
                    )
                    editor.apply_corrected_types(corrected)
        return True

    def validateCurrentPage(self) -> bool:
        if self.currentId() == self.PAGE_SETTINGS and not self.name_edit.text().strip():
            QMessageBox.warning(self, VALIDATION_TITLE, MSG_TASK_NAME_REQUIRED)
            return False
        if self.currentId() == self.PAGE_SETTINGS:
            self.name_edit.setText(self._resolved_name())
            self._activate_settings(self._current_type())
            self._refresh_schema_selectors(force=True)
        return True

    def _compute_schema(self, step_type: str, settings: dict[str, Any], inputs: dict[str, str]) -> list[str]:
        source = list(self._schema_by_output.get(inputs.get("source", ""), []))
        if step_type == "file_list":
            return list(FILE_LIST_SCHEMA)
        if step_type == "zip_content":
            return list(ZIP_CONTENT_SCHEMA)
        if step_type == "pdf_page_count":
            return pdf_result_columns(settings)
        if step_type == "pdf_barcode_scan":
            return pdf_barcode_result_columns(settings)
        if step_type == "ocr_text_search":
            return list(ocr_result_columns(settings))
        if step_type in {"table_group", "csv_table_export"}:
            from app.schema import infer_step_schema

            return infer_step_schema({"type": step_type, "settings": settings, "inputs": inputs}, self._schema_by_output)
        if step_type == "xml_read":
            schema = [str(name) for name in settings.get("discovered_xml_paths", []) if str(name)]
            return schema + list(xml_metadata_columns(schema, settings).values())
        if step_type in {"csv_load", "excel_load", "mdb_load", "csv_merge"}:
            source_normalizer = protect_source_column_names if step_type == "mdb_load" else normalize_source_column_names
            schema = source_normalizer(settings.get("discovered_columns", []))
            raw_columns = list(schema)
            raw_context = (settings.get("discovered_tables", {}) or {}).get(str(settings.get("table", "")), []) or settings.get("discovered_columns", [])
            selected = source_column_references(settings.get("selected_columns", []), raw_context)
            if selected:
                schema = selected
            header_mode = str(settings.get("header_mode", "")).lower()
            if not schema and header_mode in {"no_header", "none", "no"}:
                schema = normalize_source_column_names(settings.get("custom_columns", []))
                if not schema:
                    schema = normalize_source_column_names(settings.get("automatic_columns", []))
            reservations = list(dict.fromkeys([*raw_columns, *schema]))
            metadata_settings = settings
            if step_type == "excel_load":
                metadata_settings = {**settings, "add_source_sheet_column": settings.get(
                    "add_source_sheet_column", bool(settings.get("all_sheets", False))
                )}
            additions = system_source_columns(metadata_settings, data_columns=reservations)
            return schema + [value for value in additions if value not in schema]
        if step_type == "calculated_or_conditional_column":
            result = list(source)
            for item in settings.get("calculations", []):
                name = str(item.get("name", "")).strip()
                if name and name not in result:
                    result.append(name)
            return result
        if step_type == "extract_text_parts":
            result = list(source)
            for item in settings.get("extractions", []) or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if name and name not in result:
                    result.append(name)
            return result
        if step_type == "data_audit":
            result = list(source)
            result_column = str(settings.get("result_column", AUDIT_RESULT_COLUMN_DEFAULT) or "").strip()
            if result_column and result_column not in result:
                result.append(result_column)
            return result
        if step_type == "concat_column_values":
            selected = [str(value) for value in settings.get("columns", []) or []]
            target = str(settings.get("target_column", "") or "").strip()
            result = list(source) if settings.get("keep_source_columns", True) else [name for name in source if name not in selected]
            if target and target not in result:
                result.append(target)
            return result
        if step_type == "replace_column_values":
            result = list(source)
            for rule in settings.get("rules", []) or []:
                if not isinstance(rule, dict):
                    continue
                target = str(rule.get("target_column", "")).strip()
                if target and target not in result:
                    result.append(target)
            return result

        if step_type == "data_join":
            left = list(self._schema_by_output.get(inputs.get("left", ""), []))
            right = list(self._schema_by_output.get(inputs.get("right", ""), []))
            left_mode = str(settings.get("left_columns_mode") or ("selected" if settings.get("left_columns") else "all"))
            right_mode = str(settings.get("right_columns_mode") or ("selected" if settings.get("right_columns") else "all"))
            selected_left = left if left_mode == "all" else [str(value) for value in settings.get("left_columns", [])]
            selected_right = right if right_mode == "all" else [str(value) for value in settings.get("right_columns", [])]
            suffix = str(settings.get("right_suffix", "") or "_right")
            return merged_join_columns(selected_left, selected_right, suffix)
        if step_type in {"multi_source_consolidate", "append_tables"}:
            references = [str(reference) for reference in inputs.values() if str(reference).strip()]
            result: list[str] = []
            if step_type == "append_tables" and str(settings.get("column_structure_mode", "flexible")) == "strict" and references:
                result = list(self._schema_by_output.get(references[0], []))
            else:
                for reference in references:
                    for column in self._schema_by_output.get(reference, []):
                        text = str(column)
                        if text not in result:
                            result.append(text)
            if step_type == "append_tables" and settings.get("add_source_table_column", False):
                source_column = service_column_aliases(result, [QUELLTABELLE])[QUELLTABELLE]
                result.append(source_column)
            if step_type == "multi_source_consolidate" and settings.get("prefix_source_columns", False):
                input_names = [name for name, reference in inputs.items() if str(reference).strip()]
                mappings = [item for item in settings.get("keys", []) or [] if isinstance(item, dict) and any(item.values())]
                named_schemas = {
                    name: visible_columns(self._schema_by_output.get(str(inputs[name]), []))
                    for name in input_names
                }
                key_names, source_fields = source_named_output_columns(settings, named_schemas, mappings)
                result = [*key_names, *(item[2] for item in source_fields)]
            elif step_type == "multi_source_consolidate" and settings.get("merge_key_columns", False):
                input_names = [name for name, reference in inputs.items() if str(reference).strip()]
                mappings = [item for item in settings.get("keys", []) or [] if isinstance(item, dict) and any(item.values())]
                key_names, mapped_names = unified_key_output_columns(mappings, input_names)
                result = [name for name in result if name not in mapped_names or name in key_names]
            if step_type == "multi_source_consolidate" and settings.get("add_source_proof_column", False):
                proof_base = service_column_name("Datenquellen")
                proof_column = service_column_aliases(result, [proof_base])[proof_base]
                result.append(proof_column)
            return result
        if step_type == "excel_export":
            configured_sheets = settings.get("sheets", []) or []
            first_sheet = configured_sheets[0] if configured_sheets and isinstance(configured_sheets[0], dict) else {}
            if first_sheet:
                first_input_name = str(first_sheet.get("input", "source"))
                reference = str(inputs.get(first_input_name, ""))
            elif inputs.get("source"):
                reference = str(inputs.get("source", ""))
            else:
                reference = next((str(value) for value in inputs.values() if str(value).strip()), "")
            schema = list(self._schema_by_output.get(reference, []))
            selected = [str(value) for value in (first_sheet.get("selected_columns", []) or []) if str(value)]
            if selected:
                schema = [column for column in selected if column in schema]
            rename = {str(key): str(value) for key, value in (first_sheet.get("rename_columns", {}) or {}).items() if str(value).strip()}
            return [rename.get(column, column) for column in schema]
        return source

    def value(self) -> dict[str, Any]:
        step_type = self._current_type()
        self._activate_settings(step_type)
        if step_type == "excel_export":
            self._fix_duplicate_excel_filename()
            self._refresh_schema_selectors(force=True)
        if step_type == "csv_row_export":
            self._fix_duplicate_csv_subdirectory()
        settings = self._settings_pages[step_type].value()
        inputs = self._build_inputs()
        if step_type == "multi_source_consolidate":
            prefixes = {}
            choices = {str(item.get("value", "")): item for item in self._output_options}
            for input_name, reference in inputs.items():
                option = choices.get(str(reference), {})
                sheet_name = str(option.get("excel_sheet_name", "") or "").strip()
                if sheet_name:
                    prefix = sheet_name
                else:
                    label = str(option.get("label", "") or "").strip()
                    # The dropdown starts with "Aufgabe N:"; this is not part
                    # of the actual source name used in output column headers.
                    prefix = label.split(": ", 1)[1].strip() if ": " in label else label
                prefixes[str(input_name)] = prefix or str(reference)
            settings["source_column_prefixes"] = prefixes
        if step_type == "excel_export":
            inputs, sheets = self.export_inputs_editor.value()
            source_configs = self._settings_pages[step_type].excel_source_configs()
            configured: list[dict[str, Any]] = []
            for item in sheets:
                sheet = dict(item)
                input_name = str(sheet.get("input", "")).strip()
                config = source_configs.get(input_name, {})
                sheet["selected_columns"] = [str(value) for value in (config.get("selected_columns", []) or [])]
                sheet["selected_columns_order"] = [str(value) for value in (config.get("selected_columns_order", []) or [])]
                sheet["rename_columns"] = {str(key): str(value) for key, value in (config.get("rename_columns", {}) or {}).items()}
                configured.append(sheet)
            settings["sheets"] = configured
            settings.pop("selected_columns", None)
            settings.pop("selected_columns_order", None)
            settings.pop("rename_columns", None)
        result = copy.deepcopy(self._original)
        step_id = str(result.get("id") or new_step(step_type)["id"])
        output = str(result.get("output", "")).strip()
        suffix = step_id.rsplit("_", 1)[-1]
        if not output:
            output = f"result_{suffix}"
        if step_type == "deduplicate":
            deduplication = settings.get("deduplication", {}) or {}
            if deduplication.get("removed_output") == "__AUTO__":
                deduplication["removed_output"] = f"Entfernte_Duplikate_{suffix}"
        if settings.get("unmatched_output") == "__AUTO__":
            settings["unmatched_output"] = f"unmatched_left_{suffix}"
        if settings.get("right_unmatched_output") == "__AUTO__":
            settings["right_unmatched_output"] = f"unmatched_right_{suffix}"
        if step_type == "convert_data_type" and settings.get("conversion_error_output") == "__AUTO__":
            settings["conversion_error_output"] = f"Konvertierungsfehler_{suffix}"
        if step_type in {"file_list", "zip_content", "csv_merge"} and settings.get("excluded_output") == "__AUTO__":
            settings["excluded_output"] = f"Ausgeschlossene_Eintraege_{suffix}"
        if step_type == "xml_read" and settings.get("rejected_output") == "__AUTO__":
            settings["rejected_output"] = f"Abgewiesene_XML_{suffix}"
        description = limit_description(self.description_edit.toPlainText())
        result.update({
            "id": step_id,
            "name": self._resolved_name(),
            "description": description if description.strip() else "",
            "description_important": self.description_important_check.isChecked(),
            "type": step_type,
            "output": output,
            "inputs": inputs,
            "schema": self._compute_schema(step_type, settings, inputs),
            "settings": settings,
        })
        if step_type == "excel_export":
            ensure_excel_passthrough_specs(result, sources=configured_excel_sources(result))
        return result
