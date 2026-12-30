; ============================================================================
;  DeckDeck - Inno Setup 6 installer script
;
;  Build:            ISCC.exe installer\DeckDeck.iss
;  Version override: ISCC.exe /DMyAppVersion=4.4.0 installer\DeckDeck.iss
;  Output:           dist\DeckDeck-Setup-<version>.exe
; ============================================================================

#ifndef MyAppVersion
  #define MyAppVersion "4.4.0"
#endif
#define MyAppName "DeckDeck"
#define MyAppPublisher "FunnyRain"
#define MyAppURL "https://github.com/FunnyRain/DeckDeck"
#define MyAppExeName "SteamDeckManager.exe"
; Numeric part of the version for the PE VersionInfo resource
; (e.g. "4.3.0-beta.1" -> "4.3.0"). The full version is still used in file names.
#define MyAppVersionNumeric Copy(MyAppVersion, 1, Pos("-", MyAppVersion + "-") - 1)

[Setup]
; Stable application identifier (do not change between releases, otherwise
; Windows will treat new versions as a different product during upgrades).
AppId={{4D565F1A-5EC4-4D1A-8CBD-24EE3129C82E}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Per-user install by default ({autopf} -> %LOCALAPPDATA%\Programs\DeckDeck);
; the user can still opt into an all-users install from the dialog or via
; the /ALLUSERS command-line switch.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=DeckDeck-Setup-{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} {#MyAppVersion}
LicenseFile=..\LICENSE
WizardStyle=modern
WizardImageFile=branding\wizard-large.bmp
WizardSmallImageFile=branding\wizard-small.bmp
Compression=lzma2/max
SolidCompression=yes
VersionInfoVersion={#MyAppVersionNumeric}
VersionInfoCompany={#MyAppPublisher}
VersionInfoCopyright=Copyright (c) 2026 {#MyAppPublisher}
VersionInfoDescription={#MyAppName} {#MyAppVersion} Setup
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersionNumeric}
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=auto
ChangesAssociations=no
DisableWelcomePage=no
AllowNoIcons=yes

[Languages]
; Russian is listed first, so it is the default when the language dialog is
; shown (ShowLanguageDialog=auto).
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
russian.LaunchApp=Запустить DeckDeck
english.LaunchApp=Launch DeckDeck

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent
