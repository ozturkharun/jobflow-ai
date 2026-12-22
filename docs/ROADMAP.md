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
- [x] 12-state `JobStatus` state machine + `state_transitions` audit log (`src/workflow/state_machine.py`)
- [x] `(source, apply_type)` `HandlerRegistry` (`src/workflow/handlers.py`)
- [x] Linux Docker (`Xvfb` + `fluxbox` + `x11vnc` + `noVNC`) & deployment docs (`Dockerfile`, `docker-compose.yml`, `docs/LINUX_DEPLOY.md`)
- [x] DB & workflow unit tests (`tests/test_db_and_workflow.py`)

## Phase 2: Universal CV Parsing, LLM Adapter & Headless Pipeline (Complete)
- [x] Multi-provider LLM adapter (`GeminiProvider`, `OpenAICompatibleProvider`, `AnthropicProvider`, `get_llm_provider` with per-task overrides)
- [x] Universal PDF/DOCX/TXT/MD CV parser -> `CanonicalResume` + `CandidateProfile` confirmation
- [x] Rule-based pre-filter + LLM `JobEvaluator` + `FormFiller` (`NEEDS_HUMAN_INPUT` detection)
- [x] `ScanOrchestrator` (`semi_auto` & `full_auto` with `DRY_RUN` guard) & headless CLI (`src/cli.py`)
- [x] Pipeline unit tests (`tests/test_phase2_pipeline.py`, 34/34 passing)

## Phase 3: Web Panel, Tailored CVs & Self-Learning Workflow (Immediate Next)
- [ ] **Auth-Enabled FastAPI Web Panel + Onboarding Wizard**: `local_jwt` / `none` auth modes, CV upload, search profile setup, pending approvals (`AWAITING_APPROVAL`), and `NEEDS_HUMAN_INPUT` resolution UI.
- [ ] **Browser Notifications (`NotificationChannel`)**: Pluggable notification abstraction with real-time Web Panel / browser push alerts.
- [ ] **Interactive CV Confirm & Per-Job CV Tailoring**: Side-by-side CV editor/confirmation and per-job tailored `ResumeVersion` PDF generation.
- [ ] **Self-Learning Q&A Memory**: Automatically save answers provided during `NEEDS_HUMAN_INPUT` into `custom_qa` and reuse them on future applications.
- [ ] **Multi-Language Summary & CV Selection**: Select/generate language-matched CV versions and summaries (e.g., EN/TR) per job posting.
- [ ] **Active-Hours Scheduler & Company Blacklist UI**: Configurable active-hours `ScanRun` scheduler and UI management for `companies` blacklist rules.

## Phase 4: Cloud & Remote Operations
- [ ] **Supabase PostgreSQL + Auth + Storage Migration**: Seamless switch to `DATABASE_URL` PostgreSQL, `AUTH_MODE=supabase`, and `SupabaseStorageBackend`.
- [ ] **Cloudflare Tunnel Setup**: Zero-port-forwarding HTTPS remote access guide and configuration for `self_hosted_remote` mode.
- [ ] **Cover Letter & Recruiter Intro Message Generation**: Tailored cover letters and short recruiter outreach drafts per matched job.
- [ ] **Application CRM & CV A/B Performance Analytics**: Track response/interview rates across `ResumeVersion` variants and application channels.
- [ ] **Telegram / Discord / Email Notification Adapters**: Implement `NotificationChannel` plugins for mobile and email alerts.
- [ ] **Company Whitelist, Blacklist, Filter Modes & Auto-Enrichment**: Extend `companies` with `is_whitelisted` and `company_profile_json` (employee count/range, corporate/startup/agency type, reviews/rating summary, work conditions, `enriched_at`); support `company_filter_mode` (`blacklist_only`, `whitelist_only`, `auto_qualify`) with symmetrical manual + AI-driven qualification/enrichment for both Whitelist and Blacklist via free-text user prompts (`whitelist_criteria_prompt` and `blacklist_criteria_prompt`) plus optional structured rules (`company_criteria_json`), never restricted to hardcoded fields.

## Phase 5: Multi-Platform Expansion & Hosted SaaS
- [ ] **Interview Prep & Company Briefs**: Automated company research summaries and role-specific interview prep guides.
- [ ] **Additional Job Source Engines**: `JobSourceEngine` adapters for Greenhouse, Lever, Kariyer.net, and Indeed.
- [ ] **Cross-Platform Job Deduplication**: Detect and link identical job postings appearing across different platforms (e.g., LinkedIn, Greenhouse, Kariyer.net, Indeed) — to be designed in detail when Phase 5 starts.
- [ ] **Chrome Extension Bridge**: Relay browser actions through hosted users' own residential IP without server-side credential storage.
- [ ] **Billing, Quota & Rate-Limit Layer**: `plan_tier`, daily scan/apply quotas, and Stripe / LemonSqueezy webhook hooks for `hosted_saas` mode.

## Release & Pre-Launch Cleanup Gates

Track dev/debug removals and end-user polish items in [docs/RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md):
- **Aşama 1 (Şimdi Yapılabilir):** Raw CV JSON editor, `DRY RUN` wording, `Full-Auto` lock, AI company test relocation.
- **Aşama 2 (Beta / Özellik Dondurma):** Collapsible scan logs, simplified job history, advanced AI settings fold, legacy `/api/settings/llm` removal.
- **Aşama 3 (v1.0 Final):** Remove `#pref-tests` & `/api/jobs/apply-url`, review `DRY_RUN` default, scrub local IPs/hostnames from docs, final clean-install verification.
