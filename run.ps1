# Starts the budget control system on http://localhost:8000
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
# Prefer the real install; "python" on PATH may be the Microsoft Store stub.
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
& $py -m pip install --quiet -r requirements.txt
$port = if ($env:PORT) { $env:PORT } else { 8000 }
& $py -m uvicorn app.main:app --host 127.0.0.1 --port $port
