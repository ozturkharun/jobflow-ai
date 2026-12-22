# JobFlow AI — Roadmap

## Phase 0: Core Contract & Browser Smoke Test (Complete)
- [x] `JobSourceEngine` protocol and Pydantic v2 models (`src/core/`)
- [x] `LinkedInPlaywrightEngine` with persistent `browser_profile/` (`src/engines/`)
- [x] Unauthenticated & authenticated SDUI job search + full description expansion
- [x] Multi-step Easy Apply modal inspection (English & Turkish) without submitting
- [x] Contract & model unit tests (`tests/test_engine_contract.py`)

## Phase 1: Database, Workflow Core & Linux Docker (Complete)
- [x] SQLAlchemy 2.0 + Alembic migrations (`src/db/`, `alembic/`)
- [x] Multi-tenant (`user_id`) 10-table schema compatible with SQLite & PostgreSQL/Supabase
- [x] Job workflow state machine + `state_transitions` audit log (`src/workflow/state_machine.py`)
- [x] `(source, apply_type)` `HandlerRegistry` (`src/workflow/handlers.py`)
- [x] Linux Docker (`Xvfb` + `fluxbox` + `x11vnc` + `noVNC`) & deployment docs (`Dockerfile`, `docker-compose.yml`, `docs/LINUX_DEPLOY.md`)
- [x] DB & workflow unit tests (`tests/test_db_and_workflow.py`)

## Phase 2: Universal CV Parsing, LLM Adapter & Headless Pipeline (Complete)
- [x] Multi-provider LLM adapter (`GeminiProvider`, `OpenAICompatibleProvider`, `AnthropicProvider`, `get_llm_provider` with per-task overrides)
- [x] Universal PDF/DOCX/TXT/MD CV parser -> `CanonicalResume` + `CandidateProfile` confirmation
- [x] Rule-based pre-filter + LLM `JobEvaluator` + `FormFiller` (`NEEDS_HUMAN_INPUT` detection)
- [x] `ScanOrchestrator` (`semi_auto` & `full_auto` with `DRY_RUN` guard) & headless CLI (`src/cli.py`)
- [x] Pipeline unit tests (`tests/test_phase2_pipeline.py`)

## Phase 3: Web Panel, Tailored CVs & Self-Learning Workflow (Complete)
- [x] FastAPI Web Panel + 4-step Onboarding Banner (LinkedIn Login, API Key, CV & Confirm, First Scan)
- [x] Multi-API & 6-feature AI settings with model discovery, thinking level, fallback model, and Google Search Grounding
- [x] Interactive CV upload modal, confirmation, PDF/DOCX preview, and per-job tailored `ResumeVersion` PDF generation
- [x] Self-learning Q&A Memory storage & UI (`qa_memories`)
- [x] EN/TR localization parity (`src/i18n/locales/`), Dark/Light themes, cached job description translation
- [x] Company rules (whitelist/blacklist/AI qualification), live scan progress + `BrowserCoordinator` + `EventBus`/SSE, reversible `Başvurdum` & `Atla`

## Phase 3.1: Test Infrastructure & Critical Security/Resilience Fixes (Complete)
- [x] `tests/conftest.py` global isolation (`JOBFLOW_SYSTEM_SETTINGS_PATH`, `JOBFLOW_LLM_SETTINGS_PATH`), `ruff` config, GitHub Actions CI
- [x] Emergency automation safety: `O1` exact-match discard selector + submit denylist, `O4` `walk_apply_steps=False`, `O7` disable `full_auto` in API/UI, temporarily disable `/api/jobs/apply-url` until real-DOM tests land
- [x] `G2` prevent saved API key reuse on changed `base_url`/`provider` + Gemini `x-goog-api-key` header
- [x] `G4` fix company name XSS in `onclick` (`reevaluateCompanyById`)
- [x] `G9` restrict `reset-data` deletion strictly to managed storage directory
- [x] `D1`/`D2`/`D4` timeout `OPEN->OPEN` fix, startup `ScanRun` recovery (`WARNING` log), atomic `system_settings.json` + corrupt JSON fallback
- [x] `P4`/`P5`/`P6` SSE heartbeat timeout fix (no generator cancel), per-connection `busy_timeout=15000` + `WAL`, `BrowserCoordinator` lock on sync scan path
- [x] Network & VNC defaults: `BIND_HOST` & `VNC_BIND_HOST` (default `127.0.0.1`), auto-generated visible `VNC_PASSWORD` (no `-nopw`), hide inactive Scheduler UI card until Phase 3.4

