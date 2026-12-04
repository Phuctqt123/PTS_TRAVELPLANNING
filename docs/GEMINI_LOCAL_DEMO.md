# Gemini API local demo

Claude CLI remains the default LLM provider. This demo selects a separate
Gemini API text provider for prompt parsing, preference extraction, plan
comparison, and the tournament judge. It leaves `app/services/cli_llm.py` and
the live data providers unchanged. The launch script disables live providers
to keep the local demo on generated CSV data.

The checked-in local CSVs contain hotels, restaurants, and attractions for Da
Nang, but no flight CSV. A trip from another city therefore produces a
**partial** itinerary: the flight check fails and the displayed cost excludes
missing flight tickets. It is not a complete trip quote. Supply a flight
source to obtain a complete result.

## Isolated sandbox for a complete local plan

The application is CSV-backed, so this sandbox uses a separate CSV datastore
at `data/sandbox/` rather than adding an unused SQL database. It copies the
local Da Nang service tables once, starts with empty users/reviews, and creates
synthetic Ho Chi Minh City ↔ Da Nang flights for the next 120 days. Profiles,
sessions, and feedback created in this mode remain inside `data/sandbox/`.
The folder is gitignored and `data/generated/` is not rewritten.

```powershell
.\run_sandbox_demo.ps1
```

Open `http://127.0.0.1:8010/gemini_demo.html`. A Gemini key is optional; without
one, text and embedding use local fallback. The sandbox launcher disables live
providers. Flight prices are fixed synthetic fixtures for pipeline testing,
not real fares or bookable inventory. The demo covers the Ho Chi Minh City ↔
Da Nang route; other routes need their own local flight and service fixtures.

## Start

Install dependencies once:

```powershell
py -3.12 -m pip install -r requirements.txt
```

Run the separate demo launcher:

```powershell
.\run_gemini_demo.ps1
```

Open `http://127.0.0.1:8010/gemini_demo.html` and enter the Gemini API key in
the key field. The dedicated page collects the trip prompt, runs the seven
DISC onboarding questions, then displays the DISC profile, Fusion IR, handoff
status, pipeline steps, and generated plan.
Leave the budget scope at "Tự nhận từ prompt" when the prompt already says
"for the entire group" or "per person". If you select a scope manually, it
must agree with the prompt; Fusion blocks contradictory monetary evidence.
Alternatively, set `$env:GOOGLE_API_KEY` in the same PowerShell session before
launching. To choose another model available in your project's free tier:

```powershell
.\run_gemini_demo.ps1 -Model "MODEL_FROM_AI_STUDIO"
```

Check the selected provider and make an actual text request:

```powershell
Invoke-RestMethod http://127.0.0.1:8010/api/key-status
Invoke-RestMethod http://127.0.0.1:8010/api/llm-check
```

`/api/llm-check` should return `ok: true` and `source: gemini_api`.
`/api/gemini-check` separately tests embedding. A key being present does not
guarantee model access or remaining quota; errors fall back to local rules and
are reported by `/api/llm-check`.

The original browser form at `/` still uses the legacy tournament flow. The
dedicated page uses `/api/disc-questionnaire`, `/api/disc-onboarding`, then
`/api/plan` with `mode: "disc_fusion"` and an explicit budget scope. The isolated
HTTP lifecycle test covers that route:

```powershell
py -3.12 -m pytest -q -p no:cacheprovider tests/disc_fusion/test_lifecycle.py::test_full_standalone_application_lifecycle
```

Without `LLM_PROVIDER=gemini_api`, the application keeps its original Claude
CLI behavior. The new provider does not call Claude CLI for text reasoning.
