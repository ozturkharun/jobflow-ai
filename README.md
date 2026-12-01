# JobFlow AI

**JobFlow AI** is an extensible, multi-platform AI job discovery, universal CV parsing & tailoring, LLM job matching, and semi/full-auto application engine with both a CLI and an authenticated Web Panel.

> [!NOTE]
> **Current Status:** Phase 0 (LinkedIn Playwright engine + smoke tests) and Phase 1 (SQLAlchemy + Alembic database core, 12-state workflow state machine, handler registry, and Linux Docker + noVNC infrastructure) are complete.

## Key Capabilities (Vision & Architecture)

- **Ports & Adapters (`JobSourceEngine`)**: Platform-agnostic async protocol (`health_check`, `search_jobs`, `inspect_apply_flow`, `submit_easy_apply`) decoupled from Playwright/browser implementations.
- **Multi-Tenant Database Core**: SQLAlchemy 2.0 + Alembic migrations supporting local SQLite (`sqlite:///./data/app.db`) out of the box and seamless migration to Supabase / PostgreSQL via `DATABASE_URL`, with `user_id` scoping across user-owned tables.
- **Audited 12-State Workflow**: Strict `JobStatus` state machine (`DISCOVERED` -> `PRE_FILTERED_OUT` / `EVALUATED_REJECTED` / `NEEDS_EXTERNAL_APPLY` / `PREPARING_FORM` -> `AWAITING_APPROVAL` -> `APPLYING` -> `APPLIED` / `FAILED`) with immutable `state_transitions` audit logs.
- **Extensible `HandlerRegistry`**: Routes application execution by `(source, apply_type)` (e.g., `("linkedin", "easy_apply")`, `("linkedin", "external")`).
- **Universal CV Parsing & Tailoring** *(Planned)*: Parse any PDF/DOCX CV once, confirm structured profile, and generate job-tailored `ResumeVersion` PDFs.
- **Multi-Provider LLM Adapter** *(Planned)*: Pluggable LLM evaluation, fit scoring, and form-field answering.
- **CLI + Authenticated Web Panel** *(Planned)*: Local/remote control via CLI or Web Panel (e.g., behind Cloudflare Tunnel), designed for future Hosted SaaS readiness.
- **Linux Docker + noVNC**: Headless-friendly container with `Xvfb`, `fluxbox`, `x11vnc`, and `noVNC` for visual browser login and human-in-the-loop checkpoints.

## Quick Start (Local Development)

### 1. Environment Setup

```bash
cp .env.example .env
# Edit .env with your settings (never commit .env)
```

### 2. Install Dependencies

```bash
uv venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
uv pip install -e ".[dev]"
playwright install chromium
```

### 3. Initialize Database

```bash
alembic upgrade head
```

### 4. Run Tests

```bash
pytest -v
```

## Documentation

- [Architecture Overview](docs/ARCHITECTURE.md)
- [Product & Engineering Roadmap](docs/ROADMAP.md)
- [Linux Docker & noVNC Deployment](docs/LINUX_DEPLOY.md)

## Safety & Compliance

- **Dry-run by default**: `DRY_RUN=true` prevents accidental live submissions during testing.
- **No CAPTCHA bypass**: Anti-bot or login checkpoints pause and surface for manual human resolution.
- **Public repo hygiene**: `.env`, `*.db`, `browser_profile/`, `storage_state*.json`, `profile.json`, `*.pdf`, `*.docx`, `output/`, and `*.xlsx` are strictly gitignored.