## Phase 3.2: Security Layer & First-Run Protection (Complete)
- [x] First-run security setup flow: loopback offers *Protect with Password / Continue Without Password*; non-loopback (`BIND_HOST != 127.0.0.1`) refuses to start unless `INITIAL_ADMIN_PASSWORD` is configured or already initialized
- [x] Automatic `default_user` data ownership migration when first owner account is created; close open `/register` after owner setup
- [x] `HttpOnly; SameSite=Lax` cookie sessions (fixes SSE auth + `localStorage` JWT), auto-generated persistent `JWT_SECRET`, login rate limiting
- [x] `G3` Origin check middleware on mutating requests
- [x] `G7` strip upstream LLM error bodies from API responses
- [x] `G8` 10 MB CV upload cap
- [x] `G10` `0600` permissions on `llm_settings.json` and `.jwt_secret`, ReportLab XML escaping
- [x] `O8` randomized prompt injection delimiters, `auto_add=False` default

## Phase 3.3: End-to-End Assisted Apply & Connected Pipelines (Complete)
- [x] `src/engines/selectors.py` (EN/TR single source + narrow confirmation heading labels)
- [x] Unified `src/apply/service.py` (panel `/approve`, `/confirm-submitted`, `/cancel-ready`) connecting `lookup_qa_memory()` inside `FormFiller`
- [x] Honest `DRY_RUN`: preview report only (`OPEN`, never fake `READY_TO_SUBMIT` or `APPLIED`)
- [x] Live Assisted Apply `READY_TO_SUBMIT` state + startup recovery back to `OPEN` + `(user_id, job_id)` idempotency (`D8`)
- [x] Single safe `DRY_RUN` parser (`parse_safe_bool`, `O6`) defaulting to `True` on typos
- [x] Company enrichment guard (`linkedin_url IS NOT NULL`) + per-scan cap (`max_companies=5`); typed status enums (`EnrichmentStatus`, `ScanRunStatus`, `ApplicationStatus`)

## Phase 3.4: Performance, Rate Limiting, Scheduler & Beta Gate (Complete)
- [x] `P1` `GET /api/jobs` pagination (`limit`, `offset`, `total`)
- [x] `P2` `asyncio.to_thread` for LibreOffice/PDF + SHA-256 disk PDF preview cache
- [x] `P3` `visibilitychange` guard on notification polling + collapsible technical scan log
- [x] `src/apply/rate_guard.py`: daily submitted application limit (`applied_by_app`) & `CaptchaCooldown`
- [x] Re-enabled `ScanScheduler` settings card in System tab
- [x] Automated doc-sync test (`UX_FLOWS.md` vs `JobStatus` enum) + Playwright smoke tests (`tests/test_phase3_4_beta.py`)

## Phase 4.1: Security/Cookie UI, Assisted Apply Wiring, Rate Guard & Structured Summary (Complete)
- [x] Frontend `#securitySetupModal`, `HttpOnly` cookie login/logout UI, `READY_TO_SUBMIT` confirm/cancel buttons, honest `dry_run` preview toast
- [x] `rate_guard.py` daily apply limit enforced in live `/api/jobs/{id}/approve` (HTTP 429) + `applied_today` & `captcha_cooldown_seconds` in `/api/settings/system`
- [x] Structured AI Job Summary (`role_summary`, `key_responsibilities`, `core_requirements`, `nice_to_have`, zero extra LLM calls) in `EvaluationResult`, `/api/jobs`, and Job Description tab
- [x] Removed raw `History` button from main job card action bar (`RELEASE_CHECKLIST.md` Phase 2 item)

