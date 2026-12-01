"""Phase 0 Easy Apply multi-step walk smoke test (never submits)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook

from src.core.models import SearchCriteria
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine


def load_jobs_from_xlsx(xlsx_path: Path) -> list[dict]:
    """Read job ID, title, company, and URL from an existing growth_jobs_test.xlsx."""
    wb = load_workbook(xlsx_path)
    ws = wb.active
    headers = [cell.value for cell in ws[1]]
    col_map = {str(name): idx for idx, name in enumerate(headers) if name is not None}
    jobs: list[dict] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not any(row):
            continue
        jobs.append(
            {
                "external_job_id": str(row[col_map["İlan ID"]] or ""),
                "title": str(row[col_map["İlan Başlığı"]] or ""),
                "company": str(row[col_map["Firma"]] or ""),
                "url": str(row[col_map["İlan Linki"]] or ""),
            }
        )
    return jobs


async def run_easy_apply_walk(
    source_xlsx: Path,
    output_xlsx: Path,
    profile_dir: str,
) -> dict:
    """Inspect and walk all Easy Apply steps for Easy Apply jobs without submitting."""
    if source_xlsx.exists():
        candidate_jobs = load_jobs_from_xlsx(source_xlsx)
    else:
        candidate_jobs = []

    engine = LinkedInPlaywrightEngine(
        profile_dir=Path(profile_dir),
        headless=True,
        fetch_descriptions=False,
    )

    results: list[dict] = []
    async with engine:
        status = await engine.health_check()
        if not status.authenticated:
            return {
                "error": "LinkedIn session is not authenticated.",
                "health_check": status.model_dump(mode="json"),
            }

        if not candidate_jobs:
            found = await engine.search_jobs(
                SearchCriteria(keywords="growth", limit=10)
            )
            candidate_jobs = [
                {
                    "external_job_id": j.external_job_id,
                    "title": j.title,
                    "company": j.company,
                    "url": j.url,
                }
                for j in found
            ]

        for job in candidate_jobs:
            spec = await engine.inspect_apply_flow(job["url"])
            results.append(
                {
                    "external_job_id": job["external_job_id"],
                    "title": job["title"],
                    "company": job["company"],
                    "url": job["url"],
                    "is_easy_apply": spec.is_easy_apply,
                    "total_steps": spec.total_steps,
                    "fields_count": len(spec.fields),
                    "requires_resume_upload": spec.requires_resume_upload,
                    "reached_submit_screen": "reached_submit_screen=True" in spec.notes,
                    "notes": spec.notes,
                    "fields": [
                        {
                            "step_index": f.step_index,
                            "field_id": f.field_id,
                            "label": f.label,
                            "field_type": f.field_type,
                            "required": f.required,
                            "current_value": f.current_value,
                        }
                        for f in spec.fields
                    ],
                }
            )

    output_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "EasyApplyWalk"
    ws.append(
        [
            "İlan ID",
            "İlan Başlığı",
            "Firma",
            "İlan Linki",
            "Kolay Başvuru mu?",
            "Toplam Adım",
            "Alan Sayısı",
            "Submit Ekranına Ulaştı mı?",
            "Notlar",
        ]
    )
    for idx, item in enumerate(results, start=2):
        ws.append(
            [
                item["external_job_id"],
                item["title"],
                item["company"],
                item["url"],
                "Evet" if item["is_easy_apply"] else "Hayır",
                item["total_steps"],
                item["fields_count"],
                "Evet" if item["reached_submit_screen"] else "Hayır",
                item["notes"],
            ]
        )
        link_cell = ws.cell(row=idx, column=4)
        link_cell.hyperlink = item["url"]
        link_cell.style = "Hyperlink"

    wb.save(output_xlsx)

    easy_apply_only = [r for r in results if r["is_easy_apply"]]
    return {
        "total_checked": len(results),
        "easy_apply_count": len(easy_apply_only),
        "xlsx_path": str(output_xlsx),
        "easy_apply_jobs": easy_apply_only,
        "non_easy_apply_count": len(results) - len(easy_apply_only),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Walk all Easy Apply modal steps without submitting."
    )
    parser.add_argument("--source-xlsx", default="output/growth_jobs_test.xlsx")
    parser.add_argument("--output-xlsx", default="output/easy_apply_walk_test.xlsx")
    parser.add_argument("--profile-dir", default="browser_profile")
    args = parser.parse_args()

    result = asyncio.run(
        run_easy_apply_walk(
            source_xlsx=Path(args.source_xlsx),
            output_xlsx=Path(args.output_xlsx),
            profile_dir=args.profile_dir,
        )
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if "error" not in result else 1


if __name__ == "__main__":
    sys.exit(main())
