# Build script: compiles DualMind.exe (PyInstaller) and DualMind_Setup_<version>.exe (Inno Setup 6)
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    throw "No se encontro el entorno virtual en .venv. Ejecuta 'uv sync' primero."
}

# Read version from app/version.py
$Version = (& $Py -c "from app.version import __version__; print(__version__)").Trim()
Write-Host "=== Compilando DualMind v$Version ===" -ForegroundColor Cyan

# Locate Inno Setup compiler
$IsccCandidates = @(
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
)
$Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    throw "No se encontro Inno Setup 6 (ISCC.exe). Instalalo con: winget install JRSoftware.InnoSetup"
}

# 1. Build standalone DualMind.exe via PyInstaller
Write-Host "[1/2] Empaquetando DualMind.exe con PyInstaller..." -ForegroundColor Yellow
& $Py -m PyInstaller --clean --noconfirm dualmind.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller fallo con codigo $LASTEXITCODE"
}

# 2. Compile real Windows installer via Inno Setup 6 (build in %TEMP% to avoid OneDrive file locks)
Write-Host "[2/2] Generando instalador de Windows con Inno Setup..." -ForegroundColor Yellow
$TempOut = Join-Path $env:TEMP "DualMind_InnoOut"
New-Item -ItemType Directory -Force -Path $TempOut | Out-Null
& $Iscc "/DMyAppVersion=$Version" "/O$TempOut" "installer\dualmind.iss"
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup fallo con codigo $LASTEXITCODE"
}

$ReleaseDir = Join-Path $Root "release"
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
$InstallerName = "DualMind_Setup_$Version.exe"
$InstallerPath = Join-Path $ReleaseDir $InstallerName
Copy-Item -Path (Join-Path $TempOut $InstallerName) -Destination $InstallerPath -Force
$SizeMB = [Math]::Round((Get-Item $InstallerPath).Length / 1MB, 2)
Write-Host ""
Write-Host "LISTO! Instalador creado:" -ForegroundColor Green
Write-Host "  $InstallerPath ($SizeMB MB)" -ForegroundColor Green
