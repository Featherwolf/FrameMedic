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
; (both only changed for an isolated test build)
#ifndef AppIdGuid
  #define AppIdGuid "93E3F1F9-9958-4B6F-86F2-12217A6C82A2"
#endif
#ifndef AppKey
  #define AppKey "Software\FrameMedic"
#endif

[Setup]
; Never change AppId: Windows uses it to find an existing installation to upgrade or uninstall.
AppId={{{#AppIdGuid}}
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
VersionInfoOriginalFileName=FrameMedic-Setup.exe

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\FrameMedic.exe"; DestDir: "{app}"; Flags: ignoreversion
; only the app: its licence and third-party notices are inside it (About shows them), so Setup never writes
; a file of another name into the folder you chose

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

{ True if this installer (this app ID) installed FrameMedic in Dir, by Windows' record of the installation. }
function InstalledHere(Dir: String): Boolean;
var
  P: String;
  Key: String;
begin
  Result := False;
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{' + '{#AppIdGuid}' + '}_is1';
  if RegQueryStringValue(HKLM, Key, 'Inno Setup: App Path', P) or
     RegQueryStringValue(HKCU, Key, 'Inno Setup: App Path', P) then
    Result := CompareText(RemoveBackslashUnlessRoot(P), RemoveBackslashUnlessRoot(Dir)) = 0;
end;

{ True if Exe is the FrameMedic.exe this installer put in its folder: installed here, and (once recorded) still
  the exact file it installed. Only such a file is ever replaced, restarted or run. }
function ExeIsOurs(Exe: String): Boolean;
var
  Want: String;
begin
  Result := False;
  if not InstalledHere(ExtractFileDir(Exe)) then
    Exit;
  if RegQueryStringValue(HKA, '{#AppKey}', 'ExeSha256', Want) and (Want <> '') then
  begin
    try
      Result := CompareText(GetSHA256OfFile(Exe), Want) = 0;
    except
      Result := False;
    end;
  end
  else
    Result := True;     { installed by a version that didn't record it yet: its own installation folder }
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    { which exact FrameMedic.exe this installer put here }
    RegWriteStringValue(HKA, '{#AppKey}', 'ExeSha256', GetSHA256OfFile(ExpandConstant('{app}\FrameMedic.exe')));
end;

{ Never put an older FrameMedic over a newer one by accident. Checked right before any file is written,
  while this setup holds its mutex (no other FrameMedic setup can run meanwhile), against the exe actually
  in the folder being installed to. Going back to an older version is only done from FrameMedic itself
  (About > Install another version), which first switches to Report only and passes /ALLOWOLDER=1. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Dest: String;
  Installed, Ours: Int64;
  ResultCode: Integer;
  Refuse: Boolean;
begin
  Result := '';
  Dest := ExpandConstant('{app}\FrameMedic.exe');
  if not FileExists(Dest) then
    Exit;
  if not ExeIsOurs(Dest) then
  begin
    Result := 'A FrameMedic.exe that this installer didn''t install is already in ' + ExpandConstant('{app}') +
      ', so nothing was changed. Choose another folder.';
    Log(Result);
    Exit;
  end;
  if ExpandConstant('{param:ALLOWOLDER|0}') = '1' then
    Exit;
  if not StrToVersion('{#AppVersionNumeric}', Ours) then
  begin
    Result := 'This installer''s version can''t be read; nothing was changed.';
    Exit;
  end;
  if GetPackedVersion(Dest, Installed) then
    Refuse := ComparePackedVersion(Installed, Ours) > 0
  else
    { a FrameMedic whose version can't be read: replaced only if you say so }
    Refuse := WizardSilent or (MsgBox('The version of the FrameMedic installed in ' + ExpandConstant('{app}') +
      ' can''t be read. Replace it with FrameMedic {#AppVersion}?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) <> IDYES);
  if Refuse then
  begin
    Result := 'A newer FrameMedic is already installed in ' + ExpandConstant('{app}') + ', so FrameMedic ' +
      '{#AppVersion} wasn''t installed and nothing was changed. To go back to an older version, use About > ' +
      'Install another version in FrameMedic, which makes it safe first.';
    Log(Result);
    { an in-app update that found a newer FrameMedic already there: start that one again }
    if RestartAfterUpdate then
      ExecAsOriginalUser(Dest, '', '', SW_SHOWNORMAL, ewNoWait, ResultCode);
  end;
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
    { Removes the nightly scheduled task (and, with --all, the data folder and saved keys); only run if it's
      still the exact FrameMedic.exe this installer put here. }
    ResultCode := 1;
    if ExeIsOurs(ExpandConstant('{app}\FrameMedic.exe')) then
      Exec(ExpandConstant('{app}\FrameMedic.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode)
    else
      Log('FrameMedic.exe isn''t the file this installer put there; it wasn''t run.');
    if RemoveData and (ResultCode <> 0) and not UninstallSilent then
      MsgBox('Some of FrameMedic''s files couldn''t be removed (they may be in use). Delete the FrameMedic ' +
        'folder in %LOCALAPPDATA% by hand if you want them gone.', mbInformation, MB_OK);
  end;
end;

procedure DeinitializeUninstall;
begin
  RegDeleteKeyIncludingSubkeys(HKA, '{#AppKey}');    { the record of which exe was installed }
end;
