@echo off
setlocal
cd /d "%~dp0"

rem Optional argument: build_installer.bat 4.3.0
rem Without it the version is read from installer\DeckDeck.iss.
set "APP_VERSION=%~1"

if not exist "dist\SteamDeckManager.exe" (
    echo [DeckDeck] dist\SteamDeckManager.exe not found.
    echo Run build_exe.bat first to build the application.
    pause
    exit /b 1
)

set "ISCC="
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC (
    for /f "delims=" %%I in ('where iscc 2^>nul') do if not defined ISCC set "ISCC=%%I"
)
if not defined ISCC (
    echo [DeckDeck] Inno Setup 6 was not found.
    echo Install it with: winget install JRSoftware.InnoSetup
    echo or download it from https://jrsoftware.org/isdl.php and retry.
    pause
    exit /b 1
)

if not defined APP_VERSION (
    for /f "tokens=3" %%V in ('findstr /c:"#define MyAppVersion " "installer\DeckDeck.iss"') do set "APP_VERSION=%%~V"
)
if not defined APP_VERSION (
    echo [DeckDeck] Could not determine the application version.
    pause
    exit /b 1
)

echo [DeckDeck] Compiler: %ISCC%
echo [DeckDeck] Version:  %APP_VERSION%
echo [DeckDeck] Building installer ...

"%ISCC%" /DMyAppVersion=%APP_VERSION% "installer\DeckDeck.iss"
if errorlevel 1 (
    echo.
    echo [DeckDeck] Installer build failed.
    pause
    exit /b 1
)

set "SETUP_FILE=dist\DeckDeck-Setup-%APP_VERSION%.exe"
if not exist "%SETUP_FILE%" (
    echo.
    echo [DeckDeck] Expected output not found: %SETUP_FILE%
    pause
    exit /b 1
)

echo.
echo [DeckDeck] Installer build complete: %SETUP_FILE%
for %%F in ("%SETUP_FILE%") do echo Size: %%~zF bytes
pause
endlocal
