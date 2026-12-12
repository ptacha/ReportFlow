"""Preview wrapping changes geometry without rewriting the cell's literal text."""
from __future__ import annotations

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication,QStyleOptionViewItem,QTableWidget,QTableWidgetItem

from app.system_columns import VOLLSTAENDIGER_PFAD
from app.ui.task_visuals import configure_preview_table_layout


def test_preview_preserves_item_text_spaces_and_user_data_across_relayout():
    app=QApplication.instance() or QApplication(['literal-preview'])
    values=[' A ','   ','A  B ','\u00a0A\u00a0','\tA\t','line1\nline2 ',
            ' A '+('long text  '*30)+' Z ']
    table=QTableWidget(len(values),1)
    table.setHorizontalHeaderLabels(['Literal'])
    for row,value in enumerate(values):
        item=QTableWidgetItem(value)
        item.setData(Qt.ItemDataRole.UserRole,{'source_row':row})
        table.setItem(row,0,item)
    table.resize(650,400)
    table.show()
    app.processEvents()
    try:
        identities=[id(table.item(row,0)) for row in range(len(values))]
        for width in (45,18,45):
            configure_preview_table_layout(table,wrap_chars=width)
            app.processEvents()
            assert [table.item(row,0).text() for row in range(len(values))]==values
            assert [table.item(row,0).data(Qt.ItemDataRole.DisplayRole) for row in range(len(values))]==values
            assert [table.item(row,0).data(Qt.ItemDataRole.UserRole) for row in range(len(values))]==[
                {'source_row':row} for row in range(len(values))]
            assert [id(table.item(row,0)) for row in range(len(values))]==identities
            assert table.wordWrap() and table.textElideMode()==Qt.TextElideMode.ElideNone
            assert table.rowHeight(len(values)-1)>table.rowHeight(0)
    finally:
        table.close()
        table.deleteLater()
        app.processEvents()


def test_preview_full_paths_wrap_at_separators_without_changing_item_values():
    app = QApplication.instance() or QApplication(['preview-full-path'])
    paths = [
        r'C:\Ordner Eins\Nächster Ordner\PDF Beispiele\Weitere Dateien\Test.pdf',
        r'\\Server\Freigabe\Ordner Eins\Nächster Ordner\PDF Beispiele\Weitere Dateien\Test.pdf',
    ]
    table = QTableWidget(len(paths), 2)
    table.setHorizontalHeaderLabels([VOLLSTAENDIGER_PFAD, 'Normale Spalte'])
    for row, path in enumerate(paths):
        item = QTableWidgetItem(path)
        item.setData(Qt.ItemDataRole.UserRole, {'row': row})
        table.setItem(row, 0, item)
        table.setItem(row, 1, QTableWidgetItem('Kurz'))
    table.resize(750, 420)
    table.show()
    try:
        configure_preview_table_layout(table)
        metrics = table.fontMetrics()
        table.setColumnWidth(0, metrics.horizontalAdvance('\\\\Server\\Freigabe\\Ordner Eins\\') + 16)
        app.processEvents()
        narrow_heights = [table.rowHeight(row) for row in range(len(paths))]
        delegate = table.itemDelegateForColumn(0)
        assert delegate is not None
        assert table.itemDelegateForColumn(1) is None
        roots = ['C:\\Ordner Eins\\', '\\\\Server\\Freigabe\\Ordner Eins\\']
        for row, (path, root) in enumerate(zip(paths, roots, strict=True)):
            index = table.model().index(row, 0)
            option = QStyleOptionViewItem()
            delegate.initStyleOption(option, index)
            lines = option.text.splitlines()
            assert len(lines) >= 3 and lines[0].startswith(root)
            assert all(line.endswith('\\') for line in lines[:-1])
            assert ''.join(lines) == path
            assert index.data(Qt.ItemDataRole.DisplayRole) == path
            assert index.data(Qt.ItemDataRole.UserRole) == {'row': row}

        table.setColumnWidth(0, max(metrics.horizontalAdvance(path) for path in paths) + 30)
        app.processEvents()
        assert all(table.rowHeight(row) < height for row, height in enumerate(narrow_heights))

        table.setHorizontalHeaderLabels(['Normale Spalte', 'Vollständiger Pfad'])
        configure_preview_table_layout(table)
        assert table.itemDelegateForColumn(0) is None
        assert table.itemDelegateForColumn(1) is delegate
    finally:
        table.close()
        table.deleteLater()
        app.processEvents()
