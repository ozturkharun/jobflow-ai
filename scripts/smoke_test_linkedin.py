"""Phase 0 smoke test for LinkedInPlaywrightEngine."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from src.core.engine import JobSourceEngine
from src.core.models import SearchCriteria
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine


async def run_smoke_test(
    keywords: str,
    location: str,
    limit: int,
    headless: bool,
    profile_dir: str,
) -> dict:
    """Run health_check() and search_jobs() and return structured results."""
    engine = LinkedInPlaywrightEngine(
        profile_dir=Path(profile_dir),
        headless=headless,
        fetch_descriptions=False,
    )
    assert isinstance(engine, JobSourceEngine), "Engine does not satisfy JobSourceEngine"

    result: dict = {
        "contract_check": True,
        "health_check": None,
        "search_criteria": {
            "keywords": keywords,
            "location": location,
            "limit": limit,
        },
        "jobs_count": 0,
        "jobs": [],
        "error": None,
    }

    async with engine:
        status = await engine.health_check()
        result["health_check"] = status.model_dump(mode="json")

        if status.requires_captcha:
            result["error"] = "CAPTCHA/security gate detected during health_check."
            return result

        try:
            criteria = SearchCriteria(
                keywords=keywords,
                location=location,
                limit=limit,
            )
            jobs = await engine.search_jobs(criteria)
            result["jobs_count"] = len(jobs)
            result["jobs"] = [
                {
                    "external_job_id": j.external_job_id,
                    "title": j.title,
                    "company": j.company,
                    "location": j.location,
                    "url": j.url,
                    "is_easy_apply": j.is_easy_apply,
                    "posted_at": j.posted_at,
                }
                for j in jobs
            ]
        except Exception as exc:
            result["error"] = str(exc)

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="LinkedIn Playwright Engine Smoke Test")
    parser.add_argument("--keywords", default="Python Developer")
    parser.add_argument("--location", default="Remote")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--headed", action="store_true", help="Run browser visibly")
    parser.add_argument("--profile-dir", default="browser_profile")
    args = parser.parse_args()

    output = asyncio.run(
        run_smoke_test(
            keywords=args.keywords,
            location=args.location,
            limit=args.limit,
            headless=not args.headed,
            profile_dir=args.profile_dir,
        )
    )
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if output.get("error") is None else 1


if __name__ == "__main__":
    sys.exit(main())
