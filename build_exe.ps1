$ErrorActionPreference = "Stop"
.\.venv\Scripts\pyinstaller.exe --clean --noconfirm Snipex.spec
Write-Host "Build completed: dist\Snipex.exe"
