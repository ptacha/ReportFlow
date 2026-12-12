from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from app.step_description import (
    TASK_DESCRIPTION_MAX_LENGTH,
    description_length_valid,
    limit_description,
    normalize_description,
    description_overflow_span,
    qt_text_position,
    python_text_position,
)


class DescriptionEdit(QPlainTextEdit):
    """Wrapping text-area editor for one-line task documentation."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checking = False
        self._last_inserted_end: int | None = None
        self.document().contentsChange.connect(self._record_document_change)
        self.textChanged.connect(self._enforce_length)

    def setPlainText(self, text: str) -> None:  # noqa: N802 - Qt API
        # Cap whole-document assignments before Qt receives them. This also clears
        # undo history, so loading cannot leave an oversized legacy state to undo to.
        super().setPlainText(limit_description(text))

    def load_description(self, text: str) -> None:
        self._checking = True
        try:
            self.setPlainText(text)
            self._last_inserted_end = None
        finally:
            self._checking = False

    def has_valid_length(self) -> bool:
        return description_length_valid(self.toPlainText())

    def insertFromMimeData(self, source) -> None:  # noqa: N802 - Qt API
        # Bound clipboard/drop input before insertion and preserve a selected
        # replacement as one undoable edit. Other input paths use the same guard.
        if self.isReadOnly() or not source.hasText():
            return
        text = normalize_description(source.text())
        if not text:
            return
        cursor = self.textCursor()
        room = TASK_DESCRIPTION_MAX_LENGTH - (len(self.toPlainText()) - len(cursor.selectedText()))
        text = text[:max(0, room)]
        if not text:
            return
        cursor.beginEditBlock()
        cursor.insertText(text)
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def inputMethodEvent(self, event) -> None:  # noqa: N802 - Qt API
        # Some input methods commit text without going through keyPressEvent().
        # Flatten hard line breaks there as well so every interactive input path
        # preserves the one-logical-line invariant.
        commit = event.commitString()
        normalized = normalize_description(commit)
        if normalized != commit:
            event.setCommitString(normalized, event.replacementStart(), event.replacementLength())
        super().inputMethodEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        # The field stays a wrapping text area for comfortable editing, but hard
        # line breaks are not part of task documentation. Enter is deliberately inert.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            return

        # Reject a plain keystroke at the ceiling before it enters undo history.
        shortcut = event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)
        insertion = event.text()
        if not shortcut and any(char.isprintable() for char in insertion):
            cursor = self.textCursor()
            remaining = TASK_DESCRIPTION_MAX_LENGTH - (len(self.toPlainText()) - len(cursor.selectedText()))
            # Tab, Backspace and other control keys retain their native behavior.
            if remaining <= 0:
                event.accept()
                return
        super().keyPressEvent(event)

    def _record_document_change(self, position: int, removed: int, added: int) -> None:
        if not self._checking:
            self._last_inserted_end = position + added

    def _enforce_length(self) -> None:
        if self._checking:
            return
        current = self.toPlainText()
        end = self._last_inserted_end
        self._last_inserted_end = None
        # A document replacement can include its final paragraph separator;
        # conversion clamps that sentinel to the real plain-text length.
        inserted_end = len(current) if end is None else python_text_position(current, end)
        overflow = description_overflow_span(current, TASK_DESCRIPTION_MAX_LENGTH, inserted_end)
        if overflow is not None:
            # Correct only the new excess, not the end of the existing document.
            # Join the correction to the initiating edit so undo does not expose
            # an intermediate oversized description. Preserve Unicode characters.
            self._checking = True
            try:
                start, end = overflow
                cursor = QTextCursor(self.document())
                cursor.joinPreviousEditBlock()
                cursor.setPosition(qt_text_position(current[:start]))
                cursor.setPosition(qt_text_position(current[:end]), QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                cursor.endEditBlock()
            finally:
                self._checking = False
