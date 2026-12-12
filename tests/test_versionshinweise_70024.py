"""The author's original Russian version table appears in the Copyright dialog."""

from __future__ import annotations

from html.parser import HTMLParser

from app.license_documents import _version_cell_html, copyright_html
from app.version_history import VERSION_HISTORY_ROWS, VERSION_HISTORY_TITLE


class TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_version_table = False
        self.table_seen = 0
        self.rows = []
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table_seen += 1
            self.in_version_table = True
        if self.in_version_table and tag == "tr":
            self._row = []
        if self.in_version_table and tag in {"td", "th"}:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if not self.in_version_table:
            return
        if tag in {"td", "th"} and self._cell is not None:
            self._row.append("".join(self._cell))
            self._cell = None
        if tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        if tag == "table":
            self.in_version_table = False


def test_versionshinweise_table_preserves_original_russian_rows_and_appends_current_note():
    assert VERSION_HISTORY_TITLE == "Versionshinweise"
    assert len(VERSION_HISTORY_ROWS) == 47
    earlier_rows = VERSION_HISTORY_ROWS[:-3]
    assert earlier_rows[-3] == ("7.3.2.0", 'Улучшение перформанса при массовой обработки файлов (XML, ZIP, PDF, CSV)')
    assert earlier_rows[-2] == ("7.3.2.1", "Ускорение обработки файлов за счёт отключения автообновления терминала по умолчанию")
    assert earlier_rows[-1] == (
        "**7.3.2.2 Reserve**",
        "Добавление статистики использования диска, очистки промежуточных таблиц и резервного копирования данных",
    )
    assert VERSION_HISTORY_ROWS[-3] == ("7.4.1.1", "Улучшение перформанса по распознованию баркодов на PDF страницах")
    assert VERSION_HISTORY_ROWS[-2] == (
        "**7.5.1.1 OCR**",
        "Поиск текста в PDF и изображениях, растровый OCR от 64 ГБ, 8 ядер и 16 потоков, учёт страниц и проверка пустых листов, группировка таблиц и экспорт в CSV",
    )
    assert VERSION_HISTORY_ROWS[-1] == ("7.5.1.2", "Добавление опции поиска сломанных баркодов на базе Code-128")
    html = copyright_html()
    parser = TableParser()
    parser.feed(html)
    assert parser.table_seen == 1
    assert '<table border="0"' in html
    assert '<table border="1"' not in html
    assert '<th' not in html
    assert 'Beschreibung der Änderungen' not in html
    assert ('<p><a href="#top">Zurück zum Inhalt</a></p>'
            '<p style="margin: 0">&nbsp;</p>'
            '<table border="0"') in html
    expected_rows = [
        [version.replace("**", ""), description.replace("**", "")]
        for version, description in VERSION_HISTORY_ROWS
    ]
    assert parser.rows == expected_rows
    assert all(any("А" <= c <= "я" or c == "ё" for c in description) for _, description in VERSION_HISTORY_ROWS)
    assert all(not description.endswith(".") for _, description in VERSION_HISTORY_ROWS)
    assert all(not description.endswith(chr(0x2014)) for _, description in VERSION_HISTORY_ROWS)


