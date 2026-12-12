@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ReportFlow: Performance-Test

set "PYTHON="
call :try_python ".venv\Scripts\python.exe"
if defined PYTHON goto :python_ready

for %%V in (3.13) do (
    if not defined PYTHON for /f "usebackq delims=" %%P in (`py -%%V -c "import sys; print(sys.executable)" 2^>nul`) do (
        if not defined PYTHON call :try_python "%%P"
    )
)
if defined PYTHON goto :python_ready

for %%V in (313) do (
    if not defined PYTHON call :try_python "%ProgramFiles%\Python%%V\python.exe"
    if not defined PYTHON call :try_python "%LocalAppData%\Programs\Python\Python%%V\python.exe"
    if not defined PYTHON call :try_python "%ProgramFiles(x86)%\Python%%V\python.exe"
)
if defined PYTHON goto :python_ready

for /f "usebackq delims=" %%P in (`where python 2^>nul`) do (
    if not defined PYTHON call :try_python "%%P"
)
if defined PYTHON goto :python_ready

for /f "usebackq delims=" %%P in (`where python3 2^>nul`) do (
    if not defined PYTHON call :try_python "%%P"
)
if defined PYTHON goto :python_ready

goto :python_missing

:try_python
set "CANDIDATE=%~1"
if not defined CANDIDATE exit /b 0
if not exist "%CANDIDATE%" exit /b 0
"%CANDIDATE%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,13) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "PYTHON=%CANDIDATE%"
exit /b 0

:python_ready
echo Verwende Python:
"%PYTHON%" --version
if errorlevel 1 goto :error

echo.
echo ReportFlow Performance-Test
echo Standard: 100 CSV-Dateien, 100000 Zeilen, 50 Quellspalten, 2 Excel-Spalten
"%PYTHON%" tools\performance_check.py
if errorlevel 1 goto :error

echo.
echo Performance-Test abgeschlossen.
pause
exit /b 0

:python_missing
echo Python 3.13 wurde nicht gefunden. Andere Versionen sind nicht zulaessig.
pause
exit /b 1

:error
set "ERR=%ERRORLEVEL%"
if "%ERR%"=="0" set "ERR=1"
echo.
echo Performance-Test fehlgeschlagen. Fehlercode: %ERR%
pause
exit /b %ERR%
