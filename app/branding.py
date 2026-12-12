from __future__ import annotations

APP_NAME = "ReportFlow"
APP_TAGLINE = "Szenarien für automatisierte Datenverarbeitung und Berichterstellung"
APP_VERSION = "7.5.1.1"
APP_RELEASE_STAGE = "OCR"
APP_RELEASE_DATE = "28.11.2026"
APP_DEVELOPER = "Andrey Shpak"
APP_SUPPORT_EMAIL = "shpak@outlook.com"
APP_REPOSITORY_URL = "https://github.com/ptacha/ReportFlow"
APP_LICENSE_ID = "AGPL-3.0-only"
APP_LICENSE_NAME = "GNU Affero General Public License, Version 3 (AGPLv3)"
APP_COPYRIGHT_NOTICE = f"Copyright © 2025-2026 {APP_DEVELOPER}"
APP_ORIGINAL_AUTHORSHIP = f"Ursprüngliche Idee, Konzeption und Umsetzung: {APP_DEVELOPER} ({APP_SUPPORT_EMAIL})"
APP_COPYRIGHT = f"{APP_COPYRIGHT_NOTICE} | {APP_NAME} {APP_VERSION}{' ' + APP_RELEASE_STAGE if APP_RELEASE_STAGE else ''} | Open Source"
APP_LICENSE_DISTRIBUTION_NOTICE = (
    f"ReportFlow wird unter der {APP_LICENSE_NAME}, SPDX-License-Identifier: {APP_LICENSE_ID}, "
    "bereitgestellt. Nutzung, Änderung, Erweiterung und Weitergabe sind unter den Bedingungen "
    "dieser Lizenz auch für private und kommerzielle Zwecke gestattet\n\n"
    "Die ursprünglichen Urheber- und Lizenzhinweise sind bei einer Weitergabe gemäß der AGPLv3 "
    "beizubehalten. Änderungen sind entsprechend den Lizenzbedingungen als solche zu kennzeichnen. "
    "Weitere Mitwirkende können Angaben zu ihren eigenen Beiträgen ergänzen\n\n"
    "Bei der Weitergabe von ReportFlow ist der zugehörige Quellcode gemäß der AGPLv3 zugänglich "
    "zu machen. Für geänderte Versionen, die eine Interaktion über ein Netzwerk ermöglichen, "
    "gelten zusätzlich die Bestimmungen des Abschnitts 13 der AGPLv3"
)
APP_THIRD_PARTY_NOTICE = (
    "Verwendete Komponenten und Bibliotheken von Drittanbietern unterliegen den jeweiligen "
    "Urheberrechten und Lizenzbedingungen ihrer Rechteinhaber. Die Lizenztexte der Python- und "
    "Laufzeitabhängigkeiten sind in ReportFlow eingebettet. Lizenzinformationen der portablen "
    "PDF-Werkzeuge befinden sich zusätzlich im ausgelieferten Ordner Tools"
)
APP_OFFLINE_NOTICE = (
    "Für die Datenverarbeitung ist keine Internetverbindung erforderlich. "
    "Die Verarbeitung erfolgt auf dem lokalen Computer. Dateien können auch aus dem "
    "internen Netzwerk gelesen und dort gespeichert werden"
)
APP_SOURCE_SETUP_NOTICE = (
    "Die Einrichtung der Python-Umgebung beim Start aus dem Quellcode kann eine "
    "Internetverbindung erfordern"
)
APP_WARRANTY_NOTICE = (
    "ReportFlow wird ohne Gewährleistung bereitgestellt, soweit gesetzlich zulässig. "
    "Die maßgeblichen Bestimmungen zu Gewährleistung und Haftung ergeben sich aus der AGPLv3"
)
APP_DEVELOPMENT_NOTICE = (
    "Bei der Entwicklung und Überarbeitung des Programmcodes werden KI-gestützte Werkzeuge "
    "unterstützend eingesetzt"
)
APP_ICON_NOTICE = (
    "Das Programmsymbol von ReportFlow wurde mit Hilfe KI-gestützter Bildgenerierung erstellt "
    "und für die Verwendung als Anwendungssymbol nachbearbeitet"
)
APP_SIGNATURE_NOTICE = (
    "Die von Andrey Shpak als ursprünglichem Entwickler veröffentlichten Windows-EXE-Dateien "
    "von ReportFlow werden seit Version 7.3.1.3 digital signiert. Im Signaturzertifikat ist "
    '"Open Source Developer Andrey Shpak" als Herausgeber angegeben'
)
APP_COPYRIGHT_SECTIONS = (
    ("Programm und ursprünglicher Autor", f"{APP_COPYRIGHT_NOTICE}\n{APP_ORIGINAL_AUTHORSHIP}"),
    ("Originalveröffentlichungen und digitale Signatur", APP_SIGNATURE_NOTICE),
    ("Entwicklungshinweis", APP_DEVELOPMENT_NOTICE),
    ("Programmsymbol", APP_ICON_NOTICE),
    ("Lizenz und Weitergabe", APP_LICENSE_DISTRIBUTION_NOTICE),
    ("Quellcode und Projektseite", f"GitHub-Repository: {APP_REPOSITORY_URL}"),
    ("Drittanbieter-Komponenten", APP_THIRD_PARTY_NOTICE),
    ("qpdf - optionale PDF-Strukturprüfung",
     "qpdf 12.3.1. Copyright der qpdf-Entwickler\n"
     "Lizenz: Apache License 2.0. Das Windows-Release enthält qpdf als eigenständiges "
     "Programm in Tools/qpdf/bin; der vollständige Lizenztext liegt unter Tools/qpdf/LICENSE-APACHE-2.0.txt. "
     "Quellcode und Lizenzinformationen: https://github.com/qpdf/qpdf"),
    ("Poppler - optionale PDF-Inhaltsprüfung",
     "Poppler 25.12.0. Copyright der Poppler-Entwickler und weiterer Rechteinhaber\n"
     "Lizenz: GNU GPL, bei Komponenten zusätzliche Drittanbieter-Lizenzen. Die "
     "portablen Werkzeuge und zugehörigen Lizenztexte liegen im Windows-Release in Tools/poppler. "
     "Die Bereitstellung von Binärdateien unterliegt den entsprechenden Quellcode-, "
     "Urheber- und Weitergabebedingungen. "
     "Quellcode: https://gitlab.freedesktop.org/poppler/poppler"),
    ("Texterkennung",
     "Windows OCR wird lokal als Windows-Komponente verwendet"),
    ("Lokale Datenverarbeitung", f"{APP_OFFLINE_NOTICE}\n\n{APP_SOURCE_SETUP_NOTICE}"),
    ("Gewährleistung und Haftung", APP_WARRANTY_NOTICE),
)
APP_WINDOW_TITLE = f"{APP_NAME}: {APP_TAGLINE} [Version {APP_VERSION}{' ' + APP_RELEASE_STAGE if APP_RELEASE_STAGE else ''}]"
APP_EXECUTABLE_NAME = f"ReportFlow_{APP_VERSION}"
