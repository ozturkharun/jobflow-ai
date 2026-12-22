# JobFlow AI

**JobFlow AI** is a self-hosted, AI-powered job discovery, universal CV parsing & tailoring, company qualification, and assisted application engine with a bilingual (`EN` / `TR`) Web Panel.

> [!NOTE]
> **Safety first:** JobFlow AI runs in **Dry-Run mode (`DRY_RUN=true`)** by default so you can scan, evaluate, translate, and test workflows safely without submitting accidental live applications.

## Key Features

- **Multi-API & Per-Feature AI Pipeline**: Configure up to 10 API connections (Gemini, OpenAI, Anthropic, Ollama, or OpenAI-compatible) and assign API, model, thinking level, web search grounding, and fallback model independently in user-journey order:
  1. CV Parsing
  2. Company Filtering, Whitelist & Blacklist
  3. Job Matching & Scoring
  4. Job Description Translation (on-demand, cached per job)
  5. Per-Job CV Tailoring
  6. Easy Apply Form Filling
- **Live Job Discovery & Diagnostics**: Playwright-based LinkedIn scanner with concurrent 3-pipeline evaluation, real-time progress/stall tracking, cancel support, and background company enrichment & AI scoring.
- **Clean, Actionable Job Cards**:
  - **AI Match Analysis** open by default with matched & missing skill chips.
  - **Normalized Job Description** with structured headings, clean bullets, and on-demand translation when the posting language differs from the UI language.
  - **Company Info** with AI score, confidence, score breakdown, industry, size, and locations.
  - Per-job & bulk **Re-evaluate** (`Job Match`, `Company Match`, or `Both`), posted date + elapsed days, and persistent sorting (`Job Match`, `Best Overall`, `Company Match`, `Posted Date`, `Recently Found`).
- **LinkedIn Saved CV Priority & Live Sync**: Easy Apply defaults to your **last used CV on LinkedIn**, supports syncing your uploaded LinkedIn CV list (`linkedin.com/jobs/application-settings/`), or uploading a saved/tailored CV from the app.
- **Universal CV Parsing, Tailoring & PDF Preview**: Upload PDF/Word/TXT resumes, confirm your structured profile, generate job-tailored versions, and preview PDFs directly in a modal.
- **Bilingual UI & Themes**: Full English / Turkish interface parity with Dark and Light modes, zero external CDN dependencies.
- **Multi-Tenant Database Core**: SQLAlchemy 2.0 + Alembic migrations with local SQLite (`sqlite:///./data/app.db`) out of the box and PostgreSQL compatibility via `DATABASE_URL`.

## Quick Start — Docker (Recommended)

```bash
git clone https://github.com/ozturkharun/jobflow-ai.git
cd jobflow-ai
cp .env.example .env
docker compose up -d --build
```

Database migrations run automatically on container startup.

- **Web Panel:** `http://localhost:8000`
- **noVNC Live Browser (for LinkedIn login):** `http://localhost:6080/`

### First-Time Setup (4 Steps)

1. Open `http://localhost:6080/` (noVNC) and sign in to LinkedIn once. Your session is persisted locally in `browser_profile/`.
2. Open `http://localhost:8000` → **Preferences → AI** and add at least one LLM API key (e.g., Gemini, OpenAI, Anthropic, or local Ollama).
3. Open **CV & Tailoring**, upload your CV (PDF, DOCX, or TXT), and confirm your parsed profile.
4. Open **Jobs & Applications**, enter your keywords and location, and click **Run Scan**.

## Local Development (Without Docker)

Requires **Python 3.11+**.

```bash
# 1. Create virtual environment
uv venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate

# 2. Install dependencies and browser
uv pip install -e ".[dev]"
playwright install chromium

# 3. Configure environment & initialize database
cp .env.example .env
alembic upgrade head

# 4. Run tests
pytest -q

# 5. Start the Web Panel
uvicorn src.web.app:app --host 0.0.0.0 --port 8000
```

> [!NOTE]
> **Unified Browser Flow (Docker & Local):** Both Docker (`noVNC :6080`) and local Windows/macOS/Linux installs (visible desktop Chrome window) run the exact same `HEADLESS=false` Playwright code and adapt automatically to the environment—no separate login or CAPTCHA workflow is needed.
>
> **`.docx` CV Preview:** On non-Docker local installs, in-app `.docx` preview requires **LibreOffice** (`libreoffice` / `soffice` on `PATH`). Docker already includes `libreoffice-writer-nogui`. `.pdf` preview works without LibreOffice.

## Documentation

- [Architecture Overview](docs/ARCHITECTURE.md)
- [UX & System Flows](docs/UX_FLOWS.md)
- [Product & Engineering Roadmap](docs/ROADMAP.md)
- [Linux Docker & noVNC Deployment](docs/LINUX_DEPLOY.md)
- [Cloudflare Tunnel Remote Access](docs/CLOUDFLARE_TUNNEL.md)

## Safety & Privacy

- **Dry-Run by default**: Set `DRY_RUN=true` (default in `.env.example`) while testing; live submission is explicitly controlled by the user.
- **No CAPTCHA bypass**: Login or anti-bot checkpoints pause and surface for manual human completion (Docker: noVNC `:6080` · Local: visible desktop browser window).
- **Local-only personal data**: `.env`, `data/`, `*.db`, `browser_profile/`, `storage_state*.json`, `profile.json`, `*.pdf`, `*.docx`, `output/`, and `*.xlsx` are gitignored.

## License

This project is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE) (`PolyForm-Noncommercial-1.0.0`).
You may use, modify, and share it for **personal, educational, and other noncommercial purposes**. Commercial use requires separate permission from the copyright holder.
