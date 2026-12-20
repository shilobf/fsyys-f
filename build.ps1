# Builds a standalone package: dist\BudgetControl\ and dist\BudgetControl-standalone.zip
# The package includes Python and every dependency, so the target computer needs no Python and no internet.
# Building needs internet once (to download the dependencies); run it on a connected machine.
# Native tools (pip, PyInstaller) log to stderr; failures are detected by $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$venv = Join-Path $PSScriptRoot ".build-venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) { & $py -m venv $venv }
$vpy = "$venv\Scripts\python.exe"
& $vpy -m pip install --quiet --disable-pip-version-check -r requirements-standalone.txt
if ($LASTEXITCODE) { throw "pip install failed" }

# --windowed: an app window of its own (pywebview / Edge WebView2), no console window.
& $vpy -m PyInstaller launcher.py `
    --name BudgetControl `
    --onedir --windowed --noconfirm --clean `
    --icon "$PSScriptRoot\packaging\app.ico" `
    --add-data "$PSScriptRoot\static;static" `
    --collect-submodules uvicorn `
    --distpath dist --workpath build --specpath build
if ($LASTEXITCODE) { throw "PyInstaller failed" }

$out = "dist\BudgetControl"
Copy-Item packaging\*.txt, packaging\*.bat $out -Force -ErrorAction Stop

$zip = "dist\BudgetControl-standalone.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path $out -DestinationPath $zip -ErrorAction Stop
Write-Host "`nDone: $out  and  $zip"
