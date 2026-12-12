# Builds dist\GhostMap-Setup-<version>.exe. Needs: python 3.14 (win_amd64), Inno Setup 6.
# Usage: powershell -File packaging\windows\build_windows.ps1 [-Python python]
param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location $Root

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe basarisiz oldu (cikis kodu $LASTEXITCODE)" }
}

$Version = [regex]::Match((Get-Content app\__init__.py -Raw), '__version__ = "([^"]+)"').Groups[1].Value
if (-not $Version) { throw "Surum app\__init__.py icinde bulunamadi" }

$Build = Join-Path $Root "build\windows"
$Dist = Join-Path $Build "dist\GhostMap"

Write-Host "==> Bagimliliklar"
Invoke-Native $Python @("-m", "pip", "install", "--disable-pip-version-check", "-r", "packaging\windows\requirements-windows.txt")

Write-Host "==> PostgreSQL / PostGIS / Redis (build\windows\runtime)"
Invoke-Native $Python @("packaging\windows\fetch_deps.py")

Write-Host "==> Visual C++ calisma zamani (uygulama-yerel)"
# Clean Windows installs have no VC++ runtime; PostgreSQL's ICU/libcurl DLLs need it.
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) { throw "vswhere.exe bulunamadi: $vswhere" }
$crt = & $vswhere -latest -products * -find "VC\Redist\MSVC\*\x64\Microsoft.VC14*.CRT" |
    Sort-Object { [version]($_ -replace '^.*\\MSVC\\([^\\]+)\\.*$', '$1') } -Descending | Select-Object -First 1
if (-not $crt) { throw "Visual C++ yeniden dagitilabilir dosyalari (Microsoft.VC14*.CRT) bulunamadi" }
Write-Host "    $crt"
Copy-Item (Join-Path $crt "*.dll") (Join-Path $Build "runtime\pgsql\bin") -Force

Write-Host "==> DLL bagimlilik denetimi"
Invoke-Native $Python @("packaging\windows\check_dlls.py", (Join-Path $Build "runtime"))

Write-Host "==> PyInstaller"
Invoke-Native $Python @("-m", "PyInstaller", "--noconfirm", "--clean",
    "--distpath", (Join-Path $Build "dist"), "--workpath", (Join-Path $Build "work"),
    "packaging\windows\ghostmap.spec")

Write-Host "==> runtime kopyalaniyor"
Copy-Item -Recurse -Force (Join-Path $Build "runtime") (Join-Path $Dist "runtime")

Write-Host "==> Inno Setup"
$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
              "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $iscc) { throw "Inno Setup 6 (iscc) bulunamadi" }
Invoke-Native $iscc @("/DAppVersion=$Version", "/DDistDir=$Dist", "packaging\windows\ghostmap.iss")

Write-Host "Kurulum dosyasi: dist\GhostMap-Setup-$Version.exe"
