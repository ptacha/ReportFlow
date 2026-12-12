# ReportFlow

Version **7.5.1.2**, 12.12.2026

Kostenlose Open-Source-Anwendung für Windows 10 und 11 zur automatisierten Datenverarbeitung und Berichterstellung. Die Verarbeitung erfolgt auf dem eigenen Rechner, auch für Dateien aus dem internen Netzwerk.

## Neu in dieser Version

- Optionale Suche nach beschädigten Code-128-Barcodes anhand von Code-39-Mustern ohne Start- und Stoppzeichen.
- Optionale Suche auf PDF-Seiten bis zu einer einstellbaren Größe in KB. Die Ergebnistabelle zeigt die Seitengröße in Bytes und den Grund für übersprungene Seiten.

## Vorherige Änderungen

Version 7.5.1.1 OCR

- Seitenübersicht und optionale Prüfung auf leere Seiten in der Analyse von PDF-Dateien.
- Texterkennung und Textsuche in PDF-Dateien und Bildern. Die automatische Wahl der Textquelle verwendet geeigneten vorhandenen PDF-Text und erkennt bei Bedarf Text lokal mit Windows OCR. Windows OCR bevorzugt Deutsch und verwendet sonst Englisch. Treffer werden je Seite und Suchbegriff zusammengefasst oder als einzelne Zeilen ausgegeben.
- Bildbasierte Texterkennung ist vorläufig ab 64 GB installiertem RAM, 8 physischen Prozessorkernen und 16 logischen Prozessoren verfügbar. Auf anderen Rechnern steht die Suche in vorhandenen PDF-Textschichten unter `Nur PDF-Textschicht` zur Verfügung.
- Optionale Randprüfung für PDF-Seiten und Bilder. Die Tabelle Textrand zeigt betroffene Ränder, den gemessenen Mindestabstand und einen Textausschnitt. Die Randbreite liegt zwischen 0,1 und 5 mm. Bei Bildern ohne Auflösungsmetadaten kann die Bildauflösung für diese Prüfung angegeben werden.
- Optionale Prüfung der Textausrichtung pro Seite. Die Tabelle Textausrichtung zeigt die empfohlene Drehung im Uhrzeigersinn und eine Begründung. Die Ergebnisse lassen sich filtern und als CSV exportieren.
- Gruppierung und Aggregation von Tabellen sowie Export einer Tabelle in eine CSV-Datei.
- Filterung und XML-Import verwenden in der Vorschau die vollständige Liste der ZIP-Einträge. Die XML-Vorschau liest bis zu 25 passende Dokumente.
- Nach einem Zeitlimit bietet die XML-Strukturerkennung einen neuen Versuch mit bis zu fünf Minuten an.

Version 7.4.1.1

Verbesserte Erkennungsleistung für Barcodes auf PDF-Seiten

Version 7.3.2.2 Reserve

Добавление статистики использования диска, очистки промежуточных таблиц и резервного копирования данных

Diese Version ergänzt eine Übersicht zur Datenträgerbelegung, die Bereinigung von Zwischentabellen und die Datensicherung.

Das Datenbanksymbol neben der Suche unter **Szenarien** öffnet die **Speicherbelegung** mit der Größe des Datenordners, der Zwischentabellen und der internen Ergebnisdateien. Die Papierkorb-Schaltflächen dienen der **Bereinigung des Vorschau-Caches** und der **Bereinigung alter Tabellen**. Sie entfernen jeweils ungenutzte Vorschaudaten oder freigegebene Zwischentabellen früherer Ausführungen. Das Fenster zeigt für beide Aktionen den freigebbaren Speicherplatz an.

ReportFlow speichert Sicherungen im Ordner `Temp` auf dem Windows-Systemlaufwerk, zum Beispiel unter `C:\Temp\ReportFlow_Data_Reserve_JJJJ-MM-TT_HH-MM-SS.zip`. Das Fenster zeigt den vollständigen Speicherpfad vor der Sicherung an. Mit **Sicherung erstellen** können Ergebnisdateien und Zwischentabellen ein- oder ausgeschlossen werden. Die optionale **Automatische Sicherung beim Schließen** speichert Szenarien, Einstellungen und Verlauf bei Änderungen. Bisherige Kopien bleiben erhalten.