def test_original_named_milestones_are_emphasized_and_verbatim():
    rows = dict((name.replace("**", ""), description) for name, description in VERSION_HISTORY_ROWS)
    assert rows["0.1"].startswith("**Середина 2025 года. Внутренняя разработка.**")
    assert rows["0.7.7 Alpha"].startswith("**Переименование FileFlow в IM ReportFlow.**")
    assert rows["3.x Beta"].startswith("**Переименование IM ReportFlow в ReportFlow.**")
    assert rows["5.0.0.1 Release"].startswith("**Начало августа 2026 года. Первый официальный выпуск ReportFlow.**")
    assert rows["7.0 Final"].startswith("**Начало октября 2026 года. Завершение основного этапа разработки ReportFlow.**")
    assert rows["7.0.0.21-7.1.0.1"].startswith("Оптимизация экспорта Excel")
    assert rows["7.1.0.2-7.1.0.6"] == (
        "Введение баланса записей с контролем источников и исключений, "
        "упрощение и структурирование настроек консолидации таблиц по ключам"
    )
    assert rows["7.1.0.7-7.1.0.9"] == (
        "Введение задачи аудита данных с проверкой значений колонок по настраиваемым условиям"
    )
    earlier_rows = VERSION_HISTORY_ROWS[:-3]
    assert earlier_rows[-12][0] == "7.1.0.7-7.1.0.9"
    assert earlier_rows[-11][0] == "7.2.0.1"
    assert earlier_rows[-10][0] == "**7.2.0.2 Core**"
    assert earlier_rows[-9][0] == "7.3.0.1"
    assert earlier_rows[-8][0] == "7.3.0.2"
    assert earlier_rows[-7][0] == "7.3.1.1"
    assert earlier_rows[-6][0] == "7.3.1.2"
    assert earlier_rows[-4][0] == "7.3.1.4"
    assert earlier_rows[-5][0] == "**7.3.1.3 Signatur**"
    assert rows["7.3.1.4"] == "Добавление новой задачи по извлечению частей текста по заданному параметру"
    assert rows["7.2.0.1"].startswith("Расширение обработки PDF внутри ZIP-архивов")
    assert rows["7.2.0.2 Core"] == (
        "Увеличение скорости обработки по правилу 3-6-9 с динамическим контролем "
        "RAM (оперативной памяти) и CPU (процессора)"
    )
    assert rows["7.3.0.1"] == ("Добавление новой задачи по экспорту записей в CSV "
                                                    "для создания мета-данных в формате CSV")
    assert rows["7.3.0.2"].startswith("Расширение анализа PDF")
    assert rows["7.3.1.1"] == "Аварийный выход через диалоговое окно, дополнительная стабилизация CSV-настроек"
    assert rows["7.3.1.2"] == "Улучшение баланса записей и обработки файлов Excel (в связи со специфическими функциями некоторых файлов). Введение подсветки неиспользуемых таблиц в полном объеме"
    assert rows["7.3.1.3 Signatur"] == (
        "Введение избранных сценариев, цветовой индикации выполняющихся сценариев "
        "и защиты от удаления сценариев с открытыми файлами. "
        "Цифровая подпись официальных Windows-EXE сертификатом автора"
    )
    html = copyright_html()
    for milestone in ("0.7.7 Alpha", "3.x Beta", "5.0.0.1 Release", "7.0 Final", "7.2.0.2 Core", "7.3.1.3 Signatur"):
        assert f"<b>{milestone}</b>" in html
    assert "<b>7.3.2.2 Reserve</b>" in html
    assert "<b>7.5.1.1 OCR</b>" in html
    assert "<b>7.0.0.21-7.1.0.1</b>" not in html
    assert "<b>7.1.0.2-7.1.0.6</b>" not in html
    assert "7.1.0.2 - по актуальную версию" not in html
    assert "<b>7.2.0.1</b>" not in html
    for numeric_version in ("0.1", "7.3.1.4", "7.3.2.0", "7.3.2.1", "7.4.1.1", "7.5.1.2"):
        assert f"<b>{numeric_version}</b>" not in html
    assert "<b>7.3.0.1</b>" not in html
    assert "<b>7.3.0.2</b>" not in html
    assert "<b>7.3.1.1</b>" not in html
    assert "<b>7.3.1.2</b>" not in html


def test_versionshinweise_is_reachable_without_external_navigation_and_keeps_license():
    html = copyright_html()
    assert '<a href="#versionshinweise">Versionshinweise</a>' in html
    assert '<a name="versionshinweise"></a>' in html
    assert html.index('<a name="overview"></a>') < html.index('<a name="versionshinweise"></a>')
    assert html.index('<a name="versionshinweise"></a>') < html.index('<a name="reportflow-agplv3"></a>')
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in html
    assert "Copyright © 2025-2026 Andrey Shpak" in html
    assert "http://" not in html


def test_version_history_escape_and_bold_are_safe():
    assert _version_cell_html('A & <bad> **жирный**') == 'A &amp; &lt;bad&gt; <b>жирный</b>'
