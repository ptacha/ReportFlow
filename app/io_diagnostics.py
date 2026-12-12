"""Actionable file diagnostics without changing reader or publication semantics."""
from __future__ import annotations

import csv


class CSVEncodingError(UnicodeDecodeError):
    """Retain the strict decoder exception contract while naming the source."""
    def __init__(self, error: UnicodeDecodeError, source: str, encoding: str):
        super().__init__(error.encoding, error.object, error.start, error.end, error.reason)
        self.message = (f'CSV-Datei "{source}" konnte mit der Kodierung "{encoding}" nicht gelesen werden. '
                        'Die tatsächliche Dateikodierung prüfen und in der CSV-Aufgabe auswählen')
        if error.reason.startswith('BOM-Konflikt:'):
            self.message += f'. {error.reason}'

    def __str__(self) -> str:
        return self.message


def csv_read_error(error: Exception, source: str, encoding: str) -> Exception:
    if isinstance(error, UnicodeDecodeError):
        return CSVEncodingError(error, source, encoding or error.encoding)
    return csv.Error(
        f'CSV-Datei "{source}" enthält ungültige Anführungszeichen oder ein unvollständiges Datenfeld '
        f'(Kodierung "{encoding}"). Anführungszeichen und CSV-Format in der Quelldatei prüfen'
    )


def file_access_error(source: str, *, output: bool = False) -> PermissionError:
    action = 'geschrieben' if output else 'gelesen'
    return PermissionError(
        f'Datei "{source}" konnte nicht {action} werden. '
        'Datei in Excel oder einem anderen geöffneten Programm schließen und Zugriffsrechte prüfen'
    )


def excel_format_error(source: str) -> ValueError:
    return ValueError(
        f'Excel-Datei "{source}" ist beschädigt oder besitzt kein gültiges Excel-Format. '
        'Datei in Excel öffnen und erneut als .xlsx oder .xls speichern oder eine unbeschädigte Datei auswählen'
    )


def mdb_failure_message(source: str, table: str, primary: Exception | None) -> str:
    reason = str(primary or '').casefold()
    location = f'MDB-Datei "{source}", Tabelle "{table}"'
    if any(word in reason for word in ('nicht gefunden', 'not found', 'does not exist')):
        return location + ': Tabelle nicht gefunden. MDB-Struktur erneut lesen und eine vorhandene Tabelle auswählen'
    if isinstance(primary, PermissionError) or any(word in reason for word in ('permission denied', 'access denied', 'zugriff verweigert', 'bereits verwendet')):
        return location + ': Datei konnte nicht geöffnet werden. Datei in Access oder einem anderen Programm schließen und Zugriffsrechte prüfen'
    return (location + ' konnte mit keinem Reader zuverlässig gelesen werden. '
            'Datei auf Beschädigung prüfen, MDB-Struktur erneut lesen und Tabelle auswählen. '
            'Technische Reader-Details stehen im Fehlerprotokoll. Die Aufgabe wurde ohne Ausgabe beendet')


def check_excel_destination_before_publish(path, probe) -> None:
    """Reject an existing or ambiguous destination before atomic publication."""
    state, detail = probe(path)
    if state == "exists":
        raise FileExistsError(
            f"Ausgabedatei ist bereits vorhanden: {path}. "
            "Überschreiben aktivieren oder anderen Dateinamen wählen"
        )
    if state in {"directory", "unknown"}:
        raise OSError(f"Ausgabedatei kann nicht sicher geprüft werden: {path} ({detail or state})")
