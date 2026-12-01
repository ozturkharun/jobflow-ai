# JobFlow AI — Architecture

## 1. High-Level Design

JobFlow AI follows a **Ports & Adapters (Hexagonal)** architecture so that job sources, LLM providers, storage backends, notification channels, authentication, and user interfaces (CLI / Web Panel) remain cleanly decoupled.

```text
+-------------------+     +-----------------------+     +----------------------+
|   CLI / Web UI    | --> |   Workflow & State    | --> |   HandlerRegistry    |
|  (FastAPI / CLI)  |     |  Machine (12 states)  |     | (source, apply_type) |
+-------------------+     +-----------------------+     +----------------------+
         |                           |                             |
         v                           v                             v
+-------------------+     +-----------------------+     +----------------------+
| Auth & Storage    |     |  SQLAlchemy + Alembic |     |   JobSourceEngine    |
| (Local / Supabase)|     | (SQLite -> Postgres)  |     | (Playwright / Ext.)  |
+-------------------+     +-----------------------+     +----------------------+
```

## 2. Core Contracts (`src/core/`)

- **`src/core/models.py`**: Pydantic v2 domain models (`EngineStatus`, `SearchCriteria`, `RawJobPosting`, `FormField`, `ApplyFlowSpec`, `FormAnswers`, `ApplyResult`).
- **`src/core/engine.py`**: `@runtime_checkable` `JobSourceEngine` protocol defining:
  - `health_check() -> EngineStatus`
  - `search_jobs(criteria: SearchCriteria) -> list[RawJobPosting]`
  - `inspect_apply_flow(job_url: str) -> ApplyFlowSpec`
  - `submit_easy_apply(job_url: str, answers: FormAnswers) -> ApplyResult`

## 3. Job Source Adapters (`src/engines/`)

- **`LinkedInPlaywrightEngine`** (`src/engines/linkedin_playwright.py`):
  - Uses a persistent browser context (`browser_profile/`) to preserve session cookies.
  - Supports both public job search and authenticated SDUI (`/jobs/search-results/`) DOM parsing.
  - Expands full job descriptions (`Daha fazla göster` / `Show more` / `See more`).
  - Inspects Easy Apply `<dialog>` modals (multi-step, English & Turkish labels) without submitting.
  - Detects login and CAPTCHA gates without attempting any bypass.
- **Future Adapters (Phase 5)**: Greenhouse, Lever, Kariyer.net, Indeed, and an optional **Chrome Extension Bridge** so hosted SaaS users can execute browser actions over their own residential IP.

## 4. Database & Multi-Tenancy (`src/db/` & `alembic/`)

- **Engine & Session** (`src/db/session.py`): Reads `DATABASE_URL` (defaults to `sqlite:///./data/app.db`). Automatically enables `PRAGMA foreign_keys=ON` for SQLite and `pool_pre_ping=True` for PostgreSQL/Supabase.
- **Multi-Tenant Ready**: Every user-owned table carries `user_id` (defaulting to `"default_user"` for single-user local mode, ready for Supabase Auth UUID isolation in Hosted SaaS).
- **10-Table Schema** (`src/db/models.py`):
  1. `companies` — Employer metadata, blacklist/whitelist flags (`is_blacklisted`, `is_whitelisted`), and `company_profile_json` (employee count/range, company type such as corporate/startup/agency, general reviews/rating summary, work conditions, `enriched_at`).
  2. `candidate_profiles` — `raw_cv_path`, `parsed_resume_json`, `is_confirmed`.
  3. `resume_versions` — Base and per-job tailored resumes (`is_tailored`, `content_json`, `pdf_path`).
  4. `search_profiles` — Saved search queries, active-hours schedules, and filter presets.
  5. `jobs` — Deduplicated per source by `UniqueConstraint("user_id", "source", "external_job_id")`, tracking `apply_type`, `metadata_json`, and `status`. *(Phase 5 will add cross-platform job deduplication to detect identical postings across LinkedIn, Greenhouse, Lever, Kariyer.net, and Indeed.)*
  6. `job_evaluations` — Pre-filter results, LLM scores, and reasoning.
  7. `applications` — Channel, `resume_version_id`, `form_snapshot`, `dry_run`, and timestamps.
  8. `notifications` — Outbound alerts for external-apply or human-input jobs.
  9. `scan_runs` — Execution logs for scheduled/manual discovery runs.
  10. `state_transitions` — Immutable audit log of every `JobStatus` change.

## 5. Workflow State Machine & Handlers (`src/workflow/`)

