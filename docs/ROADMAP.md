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
  > [!WARNING]
  > Until Phase 3.2 (app password protection) ships, setting `BIND_HOST=0.0.0.0` exposes the web panel without application-level authentication.

## Phase 3.2: Security Layer & First-Run Protection
- [ ] First-run security setup flow: loopback offers *Protect with Password / Continue Without Password*; non-loopback (`BIND_HOST != 127.0.0.1`) refuses to start unless `INITIAL_ADMIN_PASSWORD` is configured or already initialized
- [ ] Automatic `default_user` data ownership migration when first owner account is created; close open `/register` after owner setup
- [ ] `HttpOnly; SameSite=Lax` cookie sessions (fixes SSE auth + `localStorage` JWT), auto-generated persistent `JWT_SECRET`, login rate limiting, min 8-char password
- [ ] `G3` `TrustedHostMiddleware` (`ALLOWED_HOSTS`) + Origin/Referer check on mutating requests
- [ ] `G6`/`G7` strict LinkedIn job URL allowlist; strip upstream LLM error bodies from API responses
- [ ] `G8` 10 MB CV upload cap + temp file cleanup + non-root Docker `USER` with safe ownership migration
- [ ] `G10` `0600` permissions on `llm_settings.json`, ReportLab XML escaping, `href` HTML escaping
- [ ] `O8` randomized prompt injection delimiters, `auto_add=False` default, lock identity/contact/date/employer fields during CV tailoring

## Phase 3.3: End-to-End Assisted Apply & Connected Pipelines
- [ ] Split `selectors.py` (EN/TR single source) & `easy_apply_modal.py` with saved real-page EN/TR DOM fixtures
- [ ] Unified `src/apply/service.py` (panel `/approve`, CLI, orchestrator) connecting `_handle_resume_step()` and `lookup_qa_memory()`
- [ ] Honest `DRY_RUN`: inspection/preview report only (`OPEN`, never `READY_TO_SUBMIT` or `APPLIED`)
- [ ] Live Assisted Apply `READY_TO_SUBMIT` rules: narrow confirmation dialog detection + manual fallback; review timeout/cancel closes modal & returns to `OPEN`; startup recovery covers `READY_TO_SUBMIT`
- [ ] `D5`/`D6`/`D8` remove silent `except: pass` on critical checks, cooperative cancel stops waiting & LLM queue, `(user_id, job_id)` idempotency
- [ ] Single safe `DRY_RUN` parser (`O6`) defaulting to `True` on typos
- [ ] Company enrichment triggers (`pending`) strictly for companies with `linkedin_url` + per-scan cap until Phase 3.4 rate limiting; convert status strings to enums; remove dead `SearchProfile` / `LinkedInEasyApplyHandler`

## Phase 3.4: Performance, Modular Architecture, Rate Limiting & Scheduler (Beta)
- [ ] `P1` `GET /api/jobs` pagination + batched queries (no N+1) + on-demand description loading
- [ ] `P2` `asyncio.to_thread` for LibreOffice/PDF + hash-based PDF preview cache
- [ ] `P3` stop duplicate 1.5s polling when SSE is connected, `visibilitychange` handling, targeted card updates + Playwright frontend smoke tests
- [ ] `P7` unified LLM retry/backoff (`Retry-After`) + per-feature token & estimated cost tracking
- [ ] Low-volume pacing, daily applied limit (`applied_by_app`), CAPTCHA cooldown -> then enable `ScanScheduler` + active hours UI
- [ ] Split `src/web/app.py` into FastAPI `APIRouter` modules, split `src/web/static/index.html` into local ES modules (zero CDN), finish `linkedin_playwright.py` page objects
- [ ] Automated doc-sync test (`UX_FLOWS.md` & `ARCHITECTURE.md` vs code) + `RELEASE_CHECKLIST.md` Phase 2 cleanup

## Phase 4: Smart Assistant, CRM, Cloud/Remote Operations & v1.0 Release
- [ ] Structured AI Job Summary (`docs/FUTURE_IDEAS.md`, zero extra LLM calls)
- [ ] Cover Letter & Recruiter Intro Message Generation
- [ ] Application CRM & CV A/B Performance Analytics + 20–30 item matching quality benchmark suite
- [ ] Cloudflare Tunnel Setup, Supabase PostgreSQL + Auth + Storage Migration, Telegram / Discord / Email Notification Adapters
- [ ] v1.0 Release Gate (`RELEASE_CHECKLIST.md` Phase 3): remove `#pref-tests` & `/api/jobs/apply-url`, finalize `DRY_RUN` default, scrub local IPs/hostnames from docs, clean-install verification

## Phase 5: Browser Extension Bridge, Multi-Platform & Hosted SaaS
- [ ] **Chrome Extension Bridge**: Relay assisted browser actions through the user's own residential IP without server-side credential storage
- [ ] **Additional Job Source Engines**: `JobSourceEngine` adapters for Greenhouse, Lever, Kariyer.net, and Indeed + cross-platform job deduplication
- [ ] **Interview Prep & Company Briefs**: Automated company research summaries and role-specific interview prep guides
- [ ] **Billing, Quota & Rate-Limit Layer**: `plan_tier`, daily scan/apply quotas, and Stripe / LemonSqueezy webhook hooks for `hosted_saas` mode

## Release & Pre-Launch Cleanup Gates

Track dev/debug removals and end-user polish items in [docs/RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md):
- **Aşama 1 (Complete):** Raw CV JSON editor, `DRY RUN` wording, `Full-Auto` lock, AI company test relocation.
- **Aşama 2 (Phase 3.4 / Beta):** Collapsible scan logs, simplified job history, advanced AI settings fold, legacy `/api/settings/llm` removal.
- **Aşama 3 (Phase 4 / v1.0 Final):** Remove `#pref-tests` & `/api/jobs/apply-url`, review `DRY_RUN` default, scrub local IPs/hostnames from docs, final clean-install verification.