Version 7.3.2.1

Ускорение обработки файлов за счёт отключения автообновления терминала по умолчанию

Die automatische Aktualisierung des Terminals ist standardmäßig ausgeschaltet. Das Ausführungsprotokoll wird weiterhin vollständig gespeichert. Die Live-Anzeige lässt sich bei Bedarf über "Automatische Aktualisierung" einschalten.

Version 7.3.2.0

Улучшение перформанса при массовой обработки файлов (XML, ZIP, PDF, CSV)

Die Verarbeitung größerer XML-, ZIP-, PDF- und CSV-Dateimengen vermeidet wiederholtes Lesen derselben Quelldaten. XML-Dokumente werden beim Einlesen zugleich ausgewertet und auf Datenträger zwischengespeichert. ZIP-Verzeichnisse werden innerhalb einer Verarbeitung wiederverwendet. Für die erweiterte PDF-Analyse wird derselbe entpackte PDF-Inhalt für die ausgewählten Prüfungen verwendet.

Beim Zusammenführen von CSV-Dateien werden kleine Datenmengen zu begrenzten Schreibblöcken zusammengefasst, während jede Quelldatei nur einmal gelesen wird. Bei passender Spaltenstruktur wird die bereits geschriebene Ergebnistabelle direkt übernommen. Zusätzliche Projektionen bleiben für Fälle erhalten, in denen Spaltenauswahl, fehlende Felder oder die endgültige Spaltenreihenfolge sie erfordern.

Für die manuelle CSV-Verarbeitung gibt es nur die Kopfzeileneinstellungen "Vorhanden" und "Nicht vorhanden". Die Einstellung gilt für jede Datei. Die frühere gespeicherte Einstellung "Nur erste Datei mit Kopfzeile" wird als "Vorhanden" für jede Datei übernommen.

Nach erfolgreichem Einlesen arbeitet das Szenario mit den importierten Daten. Die abschließende erneute Prüfung von Größe und Änderungszeit der Originaldateien entfällt. Änderungen nach dem Einlesen werden bei einer erneuten Ausführung berücksichtigt. Lese- und Formatprüfungen sowie der Schutz vor dem Überschreiben von Quelldateien bleiben erhalten.

Die PDF-Analyse zeigt eingeplante und abgeschlossene Dateien mit ihrem Quellpfad im Ausführungsprotokoll. Auch wenn eine frühere PDF-Datei noch bearbeitet wird, erscheinen die Abschlüsse späterer Dateien sofort. Bei längerer Verarbeitung wird alle zehn Sekunden der Stand der ausstehenden Ergebnisse mit Dateiname und Wartezeit angezeigt. Dafür werden die Quelldateien nicht erneut abgefragt. Die Reihenfolge der gespeicherten Ergebnisse bleibt erhalten.

Version 7.3.2.0 wird getrennt von 7.3.1.4 erstellt. Spalten, Datentypen und Dateireihenfolge bleiben erhalten.

## Ordnung der Szenarien

Szenarien lassen sich mit dem Stern als Favorit oder mit dem Schachtelsymbol als archiviert markieren. Eine Karte kann nur eine dieser Markierungen tragen. Erneutes Anklicken der aktiven Markierung stellt die normale Ansicht wieder her.

Favoriten stehen oben, normale Szenarien in der Mitte und archivierte Szenarien unten. Die Gruppen sind jeweils alphabetisch sortiert und durch Linien voneinander getrennt. Die Schaltfläche zum Erstellen eines Szenarios bleibt vor dem Archiv. Die Markierung wird unabhängig vom Szenarioinhalt gespeichert.

## Extraktion von Teiltexten

Добавление новой задачи по извлечению частей текста по заданному параметру

Die neue Aufgabe **Extraktion von Teiltexten** befindet sich unter **Transformationen**. Jedes Extraktionsregelwerk ergänzt eine neue Textspalte; die Ausgangsspalten sowie die Reihenfolge und Anzahl der Zeilen bleiben erhalten. Mehrere Regeln lassen sich direkt in der Tabelle konfigurieren.

