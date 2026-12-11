# Reproducible Windows build.
#
#   powershell -ExecutionPolicy Bypass -File build.ps1           # single exe -> dist\FrameMedic.exe
#   powershell -ExecutionPolicy Bypass -File build.ps1 -OneDir   # folder build -> dist\FrameMedic\
#   powershell -ExecutionPolicy Bypass -File build.ps1 -Installer      # exe + dist\FrameMedic-Setup.exe (needs Inno Setup 6)
#   powershell -ExecutionPolicy Bypass -File build.ps1 -InstallerOnly  # installer from the existing dist\FrameMedic.exe
#
# Needs Python 3.11+ on PATH. Creates .venv, installs the pinned build requirements, runs the tests,
# draws the icon and runs PyInstaller with framemedic.spec.
param([switch]$OneDir, [switch]$SkipTests, [switch]$Installer, [switch]$InstallerOnly)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Write-Checksum($file) {
    $hash = (Get-FileHash $file -Algorithm SHA256).Hash
    "$hash  $(Split-Path $file -Leaf)" | Set-Content -Encoding ASCII "$file.sha256"
    return $hash
}

# Windows version numbers are four numbers, compared in order. A beta (0.3.0-beta.15) is 0.3.0.15 and the
# release itself 0.3.0.9999, so Setup can tell which of two builds is newer (it never puts an older one over a
# newer one by accident).
function Get-NumericVersion([string]$ver) {
    $parts = $ver.Split('-', 2)
    $core = @(($parts[0].Split('.') + @('0', '0', '0'))[0..2])
    $build = 9999
    if ($parts.Count -gt 1) { $build = [int]($parts[1].Split('.')[-1]) }
    if ($build -lt 1 -or $build -gt 9999 -or ($parts.Count -gt 1 -and $build -eq 9999)) { throw "unsupported version $ver" }
    return @($core + "$build")
}

function Build-Installer {
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
              "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { throw "Inno Setup 6 (ISCC.exe) not found: install it from jrsoftware.org to build the installer" }
    if (-not (Test-Path dist\FrameMedic.exe)) { throw "dist\FrameMedic.exe is missing: build the exe first" }
    if (-not (Test-Path assets\app.ico)) { & .venv\Scripts\python.exe tools\make_icon.py }
    $v = (& .venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'src'); import framemedic; print(framemedic.__version__)").Trim()
    $vn = (Get-NumericVersion $v) -join '.'
    & $iscc /Q "/DAppVersion=$v" "/DAppVersionNumeric=$vn" installer\FrameMedic.iss
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
    $h = Write-Checksum "dist\FrameMedic-Setup.exe"
    Write-Host "Built dist\FrameMedic-Setup.exe ($([math]::Round((Get-Item dist\FrameMedic-Setup.exe).Length / 1MB, 1)) MB)  SHA256 $h"
}

if ($InstallerOnly) {
    if (-not (Test-Path .venv\Scripts\python.exe)) { python -m venv .venv }
    Build-Installer
    return
}

if (-not (Test-Path .venv\Scripts\python.exe)) { python -m venv .venv }
$py = Resolve-Path .venv\Scripts\python.exe
& $py -m pip install --quiet --disable-pip-version-check -r requirements-build.txt

if (-not $SkipTests) {
    & $py -B -m unittest discover -s tests      # -B: no bytecode written into the repository
    if ($LASTEXITCODE -ne 0) { throw "tests failed" }
}

& $py tools\make_icon.py
$ver = (& $py -c "import sys; sys.path.insert(0,'src'); import framemedic; print(framemedic.__version__)").Trim()
$v4 = (Get-NumericVersion $ver) -join ','         # see Get-NumericVersion
$name = (& $py -c "import sys; sys.path.insert(0,'src'); import framemedic; print(framemedic.APP_NAME)").Trim()
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($v4), prodvers=($v4)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('ProductName', '$name'),
    StringStruct('FileDescription', '$name'),
    StringStruct('FileVersion', '$ver'),
    StringStruct('ProductVersion', '$ver'),
    StringStruct('LegalCopyright', 'MIT License'),
    StringStruct('OriginalFilename', 'FrameMedic.exe')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
"@ | Set-Content -Encoding UTF8 assets\version.txt

$env:ONEDIR = if ($OneDir) { "1" } else { "0" }
& $py -m PyInstaller --noconfirm --clean framemedic.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$out = if ($OneDir) { "dist\FrameMedic\FrameMedic.exe" } else { "dist\FrameMedic.exe" }
$hash = Write-Checksum $out
Write-Host "Built $out ($([math]::Round((Get-Item $out).Length / 1MB, 1)) MB)  SHA256 $hash"
if ($Installer -and -not $OneDir) { Build-Installer }
