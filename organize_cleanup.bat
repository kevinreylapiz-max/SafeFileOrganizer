@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM SafeFileOrganizer v0.1 -- Windows launcher (dry-run only).
REM SAFECLI-R3, SAFECLI-R7, SC-08: this launcher never passes --apply or
REM --yes, never elevates privileges, never installs packages, and never
REM modifies system settings. It only runs a dry-run and opens the report.

set "SCRIPT_DIR=%~dp0"
set "APP=%SCRIPT_DIR%organize_cleanup.py"

if not exist "%APP%" (
    echo ERROR: organize_cleanup.py not found next to this launcher.
    echo Expected: %APP%
    pause
    exit /b 2
)

set "PYEXE="

REM Try the Windows py launcher first (selects latest Python 3).
py -3 -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)" >nul 2>nul
if !ERRORLEVEL! EQU 0 (
    set "PYEXE=py -3"
)

REM Fall back to python on PATH.
if not defined PYEXE (
    python -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)" >nul 2>nul
    if !ERRORLEVEL! EQU 0 (
        set "PYEXE=python"
    )
)

if not defined PYEXE (
    echo ERROR: Python 3.10 or later is required.
    echo Install Python from https://www.python.org/downloads/
    echo During install, tick "Add Python to PATH".
    pause
    exit /b 2
)

echo Running SafeFileOrganizer dry-run...
echo.
%PYEXE% "%APP%"
set "RC=%ERRORLEVEL%"
echo.

set "REPORT=%USERPROFILE%\.organize_cleanup\organize_cleanup_report.html"
if exist "%REPORT%" (
    echo Opening report: %REPORT%
    start "" "%REPORT%"
) else (
    echo No HTML report was generated this run.
)

echo.
echo Exit code: %RC%
pause
exit /b %RC%