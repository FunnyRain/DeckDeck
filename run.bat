@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [Steam Deck Manager] Python was not found in PATH.
    echo Install Python 3.11+ and run: python -m pip install -r requirements.txt
    pause
    exit /b 1
)

python run.py
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [Steam Deck Manager] Application exited with error code %RC%.
    echo Install dependencies: python -m pip install -r requirements.txt
    pause
    exit /b %RC%
)

endlocal
