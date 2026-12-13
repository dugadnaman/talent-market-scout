# Talent Market Scout

Talent Market Scout turns a hiring request into a brief on demand, advertised pay, and requested skills. It uses real Adzuna postings from the United States and India. Ambiguous requests pause for clarification before any jobs query runs. Use the browser or CLI, then export the brief as JSON and Markdown.

## Sample reports

| Request | What happened | Report |
| --- | --- | --- |
| Data Analyst, Chicago, USA | Clear request. 30 unique postings matched and analysed. | [Markdown](samples/clear/brief.md) · [JSON](samples/clear/brief.json) |
| Engineer, Texas | Clarification narrowed the role to Software Engineer and confirmed statewide scope. 30 unique postings matched and analysed. | [Markdown](samples/ambiguous/brief.md) · [JSON](samples/ambiguous/brief.json) |

The reports are dated snapshots. [Read the one-page technical write-up.](WRITEUP.md)

## Local setup

Use Python 3.12 and Node.js 22 with npm. Run these commands from the repository root.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
npm --prefix web ci
cp -n .env.example .env
```

The tests and sample reports require no credentials. For live runs, get a Gemini Developer API key and an Adzuna application ID and key. Use accounts with billing disabled and confirm that both have free quota remaining. Check the dashboard for current model availability and limits. [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) · [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) · [Adzuna API](https://developer.adzuna.com/)

Set these values in the repository-root `.env`. Keep the template and local credentials separate.

| Variable | Value |
| --- | --- |
| `GEMINI_API_KEY` | Gemini Developer API key |
| `GEMINI_MODEL` | Defaults to `gemini-3.1-flash-lite`. Verify your selected model supports tools and structured responses. |
| `ADZUNA_APP_ID` and `ADZUNA_APP_KEY` | Adzuna application credentials |
| `LIVE_ENABLED` | Defaults to `false`. Set to `true` only after checking free quota. |
| `DEMO_CODE` | Optional for loopback development. Set a shared access code for hosted live runs. |

The API treats Render or a process with `SCOUT_HOSTED=true` as hosted and blocks live starts if the demo code is missing. Recheck quota before a demo. The hourly start limit is process-local and separate from the provider's account quota.

Run the provider probe if you need to verify new credentials. It checks structured output and tool selection with synthetic Gemini inputs, plus one Adzuna page for each supported country.

```bash
python -m scout.probe --live --confirm-free-quota
```

## Run a scan

### Browser

With the venv active, start FastAPI in one terminal.

```bash
python -m uvicorn scout.api:app --host 127.0.0.1 --port 8000 --workers 1
```

In another terminal, start Next.js.

```bash
npm --prefix web run dev
```

Open [the local workspace](http://localhost:3000). Enter a request, answer any clarification questions, and download the completed brief. If a demo code is configured, enter it under **Demo access** before starting. A refresh in the same tab restores the run while the server session exists. The capability stays in session storage and travels in an authorization header. Currency memory is optional across scans in the same browser. The report records when it applies a saved preference, and **Clear saved currency** removes it.

### CLI

```bash
python -m scout.cli --request 'Engineer, Texas' --out private/texas
```

Answer with the engineering discipline and geographic scope when prompted. Enable **Review search plan before fetching** in the browser or pass `--review` in the CLI to approve or edit titles, dates, and target before search. Without `--out`, the CLI prints Markdown. With `--out`, it also saves `brief.json` and `brief.md`. For a small smoke test, set both the posting target and the maximum number of jobs API attempts.

```bash
python -m scout.cli --request 'Data Analyst, Chicago, USA' --target 1 --jobs-budget 1 --out private/smoke
```

## How the agent works

```mermaid
flowchart TD
    start([Start]) --> intake[Intake]
    intake -->|Ambiguous| clarify[Clarify and pause]
    clarify -->|Resume with answers| intake
    intake -->|Clear| plan[Plan]
    intake -->|Still unresolved or failed| finish[Finish]
    plan -->|Review enabled| approve[Review the plan and pause]
    approve -->|Approve or apply edits| select[Select an approved jobs query]
    plan -->|Review off| select
    select --> fetch[Fetch and filter]
    fetch --> assess[Assess evidence]
    assess -->|Thin and budget remains| broaden[Widen date window]
    broaden --> select
    assess -->|Usable postings| dispatch[Pack batches]
    assess -->|No usable postings| finish
    dispatch -->|Send per batch| extract[Extract skills in up to two workers]
    dispatch -->|Batching failed| finish
    extract --> merge[Aggregate evidence]
    merge -->|Analysis succeeded| compose[Compose brief]
    merge -->|All analysis failed| finish
    compose --> finish
    finish --> end_node([End])
