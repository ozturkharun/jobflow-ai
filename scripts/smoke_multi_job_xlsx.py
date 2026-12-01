"""Multi-job LinkedIn scraping smoke test with full description expansion and XLSX export."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook

from src.core.models import SearchCriteria
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine


def extract_first_last_sentence(description: str) -> tuple[str, str]:
    """Extract clean first and last sentence/line from a job description."""
    if not description or not description.strip():
        return "", ""

    text = re.sub(
        r"(?:\s*(?:…\s*daha fazla|daha az|show less|see less|\.\.\.\s*more))\s*$",
        "",
        description.strip(),
        flags=re.IGNORECASE,
    )
    chunks: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"(?<=[.!?])\s+", line)
        for part in parts:
            part = part.strip()
            if part:
                chunks.append(part)

    if not chunks:
        return "", ""
    return chunks[0], chunks[-1]


def write_jobs_workbook(rows: list[dict], output_path: Path) -> None:
    """Write normalized job rows to an Excel workbook with clickable links."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Jobs"
    ws.append(
        [
            "İlan No",
            "İlan ID",
            "İlan Başlığı",
            "Firma",
            "İlan Linki",
            "İlk Cümle",
            "Son Cümle",
            "İlan Açıklaması",
        ]
    )

    for item in rows:
        row_idx = item["index"] + 1
        ws.append(
            [
                item["index"],
                item["external_job_id"],
                item["title"],
                item["company"],
                item["url"],
                item["first_sentence"],
                item["last_sentence"],
                item["description"],
            ]
        )
        link_cell = ws.cell(row=row_idx, column=5)
        link_cell.hyperlink = item["url"]
        link_cell.style = "Hyperlink"

    wb.save(output_path)


def enrich_existing_workbook(xlsx_path: Path) -> dict:
    """Read existing XLSX, compute İlk Cümle & Son Cümle from İlan Açıklaması, and save."""
    wb = load_workbook(xlsx_path)
    ws = wb.active
    headers = [cell.value for cell in ws[1]]
    col_map = {str(name): idx for idx, name in enumerate(headers) if name is not None}

    rows_data: list[dict] = []
    summary_jobs: list[dict] = []

    for row in ws.iter_rows(min_row=2, values_only=True):
        if not any(row):
            continue
        idx = int(row[col_map["İlan No"]])
        job_id = str(row[col_map["İlan ID"]] or "")
        title = str(row[col_map["İlan Başlığı"]] or "")
        company = str(row[col_map["Firma"]] or "")
        url = str(row[col_map["İlan Linki"]] or "")
        description = str(row[col_map["İlan Açıklaması"]] or "")

        first_s, last_s = extract_first_last_sentence(description)
        rows_data.append(
            {
                "index": idx,
                "external_job_id": job_id,
                "title": title,
                "company": company,
                "url": url,
                "first_sentence": first_s,
                "last_sentence": last_s,
                "description": description,
            }
        )
        summary_jobs.append(
            {
                "index": idx,
                "title": title,
                "company": company,
                "url": url,
                "first_sentence": first_s,
                "last_sentence": last_s,
                "description_length": len(description),
            }
        )

    write_jobs_workbook(rows_data, xlsx_path)
    return {
        "jobs_scraped": len(summary_jobs),
        "xlsx_path": str(xlsx_path),
        "jobs": summary_jobs,
    }


async def run_multi_job_export(
    keywords: str,
    location: str,
    limit: int,
    output_path: Path,
    profile_dir: str,
) -> dict:
    """Search jobs, expand full descriptions, and export to an Excel workbook."""
    engine = LinkedInPlaywrightEngine(
        profile_dir=Path(profile_dir),
        headless=True,
        fetch_descriptions=True,
    )

    async with engine:
        status = await engine.health_check()
        if not status.authenticated:
            return {
                "error": "LinkedIn session is not authenticated.",
                "health_check": status.model_dump(mode="json"),
            }

        criteria = SearchCriteria(
            keywords=keywords,
            location=location,
            easy_apply_only=False,
            limit=limit,
        )
        jobs = await engine.search_jobs(criteria)

    rows_data: list[dict] = []
    per_job_summary: list[dict] = []
    for idx, job in enumerate(jobs, start=1):
        first_s, last_s = extract_first_last_sentence(job.description)
        rows_data.append(
            {
                "index": idx,
                "external_job_id": job.external_job_id,
                "title": job.title,
                "company": job.company,
                "url": job.url,
                "first_sentence": first_s,
                "last_sentence": last_s,
                "description": job.description,
            }
        )
        per_job_summary.append(
            {
                "index": idx,
                "title": job.title,
                "company": job.company,
                "url": job.url,
                "first_sentence": first_s,
                "last_sentence": last_s,
                "description_length": len(job.description),
            }
        )

    write_jobs_workbook(rows_data, output_path)
    return {
        "jobs_scraped": len(jobs),
        "xlsx_path": str(output_path),
        "jobs": per_job_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Multi-job LinkedIn scrape with full description expansion & XLSX export"
    )
    parser.add_argument("--keywords", default="growth")
    parser.add_argument("--location", default="")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--output", default="output/growth_jobs_test.xlsx")
    parser.add_argument("--profile-dir", default="browser_profile")
    parser.add_argument(
        "--enrich-existing",
        action="store_true",
        help="Add İlk Cümle & Son Cümle to existing XLSX without re-scraping LinkedIn.",
    )
    args = parser.parse_args()

    output_path = Path(args.output)
    if args.enrich_existing:
        result = enrich_existing_workbook(output_path)
    else:
        result = asyncio.run(
            run_multi_job_export(
                keywords=args.keywords,
                location=args.location,
                limit=args.limit,
                output_path=output_path,
                profile_dir=args.profile_dir,
            )
        )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if "error" not in result else 1


if __name__ == "__main__":
    sys.exit(main())
