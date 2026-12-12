from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ExecutionUi43223Tests(unittest.TestCase):
    def test_terminal_uses_full_splitter_width(self):
        source = (ROOT / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn("layout.setContentsMargins(0, 0, 0, 0)", source)
        self.assertNotIn("layout.setContentsMargins(20, 8, 20, 8)", source)
        self.assertIn("padding: 8px 22px 8px 22px;", source)


if __name__ == "__main__":
    unittest.main()
