@echo off
setlocal EnableExtensions

set "PROJECT_DIR=%~dp0"
cd /d "%PROJECT_DIR%" || (
    echo Failed to enter project folder:
    echo %PROJECT_DIR%
    pause
    exit /b 1
)

if /i "%~1"=="--check" (
    echo Launcher check OK.
    exit /b 0
)

set "PYTHON_CMD="
where py.exe >nul 2>nul
if not errorlevel 1 set "PYTHON_CMD=py -3"

if not defined PYTHON_CMD (
    where python.exe >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
    echo Python was not found.
    echo Please install Python 3.9 or newer and enable "Add Python to PATH".
    echo Download: https://www.python.org/downloads/
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating local Python environment...
    call %PYTHON_CMD% -m venv .venv
    if errorlevel 1 (
        echo Failed to create the local Python environment.
        pause
        exit /b 1
    )
)

set "VENV_PY=%PROJECT_DIR%.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo The local Python executable was not found:
    echo %VENV_PY%
    pause
    exit /b 1
)

echo Installing or checking dependencies. First run may take a few minutes...
"%VENV_PY%" -m pip install --upgrade pip >nul
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed. Please check your network and try again.
    pause
    exit /b 1
)

echo Starting PDF compressor...
"%VENV_PY%" pdf_compressor_app.py
if errorlevel 1 pause