### 12-State `JobStatus` Lifecycle (`src/workflow/state_machine.py`)

```text
DISCOVERED
  ├──> PRE_FILTERED_OUT      (terminal)
  ├──> EVALUATED_REJECTED    (terminal)
  ├──> NEEDS_EXTERNAL_APPLY  ──> NOTIFIED ──> APPLIED / SKIPPED_BY_USER / FAILED
  ├──> PREPARING_FORM
  │      ├──> NEEDS_HUMAN_INPUT ──> PREPARING_FORM / AWAITING_APPROVAL
  │      ├──> AWAITING_APPROVAL ──> APPLYING / SKIPPED_BY_USER
  │      └──> APPLYING ──> APPLIED (terminal) / NEEDS_HUMAN_INPUT / FAILED
  └──> SKIPPED_BY_USER       (terminal)
```

Every transition is validated against `ALLOWED_TRANSITIONS` by `transition_job_status(...)` and writes an immutable `StateTransition` audit row.

### `HandlerRegistry` (`src/workflow/handlers.py`)

Keys application handlers by `(source, apply_type)`:
- `("linkedin", "easy_apply")` -> `LinkedInEasyApplyHandler`
- `("linkedin", "external")` -> `ExternalNotifyHandler`

## 6. AI, Matching & Resume Pipeline (`src/llm/`, `src/resume/`, `src/matching/`, `src/apply/`)

- **Multi-Provider LLM Adapter** (`src/llm/`): `LLMProvider` protocol supporting Gemini (`generateContent`), OpenAI-compatible/Ollama (`/v1/chat/completions`), and Anthropic (`/v1/messages`) with per-task model overrides (`LLM_MATCH_MODEL`, `LLM_FORM_MODEL`).
- **Universal CV Parsing & Tailoring** (`src/resume/`): Extracts text from `.pdf`, `.docx`, `.txt`, `.md` -> `CanonicalResume` -> interactive confirmation -> per-job tailored `ResumeVersion` PDFs + multi-language CV selection.
- **Pre-Filter & LLM Evaluator** (`src/matching/`): Zero-cost rule pre-filter (company blacklist/whitelist modes `blacklist_only`, `whitelist_only`, `auto_qualify`; excluded keywords; work type; language) followed by LLM fit scoring (`JobEvaluation`). Company Blacklist and Company Whitelist share symmetrical logic: both support manual management and AI-driven auto-enrichment/qualification against free-text user prompts (`whitelist_criteria_prompt` and `blacklist_criteria_prompt` — e.g., natural-language preferences for culture, product vs. agency, global/remote footprint, compensation style) plus optional structured filters (`company_criteria_json`), never restricted to hardcoded fields, automatically adding or suggesting companies for the respective list when matched.
- **Self-Learning Form Filler** (`src/apply/`): Maps `CanonicalResume` + `custom_qa` first, falls back to LLM for open questions, flags uncertain required fields as `NEEDS_HUMAN_INPUT`, and saves user-provided answers back to Q&A memory for automatic reuse.

## 7. Deployment Modes (`DEPLOYMENT_MODE` & `AUTH_MODE`)

JobFlow AI supports three deployment topologies via configuration without rewriting core logic:

| `DEPLOYMENT_MODE` | `AUTH_MODE` | Database | File Storage | Browser / Access |
| --- | --- | --- | --- | --- |
| `local` | `none` or `local_jwt` | SQLite (`./data/app.db`) | `LocalStorageBackend` (`./data/`) | Localhost CLI + Web Panel + Docker `noVNC` |
| `self_hosted_remote` | `local_jwt` or `supabase` | SQLite or Supabase PostgreSQL | `LocalStorageBackend` or `SupabaseStorageBackend` | HTTPS via Cloudflare Tunnel + Docker `noVNC` |
| `hosted_saas` | `supabase` | Supabase PostgreSQL (`user_id` RLS/isolation) | `SupabaseStorageBackend` | Multi-user Web Panel + optional Chrome Extension Bridge + Billing/Quota layer |

## 8. Notification & Infrastructure Abstractions

- **`NotificationChannel` Abstraction**: Decouples alert delivery across Browser Notifications (Web Panel), Telegram, Discord, and Email adapters.
- **Linux Docker (`Dockerfile`, `docker-compose.yml`, `docker/entrypoint.sh`)**: Runs `Xvfb`, `fluxbox`, `x11vnc`, and `noVNC` (`6080`) alongside the Python runtime (`8000`) with persistent `./data`, `./browser_profile`, and `./output` volumes.
