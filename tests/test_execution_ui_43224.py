from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ExecutionUi43224Tests(unittest.TestCase):
    def test_terminal_uses_external_scrollbars(self):
        source = (ROOT / "app" / "ui" / "terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn("QScrollBar(Qt.Orientation.Vertical, self)", source)
        self.assertIn("QScrollBar(Qt.Orientation.Horizontal, self)", source)
        self.assertIn("ScrollBarAlwaysOff", source)
        self.assertIn("layout.addWidget(self.vertical_scrollbar, 0, 1, 2, 1)", source)
        self.assertIn("layout.addWidget(self.horizontal_scrollbar,", source)

    def test_terminal_history_splitter_has_visible_grip(self):
        source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("class ExecutionSplitterHandle(QSplitterHandle)", source)
        self.assertIn("painter.drawLine(left, center - 2", source)
        self.assertIn("painter.drawLine(left, center + 1", source)
        self.assertIn("splitter = ExecutionSplitter(Qt.Orientation.Vertical)", source)
        self.assertIn("splitter.setHandleWidth(9)", source)


if __name__ == "__main__":
    unittest.main()
