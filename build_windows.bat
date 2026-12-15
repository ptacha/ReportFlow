@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ReportFlow: EXE-Build

rem Windows-Build ausschliesslich mit Python 3.13.x. Andere Versionen sind gesperrt.
set "BASE_PYTHON="
set "BUILD_VENV=.venv_build"
set "PYTHON=%BUILD_VENV%\Scripts\python.exe"
set "BUILD_STAGE=Python-Erkennung"
set "BUILD_ERROR="

rem 0) Aus einer vorhandenen Build-Umgebung nur den Basis-Python ermitteln.
rem Die Build-Umgebung selbst wird für jeden Release vollständig neu erstellt.
if exist "%PYTHON%" for /f "usebackq delims=" %%P in (`"%PYTHON%" -c "import sys; print(sys._base_executable)" 2^>nul`) do (
    if not defined BASE_PYTHON call :try_python "%%P"
)
if defined BASE_PYTHON goto :prepare_venv

rem 1) Offizieller Windows Python Launcher: nur Python 3.13.
for %%V in (3.13) do (
    if not defined BASE_PYTHON for /f "usebackq delims=" %%P in (`py -%%V -c "import sys; print(sys.executable)" 2^>nul`) do (
        if not defined BASE_PYTHON call :try_python "%%P"
    )
)
if defined BASE_PYTHON goto :prepare_venv

rem 2) Optional explizit angegebener Build-Python.
if defined REPORTFLOW_BUILD_PYTHON call :try_python "%REPORTFLOW_BUILD_PYTHON%"
if defined BASE_PYTHON goto :prepare_venv

rem Rueckwaertskompatibel mit dem bisherigen Variablennamen.
if defined REPORTFLOW_PYTHON313 call :try_python "%REPORTFLOW_PYTHON313%"
if defined BASE_PYTHON goto :prepare_venv

rem 3) Python aus PATH. Entscheidend ist die echte Version, nicht der Dateiname.
for /f "usebackq delims=" %%P in (`where python 2^>nul`) do (
    if not defined BASE_PYTHON call :try_python "%%P"
)
if defined BASE_PYTHON goto :prepare_venv

for %%N in (python3.13) do (
    if not defined BASE_PYTHON for /f "usebackq delims=" %%P in (`where %%N 2^>nul`) do (
        if not defined BASE_PYTHON call :try_python "%%P"
    )
)
if defined BASE_PYTHON goto :prepare_venv

rem 4) Haeufige Installationsorte, auch ohne Launcher/PATH.
for %%V in (313) do (
    if not defined BASE_PYTHON call :try_python "%ProgramFiles%\Python%%V\python.exe"
    if not defined BASE_PYTHON call :try_python "%LocalAppData%\Programs\Python\Python%%V\python.exe"
    if not defined BASE_PYTHON call :try_python "%ProgramFiles(x86)%\Python%%V\python.exe"
    if not defined BASE_PYTHON call :try_python "%SystemDrive%\Python%%V\python.exe"
    if not defined BASE_PYTHON call :try_python "%USERPROFILE%\Python%%V\python.exe"
)
if defined BASE_PYTHON goto :prepare_venv
goto :python_missing

:try_python
set "CANDIDATE=%~1"
if not defined CANDIDATE exit /b 0
if not exist "%CANDIDATE%" exit /b 0
"%CANDIDATE%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,13) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "BASE_PYTHON=%CANDIDATE%"
exit /b 0

:prepare_venv
set "BUILD_STAGE=Build-Umgebung"
if exist "%BUILD_VENV%" (
    echo Entferne vorhandene Build-Umgebung fuer einen reproduzierbaren Release-Build...
    rmdir /s /q "%BUILD_VENV%"
    if errorlevel 1 goto :error
)
echo Erstelle dedizierte Build-Umgebung mit:
echo   "%BASE_PYTHON%"
"%BASE_PYTHON%" -m venv "%BUILD_VENV%"
if errorlevel 1 goto :error

:venv_ready
set "BUILD_STAGE=Build-Python-Pruefung"
if not exist "%PYTHON%" goto :error
echo Verwende Build-Python:
"%PYTHON%" --version
if errorlevel 1 goto :error
"%PYTHON%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,13) else 1)"
if errorlevel 1 goto :error

set "BUILD_STAGE=BAT-Audit"
echo.
echo Pruefe Windows-BAT-Dateien...
"%PYTHON%" tools\audit_batch_files.py
if errorlevel 1 goto :error

