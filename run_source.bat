@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ReportFlow: Start

rem Запуск из исходников всегда использует отдельное виртуальное окружение .venv.
rem Это исключает зависимость ReportFlow от пакетов глобальной установки Python.
set "SOURCE_VENV=.venv"
set "PYTHON=%SOURCE_VENV%\Scripts\python.exe"
set "BASE_PYTHON="

rem 1) Повторно используем существующее исправное окружение проекта.
call :try_python "%PYTHON%"
if defined BASE_PYTHON goto :venv_ready

rem 2) Ищем Python через официальный Windows Python Launcher.
for %%V in (3.13) do (
    if not defined BASE_PYTHON for /f "usebackq delims=" %%P in (`py -%%V -c "import sys; print(sys.executable)" 2^>nul`) do (
        if not defined BASE_PYTHON call :try_python "%%P"
    )
)
if defined BASE_PYTHON goto :prepare_venv

rem 3) Ищем типовые установки Python, даже если они не добавлены в PATH.
for %%V in (313) do (
    if not defined BASE_PYTHON call :try_python "%ProgramFiles%\Python%%V\python.exe"
    if not defined BASE_PYTHON call :try_python "%LocalAppData%\Programs\Python\Python%%V\python.exe"
    if not defined BASE_PYTHON call :try_python "%ProgramFiles(x86)%\Python%%V\python.exe"
)
if defined BASE_PYTHON goto :prepare_venv

rem 4) В последнюю очередь используем python/python3 из PATH.
for /f "usebackq delims=" %%P in (`where python 2^>nul`) do (
    if not defined BASE_PYTHON call :try_python "%%P"
)
if defined BASE_PYTHON goto :prepare_venv

for /f "usebackq delims=" %%P in (`where python3 2^>nul`) do (
    if not defined BASE_PYTHON call :try_python "%%P"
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
if exist "%SOURCE_VENV%" rmdir /s /q "%SOURCE_VENV%"
echo Erstelle ReportFlow-Umgebung mit:
echo   "%BASE_PYTHON%"
"%BASE_PYTHON%" -m venv "%SOURCE_VENV%"
if errorlevel 1 goto :error

:venv_ready
set "PYTHON=%SOURCE_VENV%\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo ReportFlow-Umgebung wurde nicht gefunden.
    goto :error
)

echo Verwende Python:
"%PYTHON%" --version
if errorlevel 1 goto :error
"%PYTHON%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,13) else 1)"
if errorlevel 1 (
    echo Fehler: Die ReportFlow-Quellcodeversion darf nur mit Python 3.13.x starten.
    goto :error
)

rem Зависимости сверяются при обновлении версии ReportFlow или списка пакетов.
set "APP_VERSION="
set "VERSION_FILE=%TEMP%\reportflow_source_version_%RANDOM%_%RANDOM%.txt"
if exist "%VERSION_FILE%" del /q "%VERSION_FILE%"
"%PYTHON%" -c "from app.branding import APP_VERSION; print(APP_VERSION)" > "%VERSION_FILE%"
if errorlevel 1 (
    if exist "%VERSION_FILE%" del /q "%VERSION_FILE%"
    echo ReportFlow-Version konnte nicht aus app\branding.py gelesen werden.
    goto :error
)
set /p "APP_VERSION=" < "%VERSION_FILE%"
if exist "%VERSION_FILE%" del /q "%VERSION_FILE%"
if not defined APP_VERSION (
    echo ReportFlow-Version konnte nicht aus app\branding.py gelesen werden.
    goto :error
)

set "REQ_STAMP=%SOURCE_VENV%\.reportflow_requirements_%APP_VERSION%.ok"
if not exist "%REQ_STAMP%" goto :install_dependencies
fc /b "%REQ_STAMP%" "requirements.txt" >nul 2>nul
if not errorlevel 1 goto :dependencies_ready

:install_dependencies
echo.
echo Pruefe und installiere ReportFlow-Abhaengigkeiten...
"%PYTHON%" -m pip install --disable-pip-version-check --only-binary=zxing-cpp -r requirements.txt
if errorlevel 1 goto :dependency_error
copy /y "requirements.txt" "%REQ_STAMP%" >nul
if errorlevel 1 goto :dependency_error

:dependencies_ready
echo.
echo Starte ReportFlow %APP_VERSION%...
"%PYTHON%" main.py
set "APP_EXIT=%ERRORLEVEL%"
if not "%APP_EXIT%"=="0" (
    echo.
    echo ReportFlow konnte nicht gestartet werden. Fehlercode: %APP_EXIT%
    if exist "startup_error.log" (
        echo.
        echo Fehlerdetails:
        type "startup_error.log"
    )
    echo.
    echo Bei Bedarf startup_error.log an den Support senden: shpak@outlook.com
    pause
)
exit /b %APP_EXIT%

:dependency_error
set "DEPENDENCY_ERROR=%ERRORLEVEL%"
if "%DEPENDENCY_ERROR%"=="0" set "DEPENDENCY_ERROR=1"
echo.
echo Die ReportFlow-Abhaengigkeiten konnten nicht installiert oder aktualisiert werden.
echo Pruefen Sie die pip-Ausgabe oben und die Internetverbindung.
echo Fehlercode: %DEPENDENCY_ERROR%
pause
exit /b %DEPENDENCY_ERROR%

:python_missing
echo Python 3.13 wurde nicht gefunden.
echo ReportFlow darf aus dem Quellcode nur mit Python 3.13.x gestartet werden.
echo.
echo ReportFlow installiert oder aktualisiert Python selbst nicht.
pause
exit /b 1

:error
set "ERR=%ERRORLEVEL%"
if "%ERR%"=="0" set "ERR=1"
echo.
echo Start aus den Quellen fehlgeschlagen. Fehlercode: %ERR%
pause
exit /b %ERR%
