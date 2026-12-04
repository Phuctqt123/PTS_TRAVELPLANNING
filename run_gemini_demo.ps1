param(
    [string]$Model = "gemini-2.5-flash",
    [int]$Port = 8010
)

$ErrorActionPreference = "Stop"
$env:LLM_PROVIDER = "gemini_api"
$env:GEMINI_LLM_MODEL = $Model

# Local demo uses the generated CSV data. Live data providers still use their
# original Claude CLI/web integrations and are independent from Gemini LLM.
$env:USE_LIVE_FLIGHTS = "0"
$env:USE_LIVE_TRANSPORT = "0"
$env:USE_LIVE_ATTRACTIONS = "0"
$env:USE_LIVE_RESTAURANTS = "0"
$env:USE_LIVE_HOTELS = "0"
$env:USE_OSRM = "0"

Write-Host "Gemini DISC Fusion local demo: http://127.0.0.1:$Port/gemini_demo.html"
Write-Host "Enter GOOGLE_API_KEY in the web UI, or set it in this PowerShell session before running."
py -3.12 web_app.py --host 127.0.0.1 --port $Port
