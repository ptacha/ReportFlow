from pathlib import Path


def test_main_window_is_maximized_on_its_first_show() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert "self.showMaximized()" in source
    assert "QTimer.singleShot(80, self._maximize_initial_window)" not in source


def test_initial_show_does_not_schedule_visible_geometry_corrections() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    start = source.index("    def open_workspace(self) -> None:")
    end = source.index("\n    def ", start + 8)
    block = source[start:end]
    assert block.count("self.prepare_workspace()") == 1
    assert "self.show()" not in block
    assert "QTimer.singleShot" not in block
