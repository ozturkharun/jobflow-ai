"""Browser-based Web Login Bridge for manual LinkedIn authentication.

Run with:
    .venv\\Scripts\\python.exe scripts\\web_login_bridge.py
Then open http://127.0.0.1:8000 in your browser.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse
from playwright.async_api import BrowserContext, Page, Playwright, async_playwright
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

VIEWPORT_WIDTH = 1280
VIEWPORT_HEIGHT = 800
PROFILE_DIR = Path("browser_profile")


class ClickPayload(BaseModel):
    x: float = Field(..., ge=0, le=VIEWPORT_WIDTH)
    y: float = Field(..., ge=0, le=VIEWPORT_HEIGHT)


class TypePayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class KeyPayload(BaseModel):
    key: Literal[
        "Enter",
        "Backspace",
        "Tab",
        "Escape",
        "ArrowUp",
        "ArrowDown",
        "ArrowLeft",
        "ArrowRight",
        "Delete",
    ]


class BridgeState:
    def __init__(self) -> None:
        self.playwright: Playwright | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.startup_error: str | None = None
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        async with self.lock:
            self.startup_error = None
            try:
                PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                self.playwright = await async_playwright().start()
                self.context = await self.playwright.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR),
                    headless=True,
                    viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                    args=["--disable-blink-features=AutomationControlled"],
                )
                self.page = (
                    self.context.pages[0]
                    if self.context.pages
                    else await self.context.new_page()
                )
                self.page.set_default_timeout(20_000)
            except Exception as exc:
                self.startup_error = f"Playwright startup failed: {exc}"
                logger.exception("Playwright startup failed")
                raise

        try:
            async with self.lock:
                if self.page is not None:
                    await self.page.goto(
                        "https://www.linkedin.com/login",
                        wait_until="domcontentloaded",
                        timeout=20_000,
                    )
        except Exception as exc:
            logger.warning("Initial navigation warning: %s", exc)

    async def stop(self) -> None:
        async with self.lock:
            if self.context is not None:
                await self.context.close()
                self.context = None
                self.page = None
            if self.playwright is not None:
                await self.playwright.stop()
                self.playwright = None


state = BridgeState()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await state.start()
    try:
        yield
    finally:
        await state.stop()


app = FastAPI(title="LinkedIn Web Login Bridge", lifespan=lifespan)


_HTML_PAGE = """<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>LinkedIn Web Login Bridge</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f172a;
      color: #e2e8f0;
      display: flex;
      flex-direction: column;
      align-items: center;
      min-height: 100vh;
      padding: 16px;
    }
    .topbar {
      width: 100%;
      max-width: 1280px;
      background: #1e293b;
      border: 1px solid #334155;
      border-radius: 10px;
      padding: 12px 16px;
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      margin-bottom: 12px;
    }
    .topbar input[type="text"],
    .topbar input[type="password"] {
      flex: 1 1 240px;
      padding: 8px 12px;
      border-radius: 6px;
      border: 1px solid #475569;
      background: #0f172a;
      color: #f8fafc;
      font-size: 14px;
    }
    button {
      padding: 8px 14px;
      border-radius: 6px;
      border: 1px solid #475569;
      background: #2563eb;
      color: #ffffff;
      font-weight: 600;
      font-size: 13px;
      cursor: pointer;
    }
    button:hover { background: #1d4ed8; }
    button.secondary { background: #334155; }
    button.secondary:hover { background: #475569; }
    button.danger { background: #16a34a; border-color: #15803d; }
    button.danger:hover { background: #15803d; }
    .status-pill {
      padding: 6px 12px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      background: #334155;
      color: #cbd5e1;
      margin-left: auto;
    }
    .status-pill.auth { background: #14532d; color: #86efac; }
    .banner {
      display: none;
      width: 100%;
      max-width: 1280px;
      background: #14532d;
      border: 1px solid #22c55e;
      color: #dcfce7;
      border-radius: 10px;
      padding: 14px 18px;
      margin-bottom: 12px;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      font-weight: 600;
    }
    .banner.visible { display: flex; }
    .viewport-wrap {
      width: 100%;
      max-width: 1280px;
      border: 2px solid #334155;
      border-radius: 10px;
      overflow: hidden;
      background: #000;
      cursor: crosshair;
    }
    .viewport-wrap img {
      display: block;
      width: 100%;
      height: auto;
      user-select: none;
    }
    label.mask-toggle {
      display: flex;
      align-items: center;
      gap: 5px;
      font-size: 13px;
      color: #cbd5e1;
      cursor: pointer;
    }
  </style>
</head>
<body>
  <div class="topbar">
    <span style="font-size:13px;color:#94a3b8;">Sayfadaki alana tıklayıp doğrudan klavyenizle yazabilirsiniz (Ctrl+V yapıştırma desteklenir).</span>
    <details style="margin-left:8px;">
      <summary style="cursor:pointer;font-size:13px;color:#93c5fd;">Metin Gönder (Yedek)</summary>
      <div style="display:flex;gap:8px;margin-top:8px;align-items:center;">
        <input id="textInput" type="text" placeholder="Metin veya kod..." autocomplete="off" />
        <label class="mask-toggle">
          <input id="maskToggle" type="checkbox" /> Mask
        </label>
        <button onclick="sendType()">Type</button>
      </div>
    </details>
    <span id="statusPill" class="status-pill">Checking session...</span>
    <button class="danger" onclick="shutdownBridge()">Save &amp; Close Bridge</button>
  </div>

  <div id="successBanner" class="banner">
    <span>Giriş Başarılı! Oturum kaydedildi, bu sekmeyi kapatabilirsiniz.</span>
    <button class="danger" onclick="shutdownBridge()">Save &amp; Close Bridge</button>
  </div>

  <div class="viewport-wrap">
    <img id="screen" src="/screenshot" alt="LinkedIn Browser View" onclick="handleClick(event)" />
  </div>

  <script>
    const screenImg = document.getElementById("screen");
    const textInput = document.getElementById("textInput");
    const maskToggle = document.getElementById("maskToggle");
    const statusPill = document.getElementById("statusPill");
    const successBanner = document.getElementById("successBanner");

    const SPECIAL_KEYS = new Set([
      "Enter", "Backspace", "Tab", "Escape",
      "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Delete"
    ]);

    // Sequential queue so fast typing never drops or reorders characters
    let opChain = Promise.resolve();
    function enqueueOp(fn) {
      opChain = opChain.then(fn).catch(() => {});
      return opChain;
    }

    maskToggle.addEventListener("change", () => {
      textInput.type = maskToggle.checked ? "password" : "text";
    });

    textInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        sendType();
      }
    });

    document.addEventListener("keydown", (e) => {
      const tag = document.activeElement ? document.activeElement.tagName : "";
      if (tag === "INPUT" || tag === "TEXTAREA") return;

      if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        const ch = e.key;
        enqueueOp(() =>
          fetch("/type", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: ch })
          })
        );
      } else if (SPECIAL_KEYS.has(e.key)) {
        e.preventDefault();
        const k = e.key;
        enqueueOp(() =>
          fetch("/key", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ key: k })
          })
        );
      }
    });

    window.addEventListener("paste", (e) => {
      const tag = document.activeElement ? document.activeElement.tagName : "";
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const pasted = (e.clipboardData || window.clipboardData).getData("text");
      if (pasted) {
        e.preventDefault();
        enqueueOp(() =>
          fetch("/type", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: pasted })
          })
        );
      }
    });

    async function handleClick(event) {
      if (document.activeElement && document.activeElement.blur) {
        document.activeElement.blur();
      }
      const rect = screenImg.getBoundingClientRect();
      const scaleX = 1280 / rect.width;
      const scaleY = 800 / rect.height;
      const x = Math.round((event.clientX - rect.left) * scaleX);
      const y = Math.round((event.clientY - rect.top) * scaleY);
      enqueueOp(() =>
        fetch("/click", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ x, y })
        })
      );
    }

    async function sendType() {
      const val = textInput.value;
      if (!val) return;
      textInput.value = "";
      enqueueOp(() =>
        fetch("/type", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: val })
        })
      );
    }

    async function sendKey(key) {
      enqueueOp(() =>
        fetch("/key", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key })
        })
      );
    }

    async function refreshScreenshot() {
      const img = new Image();
      img.onload = () => { screenImg.src = img.src; };
      img.src = "/screenshot?t=" + Date.now();
    }

    async function pollStatus() {
      try {
        const res = await fetch("/status");
        if (!res.ok) return;
        const data = await res.json();
        if (data.authenticated) {
          statusPill.textContent = "Authenticated (li_at active)";
          statusPill.classList.add("auth");
          successBanner.classList.add("visible");
        } else {
          statusPill.textContent = "Not logged in";
          statusPill.classList.remove("auth");
          successBanner.classList.remove("visible");
        }
      } catch (_) {}
    }

    async function shutdownBridge() {
      await fetch("/shutdown", { method: "POST" });
      document.body.innerHTML = "<h2 style='margin-top:40px;color:#86efac;'>Bridge closed. Session saved to browser_profile/. You can close this tab.</h2>";
    }

    setInterval(refreshScreenshot, 700);
    setInterval(pollStatus, 1500);
    pollStatus();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    """Serve the single-page Web Login Bridge UI."""
    return _HTML_PAGE


