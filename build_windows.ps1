# Run from any directory; use only the repository interpreter.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Create the project virtual environment first.' }
& $python packaging\release_tools.py prepare
if ($LASTEXITCODE -ne 0) { throw 'Build preparation failed.' }
# PyInstaller owns only its designated build/dist output directories.
& $python -m PyInstaller --noconfirm --clean --workpath build\pyinstaller --distpath dist packaging\jobtool.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
Write-Host 'Build complete. Run acceptance and privacy checks before packaging: .venv\Scripts\python.exe packaging\release_tools.py release'
