"""Authenticated Phase 0 pre-test for LinkedInPlaywrightEngine.

Supports two modes:
  --login    Open a visible browser on LinkedIn login and wait up to 180s for manual login/2FA.
  --inspect  Verify authenticated session, search Easy Apply jobs, and inspect one ApplyFlowSpec.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from src.core.models import SearchCriteria
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine


async def run_login_flow(profile_dir: str, timeout_seconds: int = 180) -> int:
    """Launch a headed browser on LinkedIn login and wait for authenticated session."""
    engine = LinkedInPlaywrightEngine(
        profile_dir=Path(profile_dir),
        headless=False,
    )
    async with engine:
        page = await engine._get_page()
        await page.goto(
            "https://www.linkedin.com/login",
            wait_until="domcontentloaded",
            timeout=engine.timeout_ms,
        )
        print(
            json.dumps(
                {
                    "mode": "login",
                    "status": "waiting_for_user",
                    "message": (
                        f"Please log in manually in the opened browser window "
                        f"(waiting up to {timeout_seconds}s). Do not close the window."
                    ),
                },
                indent=2,
            ),
            flush=True,
        )

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            current_url = page.url.lower()
            # Only run full health_check() once the user has left login/checkpoint pages
            # so we do not interrupt typing or 2FA prompts with a navigation.
            if (
                "linkedin.com" in current_url
                and "/login" not in current_url
                and "/uas/login" not in current_url
                and "/checkpoint" not in current_url
                and "/authwall" not in current_url
            ):
                status = await engine.health_check()
                if status.authenticated:
                    print(
                        json.dumps(
                            {
                                "mode": "login",
                                "status": "authenticated",
                                "health_check": status.model_dump(mode="json"),
                            },
                            indent=2,
                        )
                    )
                    return 0
                if status.requires_captcha:
                    print(
                        json.dumps(
                            {
                                "mode": "login",
                                "status": "captcha_detected",
                                "health_check": status.model_dump(mode="json"),
                            },
                            indent=2,
                        )
                    )
                    return 1
            await asyncio.sleep(3)

        status = await engine.health_check()
        print(
            json.dumps(
                {
                    "mode": "login",
                    "status": "timeout",
                    "health_check": status.model_dump(mode="json"),
                },
                indent=2,
            )
        )
        return 1


async def run_inspect_flow(
    profile_dir: str,
    keywords: str,
    location: str,
    limit: int,
    headless: bool,
) -> int:
    """Verify authenticated session, search Easy Apply jobs, and inspect the first flow."""
    engine = LinkedInPlaywrightEngine(
        profile_dir=Path(profile_dir),
        headless=headless,
        fetch_descriptions=False,
    )
    async with engine:
        status = await engine.health_check()
        if not status.authenticated:
            print(
                json.dumps(
                    {
                        "mode": "inspect",
                        "error": "Not authenticated. Run --login first.",
                        "health_check": status.model_dump(mode="json"),
                    },
                    indent=2,
                )
            )
            return 1

        criteria = SearchCriteria(
            keywords=keywords,
            location=location,
            easy_apply_only=True,
            limit=limit,
        )
        jobs = await engine.search_jobs(criteria)
        easy_apply_jobs = [j for j in jobs if j.is_easy_apply]
        if not easy_apply_jobs:
            print(
                json.dumps(
                    {
                        "mode": "inspect",
                        "health_check": status.model_dump(mode="json"),
                        "jobs_found": len(jobs),
                        "easy_apply_jobs_found": 0,
                        "error": "No Easy Apply jobs found for the given criteria.",
                    },
                    indent=2,
                )
            )
            return 1

        target = easy_apply_jobs[0]
        spec = await engine.inspect_apply_flow(target.url)
        output = {
            "mode": "inspect",
            "health_check": status.model_dump(mode="json"),
            "selected_job": {
                "external_job_id": target.external_job_id,
                "title": target.title,
                "company": target.company,
                "location": target.location,
                "url": target.url,
            },
            "apply_flow_spec": spec.model_dump(mode="json"),
        }
        print(json.dumps(output, indent=2, ensure_ascii=False))
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Authenticated LinkedIn login & Easy Apply flow inspection"
    )
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--login",
        action="store_true",
        help="Open visible browser to log in manually and persist session.",
    )
    mode_group.add_argument(
        "--inspect",
        action="store_true",
        help="Search Easy Apply jobs and inspect the first ApplyFlowSpec without submitting.",
    )
    parser.add_argument("--profile-dir", default="browser_profile")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--keywords", default="Python Developer")
    parser.add_argument("--location", default="United States")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--headed", action="store_true", help="Run --inspect visibly")
    args = parser.parse_args()

    if args.login:
        return asyncio.run(run_login_flow(args.profile_dir, timeout_seconds=args.timeout))
    return asyncio.run(
        run_inspect_flow(
            profile_dir=args.profile_dir,
            keywords=args.keywords,
            location=args.location,
            limit=args.limit,
            headless=not args.headed,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
