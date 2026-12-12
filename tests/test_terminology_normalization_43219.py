from __future__ import annotations
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]

class TerminologyNormalization43219Tests(unittest.TestCase):

    def test_visible_ui_uses_normalized_terms(self) -> None:
        from app.core.preview_limits import normalise_preview_row_limit
        assert normalise_preview_row_limit(1) == 1
        assert normalise_preview_row_limit(17) == 17
        assert normalise_preview_row_limit(100) == 100
        assert normalise_preview_row_limit(500) == 500
        assert normalise_preview_row_limit(0) == 1
        assert normalise_preview_row_limit(10001) == 10000

    def test_sysinfo_uses_client_facing_normalized_labels(self) -> None:
        source = (ROOT / 'app/tasks/excel_runtime.py').read_text(encoding='utf-8')
        for label in ('Datum und Uhrzeit der Berichtserstellung', 'Dateiname', 'Ausführungs-ID'):
            self.assertIn(label, source)

    def test_date_extension_and_excel_sheet_terms_are_explicit(self) -> None:
        source = (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
        self.assertIn('Dateiendung', source)
        self.assertIn('Tabellenblatt', source)
        self.assertIn('Nicht ausgewählt', source)
        self.assertIn('Ja/Nein (Boolean)', source)
if __name__ == '__main__':
    unittest.main()
