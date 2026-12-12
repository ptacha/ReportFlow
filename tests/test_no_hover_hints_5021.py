from pathlib import Path

from app.branding import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_release_5021_has_no_tooltips_or_hover_help_apis():
    assert APP_VERSION == "7.5.1.2"
    forbidden = (
        ".setToolTip(",
        ".setStatusTip(",
        ".setWhatsThis(",
        "QToolTip",
        "ToolTipRole",
        "StatusTipRole",
        "WhatsThisRole",
    )
    offenders: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for marker in forbidden:
            if marker in source:
                offenders.append(f"{path.relative_to(ROOT)}: {marker}")
    assert not offenders, "Hover-/Tooltip-Hinweise gefunden: " + "; ".join(offenders)
