from pathlib import Path

from app.branding import APP_COPYRIGHT, APP_OFFLINE_NOTICE, APP_DEVELOPER, APP_RELEASE_DATE, APP_VERSION


def test_open_source_footer_branding() -> None:
    from app.branding import APP_LICENSE_ID, APP_ORIGINAL_AUTHORSHIP
    assert APP_VERSION == "7.5.1.1"
    assert APP_RELEASE_DATE == "28.11.2026"
    assert APP_DEVELOPER == "Andrey Shpak"
    assert APP_COPYRIGHT == "Copyright © 2025-2026 Andrey Shpak | ReportFlow 7.5.1.1 OCR | Open Source"
    assert APP_LICENSE_ID == "AGPL-3.0-only"
    assert APP_ORIGINAL_AUTHORSHIP == "Ursprüngliche Idee, Konzeption und Umsetzung: Andrey Shpak (shpak@outlook.com)"


def test_generated_comment_boilerplate_is_absent() -> None:
    forbidden = (
        "Выполняет внутреннюю операцию",
        "реализует внутреннюю логику ReportFlow",
        "Внутренняя логика ReportFlow для этого участка кода",
        "Табличный элемент настраивается здесь",
        "Структура данных и выбор колонок синхронизируются здесь",
        "Геометрия интерфейса настраивается здесь",
    )
    for root_name in ("app", "tools"):
        for path in Path(root_name).rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert not any(marker in source for marker in forbidden), path
