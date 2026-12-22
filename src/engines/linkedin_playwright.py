"""Playwright-based LinkedIn job scanner and Easy Apply engine."""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

from playwright.async_api import (
    BrowserContext,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    FormField,
    RawJobPosting,
    SearchCriteria,
)

logger = logging.getLogger(__name__)

_EXPERIENCE_LEVEL_MAP: dict[str, str] = {
    "internship": "1",
    "entry": "2",
    "entry_level": "2",
    "associate": "3",
    "mid_senior": "4",
    "mid-senior": "4",
    "director": "5",
    "executive": "6",
}

_CAPTCHA_MARKERS: tuple[str, ...] = (
    "/checkpoint/challenge",
    "/checkpoint/lg/login-submit",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "security check",
    "verify you are human",
)

_LOGIN_MARKERS: tuple[str, ...] = (
    "/login",
    "/uas/login",
    "/authwall",
)


def extract_job_id(text: str) -> str:
    """Extract a numeric LinkedIn job ID from a URL, URN, or componentkey string."""
    if not text:
        return ""
    for pattern in (
        r"urn:li:jobPosting:(\d+)",
        r"job-card-component-ref-(\d+)",
        r"/jobs/view/(?:[^/?#]*-)?(\d+)",
        r"currentJobId=(\d+)",
        r"-(\d{6,})(?:[/?#]|$)",
    ):
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return ""


_WORK_TYPE_MAP: dict[str, str] = {
    "onsite": "1",
    "on_site": "1",
    "remote": "2",
    "hybrid": "3",
}

_JOB_TYPE_MAP: dict[str, str] = {
    "full_time": "F",
    "part_time": "P",
    "contract": "C",
    "temporary": "T",
    "internship": "I",
}

_SORT_BY_MAP: dict[str, str] = {
    "relevance": "R",
    "recent": "DD",
}


def _build_search_url(criteria: SearchCriteria, *, start: int = 0) -> str:
    """Construct a LinkedIn job search URL from SearchCriteria."""
    params: dict[str, str] = {"keywords": criteria.keywords}
    if criteria.location:
        params["location"] = criteria.location
    if criteria.easy_apply_only:
        params["f_AL"] = "true"

    wt_codes: list[str] = []
    if criteria.remote_only:
        wt_codes.append("2")
    for wt in criteria.work_types:
        code = _WORK_TYPE_MAP.get(wt.strip().lower(), wt.strip())
        if code and code not in wt_codes:
            wt_codes.append(code)
    if wt_codes:
        params["f_WT"] = ",".join(wt_codes)

    if criteria.job_types:
        jt_codes = [
            _JOB_TYPE_MAP.get(jt.strip().lower(), jt.strip().upper())
            for jt in criteria.job_types
            if jt.strip()
        ]
        if jt_codes:
            params["f_JT"] = ",".join(jt_codes)

    if criteria.posted_within_days is not None:
        params["f_TPR"] = f"r{criteria.posted_within_days * 86400}"
    if criteria.experience_levels:
        mapped = [
            _EXPERIENCE_LEVEL_MAP.get(lvl.strip().lower(), lvl.strip())
            for lvl in criteria.experience_levels
            if lvl.strip()
        ]
        if mapped:
            params["f_E"] = ",".join(mapped)
    if criteria.sort_by:
        sort_code = _SORT_BY_MAP.get(criteria.sort_by.strip().lower(), criteria.sort_by.strip())
        if sort_code:
            params["sortBy"] = sort_code
    if start > 0:
        params["start"] = str(start)
    return f"https://www.linkedin.com/jobs/search/?{urlencode(params)}"