@app.get("/screenshot")
async def screenshot() -> Response:
    """Return a live JPEG screenshot of the Playwright page."""
    async with state.lock:
        if state.page is None:
            raise HTTPException(
                status_code=503,
                detail=state.startup_error or "Browser initializing",
            )
        data = await state.page.screenshot(type="jpeg", quality=80)
    return Response(content=data, media_type="image/jpeg")


@app.post("/click")
async def click(payload: ClickPayload) -> dict[str, str]:
    """Forward a scaled mouse click to the Playwright page."""
    async with state.lock:
        if state.page is None:
            raise HTTPException(
                status_code=503,
                detail=state.startup_error or "Browser not initialized",
            )
        await state.page.mouse.click(payload.x, payload.y)
    return {"status": "ok"}


@app.post("/type")
async def type_text(payload: TypePayload) -> dict[str, str]:
    """Type text into the currently focused element without logging it."""
    async with state.lock:
        if state.page is None:
            raise HTTPException(
                status_code=503,
                detail=state.startup_error or "Browser not initialized",
            )
        await state.page.keyboard.type(payload.text, delay=20)
    return {"status": "ok"}


@app.post("/key")
async def press_key(payload: KeyPayload) -> dict[str, str]:
    """Press a special key (Enter, Backspace, Tab, etc.) on the page."""
    async with state.lock:
        if state.page is None:
            raise HTTPException(
                status_code=503,
                detail=state.startup_error or "Browser not initialized",
            )
        await state.page.keyboard.press(payload.key)
    return {"status": "ok"}


@app.get("/status")
async def status() -> dict[str, object]:
    """Check whether LinkedIn authentication cookies (li_at) and URL are active."""
    async with state.lock:
        if state.context is None or state.page is None:
            return {
                "authenticated": False,
                "has_li_at": False,
                "initializing": state.startup_error is None,
                "error": state.startup_error,
                "url": "",
            }
        cookies = await state.context.cookies("https://www.linkedin.com")
        has_li_at = any(
            c.get("name") == "li_at" and bool(c.get("value")) for c in cookies
        )
        current_url = state.page.url
        url_lower = current_url.lower()
        on_auth_gate = any(
            m in url_lower for m in ("/login", "/uas/login", "/checkpoint", "/authwall")
        )
    return {
        "authenticated": bool(has_li_at and not on_auth_gate),
        "has_li_at": has_li_at,
        "initializing": False,
        "error": None,
        "url": current_url,
    }


@app.post("/shutdown")
async def shutdown() -> dict[str, str]:
    """Flush persistent browser context and gracefully stop the server."""
    await state.stop()
    asyncio.get_event_loop().call_later(0.3, lambda: os.kill(os.getpid(), signal.SIGINT))
    return {"status": "shutting_down"}


def main() -> None:
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8000,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