set "BUILD_STAGE=Quellcode-Audit"
echo.
echo Pruefe oeffentliche Quellen auf unerwuenschte Assistentenhinweise und alte Release-Kommentare...
"%PYTHON%" tools\audit_public_source.py
if errorlevel 1 goto :error

set "BUILD_STAGE=Release-Abhaengigkeiten"
echo.
echo Pruefe exakt fixierte Release-Abhaengigkeiten...
"%PYTHON%" tools\verify_release_requirements.py
if errorlevel 1 goto :error

set "BUILD_STAGE=Barcode-Wheel-Pruefung"
echo.
echo Pruefe fertiges zxing-cpp-Binaerpaket fuer den gewaehlten Windows-Python...
set "BARCODE_WHEEL_DIR=%BUILD_VENV%\wheelhouse"
if not exist "%BARCODE_WHEEL_DIR%" mkdir "%BARCODE_WHEEL_DIR%"
if errorlevel 1 goto :error
"%PYTHON%" -m pip download --disable-pip-version-check --only-binary=:all: --no-deps --dest "%BARCODE_WHEEL_DIR%" "zxing-cpp==3.1.1"
if errorlevel 1 (
    echo Kein passendes Windows-Binaerpaket fuer zxing-cpp 3.1.1 gefunden.
    echo ReportFlow kompiliert zxing-cpp nicht selbst. Pruefe die Python-Version und Architektur.
    goto :error
)

set "BUILD_STAGE=Abhaengigkeiten"
echo.
echo Installiere exakt fixierte Abhaengigkeiten fuer Anwendung, Tests und EXE-Build...
"%PYTHON%" -m pip install --disable-pip-version-check --only-binary=zxing-cpp --find-links "%BARCODE_WHEEL_DIR%" --requirement requirements-release.txt
if errorlevel 1 goto :error
"%PYTHON%" tools\verify_release_requirements.py --installed
if errorlevel 1 goto :error
"%PYTHON%" -m pip check
if errorlevel 1 goto :error

set "BUILD_STAGE=Excel-Import-Pruefung"
echo.
echo Pruefe Excel-Laufzeit vor dem GUI-Testlauf...
"%PYTHON%" -c "from app.excel_compat import preload_openpyxl; m=preload_openpyxl(); print('openpyxl', getattr(m, '__version__', '?'))"
if errorlevel 1 goto :error

set "BUILD_STAGE=Versionsbestimmung"
set "APP_VERSION="
set "VERSION_FILE=%TEMP%\reportflow_build_version_%RANDOM%_%RANDOM%.txt"
if exist "%VERSION_FILE%" del /q "%VERSION_FILE%"
"%PYTHON%" -c "from app.branding import APP_VERSION; print(APP_VERSION)" > "%VERSION_FILE%"
if errorlevel 1 goto :error
set /p "APP_VERSION=" < "%VERSION_FILE%"
del /q "%VERSION_FILE%" >nul 2>&1
if not defined APP_VERSION goto :error
set "EXE_NAME=ReportFlow_%APP_VERSION%.exe"
echo Ziel-EXE: %EXE_NAME%

set "BUILD_STAGE=Testlauf inklusive GUI"
echo.
echo Starte vollstaendigen ReportFlow-Testlauf inklusive GUI...
set "REPORTFLOW_REQUIRE_GUI_TESTS=1"
set "QT_QPA_PLATFORM=offscreen"
set "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"
"%PYTHON%" tools\run_release_tests.py -q
set "TEST_ERROR=%ERRORLEVEL%"
set "REPORTFLOW_REQUIRE_GUI_TESTS="
set "QT_QPA_PLATFORM="
set "PYTEST_DISABLE_PLUGIN_AUTOLOAD="
if "%TEST_ERROR%"=="0" goto :tests_passed
set "BUILD_ERROR=%TEST_ERROR%"
goto :error

:tests_passed
set "BUILD_STAGE=Windows-GUI-Soak-Test"
echo.
echo Starte Windows-GUI-Soak-Test mit normalem Garbage Collector...
set "QT_QPA_PLATFORM=offscreen"
"%PYTHON%" tools\gui_soak_test.py --cycles 120
set "SOAK_ERROR=%ERRORLEVEL%"
set "QT_QPA_PLATFORM="
if not "%SOAK_ERROR%"=="0" (
    set "BUILD_ERROR=%SOAK_ERROR%"
    goto :error
)

set "BUILD_STAGE=Pipeline-Self-Test"
echo.
echo Starte erweiterten Pipeline-Self-Test...
"%PYTHON%" -m app.core.extended_selftest
if errorlevel 1 goto :error

set "BUILD_STAGE=DPI-Pruefung"
echo.
echo Pruefe GUI-Geometrie bei 100, 125, 150 und 175 Prozent...
"%PYTHON%" tools\gui_dpi_smoke.py
if errorlevel 1 goto :error

set "BUILD_STAGE=Exception-Audit"
echo.
echo Pruefe Fehlerbehandlung...
"%PYTHON%" tools\audit_exceptions.py
if errorlevel 1 goto :error

set "BUILD_STAGE=Build-Verzeichnisse vorbereiten"
if exist "build" rmdir /s /q "build"
if exist "dist\ReportFlow\data" (
    echo Abbruch: dist\ReportFlow\data enthaelt moegliche Arbeitsdaten und wird nicht automatisch geloescht.
    echo Verschiebe oder sichere diesen Ordner und starte den Build erneut.
    goto :error
)
if exist "dist\ReportFlow" rmdir /s /q "dist\ReportFlow"
if exist "ReportFlow.spec" del /q "ReportFlow.spec"
if exist "_license_embed" rmdir /s /q "_license_embed"
mkdir "_license_embed"
if errorlevel 1 goto :error

set "BUILD_STAGE=Lizenz-Einbettung"
echo.
echo Bette Lizenztexte der Python-Laufzeitumgebung und Drittanbieter-Bibliotheken ein...
"%PYTHON%" tools\embed_third_party_licenses.py "_license_embed\reportflow_embedded_third_party_licenses.py" --requirements requirements-release.txt
if errorlevel 1 goto :error

set "BUILD_STAGE=Windows-Dateiinformationen"
echo.
echo Erzeuge Windows-EXE-Eigenschaften aus dem Programmfenstertitel...
"%PYTHON%" tools\windows_version_info.py generate "_license_embed\reportflow_version_info.txt"
if errorlevel 1 goto :error

set "BUILD_STAGE=Windows-OCR-Helfer"
set "GRAY_BMP_COMPILER=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
set "GRAY_BMP_SOURCE=%CD%\app\GrayBmpReader.cs"
set "GRAY_BMP_LIBRARY=%CD%\_license_embed\GrayBmpReader.dll"
if not exist "%GRAY_BMP_COMPILER%" (
    echo Der lokale 64-Bit-.NET-Framework-C#-Compiler fehlt.
    goto :error
)
"%GRAY_BMP_COMPILER%" /nologo /target:library /optimize+ /out:"%GRAY_BMP_LIBRARY%" "%GRAY_BMP_SOURCE%"
if errorlevel 1 goto :error
if not exist "%GRAY_BMP_LIBRARY%" goto :error

set "BUILD_STAGE=PyInstaller"
echo.
echo Erzeuge Windows-Programm...
"%PYTHON%" -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --windowed ^
  --onedir ^
  --icon "app\ui\assets\reportflow_icon.ico" ^
  --name "ReportFlow" ^
  --version-file "_license_embed\reportflow_version_info.txt" ^
  --paths "_license_embed" ^
  --add-data "app\mdb_ado_helper.ps1;app" ^
  --add-data "app\native_ocr.ps1;app" ^
  --add-data "%GRAY_BMP_LIBRARY%;app" ^
  --add-data "app\ui\assets;app\ui\assets" ^
  --collect-all access_parser ^
  --collect-all construct ^
  --collect-all pymupdf ^
  --collect-data pypdfium2 ^
  --collect-data pypdfium2_raw ^
  --collect-binaries pypdfium2_raw ^
  --hidden-import reportflow_embedded_third_party_licenses ^
  --hidden-import zxingcpp ^
  main.py
if errorlevel 1 goto :error

set "BUILD_STAGE=EXE-Umbenennung"
if not exist "dist\ReportFlow\ReportFlow.exe" goto :error
ren "dist\ReportFlow\ReportFlow.exe" "%EXE_NAME%"
if errorlevel 1 goto :error

set "BUILD_STAGE=PDF-Werkzeuge"
echo.
echo Erstelle Tools neben der ReportFlow-EXE aus lokalen oder verifizierten offiziellen Archiven...
"%PYTHON%" tools\prepare_pdf_tools.py --archive-dir "vendor\pdf_tools" --output "dist\ReportFlow\Tools"
if errorlevel 1 goto :error

