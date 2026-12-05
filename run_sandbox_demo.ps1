param(
    [string]$Model = "gemini-2.5-flash",
    [int]$Port = 8010
)

$ErrorActionPreference = "Stop"
$env:PTS_SANDBOX_MODE = "1"
$env:PTS_DATA_DIR = Join-Path $PSScriptRoot "data\sandbox"
$env:PYTHONIOENCODING = "utf-8"
$env:LLM_PROVIDER = "gemini_api"
$env:GEMINI_LLM_MODEL = $Model
$env:USE_LIVE_FLIGHTS = "0"
$env:USE_LIVE_TRANSPORT = "0"
$env:USE_LIVE_ATTRACTIONS = "0"
$env:USE_LIVE_RESTAURANTS = "0"
$env:USE_LIVE_HOTELS = "0"
$env:USE_OSRM = "0"

py -3.12 (Join-Path $PSScriptRoot "scripts\init_local_sandbox.py")
if ($LASTEXITCODE -ne 0) { throw "Sandbox initialization failed." }
Write-Host "Local sandbox demo: http://127.0.0.1:$Port/gemini_demo.html"
Write-Host "Flight fares are synthetic demo fixtures, not live or bookable fares."
py -3.12 (Join-Path $PSScriptRoot "web_app.py") --host 127.0.0.1 --port $Port
