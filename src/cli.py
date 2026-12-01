"""Headless CLI entrypoint for JobFlow AI (`python -m src.cli`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.models import FormAnswers, SearchCriteria
from src.db.base import Base
from src.db.models import Application, Job
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine
from src.llm.factory import get_llm_provider
from src.orchestrator import ScanOrchestrator
from src.resume.parser import extract_resume_text, parse_resume_to_canonical
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.workflow.state_machine import JobStatus, transition_job_status


def _get_session(database_url: str | None) -> Session:
    engine = create_db_engine(database_url)
    Base.metadata.create_all(bind=engine)
    factory = get_session_factory(engine)
    return factory()


def _cmd_db_init(args: argparse.Namespace) -> int:
    engine = create_db_engine(args.database_url)
    Base.metadata.create_all(bind=engine)
    print(json.dumps({"status": "ok", "database_url": str(engine.url)}, indent=2))
    return 0


def _cmd_cv_parse(args: argparse.Namespace) -> int:
    text = extract_resume_text(args.path)
    llm = get_llm_provider("form")
    canonical = asyncio.run(parse_resume_to_canonical(text, llm))
    with _get_session(args.database_url) as session:
        profile = upsert_candidate_profile(
            session,
            canonical,
            raw_cv_path=str(Path(args.path)),
            user_id=args.user_id,
            is_confirmed=False,
        )
        print(
            json.dumps(
                {
                    "status": "parsed",
                    "profile_id": profile.id,
                    "is_confirmed": profile.is_confirmed,
                    "canonical_resume": canonical.model_dump(mode="json"),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    return 0


def _cmd_cv_confirm(args: argparse.Namespace) -> int:
    with _get_session(args.database_url) as session:
        profile, resume_ver = confirm_candidate_profile(
            session, user_id=args.user_id
        )
        print(
            json.dumps(
                {
                    "status": "confirmed",
                    "profile_id": profile.id,
                    "is_confirmed": profile.is_confirmed,
                    "resume_version_id": resume_ver.id,
                },
                indent=2,
            )
        )
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    dry_run_env = os.getenv("DRY_RUN", "true").strip().lower() != "false"
    dry_run = False if args.live else (True if args.dry_run else dry_run_env)

    criteria = SearchCriteria(
        keywords=args.keywords,
        location=args.location,
        easy_apply_only=args.easy_apply_only,
        remote_only=args.remote_only,
        limit=args.limit,
    )
    engine = LinkedInPlaywrightEngine(
        profile_dir=Path(args.profile_dir),
        headless=not args.headed,
        fetch_descriptions=True,
        allow_live_submit=not dry_run,
    )
    llm = get_llm_provider("match")

    async def _run() -> dict:
        async with engine:
            with _get_session(args.database_url) as session:
                orch = ScanOrchestrator(
                    session,
                    engine,
                    llm,
                    min_match_score=args.min_score,
                    mode=args.mode,
                    dry_run=dry_run,
                    user_id=args.user_id,
                )
                summary = await orch.run_scan(criteria)
                return summary.model_dump(mode="json")

    output = asyncio.run(_run())
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if output.get("error") is None else 1


def _cmd_list_pending(args: argparse.Namespace) -> int:
    pending_statuses = (
        JobStatus.AWAITING_APPROVAL.value,
        JobStatus.NEEDS_HUMAN_INPUT.value,
        JobStatus.NOTIFIED.value,
    )
    with _get_session(args.database_url) as session:
        jobs = session.scalars(
            select(Job)
            .where(Job.user_id == args.user_id, Job.status.in_(pending_statuses))
            .order_by(Job.id.asc())
        ).all()
        items = [
            {
                "job_id": j.id,
                "external_job_id": j.external_job_id,
                "title": j.title,
                "company": j.company_name,
                "status": j.status,
                "apply_type": j.apply_type,
                "url": j.url,
            }
            for j in jobs
        ]
    print(json.dumps({"pending_count": len(items), "jobs": items}, indent=2, ensure_ascii=False))
    return 0


def _cmd_approve(args: argparse.Namespace) -> int:
    dry_run_env = os.getenv("DRY_RUN", "true").strip().lower() != "false"
    dry_run = False if args.live else dry_run_env

    with _get_session(args.database_url) as session:
        job = session.get(Job, args.job_id)
        if job is None:
            print(json.dumps({"error": f"Job {args.job_id} not found."}))
            return 1
        if job.status != JobStatus.AWAITING_APPROVAL.value:
            print(
                json.dumps(
                    {"error": f"Job {args.job_id} is in status {job.status}, expected AWAITING_APPROVAL."}
                )
            )
            return 1

        app_row = session.scalars(
            select(Application)
            .where(Application.job_id == job.id)
            .order_by(Application.id.desc())
        ).first()
        snapshot_answers = (
            (app_row.form_snapshot or {}).get("answers", {}) if app_row else {}
        )
        answers = FormAnswers.model_validate(
            {
                "job_url": job.url,
                "answers": snapshot_answers.get("answers", {}),
                "resume_path": snapshot_answers.get("resume_path"),
                "dry_run": dry_run,
            }
        )

        transition_job_status(
            session,
            job,
            JobStatus.APPLYING,
            reason="User approved via CLI",
            actor="user",
        )
        engine = LinkedInPlaywrightEngine(
            profile_dir=Path(args.profile_dir),
            headless=not args.headed,
            allow_live_submit=not dry_run,
        )

        async def _submit():
            async with engine:
                return await engine.submit_easy_apply(job.url, answers)

        res = asyncio.run(_submit())
        if res.status in ("submitted", "dry_run"):
            transition_job_status(
                session, job, JobStatus.APPLIED, reason=res.message, actor="user", commit=True
            )
        else:
            transition_job_status(
                session, job, JobStatus.FAILED, reason=res.message, actor="user", commit=True
            )
        print(json.dumps(res.model_dump(mode="json"), indent=2, ensure_ascii=False))
    return 0


def _cmd_skip(args: argparse.Namespace) -> int:
    with _get_session(args.database_url) as session:
        job = session.get(Job, args.job_id)
        if job is None:
            print(json.dumps({"error": f"Job {args.job_id} not found."}))
            return 1
        transition_job_status(
            session,
            job,
            JobStatus.SKIPPED_BY_USER,
            reason=args.reason or "Skipped by user via CLI",
            actor="user",
            commit=True,
        )
        print(json.dumps({"job_id": job.id, "status": job.status}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.cli", description="JobFlow AI CLI")
    parser.add_argument("--database-url", default=None, help="Override DATABASE_URL")
    parser.add_argument("--user-id", default="default_user", help="Tenant user_id")

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("db-init", help="Initialize database tables")
    p_init.set_defaults(func=_cmd_db_init)

    p_parse = sub.add_parser("cv-parse", help="Parse a CV file into CandidateProfile")
    p_parse.add_argument("path", help="Path to .pdf, .docx, .txt, or .md CV")
    p_parse.set_defaults(func=_cmd_cv_parse)

    p_confirm = sub.add_parser("cv-confirm", help="Confirm parsed CandidateProfile")
    p_confirm.set_defaults(func=_cmd_cv_confirm)

    p_scan = sub.add_parser("scan", help="Run LinkedIn job scan and evaluation pipeline")
    p_scan.add_argument("--keywords", required=True)
    p_scan.add_argument("--location", default="")
    p_scan.add_argument("--limit", type=int, default=10)
    p_scan.add_argument("--easy-apply-only", action="store_true")
    p_scan.add_argument("--remote-only", action="store_true")
    p_scan.add_argument("--mode", choices=["semi_auto", "full_auto"], default="semi_auto")
    p_scan.add_argument("--min-score", type=int, default=60)
    p_scan.add_argument("--dry-run", action="store_true")
    p_scan.add_argument("--live", action="store_true")
    p_scan.add_argument("--headed", action="store_true")
    p_scan.add_argument("--profile-dir", default="browser_profile")
    p_scan.set_defaults(func=_cmd_scan)

    p_list = sub.add_parser("list-pending", help="List jobs awaiting approval/input/notification")
    p_list.set_defaults(func=_cmd_list_pending)

    p_approve = sub.add_parser("approve", help="Approve an AWAITING_APPROVAL job")
    p_approve.add_argument("job_id", type=int)
    p_approve.add_argument("--live", action="store_true")
    p_approve.add_argument("--headed", action="store_true")
    p_approve.add_argument("--profile-dir", default="browser_profile")
    p_approve.set_defaults(func=_cmd_approve)

    p_skip = sub.add_parser("skip", help="Skip a job")
    p_skip.add_argument("job_id", type=int)
    p_skip.add_argument("--reason", default="")
    p_skip.set_defaults(func=_cmd_skip)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