```

- [Graph and state](scout/graph.py) store the original request, normalized scope, questions, and answers. Search fields include the current plan, prior plans, round, attempts, and deduplicated postings. Analysis fields hold batches, results, statistics, the final brief, and terminal status. The [state schema](scout/state.py) contains data that can be checkpointed. Provider clients and budgets belong to the runtime.
- [Clarification](scout/sessions.py) uses a LangGraph interrupt and resumes with `Command(resume=...)` on the same thread. The API checks the current pause ID and rejects replay. Intake can ask up to three questions at a time, with two clarification rounds.
- [Search](scout/tools.py) validates the model-selected tool and arguments against the plan. The graph deduplicates ads by provider ID or normalized employer, title, and location. The default sufficiency threshold is 30 unique relevant ads. A thin search can widen its date window from 30 to 60 to 90 days without changing geography. Runs cap jobs HTTP attempts at six, including retries.
- [Analysis](scout/metrics.py) aggregates dates, employers, and salary evidence from postings. Gemini extracts skills from bounded batches of snippets. Python counts each supported skill once per posting and calculates salary percentiles over all comparable annualized midpoints.
- [Brief composition](scout/brief.py) limits the model to selections from approved titles and measured evidence. The hiring outlook uses observed posting activity and named employers. It cannot observe candidate supply.

## Reading the evidence

In the Chicago sample, Adzuna returned 60 rows across two pages. After filtering and deduplication, 30 ads matched (`50.0%` confirmed pay disclosure across 15 comparable postings, median `USD 88,363`). Thirteen of the 30 dated ads fell within the 14-day window. The JSON metric `recent_14` lists those 13 supporting IDs. Confidence is Medium because there are at least 10 supporting ads and sufficient date coverage, while High would require at least 30 supporting ads.

A pay figure needs confirmed employer disclosure, valid bounds, a verified pay period, and matching currency. The quartiles and recommended pay band need at least three comparable ads. Unavailable salary data remains visible as a gap in the report.

## Tests and build

```bash
python -m scout.samples samples
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
npm --prefix web run lint
npm --prefix web run typecheck
npm --prefix web run build
```

Tests inject fake models and mocked HTTP. Local development uses Next.js to forward API calls to port 8000. When `web/out/index.html` exists at startup, FastAPI also serves the static frontend on the same origin.

## Deploy on Render Free

First verify the single-service build locally with Python 3.12 and Node 22 active.

```bash
bash scripts/build.sh
python -m uvicorn scout.api:app --host 127.0.0.1 --port 8000 --workers 1
```

Open [the production-mode preview](http://127.0.0.1:8000/) and [its health route](http://127.0.0.1:8000/health). This runs the static build and API in one process.

When the repository is on GitHub, create a Render **Web Service** from that repository. Select **Python** as the runtime and **Free** as the instance type. Use the repository root and the branch that contains the build script. The native environment includes Node and npm for the frontend build. [Render native runtimes](https://render.com/docs/native-runtimes)

| Setting | Value |
| --- | --- |
| Root directory | Leave blank to use the repository root |
| Build command | `bash scripts/build.sh` |
| Start command | `python -m uvicorn scout.api:app --host 0.0.0.0 --port $PORT --workers 1` |
| Health check path | `/health` |
| `PYTHON_VERSION` | `3.12.13` |
| `NODE_VERSION` | `22.24.0` |
| `LIVE_ENABLED` | Start with `false` |
| `SCOUT_HOSTED` | `true` |

Pin both versions in the service environment. The build log shows which versions are installed. [Render Python version configuration](https://render.com/docs/python-version) · [Render Node.js version configuration](https://render.com/docs/node-version)

To enable live runs, first confirm remaining free Gemini and Adzuna quota and that your hosted use is covered by their terms. Enter `GEMINI_API_KEY`, `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, and a new `DEMO_CODE` in the Render dashboard, then set `LIVE_ENABLED=true`. Enter the demo code in the browser through **Demo access**. Send it to reviewers separately from the public repository.

Before sharing the Render URL, check `/` and `/health` in a fresh browser, verify an incorrect demo code gets rejected, and complete a real scan through clarification and download. Render Free can spin down after 15 minutes without inbound traffic. A cold start can take around a minute, and process restarts clear paused runs and currency preferences. Keep the local or recorded walkthrough available for the assessment. [Render Free limits](https://render.com/docs/free)

## Limits and data handling

- Adzuna coverage, service availability, and search ranking shape the sample. Counts represent matched ads in that sample. Listings can be duplicated or truncated. [The Adzuna API](https://www.adzuna.co.uk/)
- The runtime allows 24 model attempts, up to 25 seconds per model attempt and 180 seconds of active time per run. The API allows one active invocation at a time and six starts per rolling hour. Idle sessions expire after 30 minutes. Restarting the process clears sessions and in-memory limits.
- Gemini sees the hiring request and bounded posting excerpts for analysis. Use non-confidential requests and review the provider's data handling before using the free tier. Sample exports contain posting IDs and derived results. [Gemini terms](https://ai.google.dev/gemini-api/terms) · [Adzuna API terms](https://developer.adzuna.com/docs/terms_of_service)