| Funktion | Einstellungen | Beispiel für `AB-001234-DE` |
| --- | --- | --- |
| Linker Teil | Zeichenanzahl | 2 Zeichen → `AB` |
| Rechter Teil | Zeichenanzahl | 2 Zeichen → `DE` |
| Teil ab Position | Startposition und Zeichenanzahl | Position 4, 6 Zeichen → `001234` |
| Nach Trennzeichen | Trennzeichen und Teilnummer | `-`, Teil 2 → `001234` |

Positionen und Teilnummern beginnen bei 1. Bei der Auswahl nach Trennzeichen bezeichnet Teil 1 den Text vor dem ersten Trennzeichen, Teil 2 den Text zwischen dem ersten und zweiten Trennzeichen und so weiter. Leere Teile werden mitgezählt. Das Trennzeichen wird wörtlich verwendet und kann aus mehreren Zeichen bestehen.

Eine Zeichenanzahl von 0 ergibt eine leere Zeichenfolge. Bei einer größeren Zeichenanzahl wird der verfügbare Text verwendet. Texte werden vollständig und ohne automatische Entfernung von Leerzeichen verarbeitet. Führende Nullen bleiben bei Textwerten erhalten. Datumswerte werden in ihrem konfigurierten Anzeigeformat verarbeitet. Bereits durch eine Zahlenkonvertierung verlorene führende Nullen können nicht wiederhergestellt werden.

Für einen fehlenden Trennzeichen-Treffer oder eine nicht vorhandene Teilnummer wird die Fehlerbehandlung einmal für die gesamte Aufgabe festgelegt. Sie gilt für alle Extraktionsregeln:

- **Leere Zelle**: ein fehlender Ergebniswert (`NULL`)
- **Fester Wert**: der unveränderte Text aus dem Feld **Wert**
- **Abbruch**: Abbruch der Aufgabe mit Angabe der betroffenen Zeile und Spalte

Leere Ausgangswerte bleiben leer. Unzulässige Einstellungen und fehlende Quellspalten werden vor der Verarbeitung gemeldet.

## Leerzeichen in Werten

Textparameter, eigene Trennzeichen, Ersatzwerte, JOIN-Suffixe und eigene Datums-/Zeitmasken behalten führende und abschließende Leerzeichen. In den entsprechenden Eingabefeldern werden normale Leerzeichen gelb markiert. Listenwerte in Filtern und im Datenaudit werden einzeln bearbeitet; Leerzeichen und Satzzeichen gehören zum jeweiligen Wert. Bisher gespeicherte Datenaudit-Listen mit Semikolon behalten ihre bisherigen Vergleichswerte.

Excel-Blattnamen und Dateinamen innerhalb eines ZIP-Archivs werden unverändert ausgewählt. Der Zeilenumbruch im Datenvorschaufenster verändert den Zelltext nicht. Die ausdrücklich gewählte Entfernung von Rand-Leerzeichen in Schlüsseln und die Typkonvertierung behalten ihre eigene Funktion.

## Verwendung

Die signierte Windows-Ausgabe vollständig entpacken und die enthaltene EXE starten. Die benötigte Python-Umgebung ist bereits enthalten.

Für den Start aus diesem Quellarchiv Python 3.13 verwenden und `run_source.bat` ausführen. `run_tests.bat` führt die automatisierten Prüfungen aus. Zum Erstellen einer Windows-Ausgabe dient `build_windows.bat`.

## Projekt und Lizenz

- Projektseite: [ptacha.org](https://ptacha.org/)
- Veröffentlichungen: [Alle Versionen und ZIP-Dateien](https://github.com/ptacha/ReportFlow/releases)
- Fragen und Fehlerberichte: [GitHub Issues](https://github.com/ptacha/ReportFlow/issues)

Copyright © 2025–2026 Andrey Shpak. Ursprüngliche Idee, Konzeption und Umsetzung: Andrey Shpak.

ReportFlow steht unter der [GNU AGPLv3](LICENSE), SPDX-License-Identifier `AGPL-3.0-only`. Siehe auch [NOTICE](NOTICE). Hinweise zu Bibliotheken und portablen PDF-Werkzeugen befinden sich zusätzlich in der Anwendung unter **Copyright und Lizenzen** sowie bei den jeweiligen Komponenten.

Bei der Entwicklung und Überarbeitung des Programmcodes werden KI-gestützte Werkzeuge unterstützend eingesetzt.
