from app.excel_outputs import unique_excel_sheet_name


def test_duplicate_excel_sheet_names_use_space_numbering():
    used: set[str] = set()
    assert unique_excel_sheet_name("Daten", used) == "Daten"
    assert unique_excel_sheet_name("Daten", used) == "Daten 2"
    assert unique_excel_sheet_name("Daten", used) == "Daten 3"


def test_duplicate_excel_sheet_names_are_case_insensitive():
    used: set[str] = set()
    assert unique_excel_sheet_name("Daten", used) == "Daten"
    assert unique_excel_sheet_name("daten", used) == "daten 2"


def test_duplicate_excel_sheet_name_keeps_31_character_limit():
    used: set[str] = set()
    long_name = "A" * 40
    first = unique_excel_sheet_name(long_name, used)
    second = unique_excel_sheet_name(long_name, used)
    assert len(first) == 31
    assert len(second) == 31
    assert second.endswith(" 2")


def test_excel_sheet_name_replaces_forbidden_characters():
    used: set[str] = set()
    assert unique_excel_sheet_name("A/B:C", used) == "A_B_C"