class LinkedInPlaywrightEngine:
    """JobSourceEngine implementation backed by a persistent Playwright context."""

    def __init__(
        self,
        profile_dir: str | Path = "browser_profile",
        headless: bool = True,
        slow_mo_ms: int = 0,
        timeout_ms: int = 20_000,
        fetch_descriptions: bool = True,
        allow_live_submit: bool = False,
        walk_apply_steps: bool = False,
    ) -> None:
        """Initialize engine configuration without launching the browser yet."""
        self.profile_dir = Path(profile_dir)
        self.headless = headless
        self.slow_mo_ms = slow_mo_ms
        self.timeout_ms = timeout_ms
        self.fetch_descriptions = fetch_descriptions
        self.allow_live_submit = allow_live_submit
        self.walk_apply_steps = walk_apply_steps

        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._last_company_url: str = ""
        self._last_company_logo_url: str = ""
        self._last_posted_at: str = ""
        self._progress_cb: Callable[..., None] | None = None
        self._on_job_found_cb: Callable[[RawJobPosting], Any] | None = None
        self._should_stop_cb: Callable[[], bool] | None = None

    def set_progress_callback(self, cb: Callable[..., None] | None) -> None:
        """Attach an optional callback `(level, stage, message, url=..., job_title=...)`."""
        self._progress_cb = cb

    def set_stream_callbacks(
        self,
        *,
        on_job_found: Callable[[RawJobPosting], Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        """Attach streaming discovery and cancellation callbacks for `search_jobs()`."""
        self._on_job_found_cb = on_job_found
        self._should_stop_cb = should_stop

    def _emit(
        self,
        level: str,
        stage: str,
        message: str,
        *,
        url: str = "",
        job_title: str = "",
    ) -> None:
        cb = getattr(self, "_progress_cb", None)
        if cb is None:
            return
        try:
            cb(
                level=level,
                stage=stage,
                message=message,
                url=url,
                job_title=job_title,
            )
        except Exception:
            pass

    async def __aenter__(self) -> LinkedInPlaywrightEngine:
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def start(self) -> None:
        """Launch the persistent Chromium browser context if not already running."""
        if self._context is not None:
            return
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._playwright = await async_playwright().start()
        self._context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            slow_mo=self.slow_mo_ms,
            viewport={"width": 1280, "height": 720},
            args=[
                "--disable-blink-features=AutomationControlled",
                "--window-position=0,0",
                "--window-size=1280,800",
            ],
        )
        self._context.set_default_timeout(self.timeout_ms)

    async def close(self) -> None:
        """Close the persistent browser context and Playwright runtime."""
        if self._context is not None:
            await self._context.close()
            self._context = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

    async def _get_page(self) -> Page:
        """Ensure the browser is started and return a usable page."""
        await self.start()
        assert self._context is not None
        if self._context.pages:
            return self._context.pages[0]
        return await self._context.new_page()

    async def _detect_gate(self, page: Page) -> tuple[bool, bool]:
        """Return (requires_captcha, requires_login) for the current page."""
        url_lower = page.url.lower()
        body_text = ""
        try:
            body_text = (await page.inner_text("body")).lower()[:4000]
        except Exception:
            pass

        requires_captcha = any(
            marker in url_lower or marker in body_text for marker in _CAPTCHA_MARKERS
        )
        requires_login = any(marker in url_lower for marker in _LOGIN_MARKERS)

        if not requires_login:
            login_form = page.locator(
                'form.login__form, input#username, input[name="session_key"]'
            )
            try:
                if await login_form.count() > 0 and await login_form.first.is_visible():
                    requires_login = True
            except Exception:
                pass

        return requires_captcha, requires_login

    async def health_check(self) -> EngineStatus:
        """Verify browser/session health and detect login or CAPTCHA gates."""
        try:
            page = await self._get_page()
            await page.goto(
                "https://www.linkedin.com/feed/",
                wait_until="domcontentloaded",
                timeout=self.timeout_ms,
            )
            await page.wait_for_timeout(1000)
        except Exception as exc:
            return EngineStatus(
                healthy=False,
                authenticated=False,
                message=f"Failed to load LinkedIn: {exc}",
            )

        requires_captcha, requires_login = await self._detect_gate(page)
        if requires_captcha:
            return EngineStatus(
                healthy=False,
                authenticated=False,
                requires_captcha=True,
                requires_login=requires_login,
                message="LinkedIn security check / CAPTCHA detected. Manual resolution required.",
            )

        if requires_login or "/feed" not in page.url.lower():
            return EngineStatus(
                healthy=True,
                authenticated=False,
                requires_login=True,
                message="LinkedIn session is not authenticated; public job search only.",
            )

        return EngineStatus(
            healthy=True,
            authenticated=True,
            requires_login=False,
            message="LinkedIn session is active.",
        )

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        """Search LinkedIn for new job postings matching criteria, skipping excluded IDs."""
        on_job_found = getattr(self, "_on_job_found_cb", None)
        should_stop = getattr(self, "_should_stop_cb", None)
        page = await self._get_page()
        excluded = set(criteria.exclude_external_ids)
        seen_ids: set[str] = set()
        postings: list[RawJobPosting] = []
        max_pages = 5

        card_selector = (
            'div[role="button"][componentkey^="job-card-component-ref-"], '
            "li.jobs-search-results__list-item, "
            "div.job-card-container, "
            "ul.jobs-search__results-list li, "
            "div.base-card"
        )

        await self._clear_blocking_dialogs(page)

        for page_idx in range(max_pages):
            if should_stop and should_stop():
                self._emit("info", "searching", "Scan cancelled by user.", url=page.url)
                break
            if len(postings) >= criteria.limit:
                break

            start = page_idx * 25
            search_url = _build_search_url(criteria, start=start)
            logger.info("Searching LinkedIn jobs (page %d): %s", page_idx + 1, search_url)
            self._emit(
                "info",
                "searching",
                f"Opening LinkedIn search page {page_idx + 1}...",
                url=search_url,
            )

            await page.goto(search_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            await page.wait_for_timeout(1500)

            requires_captcha, _ = await self._detect_gate(page)
            if requires_captcha:
                self._emit(
                    "error",
                    "searching",
                    "LinkedIn CAPTCHA or security challenge encountered during search.",
                    url=page.url,
                )
                raise RuntimeError(
                    "LinkedIn CAPTCHA or security challenge encountered during search."
                )

            try:
                await page.wait_for_selector(card_selector, timeout=12_000)
            except PlaywrightTimeoutError:
                logger.warning("No job cards found on page: %s", page.url)
                self._emit(
                    "warn",
                    "searching",
                    f"No job cards found on search page {page_idx + 1}.",
                    url=page.url,
                )
                break

            # Scroll to ensure lazy-loaded cards populate
            for _ in range(4):
                await page.mouse.wheel(0, 1200)
                await page.wait_for_timeout(500)
                if await page.locator(card_selector).count() >= 25:
                    break

            remaining = criteria.limit - len(postings)
            if (
                await page.locator(
                    'div[role="button"][componentkey^="job-card-component-ref-"]'
                ).count()
                > 0
            ):
                page_postings = await self._parse_sdui_cards(
                    page, remaining, exclude_ids=excluded, seen_ids=seen_ids
                )
            elif await page.locator("ul.jobs-search__results-list li").count() > 0:
                page_postings = await self._parse_public_cards(
                    page, remaining, exclude_ids=excluded, seen_ids=seen_ids
                )
            else:
                page_postings = await self._parse_authenticated_cards(
                    page, remaining, exclude_ids=excluded, seen_ids=seen_ids
                )

            postings.extend(page_postings)
            self._emit(
                "info",
                "searching",
                f"Page {page_idx + 1}: parsed {len(page_postings)} new job card(s) (total {len(postings)}).",
                url=page.url,
            )
            if await page.locator(card_selector).count() == 0:
                break

        if self.fetch_descriptions and postings:
            for idx, posting in enumerate(postings):
                if should_stop and should_stop():
                    self._emit("info", "fetching_detail", "Scan cancelled by user.", url=page.url)
                    break
                if idx > 0:
                    await asyncio.sleep(random.uniform(1.0, 2.0))
                self._last_company_url = ""
                self._last_company_logo_url = ""
                self._last_posted_at = ""
                desc, clicked = await self.fetch_job_details(posting.url)
                posting.description = desc
                posting.raw_metadata["show_more_clicked"] = clicked
                if not posting.posted_at and getattr(self, "_last_posted_at", ""):
                    posting.posted_at = self._last_posted_at
                if getattr(self, "_last_company_url", ""):
                    posting.company_url = self._last_company_url
                if not getattr(posting, "company_logo_url", "") and getattr(
                    self, "_last_company_logo_url", ""
                ):
                    self._set_posting_logo(posting, self._last_company_logo_url)
                if on_job_found is not None:
                    maybe_coro = on_job_found(posting)
                    if inspect.isawaitable(maybe_coro):
                        await maybe_coro
        elif on_job_found is not None and postings:
            for posting in postings:
                if should_stop and should_stop():
                    self._emit("info", "searching", "Scan cancelled by user.", url=page.url)
                    break
                maybe_coro = on_job_found(posting)
                if inspect.isawaitable(maybe_coro):
                    await maybe_coro

        return postings

    async def _parse_sdui_cards(
        self,
        page: Page,
        limit: int,
        *,
        exclude_ids: set[str] | None = None,
        seen_ids: set[str] | None = None,
    ) -> list[RawJobPosting]:
        """Parse job postings from LinkedIn's authenticated SDUI search-results view."""
        cards = page.locator('div[role="button"][componentkey^="job-card-component-ref-"]')
        total_cards = await cards.count()
        results: list[RawJobPosting] = []
        seen = seen_ids if seen_ids is not None else set()
        excluded = exclude_ids or set()

        for idx in range(total_cards):
            if len(results) >= limit:
                break
            card = cards.nth(idx)
            ck = (await card.get_attribute("componentkey")) or ""
            job_id = extract_job_id(ck)
            if not job_id or job_id in seen or job_id in excluded:
                continue
            seen.add(job_id)

            raw_text = await self._safe_text(card)
            lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            # Filter out duplicate verified-job line if the next line is its clean title
            cleaned_lines: list[str] = []
            for ln in lines:
                if ln.endswith("(Doğrulanmış iş ilanı)") or ln.endswith("(Verified job)"):
                    continue
                if not cleaned_lines or cleaned_lines[-1] != ln:
                    cleaned_lines.append(ln)

            title = cleaned_lines[0] if len(cleaned_lines) > 0 else "Unknown Title"
            company = cleaned_lines[1] if len(cleaned_lines) > 1 else "Unknown Company"
            location = cleaned_lines[2] if len(cleaned_lines) > 2 else ""

            text_lower = raw_text.lower()
            is_easy_apply = "easy apply" in text_lower or "kolay başvuru" in text_lower
            logo_url = await self._extract_logo_from_container(card)

            posting = RawJobPosting(
                external_job_id=job_id,
                source="linkedin",
                title=title,
                company=company,
                location=location,
                url=f"https://www.linkedin.com/jobs/view/{job_id}/",
                is_easy_apply=is_easy_apply,
                description="",
                raw_metadata={"view": "sdui_authenticated"},
            )
            self._set_posting_logo(posting, logo_url)
            results.append(posting)
        return results

    async def _parse_public_cards(
        self,
        page: Page,
        limit: int,
        *,
        exclude_ids: set[str] | None = None,
        seen_ids: set[str] | None = None,
    ) -> list[RawJobPosting]:
        """Parse job postings from LinkedIn's unauthenticated public search view."""
        cards = page.locator("ul.jobs-search__results-list > li")
        total_cards = await cards.count()
        results: list[RawJobPosting] = []
        seen = seen_ids if seen_ids is not None else set()
        excluded = exclude_ids or set()

        for idx in range(total_cards):
            if len(results) >= limit:
                break
            card = cards.nth(idx)
            link = card.locator("a.base-card__full-link").first
            href = (await link.get_attribute("href")) or ""
            urn = (await card.locator("[data-entity-urn]").first.get_attribute("data-entity-urn")) or ""
            job_id = extract_job_id(urn) or extract_job_id(href)
            if not job_id or job_id in seen or job_id in excluded:
                continue
            seen.add(job_id)

            title = await self._safe_text(card.locator("h3.base-search-card__title").first)
            company = await self._safe_text(card.locator("h4.base-search-card__subtitle").first)
            location = await self._safe_text(card.locator("span.job-search-card__location").first)
            posted_at = await self._extract_posted_at(card)
            card_text = (await self._safe_text(card)).lower()
            is_easy_apply = "easy apply" in card_text or "kolay başvuru" in card_text
            full_url = (
                f"https://www.linkedin.com{href.split('?')[0]}"
                if href.startswith("/")
                else (href.split("?")[0] or f"https://www.linkedin.com/jobs/view/{job_id}/")
            )
            logo_url = await self._extract_logo_from_container(card)

            posting = RawJobPosting(
                external_job_id=job_id,
                source="linkedin",
                title=title or "Unknown Title",
                company=company or "Unknown Company",
                location=location,
                url=href.split("?")[0] if href else f"https://www.linkedin.com/jobs/view/{job_id}/",
                is_easy_apply=is_easy_apply,
                description="",
                posted_at=posted_at or None,
                raw_metadata={"view": "public"},
            )
            self._set_posting_logo(posting, logo_url)
            results.append(posting)
        return results

    async def _parse_authenticated_cards(
        self,
        page: Page,
        limit: int,
        *,
        exclude_ids: set[str] | None = None,
        seen_ids: set[str] | None = None,
    ) -> list[RawJobPosting]:
        """Parse job postings from LinkedIn's authenticated search view."""
        cards = page.locator("li.jobs-search-results__list-item, div.job-card-container")
        total_cards = await cards.count()
        results: list[RawJobPosting] = []
        seen = seen_ids if seen_ids is not None else set()
        excluded = exclude_ids or set()

        for idx in range(total_cards):
            if len(results) >= limit:
                break
            card = cards.nth(idx)
            job_id = (await card.get_attribute("data-occludable-job-id")) or (
                await card.get_attribute("data-job-id")
            ) or ""
            link = card.locator("a.job-card-list__title, a.job-card-container__link").first
            href = (await link.get_attribute("href")) or ""
            if not job_id:
                job_id = extract_job_id(href)
            if not job_id or job_id in seen or job_id in excluded:
                continue
            seen.add(job_id)

            title = await self._safe_text(link)
            company = await self._safe_text(
                card.locator(
                    ".job-card-container__primary-description, .artdeco-entity-lockup__subtitle"
                ).first
            )
            location = await self._safe_text(
                card.locator(".job-card-container__metadata-item").first
            )
            posted_at = await self._extract_posted_at(card)
            card_text = (await self._safe_text(card)).lower()
            is_easy_apply = "easy apply" in card_text or "kolay başvuru" in card_text
            full_url = (
                f"https://www.linkedin.com{href.split('?')[0]}"
                if href.startswith("/")
                else (href.split("?")[0] or f"https://www.linkedin.com/jobs/view/{job_id}/")
            )
            logo_url = await self._extract_logo_from_container(card)

            posting = RawJobPosting(
                external_job_id=job_id,
                source="linkedin",
                title=title or "Unknown Title",
                company=company or "Unknown Company",
                location=location,
                url=full_url,
                is_easy_apply=is_easy_apply,
                description="",
                posted_at=posted_at or None,
                raw_metadata={"view": "authenticated"},
            )
            self._set_posting_logo(posting, logo_url)
            results.append(posting)
        return results

    @staticmethod
    def _set_posting_logo(posting: RawJobPosting, logo_url: str) -> None:
        if logo_url and hasattr(posting, "company_logo_url"):
            posting.company_logo_url = logo_url

    async def _extract_posted_at(self, container: Locator | Page) -> str:
        """Extract an ISO datetime attribute or EN/TR relative posted-at string."""
        try:
            time_el = container.locator("time").first
            if await time_el.count() > 0:
                dt_attr = ((await time_el.get_attribute("datetime")) or "").strip()
                if dt_attr:
                    return dt_attr
                txt = (await self._safe_text(time_el)).strip()
                if txt:
                    return txt
        except Exception:
            pass

        selectors = (
            ".job-details-jobs-unified-top-card__primary-description-container span",
            ".jobs-unified-top-card__subtitle-primary-grouping span",
            ".tvm__text",
            ".job-card-container__footer-item",
        )
        keywords = (
            "ago", "önce", "yesterday", "dün", "today", "bugün",
            "just now", "az önce", "reposted", "yeniden yayınlandı",
        )
        for sel in selectors:
            try:
                nodes = container.locator(sel)
                count = min(await nodes.count(), 12)
                for i in range(count):
                    txt = (await self._safe_text(nodes.nth(i))).strip()
                    low = txt.casefold()
                    if txt and len(txt) <= 80 and any(k in low for k in keywords):
                        return txt
            except Exception:
                continue
        return ""

    async def _extract_logo_from_container(self, container: Locator | Page) -> str:
        """Extract a non-placeholder company logo URL from a job card or detail header."""
        selector = (
            'img[src*="media.licdn.com/dms/image"], '
            'img[src*="company-logo"], '
            'img.ivm-view-attr__img--centered, '
            'img.artdeco-entity-image, '
            'img[data-delayed-url*="media.licdn.com"]'
        )
        try:
            imgs = container.locator(selector)
            count = await imgs.count()
            for idx in range(min(count, 4)):
                img = imgs.nth(idx)
                src = (await img.get_attribute("src")) or (
                    await img.get_attribute("data-delayed-url")
                ) or ""
                src = src.strip()
                if not src or src.startswith("data:"):
                    continue
                lower = src.lower()
                if any(tok in lower for tok in ("ghost", "placeholder", "default-avatar")):
                    continue
                if lower.startswith("http://") or lower.startswith("https://"):
                    return src
        except Exception:
            pass
        return ""

    async def _extract_company_url(self, page: Page) -> str:
        """Extract canonical LinkedIn company URL from the current job page."""
        try:
            comp_link = page.locator('a[href*="/company/"]').first
            if await comp_link.count() == 0:
                return ""
            href = (await comp_link.get_attribute("href")) or ""
            match = re.search(r"(https?://[^/]*linkedin\.com)?(/company/[^/?#]+)", href)
            if match:
                return f"https://www.linkedin.com{match.group(2).rstrip('/')}/"
        except Exception:
            pass
        return ""

    async def fetch_job_details_with_company(
        self, job_url: str
    ) -> tuple[str, bool, str]:
        """Navigate to a job posting, expand description, and also return company_url."""
        page = await self._get_page()
        await self._clear_blocking_dialogs(page)
        self._emit("info", "fetching_detail", "Navigating to job posting...", url=job_url)
        await page.goto(job_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        await page.wait_for_timeout(1200)

        requires_captcha, _ = await self._detect_gate(page)
        if requires_captcha:
            self._emit(
                "error",
                "fetching_detail",
                "LinkedIn CAPTCHA or security challenge encountered while fetching job details.",
                url=page.url,
            )
            raise RuntimeError(
                "LinkedIn CAPTCHA or security challenge encountered while fetching job details."
            )

        company_url = await self._extract_company_url(page)
        top_card = page.locator(
            ".jobs-unified-top-card, "
            ".job-details-jobs-unified-top-card__container--two-pane, "
            "main"
        ).first
        logo_url = await self._extract_logo_from_container(top_card)
        if not logo_url:
            logo_url = await self._extract_logo_from_container(page)
        self._last_company_logo_url = logo_url
        self._last_posted_at = await self._extract_posted_at(top_card)

        desc_loc = page.locator(
            'span[data-testid="expandable-text-box"], '
            "div.jobs-description__content, "
            "div#job-details, "
            "div.show-more-less-html__markup"
        ).first
        try:
            await desc_loc.wait_for(state="visible", timeout=8000)
        except PlaywrightTimeoutError:
            return "", False, company_url

        show_more_clicked = False
        expand_btn = desc_loc.locator('button[data-testid="expandable-text-button"]').first
        if await expand_btn.count() == 0:
            expand_btn = page.locator(
                'button[data-testid="expandable-text-button"], '
                "button.jobs-description__footer-button, "
                'button:has-text("Daha fazla göster"), '
                'button:has-text("Show more"), '
                'button:has-text("See more")'
            ).first

        try:
            if await expand_btn.count() > 0 and await expand_btn.is_visible():
                await expand_btn.click(timeout=3000)
                await page.wait_for_timeout(400)
                show_more_clicked = True
        except Exception:
            pass

        description = await self._safe_text(desc_loc)
        return description, show_more_clicked, company_url

    async def fetch_job_details(self, job_url: str) -> tuple[str, bool]:
        """Navigate to a job posting, expand 'Show more'/'Daha fazla göster', and return (description, show_more_clicked)."""
        description, show_more_clicked, company_url = await self.fetch_job_details_with_company(
            job_url
        )
        self._last_company_url = company_url
        return description, show_more_clicked

    async def fetch_company_about(self, company_url: str) -> dict[str, Any]:
        """Navigate to `<company_url>/about/` and extract structured company metadata."""
        if not company_url or not company_url.strip():
            return {}
        about_url = f"{company_url.rstrip('/')}/about/"
        result: dict[str, Any] = {"linkedin_url": company_url}
        try:
            page = await self._get_page()
            await page.goto(
                about_url, wait_until="domcontentloaded", timeout=self.timeout_ms
            )
            await page.wait_for_timeout(1200)
            requires_captcha, requires_login = await self._detect_gate(page)
            if requires_captcha or requires_login:
                return result

            data = await page.evaluate(
                """() => {
                    const out = {};
                    const main = document.querySelector('main') || document.body;
                    const dts = Array.from(main.querySelectorAll('dt'));
                    for (const dt of dts) {
                        const key = (dt.innerText || '').trim().toLowerCase();
                        const dd = dt.nextElementSibling;
                        const val = dd ? (dd.innerText || '').trim() : '';
                        if (!val) continue;
                        if (key.includes('industry') || key.includes('sektör')) out.industry = val;
                        else if (key.includes('size') || key.includes('büyüklük') || key.includes('çalışan')) out.company_size = val;
                        else if (key.includes('headquarters') || key.includes('genel merkez')) out.headquarters = val;
                        else if (key.includes('website') || key.includes('web sitesi')) out.website = val;
                    }
                    const pAbout = main.querySelector('section p');
                    if (pAbout) out.about = (pAbout.innerText || '').trim().slice(0, 1200);
                    return out;
                }"""
            )
            if isinstance(data, dict):
                result.update({k: v for k, v in data.items() if v})
        except Exception as exc:
            logger.warning("fetch_company_about failed for %s: %s", company_url, exc)
        return result

    async def _fetch_public_description(self, page: Page, card: Locator) -> str:
        """Click a public job card and read the right-pane description if available."""
        try:
            await card.locator("a.base-card__full-link").first.click(timeout=2000)
            desc_loc = page.locator("div.show-more-less-html__markup").first
            await desc_loc.wait_for(state="visible", timeout=3000)
            return await self._safe_text(desc_loc)
        except Exception:
            return ""

    async def _fetch_auth_description(self, page: Page, card: Locator) -> str:
        """Click an authenticated job card and read the detail pane description."""
        try:
            await card.click(timeout=2000)
            desc_loc = page.locator(
                "div.jobs-description__content, div#job-details"
            ).first
            await desc_loc.wait_for(state="visible", timeout=3000)
            return await self._safe_text(desc_loc)
        except Exception:
            return ""

    async def _get_main_text_lower(self, page: Page) -> str:
        """Return lowercased text of <main> (or <body>) for fast status checks."""
        try:
            loc = page.locator("main").first
            if await loc.count() > 0:
                return (await loc.inner_text(timeout=2000)).lower()
            return (await page.inner_text("body", timeout=2000)).lower()
        except Exception:
            return ""

    async def _is_already_applied(self, page: Page) -> bool:
        """Detect if the currently open LinkedIn job page is already applied."""
        main_text = await self._get_main_text_lower(page)
        already_applied_phrases = (
            "başvuru durumu",
            "başvuru gönderildi",
            "başvuru görüntülendi",
            "şirket sitesinde başvuru yapıldı",
            "başvuru durumunu görüntüle",
            "application status",
            "application submitted",
            "application viewed",
            "applied on company website",
            "view application",
        )
        if any(phrase in main_text for phrase in already_applied_phrases):
            return True

        applied_loc = page.locator(
            'button:text-is("Başvuruldu"), '
            'button:text-is("Applied"), '
            'a:has-text("Başvuru durumunu görüntüle"), '
            'a:has-text("View application"), '
            '.artdeco-inline-feedback--success:has-text("Başvuruldu"), '
            '.artdeco-inline-feedback--success:has-text("Applied")'
        ).first
        try:
            return await applied_loc.count() > 0 and await applied_loc.is_visible()
        except Exception:
            return False

    async def _is_closed_job(self, page: Page) -> bool:
        """Detect if the job posting is no longer accepting applications."""
        main_text = await self._get_main_text_lower(page)
        return (
            "şu an başvuru kabul etmiyor" in main_text
            or "no longer accepting applications" in main_text
        )

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        """Open the Easy Apply modal without submitting and extract form fields."""
        page = await self._get_page()
        job_id = extract_job_id(job_url)
        await self._clear_blocking_dialogs(page)
        self._emit("info", "inspecting_form", "Opening job page for Easy Apply inspection...", url=job_url)

        await page.goto(job_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        await page.wait_for_timeout(1200)

        requires_captcha, requires_login = await self._detect_gate(page)
        if requires_captcha:
            self._emit("error", "inspecting_form", "Blocked by LinkedIn CAPTCHA / security challenge.", url=page.url)
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id=job_id,
                is_easy_apply=False,
                notes="Blocked by LinkedIn CAPTCHA / security challenge.",
            )
        if requires_login:
            self._emit("warn", "inspecting_form", "Authentication required to inspect Easy Apply flow.", url=page.url)
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id=job_id,
                is_easy_apply=False,
                notes="Authentication required to inspect Easy Apply flow.",
            )

        if await self._is_already_applied(page):
            self._emit("info", "inspecting_form", "Already applied on LinkedIn.", url=page.url)
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id=job_id,
                is_easy_apply=False,
                already_applied=True,
                notes="Already applied on LinkedIn.",
            )

        if await self._is_closed_job(page):
            self._emit("info", "inspecting_form", "Job is no longer accepting applications.", url=page.url)
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id=job_id,
                is_easy_apply=False,
                notes="Job is no longer accepting applications.",
            )

        easy_apply_btn = page.locator(
            'button.jobs-apply-button:has-text("Easy Apply"), '
            'button.jobs-apply-button:has-text("Kolay Başvuru"), '
            'div.jobs-apply-button--top-card button:has-text("Easy Apply"), '
            'div.jobs-apply-button--top-card button:has-text("Kolay Başvuru"), '
            'button:has-text("Easy Apply"), '
            'button:has-text("Kolay Başvuru"), '
            'button[aria-label*="Easy Apply"], '
            'button[aria-label*="kolay başvuru" i]'
        ).first

        try:
            if await easy_apply_btn.count() == 0 or not await easy_apply_btn.is_visible():
                return ApplyFlowSpec(
                    job_url=job_url,
                    external_job_id=job_id,
                    is_easy_apply=False,
                    notes="Easy Apply button not available on this posting.",
                )
            await easy_apply_btn.click(timeout=5000)
        except Exception as exc:
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id=job_id,
                is_easy_apply=False,
                notes=f"Could not open Easy Apply modal: {exc}",
            )

        modal = page.locator(
            'dialog[open], dialog[data-testid="dialog"], div.jobs-easy-apply-modal, div[role="dialog"]'
        ).first
        try:
            await modal.wait_for(state="visible", timeout=6000)
            await page.wait_for_timeout(800)
        except PlaywrightTimeoutError:
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id=job_id,
                is_easy_apply=False,
                notes="Easy Apply modal did not appear.",
            )

        all_fields: list[FormField] = []
        filled_log: list[str] = []
        reached_submit_screen = False
        blocker = ""
        detected_total_steps = 1
        steps_visited = 0

        try:
            max_steps = 12 if self.walk_apply_steps else 1
            for step_idx in range(max_steps):
                steps_visited = step_idx + 1
                modal_text = await self._safe_text(modal)
                step_match = re.search(
                    r"(\d+)\s*/\s*(\d+)\s*(?:sayfa|page)?", modal_text, re.I
                )
                if step_match:
                    detected_total_steps = max(
                        detected_total_steps, int(step_match.group(2))
                    )
                self._emit(
                    "info",
                    "inspecting_form",
                    f"Inspecting Easy Apply modal step {steps_visited}/{detected_total_steps}...",
                    url=page.url,
                )

                step_fields = await self._extract_modal_fields(modal, step_index=step_idx)
                all_fields.extend(step_fields)

                # Passively sync any LinkedIn CV names visible on Resume steps
                try:
                    found_cvs = await self._extract_resume_names_from_container(modal)
                    if found_cvs:
                        from src.linkedin_resumes import save_linkedin_resumes

                        save_linkedin_resumes(found_cvs, merge=True)
                except Exception:
                    pass

                # HARD SAFETY GUARD: never click Submit application / Başvuruyu gönder
                submit_btn = modal.locator(
                    'button:has-text("Başvuruyu gönder"), '
                    'button:has-text("Submit application"), '
                    'button[aria-label*="Submit application" i], '
                    'button[aria-label*="Başvuruyu gönder" i]'
                ).first
                if await submit_btn.count() > 0 and await submit_btn.is_visible():
                    reached_submit_screen = True
                    break

                if not self.walk_apply_steps:
                    break

                filled_here = await self._fill_empty_required_for_walk(modal)
                filled_log.extend(filled_here)

                next_btn = modal.locator(
                    'button[aria-label*="Continue to next step"], '
                    'button[aria-label*="Sonraki adıma" i], '
                    'button:has-text("İleri"), '
                    'button:has-text("Next"), '
                    'button:has-text("İncele"), '
                    'button:has-text("Review")'
                ).first
                if await next_btn.count() == 0 or not await next_btn.is_visible():
                    break

                prev_text = modal_text
                await next_btn.click(timeout=4000)
                await page.wait_for_timeout(1200)

                new_text = await self._safe_text(modal)
                # Check if we didn't advance due to validation error
                if new_text == prev_text or (
                    step_match
                    and re.search(
                        rf"\b{re.escape(step_match.group(1))}\s*/\s*{re.escape(step_match.group(2))}\b",
                        new_text,
                    )
                    and await submit_btn.count() == 0
                ):
                    err_loc = modal.locator(
                        '[role="alert"], .artdeco-inline-feedback--error'
                    ).first
                    err_msg = await self._safe_text(err_loc)
                    blocker = (
                        f"Step {step_idx} did not advance"
                        + (f": {err_msg}" if err_msg else " (validation or missing required field)")
                    )
                    self._emit("warn", "inspecting_form", blocker, url=page.url)
                    break
        finally:
            # Always dismiss and discard the modal without submitting
            await self._dismiss_modal(page, modal)

        requires_resume = any(f.field_type == "file" for f in all_fields)
        total_steps = max(detected_total_steps, steps_visited)
        notes_parts = [
            f"Walked {steps_visited}/{total_steps} step(s) without submitting",
            f"reached_submit_screen={reached_submit_screen}",
        ]
        if filled_log:
            notes_parts.append(f"filled={filled_log}")
        if blocker:
            notes_parts.append(f"blocker={blocker}")

        return ApplyFlowSpec(
            job_url=job_url,
            external_job_id=job_id,
            is_easy_apply=True,
            total_steps=total_steps,
            fields=all_fields,
            requires_resume_upload=requires_resume,
            notes="; ".join(notes_parts),
        )

    async def _extract_resume_names_from_container(
        self, container: Locator | Page
    ) -> list[dict[str, str]]:
        """Extract uploaded resume filenames (and optional dates) from a LinkedIn page/modal."""
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        selectors = (
            "h3.jobs-document-upload-redesign-card__file-name",
            ".jobs-document-upload-redesign-card__file-name",
            ".ui-attachment__filename",
            ".jobs-resume-picker__resume-title",
            "[data-test-resume-card] h3",
        )
        for sel in selectors:
            try:
                nodes = container.locator(sel)
                count = min(await nodes.count(), 30)
                for i in range(count):
                    name = (await self._safe_text(nodes.nth(i))).strip()
                    if not name:
                        continue
                    key = name.casefold()
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append({"name": name, "uploaded_at": ""})
            except Exception:
                continue

        if not items:
            # Fallback: scan text lines matching common resume extensions inside main/modal
            try:
                raw_text = await self._safe_text(container)
                for match in re.finditer(
                    r"([^\n\r/\\:<>|\"?*]{2,120}\.(?:pdf|docx?|rtf))",
                    raw_text,
                    re.IGNORECASE,
                ):
                    name = match.group(1).strip()
                    key = name.casefold()
                    if name and key not in seen:
                        seen.add(key)
                        items.append({"name": name, "uploaded_at": ""})
            except Exception:
                pass
        return items

    async def fetch_linkedin_resumes(self) -> list[dict[str, str]]:
        """Navigate to LinkedIn's application settings page and return uploaded CVs."""
        page = await self._get_page()
        await self._clear_blocking_dialogs(page)
        await page.goto(
            "https://www.linkedin.com/jobs/application-settings/",
            wait_until="domcontentloaded",
            timeout=self.timeout_ms,
        )
        await page.wait_for_timeout(1500)
        requires_captcha, requires_login = await self._detect_gate(page)
        if requires_captcha:
            raise RuntimeError("LinkedIn CAPTCHA/security verification required.")
        if requires_login:
            raise RuntimeError("LinkedIn login required to sync resumes.")
        return await self._extract_resume_names_from_container(page)

    async def _handle_resume_step(
        self, modal: Locator, answers: FormAnswers
    ) -> tuple[bool, str]:
        """Select or upload the requested resume source on an Easy Apply Resume step."""
        if answers.resume_source == "app_cv" and answers.resume_path:
            file_input = modal.locator('input[type="file"]').first
            if await file_input.count() == 0:
                return False, "Resume upload input not found in Easy Apply modal."
            await file_input.set_input_files(answers.resume_path)
            await modal.page.wait_for_timeout(1200)
            return True, f"Uploaded app CV: {answers.resume_path}"

        if answers.resume_source == "linkedin_named":
            target = (answers.linkedin_resume_name or "").strip()
            if not target:
                return False, "No LinkedIn resume name specified."
            target_low = target.casefold()
            cards = modal.locator(
                ".jobs-document-upload-redesign-card__container, "
                ".jobs-resume-picker__resume-card, "
                "[data-test-resume-card]"
            )
            count = min(await cards.count(), 30)
            for idx in range(count):
                card = cards.nth(idx)
                card_txt = (await self._safe_text(card)).casefold()
                if target_low in card_txt:
                    btn = card.locator(
                        'button:has-text("Seç"), button:has-text("Select"), input[type="radio"], label'
                    ).first
                    if await btn.count() > 0:
                        await btn.click(timeout=3000)
                        await modal.page.wait_for_timeout(400)
                        return True, f"Selected LinkedIn CV: {target}"
                    return True, f"LinkedIn CV already active: {target}"
            return False, f"LinkedIn CV not found: {target}"

        # linkedin_default: keep LinkedIn's auto-selected last-used resume untouched
        return True, "Using last used LinkedIn CV"

    async def _extract_modal_fields(
        self, modal: Locator, step_index: int
    ) -> list[FormField]:
        """Extract visible input, select, textarea, and file fields from a modal."""
        fields: list[FormField] = []
        controls = modal.locator("input, select, textarea")
        total = await controls.count()

        for idx in range(total):
            ctrl = controls.nth(idx)
            try:
                tag = await ctrl.evaluate("el => el.tagName.toLowerCase()")
                input_type = (await ctrl.get_attribute("type") or "text").lower()
                if input_type in ("hidden", "submit", "button", "reset"):
                    continue

                ctrl_id = (await ctrl.get_attribute("id")) or f"field_{step_index}_{idx}"
                name = (await ctrl.get_attribute("name")) or ctrl_id
                label = await self._resolve_label(modal, ctrl, ctrl_id)
                required = (
                    (await ctrl.get_attribute("required")) is not None
                    or (await ctrl.get_attribute("aria-required")) == "true"
                    or "*" in label
                )
                options: list[str] = []
                field_type = self._map_field_type(tag, input_type)

                if tag == "select":
                    opt_locs = ctrl.locator("option")
                    for o_idx in range(await opt_locs.count()):
                        opt_text = (await opt_locs.nth(o_idx).inner_text()).strip()
                        if opt_text:
                            options.append(opt_text)

                current_value: str | None = None
                if field_type not in ("file", "radio", "checkbox"):
                    try:
                        val = await ctrl.input_value()
                        current_value = val if val != "" else None
                    except Exception:
                        pass

                fields.append(
                    FormField(
                        field_id=name,
                        label=label or name,
                        field_type=field_type,
                        required=required,
                        options=options,
                        current_value=current_value,
                        step_index=step_index,
                    )
                )
            except Exception:
                continue

        return fields

    async def _resolve_label(
        self, modal: Locator, ctrl: Locator, ctrl_id: str
    ) -> str:
        """Find the human-readable label for a form control."""
        aria_label = await ctrl.get_attribute("aria-label")
        if aria_label:
            return aria_label.strip()
        if ctrl_id:
            label_loc = modal.locator(f'label[for="{ctrl_id}"]').first
            if await label_loc.count() > 0:
                text = await self._safe_text(label_loc)
                if text:
                    return text
        return ""

    @staticmethod
    def _map_field_type(tag: str, input_type: str) -> str:
        """Normalize HTML tag/type into FormField.field_type literals."""
        if tag == "textarea":
            return "textarea"
        if tag == "select":
            return "select"
        if input_type in ("radio", "checkbox", "file", "number", "date"):
            return input_type
        if input_type in ("text", "email", "tel", "url", "search"):
            return "text"
        return "unknown"

    async def _fill_empty_required_for_walk(self, modal: Locator) -> list[str]:
        """Fill empty required fields with safe non-destructive test values to walk steps."""
        filled: list[str] = []
        controls = modal.locator("input, select, textarea")
        total = await controls.count()

        for idx in range(total):
            ctrl = controls.nth(idx)
            try:
                if not await ctrl.is_visible():
                    continue
                tag = await ctrl.evaluate("el => el.tagName.toLowerCase()")
                input_type = (await ctrl.get_attribute("type") or "text").lower()
                if input_type in ("hidden", "submit", "button", "reset", "file"):
                    continue

                ctrl_id = (await ctrl.get_attribute("id")) or f"ctrl_{idx}"
                label = await self._resolve_label(modal, ctrl, ctrl_id)
                label_lower = label.lower()

                if tag == "select":
                    current = await ctrl.input_value()
                    if not current or current.lower() in ("", "select an option"):
                        opts = ctrl.locator("option")
                        for o_idx in range(await opts.count()):
                            val = (await opts.nth(o_idx).get_attribute("value")) or ""
                            txt = (await opts.nth(o_idx).inner_text()).strip().lower()
                            if val and "select" not in txt and "seç" not in txt:
                                await ctrl.select_option(value=val)
                                filled.append(f"{label or ctrl_id}={val}")
                                break
                elif input_type == "radio":
                    name = await ctrl.get_attribute("name")
                    if name:
                        group = modal.locator(f'input[type="radio"][name="{name}"]')
                        any_checked = False
                        for g_idx in range(await group.count()):
                            if await group.nth(g_idx).is_checked():
                                any_checked = True
                                break
                        if not any_checked:
                            await ctrl.check(force=True)
                            filled.append(f"{label or name}=checked")
                elif input_type == "checkbox":
                    is_req = (
                        (await ctrl.get_attribute("required")) is not None
                        or (await ctrl.get_attribute("aria-required")) == "true"
                        or "*" in label
                    )
                    if is_req and not await ctrl.is_checked():
                        await ctrl.check(force=True)
                        filled.append(f"{label or ctrl_id}=True")
                else:
                    current = (await ctrl.input_value()).strip()
                    if not current:
                        if input_type == "number" or any(
                            k in label_lower
                            for k in ("year", "yıl", "deneyim", "experience", "maaş", "salary")
                        ):
                            val = "3"
                        elif any(k in label_lower for k in ("city", "şehir", "location", "konum")):
                            val = "Istanbul"
                        else:
                            val = "3"
                        await ctrl.fill(val)
                        filled.append(f"{label or ctrl_id}={val}")
            except Exception:
                continue

        return filled

    _DISCARD_EXACT_LABELS = (
        "Discard application",
        "Discard",
        "Başvuruyu iptal et",
        "Başvuruyu sil",
        "Kaydetmeden çık",
        "İptal et",
        "Vazgeç",
        "Sil",
        "At",
        "Çık",
    )
    _SUBMIT_DENY_TOKENS = (
        "submit",
        "send application",
        "gönder",
        "başvuruyu gönder",
    )
    _MODAL_CONTAINER_SELECTOR = (
        'dialog[open], dialog[data-testid="dialog"], '
        'div.jobs-easy-apply-modal, div[role="dialog"], div.artdeco-modal'
    )
    _MODAL_DISMISS_SELECTOR = (
        'button[aria-label="Dismiss"], button[aria-label="Kapat"], '
        'button[data-testid="dialog-close-button"], button.artdeco-modal__dismiss'
    )

    def _is_forbidden_submit_label(self, text: str) -> bool:
        low = (text or "").strip().lower()
        return any(tok in low for tok in self._SUBMIT_DENY_TOKENS)

    async def _any_dialog_visible(self, page: Page) -> bool:
        try:
            dialogs = page.locator(self._MODAL_CONTAINER_SELECTOR)
            count = await dialogs.count()
            for idx in range(min(count, 5)):
                if await dialogs.nth(idx).is_visible():
                    return True
        except Exception:
            pass
        return False

    async def _click_discard_if_visible(self, page: Page) -> bool:
        """Click an exact discard confirmation button inside a visible modal, never Submit."""
        try:
            dialogs = page.locator(self._MODAL_CONTAINER_SELECTOR)
            d_count = await dialogs.count()
            for idx in range(min(d_count, 5)):
                dlg = dialogs.nth(idx)
                if not await dlg.is_visible():
                    continue
                ctrl_btn = dlg.locator('button[data-control-name="discard_application_confirm_btn"]').first
                if await ctrl_btn.count() > 0 and await ctrl_btn.is_visible():
                    btn_text = (await ctrl_btn.inner_text() or "") + " " + (await ctrl_btn.get_attribute("aria-label") or "")
                    if not self._is_forbidden_submit_label(btn_text):
                        self._emit(
                            "info",
                            "inspecting_form",
                            "Discard confirmation dialog detected; clicking discard.",
                            url=page.url,
                        )
                        await ctrl_btn.click(timeout=2000)
                        await page.wait_for_timeout(500)
                        return True
                for label in self._DISCARD_EXACT_LABELS:
                    btn = dlg.get_by_role("button", name=label, exact=True).first
                    if await btn.count() > 0 and await btn.is_visible():
                        btn_text = (await btn.inner_text() or "") + " " + (await btn.get_attribute("aria-label") or "")
                        if self._is_forbidden_submit_label(btn_text):
                            continue
                        self._emit(
                            "info",
                            "inspecting_form",
                            f"Discard confirmation dialog detected; clicking exact '{label}'.",
                            url=page.url,
                        )
                        await btn.click(timeout=2000)
                        await page.wait_for_timeout(500)
                        return True
        except Exception:
            pass
        return False

    async def _clear_blocking_dialogs(self, page: Page) -> bool:
        """Dismiss any leftover Easy Apply or discard confirmation dialogs before navigating."""
        for _attempt in range(3):
            if not await self._any_dialog_visible(page):
                return True
            if await self._click_discard_if_visible(page):
                continue
            try:
                dismiss_btn = page.locator(self._MODAL_DISMISS_SELECTOR).first
                if await dismiss_btn.count() > 0 and await dismiss_btn.is_visible():
                    await dismiss_btn.click(timeout=2000)
                else:
                    await page.keyboard.press("Escape")
                await page.wait_for_timeout(800)
                await self._click_discard_if_visible(page)
            except Exception:
                pass
        if await self._any_dialog_visible(page):
            self._emit(
                "warn",
                "inspecting_form",
                "Blocking dialog remained visible after 3 clear attempts; pressing Escape.",
                url=page.url,
            )
            try:
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(400)
            except Exception:
                pass
            return not await self._any_dialog_visible(page)
        return True

    async def _dismiss_modal(self, page: Page, modal: Locator) -> None:
        """Close the Easy Apply modal and discard draft if prompted (up to 3 retries)."""
        for _attempt in range(3):
            try:
                if await self._click_discard_if_visible(page):
                    if not await self._any_dialog_visible(page):
                        self._emit("info", "inspecting_form", "Easy Apply modal dismissed.", url=page.url)
                        return
                    continue
                dismiss_btn = modal.locator(self._MODAL_DISMISS_SELECTOR).first
                if await dismiss_btn.count() == 0 or not await dismiss_btn.is_visible():
                    dismiss_btn = page.locator(self._MODAL_DISMISS_SELECTOR).first
                if await dismiss_btn.count() > 0 and await dismiss_btn.is_visible():
                    await dismiss_btn.click(timeout=2000)
                else:
                    await page.keyboard.press("Escape")
                await page.wait_for_timeout(800)
                await self._click_discard_if_visible(page)
                if not await self._any_dialog_visible(page):
                    self._emit("info", "inspecting_form", "Easy Apply modal dismissed.", url=page.url)
                    return
            except Exception:
                pass
        if await self._any_dialog_visible(page):
            self._emit(
                "warn",
                "inspecting_form",
                "Easy Apply modal still visible after 3 dismiss attempts; pressing Escape.",
                url=page.url,
            )
            try:
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(400)
            except Exception:
                pass

    async def detect_submission_confirmation(self, page: Page) -> bool:
        """Detect post-submission confirmation using narrow EN/TR heading labels only."""
        from src.engines.selectors import CONFIRMATION_HEADING_LABELS

        for label in CONFIRMATION_HEADING_LABELS:
            try:
                heading = page.get_by_role("heading", name=label, exact=True).first
                if await heading.count() > 0 and await heading.is_visible():
                    return True
                text_loc = page.get_by_text(label, exact=True).first
                if await text_loc.count() > 0 and await text_loc.is_visible():
                    return True
            except Exception:
                continue
        return False

    async def close_active_easy_apply_modal(self) -> bool:
        """Safely dismiss any open Easy Apply modal without ever clicking Submit."""
        try:
            page = await self._get_page()
            if not await self._any_dialog_visible(page):
                return False
            modal = page.locator(self._MODAL_CONTAINER_SELECTOR).first
            await self._dismiss_modal(page, modal)
            return not await self._any_dialog_visible(page)
        except Exception:
            return False

    async def prepare_easy_apply_session(
        self,
        job_url: str,
        *,
        resume_source: str = "linkedin_default",
        linkedin_resume_name: str | None = None,
        resume_file_path: str | None = None,
        qa_answers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Open Easy Apply, select resume, fill known QA answers, and STOP before Submit."""
        page = await self._get_page()
        await page.goto(job_url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(1200)
        needs_login, needs_captcha = await self._detect_gate(page)
        if needs_captcha:
            return {"status": "captcha_required", "missing_fields": []}
        if needs_login:
            return {"status": "login_required", "missing_fields": []}

        apply_btn = page.locator(
            'button.jobs-apply-button, button[aria-label*="Easy Apply"], '
            'button[aria-label*="Kolay Başvur"]'
        ).first
        if await apply_btn.count() == 0 or not await apply_btn.is_visible():
            return {"status": "apply_button_not_found", "missing_fields": []}
        await apply_btn.click(timeout=5000)
        await page.wait_for_timeout(1200)

        modal = page.locator(self._MODAL_CONTAINER_SELECTOR).first
        if await modal.count() == 0:
            return {"status": "modal_not_opened", "missing_fields": []}

        answers_map = {str(k).strip().lower(): str(v) for k, v in (qa_answers or {}).items()}
        for _step in range(8):
            try:
                await self._handle_resume_step(
                    modal,
                    resume_source=resume_source,
                    linkedin_resume_name=linkedin_resume_name,
                    resume_file_path=resume_file_path,
                )
            except Exception:
                pass

            fields = await self._extract_modal_fields(modal)
            unanswered: list[str] = []
            for f in fields:
                label_text = (f.label or "").strip()
                norm = label_text.lower()
                if f.required and not f.current_value:
                    val = answers_map.get(norm, "")
                    if not val:
                        for k, v in answers_map.items():
                            if k and k in norm:
                                val = v
                                break
                    if val and f.selector:
                        try:
                            loc = modal.locator(f.selector).first
                            if await loc.count() > 0:
                                await loc.fill(val)
                                continue
                        except Exception:
                            pass
                    if label_text:
                        unanswered.append(label_text)

            if unanswered:
                await self._dismiss_modal(page, modal)
                return {"status": "needs_human_input", "missing_fields": unanswered}

            # Advance ONLY non-submit buttons; never click Submit / Gönder
            advanced = False
            buttons = modal.locator("button")
            btn_count = await buttons.count()
            for idx in range(btn_count):
                btn = buttons.nth(idx)
                try:
                    if not await btn.is_visible() or await btn.is_disabled():
                        continue
                    txt = (await btn.inner_text(timeout=1000)).strip()
                    if self._is_forbidden_submit_label(txt):
                        return {"status": "ready_to_submit", "missing_fields": []}
                    if txt.lower() in {"next", "continue to next step", "review", "ileri", "sonraki", "incele"}:
                        await btn.click(timeout=3000)
                        await page.wait_for_timeout(800)
                        advanced = True
                        break
                except Exception:
                    continue
            if not advanced:
                return {"status": "ready_to_submit", "missing_fields": []}

        return {"status": "ready_to_submit", "missing_fields": []}

    async def submit_easy_apply(
        self, job_url: str, answers: FormAnswers
    ) -> ApplyResult:
        """Phase 0 dry-run safeguard: never submits a live application."""
        job_id = extract_job_id(job_url)
        if answers.dry_run or not self.allow_live_submit:
            return ApplyResult(
                job_url=job_url,
                external_job_id=job_id,
                status="dry_run" if answers.dry_run else "blocked",
                dry_run=True,
                message=(
                    "Phase 0 dry-run safeguard active: no application was submitted."
                ),
            )

        return ApplyResult(
            job_url=job_url,
            external_job_id=job_id,
            status="blocked",
            dry_run=True,
            message="Live submission is not enabled in Phase 0.",
        )

    @staticmethod
    async def _safe_text(locator: Locator) -> str:
        """Safely extract stripped inner text from a locator."""
        try:
            if await locator.count() == 0:
                return ""
            return (await locator.inner_text(timeout=2000)).strip()
        except Exception:
            return ""
