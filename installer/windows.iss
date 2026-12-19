; Inno Setup script for Peripherals Doctor. Build the folder first:
;   python scripts\build.py
;   iscc /DAppVersion=0.4.0 installer\windows.iss
; Output: dist\PeripheralsDoctor-Setup-<version>.exe

#ifndef AppVersion
  #define AppVersion "0.5.0"
#endif

[Setup]
AppId={{6E2B7C1A-4F0E-4B5D-9C6A-2D7E3F81A9B4}
AppName=Peripherals Doctor
AppVersion={#AppVersion}
AppPublisher=Peripherals Doctor contributors
AppPublisherURL=https://github.com/MQotp/peripherals-doctor
AppSupportURL=https://github.com/MQotp/peripherals-doctor/issues
AppUpdatesURL=https://github.com/MQotp/peripherals-doctor/releases
DefaultDirName={autopf}\Peripherals Doctor
DefaultGroupName=Peripherals Doctor
DisableProgramGroupPage=yes
; Installs for the current user without asking for admin; the user can still pick "all users".
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=PeripheralsDoctor-Setup-{#AppVersion}
SetupIconFile=..\src\peripherals_doctor\assets\icon.ico
UninstallDisplayIcon={app}\PeripheralsDoctor.exe
LicenseFile=..\LICENSE
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; The app keeps running in the tray: let the installer close it (and reopen it) when updating.
CloseApplications=yes
RestartApplications=yes

[Tasks]
Name: "startup"; Description: "Start Peripherals Doctor in the tray when I sign in (checks the fingerprint reader and internet after sleep)"; GroupDescription: "Background helper:"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\PeripheralsDoctor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Peripherals Doctor"; Filename: "{app}\PeripheralsDoctor.exe"
Name: "{autodesktop}\Peripherals Doctor"; Filename: "{app}\PeripheralsDoctor.exe"; Tasks: desktopicon

[Registry]
; Optional "start at sign-in" (the app can also switch it on/off itself, or add it once to carry on after a
; restart). Uninstall removes the value whichever way it was added.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PeripheralsDoctor"; ValueData: """{app}\PeripheralsDoctor.exe"" --tray"; Tasks: startup; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "PeripheralsDoctor"; Flags: uninsdeletevalue

[UninstallRun]
; Close the tray helper before its files are removed.
Filename: "{app}\PeripheralsDoctor.exe"; Parameters: "--quit"; Flags: runhidden; RunOnceId: "QuitApp"

[Run]
Filename: "{app}\PeripheralsDoctor.exe"; Description: "{cm:LaunchProgram,Peripherals Doctor}"; Flags: nowait postinstall skipifsilent

[Code]
// Ask a running copy (it may be hidden in the tray) to close before files are replaced.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  if FileExists(ExpandConstant('{app}\PeripheralsDoctor.exe')) then
    Exec(ExpandConstant('{app}\PeripheralsDoctor.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(800);
  Result := '';
end;