set "BUILD_STAGE=EXE-Dateiinformationen-Pruefung"
echo.
echo Pruefe EXE-Beschreibung, Produktname, Versionsnummer und Copyright...
"%PYTHON%" tools\windows_version_info.py verify "dist\ReportFlow\%EXE_NAME%"
if errorlevel 1 goto :error

if exist "_license_embed" rmdir /s /q "_license_embed"

set "BUILD_STAGE=Bundle-Pruefung"
echo.
echo Pruefe Vollstaendigkeit der Windows-Build-Ausgabe...
"%PYTHON%" tools\verify_windows_bundle.py "dist\ReportFlow" --exe "%EXE_NAME%" --require-gray8-helper --require-pdfium
if errorlevel 1 goto :error

set "BUILD_STAGE=EXE-Self-Test"
echo.
echo Starte Self-Test der gebauten EXE...
set "SELFTEST_FILE=%TEMP%\reportflow_build_selftest_%RANDOM%_%RANDOM%.txt"
if exist "%SELFTEST_FILE%" del /q "%SELFTEST_FILE%"
start "" /wait "%CD%\dist\ReportFlow\%EXE_NAME%" --self-test "%SELFTEST_FILE%"
if not exist "%SELFTEST_FILE%" goto :error
findstr /b /c:"OK" "%SELFTEST_FILE%" >nul
if errorlevel 1 (
    type "%SELFTEST_FILE%"
    del /q "%SELFTEST_FILE%"
    goto :error
)
del /q "%SELFTEST_FILE%"

set "BUILD_STAGE=EXE-GUI-Smoke-Test"
echo.
echo Starte GUI-Smoke-Test der gebauten EXE...
set "GUI_SMOKE_FILE=%TEMP%\reportflow_build_gui_smoke_%RANDOM%_%RANDOM%.txt"
if exist "%GUI_SMOKE_FILE%" del /q "%GUI_SMOKE_FILE%"
set "QT_QPA_PLATFORM=windows"
start "" /wait "%CD%\dist\ReportFlow\%EXE_NAME%" --gui-smoke "%GUI_SMOKE_FILE%"
set "QT_QPA_PLATFORM="
if not exist "%GUI_SMOKE_FILE%" goto :error
findstr /b /c:"OK" "%GUI_SMOKE_FILE%" >nul
if errorlevel 1 (
    type "%GUI_SMOKE_FILE%"
    del /q "%GUI_SMOKE_FILE%"
    goto :error
)
del /q "%GUI_SMOKE_FILE%"

set "BUILD_STAGE=Finale Bundle-Pruefung"
echo.
echo Pruefe finale Windows-Ausgabe nach dem EXE-Self-Test und GUI-Smoke-Test erneut...
"%PYTHON%" tools\verify_windows_bundle.py "dist\ReportFlow" --exe "%EXE_NAME%" --require-gray8-helper --require-pdfium
if errorlevel 1 goto :error

set "BUILD_STAGE=Abgeschlossen"
echo.
echo Build, Tests, DPI-Pruefung, Bundle-Pruefung und EXE-Self-Test abgeschlossen:
echo %CD%\dist\ReportFlow\%EXE_NAME%
pause
exit /b 0

:python_missing
echo Python 3.13 wurde fuer den Windows-Build nicht gefunden. Andere Versionen sind nicht zulaessig.
echo Geprueft wurden: .venv_build, py -3.13, REPORTFLOW_BUILD_PYTHON,
echo REPORTFLOW_PYTHON313, python/python3.13 aus PATH und uebliche Installationsordner.
echo.
echo Falls ein kompatibler Python an einem Sonderort installiert ist, kann vor dem Build gesetzt werden:
echo   set REPORTFLOW_BUILD_PYTHON=C:\Pfad\zu\Python\python.exe
echo.
echo Der normale Start aus den Quellen bleibt davon unabhaengig.
pause
exit /b 1

:error
if defined BUILD_ERROR goto :error_saved
set "ERR=%ERRORLEVEL%"
goto :error_report

:error_saved
set "ERR=%BUILD_ERROR%"

:error_report
if "%ERR%"=="0" set "ERR=1"
echo.
echo Build fehlgeschlagen.
echo Schritt: %BUILD_STAGE%
echo Fehlercode: %ERR%
if exist "_license_embed" rmdir /s /q "_license_embed" >nul 2>&1
pause
exit /b %ERR%
