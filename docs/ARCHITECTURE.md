# JobFlow AI — Architecture

## 1. High-Level Design

JobFlow AI follows a **Ports & Adapters (Hexagonal)** architecture so that job sources, LLM providers, storage backends, and user interfaces (CLI / Web Panel) remain cleanly decoupled.

```text
+-------------------+     +-----------------------+     +----------------------+
|   CLI / Web UI    | --> |   Workflow & State    | --> |   HandlerRegistry    |
|  (FastAPI / CLI)  |     |  Machine (12 states)  |     | (source, apply_type) |
+-------------------+     +-----------------------+     +----------------------+
                                     |                             |
                                     v                             v
                          +-----------------------+     +----------------------+
                          |  SQLAlchemy + Alembic |     |   JobSourceEngine    |
                          | (SQLite -> Postgres)  |     | (Playwright Adapter) |
                          +-----------------------+     +----------------------+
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

## 4. Database & Multi-Tenancy (`src/db/` & `alembic/`)

- **Engine & Session** (`src/db/session.py`): Reads `DATABASE_URL` (defaults to `sqlite:///./data/app.db`). Automatically enables `PRAGMA foreign_keys=ON` for SQLite and `pool_pre_ping=True` for PostgreSQL/Supabase.
- **Multi-Tenant Ready**: Every user-owned table carries `user_id` (defaulting to `"default_user"` for single-user local mode, ready for Hosted SaaS multi-tenancy).
- **10-Table Schema** (`src/db/models.py`):
  1. `companies` — Employer metadata.
  2. `candidate_profiles` — `raw_cv_path`, `parsed_resume_json`, `is_confirmed`.
  3. `resume_versions` — Base and job-tailored resumes (`is_tailored`, `content_json`, `pdf_path`).
  4. `search_profiles` — Saved search queries and filter presets.
  5. `jobs` — Deduplicated by `UniqueConstraint("user_id", "source", "external_job_id")`, tracking `apply_type`, `metadata_json`, and `status`.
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

New job boards or application channels can be added by implementing `ApplyHandler` and registering it in `HandlerRegistry`.

## 6. Planned Layers

- **Multi-Provider LLM Adapter**: Unified interface supporting OpenAI, Anthropic, Gemini, or local models for CV parsing, job-fit scoring, CV tailoring, and form-question answering.
- **Universal CV Pipeline**: Upload any PDF/DOCX CV -> structured JSON extraction -> user confirmation -> per-job tailored PDF generation (`ResumeVersion`).
- **CLI & Authenticated Web Panel**: FastAPI + Web UI for reviewing matches, approving `AWAITING_APPROVAL` applications, resolving `NEEDS_HUMAN_INPUT` questions, and remote access via Cloudflare Tunnel.

## 7. Deployment Architecture

- **Linux Docker (`Dockerfile`, `docker-compose.yml`, `docker/entrypoint.sh`)**: Runs `Xvfb`, `fluxbox`, `x11vnc`, and `noVNC` (`6080`) alongside the Python runtime (`8000`) with persistent `./data`, `./browser_profile`, and `./output` volumes.
