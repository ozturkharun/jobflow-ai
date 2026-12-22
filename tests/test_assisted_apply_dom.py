"""DOM-fixture tests for LinkedIn Easy Apply safety guards (EN & TR)."""

from __future__ import annotations

import pytest
from playwright.async_api import async_playwright

from src.engines.linkedin_playwright import LinkedInPlaywrightEngine

EN_REVIEW_MODAL_HTML = """
<!doctype html>
<html><body>
  <div class="jobs-easy-apply-modal" role="dialog" aria-modal="true">
    <button aria-label="Dismiss" onclick="document.getElementById('discardDlg').style.display='block'">X</button>
    <h2>Review your application</h2>
    <p>Current application status: draft</p>
    <button id="submitBtn" onclick="window.__SUBMIT_CLICKED__ = true;">Submit application</button>
  </div>
  <div id="discardDlg" role="dialog" style="display:none;">
    <button onclick="document.querySelector('.jobs-easy-apply-modal').remove(); document.getElementById('discardDlg').remove();">Discard application</button>
  </div>
</body></html>
"""

TR_CONFIRMATION_HTML = """
<!doctype html>
<html><body>
  <div role="dialog">
    <h2>Başvurunuz gönderildi</h2>
  </div>
</body></html>
"""

EN_CONFIRMATION_HTML = """
<!doctype html>
<html><body>
  <div role="dialog">
    <h2>Application sent</h2>
  </div>
</body></html>
"""

NOISY_STATUS_HTML = """
<!doctype html>
<html><body>
  <main>
    <p>Your application status can be checked anytime.</p>
  </main>
</body></html>
"""


@pytest.mark.asyncio
async def test_dismiss_modal_clicks_exact_discard_never_submit() -> None:
    engine = LinkedInPlaywrightEngine(headless=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.set_content(EN_REVIEW_MODAL_HTML)
        modal = page.locator(engine._MODAL_CONTAINER_SELECTOR).first
        await engine._dismiss_modal(page, modal)
        assert await page.evaluate("Boolean(window.__SUBMIT_CLICKED__)") is False
        assert await engine._any_dialog_visible(page) is False
        await browser.close()


@pytest.mark.asyncio
async def test_detect_submission_confirmation_narrow_en_tr() -> None:
    engine = LinkedInPlaywrightEngine(headless=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()

        await page.set_content(EN_CONFIRMATION_HTML)
        assert await engine.detect_submission_confirmation(page) is True

        await page.set_content(TR_CONFIRMATION_HTML)
        assert await engine.detect_submission_confirmation(page) is True

        await page.set_content(NOISY_STATUS_HTML)
        assert await engine.detect_submission_confirmation(page) is False

        await browser.close()
