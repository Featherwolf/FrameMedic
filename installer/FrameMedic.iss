; FrameMedic installer (Inno Setup 6). Built by build.ps1 -Installer / the release workflow:
;   ISCC.exe /DAppVersion=0.1.6 installer\FrameMedic.iss   ->  dist\FrameMedic-Setup.exe
;
; Installs per user by default (%LOCALAPPDATA%\Programs\FrameMedic: no admin needed, and FrameMedic
; can update itself there); an all-users install to Program Files can be chosen in the first dialog.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "0.0.0.0"
#endif

[Setup]
; Never change AppId: Windows uses it to find an existing installation to upgrade or uninstall.
AppId={{93E3F1F9-9958-4B6F-86F2-12217A6C82A2}
AppName=FrameMedic
AppVersion={#AppVersion}
AppVerName=FrameMedic {#AppVersion}
AppPublisher=The FrameMedic contributors
AppPublisherURL=https://github.com/Featherwolf/FrameMedic
AppSupportURL=https://github.com/Featherwolf/FrameMedic/issues
AppUpdatesURL=https://github.com/Featherwolf/FrameMedic/releases
AppCopyright=MIT License
DefaultDirName={autopf}\FrameMedic
DefaultGroupName=FrameMedic
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UsePreviousPrivileges=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=FrameMedic-Setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\FrameMedic.exe
UninstallDisplayName=FrameMedic
LicenseFile=..\LICENSE
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; FrameMedic is a one-file app that Windows' Restart Manager can't close cleanly, so instead the app
; holds the "FrameMedicApp" mutex while it runs and the code below waits for it to exit.
CloseApplications=no
RestartApplications=no
VersionInfoVersion={#AppVersionNumeric}
; held while setup runs: FrameMedic doesn't start a run while it exists
SetupMutex=FrameMedicSetup,Global\FrameMedicSetup
VersionInfoProductName=FrameMedic
; the full version (with -beta.N), which FrameMedic checks before it runs this installer
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription=FrameMedic installer

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\FrameMedic.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\FrameMedic"; Filename: "{app}\FrameMedic.exe"
Name: "{autodesktop}\FrameMedic"; Filename: "{app}\FrameMedic.exe"; Tasks: desktopicon

[Run]
; normal install: offer to start the app on the last page
Filename: "{app}\FrameMedic.exe"; Description: "Start FrameMedic"; Flags: nowait postinstall skipifsilent
; in-app update (/RESTARTAPP=1): start the new version straight away
Filename: "{app}\FrameMedic.exe"; Flags: nowait runasoriginaluser; Check: RestartAfterUpdate

[Code]
var
  RemoveData: Boolean;

const
  AppMutexName = 'FrameMedicApp,Global\FrameMedicApp';

{ Wait (up to Seconds) for FrameMedic to exit; True when it isn't running. }
function WaitForAppExit(Seconds: Integer): Boolean;
var
  i: Integer;
begin
  i := 0;
  while CheckForMutexes(AppMutexName) and (i < Seconds * 2) do
  begin
    Sleep(500);
    i := i + 1;
  end;
  Result := not CheckForMutexes(AppMutexName);
end;

{ Before installing or upgrading: FrameMedic must not be running. An in-app update starts this setup
  and then quits, so give it time; otherwise ask the user to close it. A scan running from the nightly
  task also keeps it busy: never cut that off. }
function InitializeSetup: Boolean;
begin
  Result := True;
  if WizardSilent then
  begin
    if not WaitForAppExit(60) then
    begin
      Log('FrameMedic is still running (a scan in progress?); not updating now.');
      Result := False;
    end;
    Exit;
  end;
  while not WaitForAppExit(3) do
    if MsgBox('FrameMedic is running. Please close it first (stop any scan in progress; its progress is ' +
              'saved), then click OK.', mbInformation, MB_OKCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  while not WaitForAppExit(3) do
  begin
    if UninstallSilent then
    begin
      Result := False;
      Exit;
    end;
    if MsgBox('FrameMedic is running. Please close it first (stop any scan in progress), then click OK.',
              mbInformation, MB_OKCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

function RestartAfterUpdate: Boolean;
begin
  Result := ExpandConstant('{param:RESTARTAPP|0}') = '1';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
  Params: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    { Ask before the files are removed, so FrameMedic.exe can still do its own cleanup. }
    RemoveData := ExpandConstant('{param:REMOVEDATA|0}') = '1';
    if not UninstallSilent then
      RemoveData := MsgBox('Also remove FrameMedic''s settings, results and saved API keys?' + #13#10#13#10 +
        'Choose No to keep them for a later reinstall. Media files on your library drives, including the ' +
        'quarantine folders, are never touched.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
    Params := 'uninstall-cleanup';
    if RemoveData then
      Params := Params + ' --all';
    { Removes the nightly scheduled task (and, with --all, the data folder and saved keys). }
    Exec(ExpandConstant('{app}\FrameMedic.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if RemoveData and (ResultCode <> 0) and not UninstallSilent then
      MsgBox('Some of FrameMedic''s files couldn''t be removed (they may be in use). Delete the FrameMedic ' +
        'folder in %LOCALAPPDATA% by hand if you want them gone.', mbInformation, MB_OK);
  end;
end;
