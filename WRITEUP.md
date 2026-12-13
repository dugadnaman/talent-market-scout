# Talent Market Scout

Talent Market Scout turns an English hiring request into an evidence-backed brief on demand, advertised pay, and requested skills for US and India markets. Two verified runs (`samples/clear` and `samples/ambiguous`) with matching JSON and Markdown exports are committed in the repository.

## Architecture

The agent is an explicit LangGraph `StateGraph` (`scout/graph.py`) backed by a typed `State` `TypedDict` (`scout/state.py`). Checkpointable state (`request`, `scope`, `qa`, `plans`, `attempts`, `postings`, `batches`, `results`, `stats`, `brief`, `status`) uses a deterministic `merge_by_index` reducer for parallel extraction batches, while non-serializable HTTP/LLM clients and `RunBudget` ceilings live outside state in `scout/runtime.py`.

The graph separates LLM reasoning from deterministic Python across four conditional branches:

- **Intake (`intake` → `clarify` / `plan` / `finish`):** Gemini (`with_structured_output`) extracts `Scope` and up to two title aliases. Clear `role + city` inputs skip to planning; missing or ambiguous essentials pause for clarification (capped at two rounds before `needs_input`).
- **Search (`plan` → `approve` / `select` → `fetch` → `assess`):** Gemini picks one query via a bound `@tool` (`search_jobs` in `scout/tools.py`). Python validates every call against the plan (`_allows`), filters by role/location/constraints, deduplicates by ID and employer+title+place fingerprint, and widens the window up to twice (`30 → 60 → 90` days, fixed geography) if unique ads are below target (`30`).
- **Analysis (`dispatch` → `extract` via `Send` → `merge`):** Postings pack into bounded batches (`≤20` rows / `≤12 KB`) analysed in parallel (`max_concurrency=2`). Python checks snippet grounding (`_grounded`), aggregates canonical skills and annualized pay percentiles (`25th`/`Median`/`75th`) in `scout/metrics.py`, and assigns `High`/`Medium`/`Low` confidence tags.
- **Brief (`compose` → `finish`):** Gemini selects a focus metric, approved title index, and leading skills (`Draft`), and Python renders one validated `Brief` into JSON and Markdown (`scout/brief.py`, `scout/render.py`) with every metric linked to exact posting IDs.

## Human-in-the-loop

LangGraph `interrupt()` with `InMemorySaver` (keyed by `thread_id`) pauses execution at two points:

1. **Clarification (`clarify`):** Fires before any Adzuna call when role, location, or supported country is missing or ambiguous (e.g., `"Engineer, Texas"`).
2. **Optional plan approval (`approve`):** When review is enabled, pauses after `plan` to approve or edit titles, days (`1–90`), or target (`1–240`) with geography locked.

FastAPI (`scout/sessions.py`) issues a bearer token and `pause_id`, rejects stale or concurrent replies (`409`), and resumes via `Command(resume=...)`. Browser `sessionStorage` restores active pauses across tab reloads while the process is running.

## Failure modes

- **Board coverage & snippet truncation:** Adzuna samples part of the market, and truncated snippets can omit skills or `remote`/`hybrid` keywords. Strict seniority/mode filters therefore reject valid ads lacking explicit text (returning an actionable `insufficient` message rather than guessing).
- **Salary metadata assumptions:** Adzuna search returns `"0"`/`"1"` string prediction flags and omits `salary_currency` and `salary_period`. Non-predicted bounds default to annual local currency (`USD` or `INR`), while predicted estimates are excluded.
- **Demand-only outlook & single-model retries:** Candidate supply is unobserved, so outlooks reflect posting activity only. Validation retries feed errors back to Gemini without a secondary fallback model; later HTTP timeouts or failed batches degrade to `partial` briefs, and zero matches return no outlook.

## What's next

With more time, I would replace `InMemorySaver` and `InMemoryStore` with Postgres/Redis persistence so paused runs, rate limits, and saved currency preferences survive restarts across workers. I would also add a fallback LLM for malformed batches and licensed full-description feeds to reduce truncation and single-source bias.
