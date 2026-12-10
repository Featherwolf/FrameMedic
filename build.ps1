# Reproducible Windows build.
#
#   powershell -ExecutionPolicy Bypass -File build.ps1           # single exe -> dist\FrameMedic.exe
#   powershell -ExecutionPolicy Bypass -File build.ps1 -OneDir   # folder build -> dist\FrameMedic\
#
# Needs Python 3.11+ on PATH. Creates .venv, installs the pinned build requirements, runs the tests,
# draws the icon and runs PyInstaller with framemedic.spec.
param([switch]$OneDir, [switch]$SkipTests)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv\Scripts\python.exe)) { python -m venv .venv }
$py = Resolve-Path .venv\Scripts\python.exe
& $py -m pip install --quiet --disable-pip-version-check -r requirements-build.txt

if (-not $SkipTests) {
    & $py -m unittest discover -s tests
    if ($LASTEXITCODE -ne 0) { throw "tests failed" }
}

& $py tools\make_icon.py
$ver = (& $py -c "import sys; sys.path.insert(0,'src'); import framemedic; print(framemedic.__version__)").Trim()
$v4 = ($ver.Split('.') + @('0','0','0','0'))[0..3] -join ','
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
$hash = (Get-FileHash $out -Algorithm SHA256).Hash
"$hash  $(Split-Path $out -Leaf)" | Set-Content -Encoding ASCII "$out.sha256"
Write-Host "Built $out ($([math]::Round((Get-Item $out).Length / 1MB, 1)) MB)  SHA256 $hash"
