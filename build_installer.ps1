$ErrorActionPreference = "Stop"

$running = Get-Process -Name "Snipex" -ErrorAction SilentlyContinue
if ($running) {
    Write-Error "Snipex.exe is currently running. Close it before building the installer."
    exit 1
}

# Read APP_VERSION from snipex/__init__.py
$initText = Get-Content "snipex/__init__.py" -Raw
if ($initText -notmatch 'APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"') {
    Write-Error "Could not locate APP_VERSION in snipex/__init__.py"
    exit 1
}
$appVersion = $Matches[1]
Write-Host "Building Snipex Installer v$appVersion (--onedir + Inno Setup)..."

.\.venv\Scripts\pyinstaller.exe --clean --noconfirm snipex_onedir.spec
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller onedir build failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}

# Locate Inno Setup Compiler (ISCC.exe)
$iscc = $null
$cmd = Get-Command iscc -ErrorAction SilentlyContinue
if ($cmd) {
    $iscc = $cmd.Source
} else {
    $candidates = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
    )
    foreach ($p in $candidates) {
        if (Test-Path $p) {
            $iscc = $p
            break
        }
    }
}

if (-not $iscc) {
    Write-Error "Inno Setup 6 (ISCC.exe) was not found. Install it with: winget install JRSoftware.InnoSetup"
    exit 1
}

& $iscc "/DMyAppVersion=$appVersion" "installer.iss"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Inno Setup build failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}

Write-Host "Installer build completed: dist\Snipex-Installer-v$appVersion.exe"
