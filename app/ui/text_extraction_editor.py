"""Inline rules for text extraction, using the runtime's shared validator."""
from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QLineEdit,
    QMenu, QSizePolicy, QToolButton, QWidget,
)

from app.core.text_extraction import normalize_extraction_rules
from app.ui.dialogs import (
    DeferredPopupComboBox, FilterValueEdit, FORM_CONTROL_HEIGHT, SimpleTableEditor, TABLE_CONTROL_ROW_HEIGHT,
    TABLE_ACTION_ICON_PROPERTY, _readonly_table_item, _set_full_width_add_enabled,
    configure_line_edit,
)
from app.ui.theme import ERROR_BACKGROUND, ERROR_BORDER, ERROR_TEXT
from app.ui.warning_note import WarningNoteLabel


FUNCTION_ITEMS = [
    ("Linker Teil", "left"), ("Rechter Teil", "right"),
    ("Teil ab Position", "position"), ("Nach Trennzeichen", "delimiter"),
]
ERROR_ITEMS = [("Leere Zelle", "empty"), ("Fester Wert", "fixed"), ("Abbruch", "abort")]
ROW_HEIGHT = TABLE_CONTROL_ROW_HEIGHT
DEFAULT_WIDTHS = [160, 170, 185, 230, 230]


class TextExtractionEditor(SimpleTableEditor):
    """Every parameter is edited in its row; no parameter dialogs are used."""

    changed = Signal()

    def __init__(self, rules=None, columns=None, parent=None, *, error_mode="empty", fixed_value=""):
        self._controls: list[dict[str, Any]] = []
        self._columns_known = columns is not None
        self._columns = list(dict.fromkeys(str(value) for value in (columns or [])))
        self._loading = True
        self._automatic_widths = True
        self._setting_widths = False
        self._errors: list[str] = []
        self._error_mode = error_mode
        self._fixed_value = fixed_value
        super().__init__(["Neue Spalte", "Quellspalte", "Funktion", "Parameter A", "Parameter B"], parent=parent)
        self.setObjectName("TextExtractionEditor")
        self.table.setObjectName("TextExtractionRules")
        self.table.setAccessibleName("Extraktionen von Teiltexten")
        self.table.setMinimumWidth(0)
        self.table.setFixedHeight(4 * ROW_HEIGHT + FORM_CONTROL_HEIGHT + 48)
        self.table.viewport().installEventFilter(self)
        self.table.horizontalHeader().setMinimumSectionSize(90)
        for column in range(5):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        self.reset_column_widths()
        self.table.horizontalHeader().sectionResized.connect(self._section_resized)
        self.table.horizontalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.horizontalHeader().customContextMenuRequested.connect(self._header_menu)
        self.error_note = WarningNoteLabel(parent=self)
        self.error_note.setObjectName("TextExtractionValidation")
        self.action_layout.addWidget(self.error_note)
        self.set_definitions(rules or [])

    def reset_column_widths(self):
        self._automatic_widths = True
        available = self.table.viewport().width() - self.table.columnWidth(self._action_column)
        widths = list(DEFAULT_WIDTHS)
        if available >= 450:
            widths = [max(90, round(available * width / sum(DEFAULT_WIDTHS))) for width in DEFAULT_WIDTHS]
            widths[-1] += available - sum(widths)
        self._setting_widths = True
        try:
            for column, width in enumerate(widths):
                self.table.setColumnWidth(column, width)
        finally:
            self._setting_widths = False

    def _section_resized(self, column, _old_size, _new_size):
        if column < 5 and not self._setting_widths:
            self._automatic_widths = False

    def _header_menu(self, point):
        menu = QMenu(self.table)
        action = menu.addAction("Spaltenbreiten zurücksetzen")
        action.triggered.connect(self.reset_column_widths)
        menu.exec(self.table.horizontalHeader().mapToGlobal(point))

    def _append_add_row(self):
        from app.ui.dialogs import _append_full_width_add_row
        _append_full_width_add_row(self.table, self._add_inline_row)

    def _can_add_row(self):
        return bool(self._columns) and not self.has_incomplete_required_rows()

    def _refresh_add_button_state(self):
        _set_full_width_add_enabled(self.table, self._can_add_row())

    @staticmethod
    def _host(control):
        host = QWidget()
        layout = QHBoxLayout(host)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(control)
        return host

    def _line(self, value, placeholder, *, prefixed=False):
        cls = FilterValueEdit if prefixed else QLineEdit
        edit = configure_line_edit(cls("" if value is None else str(value), self.table))
        edit.setPlaceholderText(placeholder)
        edit.setMinimumWidth(0)
        edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        edit.installEventFilter(self)
        return edit

    def _combo(self, options, value):
        combo = DeferredPopupComboBox(310, self.table)
        combo.setFixedHeight(FORM_CONTROL_HEIGHT)
        combo.setMinimumWidth(0)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(1)
        combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        for label, data in options:
            combo.addItem(label, data)
        if combo.findData(value) < 0 and value:
            combo.addItem(str(value) + " (nicht verfügbar)", value)
        combo.setCurrentIndex(max(0, combo.findData(value)))
        combo.installEventFilter(self)
        return combo

    def add_extraction(self, rule=None, *, emit=True):
        rule = copy.deepcopy(rule) if isinstance(rule, dict) else {}
        function = rule.get("function", "left")
        first = rule.get("start", 1) if function == "position" else rule.get("delimiter", "") if function == "delimiter" else rule.get("count", 1)
        second = rule.get("count", 1) if function == "position" else rule.get("part_number", 1) if function == "delimiter" else ""
        row = self._data_row_count()
        self.table.insertRow(row)
        controls = {
            "name": self._line(rule.get("name", ""), "Name der neuen Spalte"),
            "column": self._combo([("Nicht ausgewählt", ""), *[(c, c) for c in self._columns]], rule.get("column", "")),
            "function": self._combo(FUNCTION_ITEMS, function),
            "parameter_a": self._line(first, "", prefixed=True),
            "parameter_b": self._line(second, "", prefixed=True),
            "_function": function,
        }
        self._controls.append(controls)
        for column, widget in enumerate([self._host(controls["name"]), self._host(controls["column"]),
                                          self._host(controls["function"]), self._host(controls["parameter_a"]), self._host(controls["parameter_b"])]):
            self.table.setItem(row, column, _readonly_table_item())
            self.table.setCellWidget(row, column, widget)
        self.table.setRowHeight(row, ROW_HEIGHT)
        for control in controls.values():
            if isinstance(control, QLineEdit):
                control.textChanged.connect(lambda _text, c=controls: self._edited(c))
            elif isinstance(control, QComboBox):
                control.currentIndexChanged.connect(lambda _index, c=controls: self._edited(c))
        self._sync_row(controls)
        self._refresh_actions()
        self._refresh_validation()
        if emit and not self._loading:
            self.changed.emit()

    def controls(self, row):
        return {key: value for key, value in self._controls[row].items() if not key.startswith("_")}

    def _sync_row(self, controls):
        function = controls["function"].currentData()
        first, second = controls["parameter_a"], controls["parameter_b"]
        previous = controls["_function"]
        if function != previous:
            count = first.text() if previous in {"left", "right"} else second.text() if previous == "position" else "1"
            values = ("1", count) if function == "position" else ("", "1") if function == "delimiter" else (count, "")
            for control, text in zip((first, second), values):
                blocked = control.blockSignals(True)
                control.setText(text)
                control.blockSignals(blocked)
            controls["_function"] = function
        prefixes = {"left": ("Anzahl", ""), "right": ("Anzahl", ""),
                    "position": ("Position", "Anzahl"), "delimiter": ("Trennzeichen", "Teilnummer")}.get(function, ("", ""))
        first.set_prefix(prefixes[0])
        second.set_prefix(prefixes[1])
        first.set_space_markers_enabled(function == "delimiter")
        second.set_space_markers_enabled(False)
        second.setEnabled(function in {"position", "delimiter"})
        row = self._controls.index(controls) + 1
        for control, prefix in zip((first, second), prefixes):
            control.setAccessibleName(f"Extraktion {row}: {prefix or 'Parameter B'}")

    def _edited(self, controls):
        if self._loading or controls not in self._controls:
            return
        self._sync_row(controls)
        self._refresh_validation()
        self.changed.emit()

    def eventFilter(self, watched, event):
        if watched is self.table.viewport() and event.type() == QEvent.Type.Resize and self._automatic_widths and not self._setting_widths:
            self.reset_column_widths()
        if event.type() == QEvent.Type.FocusIn:
            for row, controls in enumerate(self._controls):
                if watched in controls.values():
                    self.table.setCurrentCell(row, 0)
                    break
        return super().eventFilter(watched, event)

    def _raw_rule(self, controls):
        function = controls["function"].currentData()
        result = {"name": controls["name"].text(), "column": controls["column"].currentData() or "",
                  "function": function}
        if function in {"left", "right"}:
            result["count"] = controls["parameter_a"].text()
        elif function == "position":
            result.update(start=controls["parameter_a"].text(), count=controls["parameter_b"].text())
        elif function == "delimiter":
            result.update(delimiter=controls["parameter_a"].text(), part_number=controls["parameter_b"].text())
        return result

    def raw_definitions(self):
        return [self._raw_rule(controls) for controls in self._controls]

    def validated_definitions(self):
        normalized = normalize_extraction_rules(self.raw_definitions(), self._columns if self._columns_known else None,
            error_mode=self._error_mode, fixed_value=self._fixed_value)
        return [{key: value for key, value in rule.items() if key not in {"error_mode", "fixed_value"}} for rule in normalized]

    def set_error_policy(self, error_mode, fixed_value=""):
        if (self._error_mode, self._fixed_value) == (error_mode, fixed_value):
            return
        self._error_mode, self._fixed_value = error_mode, fixed_value
        self._refresh_validation()
        self.changed.emit()

    def definitions(self):
        try:
            return self.validated_definitions()
        except ValueError:
            return self.raw_definitions()

    def validation_errors(self):
        if not self._controls:
            return ["Mindestens eine Extraktion hinzufügen."]
        try:
            self.validated_definitions()
        except ValueError as error:
            return [str(error)]
        return []

    def is_complete(self):
        return bool(self._controls) and not self.validation_errors()

    def has_incomplete_required_rows(self):
        return bool(self._controls) and not self.is_complete()

    @staticmethod
    def _mark(control, invalid):
        control.setProperty("extractionInvalid", invalid)
        kind = "QComboBox" if isinstance(control, QComboBox) else "QLineEdit"
        control.setStyleSheet(f"{kind} {{ background-color: {ERROR_BACKGROUND}; color: {ERROR_TEXT}; border: 1px solid {ERROR_BORDER}; }}" if invalid else "")

    def _refresh_validation(self):
        if self._loading:
            return
        names = [str(rule["name"]).strip().casefold() for rule in self.raw_definitions()]
        probe_name = "Prüfziel"
        while probe_name.casefold() in {c.casefold() for c in self._columns}:
            probe_name += "_"
        source = self._columns[0] if self._columns else "Prüfquelle"
        for row, controls in enumerate(self._controls):
            raw = self._raw_rule(controls)
            parameters = {"left": {"parameter_a": "count"}, "right": {"parameter_a": "count"},
                          "position": {"parameter_a": "start", "parameter_b": "count"},
                          "delimiter": {"parameter_a": "delimiter", "parameter_b": "part_number"}}.get(raw["function"], {})
            active = {"name", "column", "function", *parameters}
            for field in ("name", "column", "function", "parameter_a", "parameter_b"):
                invalid = False
                if field in active:
                    probe = {"name": probe_name, "column": source, "function": raw["function"] if raw["function"] in {v for _, v in FUNCTION_ITEMS} else "left",
                             "count": 1, "start": 1, "delimiter": "-", "part_number": 1}
                    actual_field = parameters.get(field, field)
                    probe[actual_field] = raw.get(actual_field)
                    try:
                        columns = self._columns if self._columns_known and (self._columns or field == "column") else None
                        normalize_extraction_rules([probe], columns)
                    except ValueError:
                        invalid = True
                    if field == "name" and names[row] and names.count(names[row]) > 1:
                        invalid = True
                self._mark(controls[field], invalid)
        self._errors = self.validation_errors()
        self.error_note.setText(self._errors[0] if self._controls and self._errors else "")
        self.error_note.set_warning(bool(self._controls and self._errors))
        self.error_note.setVisible(bool(self._controls and self._errors))
        self._refresh_add_button_state()

    def _refresh_actions(self):
        # QTableWidget defers deletion of replaced cell widgets. Hide them now
        # so a refresh never paints a previous action host at viewport (0, 0).
        for host in self.table.findChildren(QWidget, "TableActionCell"):
            host.hide()
        super()._refresh_actions()
        labels = {"edit": "bearbeiten", "delete": "löschen", "up": "nach oben", "down": "nach unten"}
        fields = {"name": "Neue Spalte", "column": "Quellspalte", "function": "Funktion"}
        for row, controls in enumerate(self._controls):
            for field, control in controls.items():
                if isinstance(control, (QLineEdit, QComboBox)):
                    control.setObjectName("Extraction_" + field)
                    prefix = control._prefix.text() if field in {"parameter_a", "parameter_b"} else fields[field]
                    control.setAccessibleName(f"Extraktion {row + 1}: {prefix or 'Parameter B'}")
            cell = self.table.cellWidget(row, self._action_column)
            for button in cell.findChildren(QToolButton):
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                button.setAccessibleName(f"Extraktion {row + 1} {labels.get(button.property(TABLE_ACTION_ICON_PROPERTY), '')}")
        from app.ui.dialogs import _full_width_add_button
        button = _full_width_add_button(self.table)
        if button:
            button.setAccessibleName("Extraktion hinzufügen")
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _add_inline_row(self):
        if not self._can_add_row():
            return
        self.add_extraction({"column": self._columns[0]})
        self._edit_row(len(self._controls) - 1)

    def _edit_row(self, row):
        if 0 <= row < len(self._controls):
            self.table.setCurrentCell(row, 0)
            self._controls[row]["name"].setFocus(Qt.FocusReason.OtherFocusReason)
            self._controls[row]["name"].selectAll()

    def _remove_row(self, row):
        if 0 <= row < len(self._controls):
            self._controls.pop(row)
            self.table.removeRow(row)
            self._refresh_actions()
            self._refresh_validation()
            self.changed.emit()

    def _move_row(self, row, delta):
        target = row + delta
        if 0 <= row < len(self._controls) and 0 <= target < len(self._controls):
            rules = self.raw_definitions()
            rules[row], rules[target] = rules[target], rules[row]
            self.set_definitions(rules)
            self.table.selectRow(target)
            self._edit_row(target)
            self.changed.emit()

    def set_definitions(self, rules):
        self._loading = True
        self._controls.clear()
        self.table.setRowCount(0)
        self._append_add_row()
        for rule in rules:
            self.add_extraction(rule, emit=False)
        self._loading = False
        self._refresh_actions()
        self._refresh_validation()

    def set_columns(self, columns):
        columns = list(dict.fromkeys(str(value) for value in columns))
        if self._columns_known and columns == self._columns:
            return
        self._columns_known, self._columns = True, columns
        for controls in self._controls:
            combo = controls["column"]
            selected = combo.currentData() or ""
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Nicht ausgewählt", "")
            for column in columns:
                combo.addItem(column, column)
            if selected and selected not in columns:
                combo.addItem(str(selected) + " (nicht verfügbar)", selected)
            combo.setCurrentIndex(max(0, combo.findData(selected)))
            combo.blockSignals(False)
        self._refresh_validation()
        self.changed.emit()