## Phase 4.2: Batching, LLM Cost Tracking, Outreach & CRM Analytics (Complete)
- [x] `_serialize_jobs_batch` eliminates N+1 DB queries in `GET /api/jobs`
- [x] Persistent LLM token & estimated cost tracker (`src/llm/usage.py`, `GET /api/settings/ai/usage`)
- [x] Cached Cover Letter & Recruiter Intro Message generator (`src/apply/outreach.py`, `POST /api/jobs/{id}/outreach`)
- [x] Application CRM & CV A/B Analytics endpoint (`GET /api/analytics/summary`)

## Phase 4.3: Interview Prep, Notification Adapters & Cloudflare Tunnel Guide (Complete)
- [x] Interview Prep & Company Brief generator (`src/apply/interview_prep.py`, `POST /api/jobs/{id}/interview-prep`, cached per language)
- [x] Telegram & Discord outbound notification adapters (`src/notifications/channels.py`, `.env.example`)
- [x] Zero-port-forwarding Cloudflare Tunnel HTTPS guide (`docs/CLOUDFLARE_TUNNEL.md`, linked in `README.md`)

## Phase 4.4: Remaining v1.0 Local/Self-Hosted Polish
- [ ] Live Playwright Assisted Apply browser execution inside `src/apply/service.py` (with saved real-DOM EN/TR fixtures)
- [ ] `app.py` `APIRouter` split, `index.html` local ES modules, unified LLM retry + non-root Docker `USER` with volume ownership migration, push `.github/workflows/ci.yml` (requires OAuth `workflow` scope)
- [ ] Cover Letter, Interview Prep & CRM Analytics UI panels + 20–30 item matching quality benchmark suite
- [ ] v1.0 Local/Self-Hosted Release Gate (`RELEASE_CHECKLIST.md` Phase 2 & Phase 3): collapse/clean legacy debug UI, remove `#pref-tests` & `/api/jobs/apply-url`, finalize `DRY_RUN` default, scrub local IPs/hostnames from docs, clean-install verification

## Phase 5: Browser Extension Bridge & Multi-Platform Expansion (Cloud Prerequisite)
- [ ] **Chrome Extension Bridge**: Relay assisted browser actions through the user's own residential IP without server-side credential storage (integrates with `READY_TO_SUBMIT` Assisted Apply lifecycle & `HttpOnly` session auth; solves IP-ban/cookie risks before cloud hosting)
- [ ] **Additional Job Source Engines**: `JobSourceEngine` adapters for Kariyer.net, Indeed, Greenhouse, and Lever + cross-platform job deduplication (reusing `selectors.py`, `BrowserCoordinator`, and `rate_guard.py`; validates multi-platform schema locally on SQLite before PostgreSQL/Supabase migration)

## Phase 6: Cloud & Hosted SaaS (Optional Commercial Track)
- [ ] **Supabase Migration:** PostgreSQL + Auth + Storage migration once extension bridge and multi-platform schema are stable
- [ ] **Billing, Quota & Rate-Limit Layer**: `plan_tier`, daily scan/apply quotas, and Stripe / LemonSqueezy webhook hooks for `hosted_saas` mode

## Release & Pre-Launch Cleanup Gates

Track dev/debug removals and end-user polish items in [docs/RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md):
- **Aşama 1 (Complete):** Raw CV JSON editor, `DRY RUN` wording, `Full-Auto` lock, AI company test relocation.
- **Aşama 2 & Aşama 3 (Phase 4 / v1.0 Local & Self-Hosted):** Collapsible scan logs, simplified job history, advanced AI settings fold, legacy `/api/settings/llm` removal, remove `#pref-tests` & `/api/jobs/apply-url`, review `DRY_RUN` default, scrub local IPs/hostnames from docs, final clean-install verification.
