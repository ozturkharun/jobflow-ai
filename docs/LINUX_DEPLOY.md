# JobFlow AI — Linux Docker Deployment Guide

This guide explains how to deploy and run **JobFlow AI** (`jobflow-ai`) on a Linux PC using Docker, `Xvfb`, and `noVNC` for persistent browser authentication.

## 1. Prerequisites

- Docker Engine & Docker Compose v2 (`docker compose version`)
- Git

## 2. Clone & Configure Environment

```bash
git clone https://github.com/ozturkharun/jobflow-ai.git
cd jobflow-ai

mkdir -p data browser_profile output
cp .env.example .env
```

Edit `.env` and set your configuration (e.g., `DATABASE_URL=sqlite:///./data/app.db`, search keywords, optional `VNC_PASSWORD`).

## 3. Build & Start the Container

```bash
docker compose up -d --build
```

This starts:
- `Xvfb` virtual display (`:99`, `1280x800x24`) with `fluxbox`
- `x11vnc` on port `5900`
- `noVNC` web client on port `6080`
- Persistent volumes mounted at `./data`, `./browser_profile`, and `./output`
- `1gb` shared memory (`shm_size: "1gb"`) for Chromium stability

## 4. Authenticate LinkedIn via noVNC

1. Open `http://<linux-ip>:6080/vnc.html` in your browser and click **Connect**.
2. Launch the manual login flow inside the container:

```bash
docker compose exec jobflow-ai python scripts/test_authenticated_flow.py --login
```

3. Complete the LinkedIn login (and any 2FA/checkpoint) in the `noVNC` browser window. Your session is persisted in `./browser_profile/`.

*(Alternative: you can also run `docker compose exec -p 8000:8000 jobflow-ai python scripts/web_login_bridge.py` and open `http://<linux-ip>:8000`.)*

## 5. Run Phase 0 Smoke Tests & Verification

```bash
# Public / session health check & job search smoke test
docker compose exec jobflow-ai python scripts/smoke_test_linkedin.py

# Authenticated Easy Apply modal inspection (never submits)
docker compose exec jobflow-ai python scripts/test_authenticated_flow.py --inspect

# Run unit & contract tests
docker compose exec jobflow-ai pytest -v
```
