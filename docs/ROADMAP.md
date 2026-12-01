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

## Phase 2: Universal CV Parsing & Multi-Provider LLM Adapter
- [ ] Multi-provider LLM client (OpenAI, Anthropic, Gemini) configured via `.env`
- [ ] Universal PDF/DOCX CV parser -> `CandidateProfile.parsed_resume_json`
- [ ] Interactive CV confirmation flow (`is_confirmed = True`)
- [ ] Pre-filter rules engine + LLM job-fit evaluator (`JobEvaluation`)

## Phase 3: Tailored Resumes & Semi/Full-Auto Easy Apply
- [ ] Per-job CV tailoring & PDF generation (`ResumeVersion`)
- [ ] LLM-assisted Easy Apply form-field mapper (`FormAnswers`)
- [ ] Human-in-the-loop pause for unknown questions (`NEEDS_HUMAN_INPUT`) and approval gate (`AWAITING_APPROVAL`)
- [ ] External-apply notification pipeline (`ExternalNotifyHandler`)

## Phase 4: CLI, Authenticated Web Panel & Scheduling
- [ ] CLI commands (`scan`, `evaluate`, `apply`, `status`)
- [ ] Authenticated Web Panel (FastAPI) for job review, approvals, and live status
- [ ] Cloudflare Tunnel integration guide for secure remote access
- [ ] Scheduled `ScanRun` automation

## Phase 5: Multi-Platform Expansion & Hosted SaaS Readiness
- [ ] Additional `JobSourceEngine` adapters (e.g., Indeed, Greenhouse, Lever)
- [ ] Supabase/PostgreSQL production deployment & multi-user auth
