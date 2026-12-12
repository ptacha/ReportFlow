@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ReportFlow: non-GUI-Testdiagnose

set "PYTHON=.venv_build\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Keine Build-Umgebung vorhanden.
    echo Bitte zuerst build_windows.bat starten.
    pause
    exit /b 1
)
"%PYTHON%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,13) else 1)" >nul 2>nul
if errorlevel 1 (
    echo Fuer die Release-Tests wird Python 3.13.x benoetigt.
    pause
    exit /b 1
)
set "REPORTFLOW_REQUIRE_GUI_TESTS=1"
set "QT_QPA_PLATFORM=offscreen"
set "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"
"%PYTHON%" tools\run_release_tests.py --reportflow-non-gui-only -q
set "RESULT=%ERRORLEVEL%"
echo.
echo Testberichte: %CD%\release_test_logs\
if not "%RESULT%"=="0" (
    echo Fehlerdetails: release_test_logs\FEHLERBERICHT.txt
)
pause
exit /b %RESULT%
