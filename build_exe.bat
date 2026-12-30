@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [Steam Deck Manager] Python was not found in PATH.
    echo Install Python 3.11+ and retry.
    pause
    exit /b 1
)

python -m pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo [Steam Deck Manager] PyInstaller is not installed. Installing...
    python -m pip install pyinstaller
    if errorlevel 1 (
        echo [Steam Deck Manager] Failed to install PyInstaller.
        pause
        exit /b 1
    )
)

if not exist "assets\icon.ico" (
    echo [Steam Deck Manager] assets\icon.ico not found.
    pause
    exit /b 1
)

echo [Steam Deck Manager] Building dist\SteamDeckManager.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name SteamDeckManager ^
    --icon "assets\icon.ico" ^
    --add-data "assets;assets" ^
    --collect-submodules steamdeck_manager ^
    --collect-submodules paramiko ^
    --exclude-module steamdeck_manager.tests ^
    --exclude-module cv2 ^
    --exclude-module numpy ^
    --hidden-import PySide6.QtSvg ^
    run.py
if errorlevel 1 (
    echo.
    echo [Steam Deck Manager] Build failed.
    pause
    exit /b 1
)

if exist "build" rmdir /s /q "build"

echo.
echo [Steam Deck Manager] Build complete: dist\SteamDeckManager.exe
for %%F in ("dist\SteamDeckManager.exe") do echo Size: %%~zF bytes
pause
endlocal
