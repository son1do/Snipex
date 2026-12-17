$ErrorActionPreference = "Stop"

$running = Get-Process -Name "Snipex" -ErrorAction SilentlyContinue
if ($running) {
    Write-Error "Snipex.exe が起動中です。トレイから終了してから再ビルドしてください。"
    exit 1
}

.\.venv\Scripts\pyinstaller.exe --clean --noconfirm Snipex.spec
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller build failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}
Write-Host "Build completed: dist\Snipex.exe"
