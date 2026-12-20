"""End-to-end Phase 2 scan, evaluation, form-prep, and dispatch orchestrator."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.apply.form_filler import FormFiller
from src.companies.qualifier import CompanyQualifier, get_or_create_company
from src.core.engine import JobSourceEngine
from src.core.models import FormAnswers, SearchCriteria
from src.db.base import utcnow
from src.db.models import (
    Application,
    CandidateProfile,
    Company,
    CompanyPolicy,
    Job,
    JobEvaluation,
    Notification,
    ResumeVersion,
    ScanRun,
)
from src.llm.base import LLMProvider
from src.matching.evaluator import JobEvaluator
from src.matching.pre_filter import PreFilterConfig, pre_filter_job
from src.resume.schemas import CanonicalResume
from src.scan_tracker import ScanRunTracker
from src.workflow.handlers import HandlerRegistry, create_default_registry
from src.workflow.state_machine import ApplicationSource, JobStatus, transition_job_status

logger = logging.getLogger(__name__)


class ScanSummary(BaseModel):
    """Structured summary of a ScanOrchestrator.run_scan execution."""

    scan_run_id: int
    healthy: bool
    jobs_found: int = 0
    jobs_new: int = 0
    jobs_skipped_duplicate: int = 0
    pre_filtered_out: int = 0
    evaluated_rejected: int = 0
    awaiting_approval: int = 0
    needs_human_input: int = 0
    notified_external: int = 0
    applied: int = 0
    failed: int = 0
    dry_run: bool = True
    error: str | None = None


class ScanOrchestrator:
    """Coordinates job discovery, pre-filtering, LLM evaluation, and dispatch."""

    def __init__(
        self,
        session: Session,
        engine: JobSourceEngine,
        llm: LLMProvider,
        *,
        company_llm: LLMProvider | None = None,
        registry: HandlerRegistry | None = None,
        pre_filter_config: PreFilterConfig | None = None,
        min_match_score: int = 60,
        mode: Literal["semi_auto", "full_auto"] = "semi_auto",
        dry_run: bool = True,
        user_id: str = "default_user",
        tracker: ScanRunTracker | None = None,
        run_id: int | None = None,
    ) -> None:
        self.session = session
        self.engine = engine
        self.llm = llm
        self.company_llm = company_llm or llm
        self.registry = registry or create_default_registry()
        self.pre_filter_config = pre_filter_config or PreFilterConfig()
        self.min_match_score = min_match_score
        self.mode = mode
        self.dry_run = dry_run
        self.user_id = user_id
        self.tracker = tracker
        self.run_id = run_id
        if self.tracker is not None and hasattr(self.engine, "set_progress_callback"):
            try:
                self.engine.set_progress_callback(self._on_engine_progress)
            except Exception:
                pass

    def _on_engine_progress(
        self,
        level: str,
        stage: str,
        message: str,
        *,
        url: str = "",
        job_title: str = "",
        company: str = "",
        duration_ms: int | None = None,
    ) -> None:
        self._emit(
            level,
            stage,
            message,
            url=url,
            job_title=job_title,
            company=company,
            duration_ms=duration_ms,
        )

    def _emit(
        self,
        level: str,
        stage: str,
        message: str,
        *,
        url: str = "",
        job_title: str = "",
        company: str = "",
        duration_ms: int | None = None,
    ) -> None:
        if self.tracker is not None:
            self.tracker.emit(
                self.user_id,
                level,
                stage,
                message,
                url=url,
                job_title=job_title,
                company=company,
                duration_ms=duration_ms,
            )

    def _progress(self, **counts: int) -> None:
        if self.tracker is not None:
            self.tracker.update_progress(self.user_id, **counts)

    def _inc_progress(self, **deltas: int) -> None:
        if self.tracker is not None:
            self.tracker.increment_progress(self.user_id, **deltas)

    def _load_confirmed_profile(self) -> tuple[CanonicalResume, int | None, str | None]:
        """Load the confirmed CandidateProfile and latest base ResumeVersion."""
        profile = self.session.scalars(
            select(CandidateProfile)
            .where(CandidateProfile.user_id == self.user_id)
            .order_by(CandidateProfile.id.asc())
        ).first()
        if profile is None or not profile.is_confirmed:
            raise ValueError(
                f"Confirmed CandidateProfile required for user_id={self.user_id!r}. "
                "Run cv-parse and cv-confirm first."
            )
        canonical = CanonicalResume.model_validate(profile.parsed_resume_json or {})
        resume_ver = self.session.scalars(
            select(ResumeVersion)
            .where(
                ResumeVersion.user_id == self.user_id,
                ResumeVersion.candidate_profile_id == profile.id,
            )
            .order_by(ResumeVersion.id.desc())
        ).first()
        resume_ver_id = resume_ver.id if resume_ver is not None else None
        resume_pdf = (
            resume_ver.pdf_path
            if resume_ver is not None and resume_ver.pdf_path
            else profile.raw_cv_path
        )
        return canonical, resume_ver_id, resume_pdf

    async def run_scan(
        self,
        criteria: SearchCriteria,
        *,
        search_profile_id: int | None = None,
        preferences_json: dict[str, Any] | None = None,
    ) -> ScanSummary:
        """Execute one full scan & evaluation pipeline run."""
        canonical, resume_ver_id, resume_pdf = self._load_confirmed_profile()

        scan_run = ScanRun(
            user_id=self.user_id,
            search_profile_id=search_profile_id,
            source="linkedin",
            status="running",
        )
        self.session.add(scan_run)
        self.session.flush()
        if self.tracker is not None:
            if not self.tracker.is_running(self.user_id):
                self.tracker.start_run(
                    self.user_id,
                    run_id=scan_run.id,
                    step="Checking browser session...",
                )
            else:
                self.tracker.set_run_id(self.user_id, scan_run.id)

        summary = ScanSummary(scan_run_id=scan_run.id, healthy=True, dry_run=self.dry_run)

        try:
            self._emit("info", "starting", "Checking LinkedIn session health...")
            status = await self.engine.health_check()
            if not status.healthy or status.requires_captcha:
                scan_run.status = "failed"
                scan_run.error_message = status.message
                scan_run.finished_at = utcnow()
                self.session.commit()
                summary.healthy = False
                summary.error = status.message
                self._emit(
                    "error",
                    "failed",
                    f"Session health check failed: {status.message}",
                )
                if self.tracker is not None:
                    self.tracker.finish(
                        self.user_id,
                        status="failed",
                        error_message=status.message,
                    )
                return summary

            existing_ids = set(
                self.session.scalars(
                    select(Job.external_job_id).where(
                        Job.user_id == self.user_id,
                        Job.source == "linkedin",
                    )
                ).all()
            )
            effective_criteria = criteria.model_copy(
                update={
                    "exclude_external_ids": existing_ids | set(criteria.exclude_external_ids)
                }
            )
            self._emit(
                "info",
                "searching",
                f"Searching jobs for '{criteria.keywords}'"
                + (f" in '{criteria.location}'" if criteria.location else "")
                + "...",
            )
            postings = await self.engine.search_jobs(effective_criteria)
            summary.jobs_found = len(postings)
            scan_run.jobs_found = len(postings)
            self._progress(found=len(postings))
            self._emit(
                "info",
                "searching",
                f"Found {len(postings)} job postings",
            )

            evaluator = JobEvaluator(self.llm, min_match_score=self.min_match_score)
            filler = FormFiller(self.llm, dry_run=self.dry_run)
            policy = self.session.scalars(
                select(CompanyPolicy).where(CompanyPolicy.user_id == self.user_id)
            ).first()
            effective_pf_config = (
                self.pre_filter_config.model_copy(
                    update={"filter_mode": policy.filter_mode}
                )
                if policy is not None
                else self.pre_filter_config
            )
            company_qualifier = (
                CompanyQualifier(self.company_llm)
                if policy is not None
                and ((policy.whitelist_prompt or "").strip() or (policy.blacklist_prompt or "").strip())
                else None
            )

            for idx, posting in enumerate(postings, start=1):
                self._progress(processed=idx)
                existing = self.session.scalars(
                    select(Job).where(
                        Job.user_id == self.user_id,
                        Job.source == posting.source,
                        Job.external_job_id == posting.external_job_id,
                    )
                ).first()
                if existing is not None:
                    summary.jobs_skipped_duplicate += 1
                    self._inc_progress(duplicates=1)
                    continue

                summary.jobs_new += 1
                self._inc_progress(new_jobs=1)
                self._emit(
                    "info",
                    "fetching_detail",
                    f"[{idx}/{len(postings)}] Processing {posting.title} @ {posting.company}",
                    url=posting.url,
                    job_title=posting.title,
                    company=posting.company,
                )
                company_id: int | None = None
                comp_name_clean = posting.company.strip()
                if comp_name_clean:
                    comp_row = get_or_create_company(
                        self.session,
                        self.user_id,
                        comp_name_clean,
                        linkedin_url=posting.company_url or None,
                    )
                    company_id = comp_row.id

                apply_type = "easy_apply" if posting.is_easy_apply else "external"
                job = Job(
                    user_id=self.user_id,
                    company_id=company_id,
                    search_profile_id=search_profile_id,
                    source=posting.source,
                    external_job_id=posting.external_job_id,
                    title=posting.title,
                    company_name=posting.company,
                    location=posting.location,
                    url=posting.url,
                    apply_type=apply_type,
                    description=posting.description,
                    metadata_json=posting.raw_metadata,
                    status=JobStatus.DISCOVERED.value,
                )
                self.session.add(job)
                self.session.flush()

                if company_qualifier is not None and posting.company.strip():
                    existing_comp = self.session.scalars(
                        select(Company).where(
                            Company.user_id == self.user_id,
                            func.lower(Company.name) == posting.company.strip().lower(),
                        )
                    ).first()
                    already_decided = existing_comp is not None and (
                        existing_comp.is_blacklisted or existing_comp.is_whitelisted
                    )
                    if not already_decided:
                        self._emit(
                            "info",
                            "qualifying_company",
                            f"Qualifying company: {posting.company}",
                            url=posting.url,
                            job_title=posting.title,
                            company=posting.company,
                        )
                        await company_qualifier.qualify_company(
                            self.session,
                            posting.company,
                            f"{posting.title}\n{posting.location}\n{posting.description}",
                            policy=policy,
                            user_id=self.user_id,
                        )

                pf = pre_filter_job(
                    posting,
                    effective_pf_config,
                    session=self.session,
                    user_id=self.user_id,
                )
                if not pf.passed:
                    reason = "; ".join(pf.reasons)
                    self.session.add(
                        JobEvaluation(
                            user_id=self.user_id,
                            job_id=job.id,
                            passed_prefilter=False,
                            decision="filtered_out",
                            reasoning=reason,
                        )
                    )
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.OPEN,
                        reason=reason,
                        actor="pre_filter",
                    )
                    summary.pre_filtered_out += 1
                    self._emit(
                        "info",
                        "evaluating",
                        f"Pre-filtered out ({posting.title}): {reason}",
                        url=posting.url,
                        job_title=posting.title,
                        company=posting.company,
                    )
                    continue

                self._emit(
                    "info",
                    "evaluating",
                    f"Evaluating match with AI: {posting.title}",
                    url=posting.url,
                    job_title=posting.title,
                    company=posting.company,
                )
                eval_res, eval_row = await evaluator.evaluate_and_save(
                    self.session, job, canonical
                )
                if eval_res.match_score < self.min_match_score:
                    eval_row.decision = "low_match"
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.OPEN,
                        reason=f"Score {eval_res.match_score} < {self.min_match_score}",
                        actor="evaluator",
                    )
                    summary.evaluated_rejected += 1
                    self._inc_progress(low_match=1)
                    self._emit(
                        "info",
                        "evaluating",
                        f"Low match ({eval_res.match_score}% < {self.min_match_score}%): {posting.title}",
                        url=posting.url,
                        job_title=posting.title,
                        company=posting.company,
                    )
                    continue

                eval_row.decision = "match"
                self._inc_progress(recommended=1)
                self._emit(
                    "info",
                    "evaluating",
                    f"Matched ({eval_res.match_score}%): {posting.title}",
                    url=posting.url,
                    job_title=posting.title,
                    company=posting.company,
                )

                if apply_type == "external":
                    if self.registry.has_handler(job.source, "external"):
                        handler = self.registry.resolve(job.source, "external")
                        await handler.handle(job)
                    self.session.add(
                        Notification(
                            user_id=self.user_id,
                            job_id=job.id,
                            channel="console",
                            title=f"External Apply: {job.title}",
                            message=f"{job.company_name} — {job.url}",
                            is_sent=True,
                            sent_at=utcnow(),
                        )
                    )
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.OPEN,
                        reason="External apply notification created",
                        actor="orchestrator",
                    )
                    summary.notified_external += 1
                    continue

                # Easy Apply flow
                self._emit(
                    "info",
                    "inspecting_form",
                    f"Inspecting Easy Apply form: {posting.title}",
                    url=job.url,
                    job_title=job.title,
                    company=job.company_name,
                )
                try:
                    spec = await asyncio.wait_for(
                        self.engine.inspect_apply_flow(job.url),
                        timeout=60.0,
                    )
                except asyncio.TimeoutError:
                    self._emit(
                        "stall",
                        "inspecting_form",
                        f"Easy Apply form inspection timed out after 60s for {posting.title}; continuing.",
                        url=job.url,
                        job_title=job.title,
                        company=job.company_name,
                    )
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.OPEN,
                        reason="Easy Apply form inspection timed out after 60s",
                        actor="orchestrator",
                    )
                    continue

                if spec.already_applied:
                    job.application_source = ApplicationSource.ALREADY_APPLIED_EXTERNAL.value
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.APPLIED,
                        reason=spec.notes or "Already applied on LinkedIn",
                        actor="engine",
                    )
                    self._emit(
                        "info",
                        "inspecting_form",
                        f"Already applied on LinkedIn: {posting.title}",
                        url=job.url,
                        job_title=job.title,
                        company=job.company_name,
                    )
                    continue
                plan = await filler.fill_form(
                    spec,
                    canonical,
                    preferences_json=preferences_json,
                    resume_path=resume_pdf,
                    job_title=job.title,
                    job_description=job.description,
                )
                app_row = Application(
                    user_id=self.user_id,
                    job_id=job.id,
                    resume_version_id=resume_ver_id,
                    apply_channel=f"{job.source}_{job.apply_type}",
                    status="pending",
                    form_snapshot=plan.model_dump(mode="json"),
                    dry_run=self.dry_run,
                )
                self.session.add(app_row)
                self.session.flush()

                if plan.needs_human_input:
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.NEEDS_HUMAN_INPUT,
                        reason=f"Unanswered required fields: {plan.unanswered_fields}",
                        actor="form_filler",
                    )
                    summary.needs_human_input += 1
                    self._emit(
                        "warn",
                        "inspecting_form",
                        f"Needs human input ({len(plan.unanswered_fields)} fields): {posting.title}",
                        url=job.url,
                        job_title=job.title,
                        company=job.company_name,
                    )
                elif self.mode == "semi_auto":
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.OPEN,
                        reason="Form prepared; awaiting user approval",
                        actor="orchestrator",
                    )
                    summary.awaiting_approval += 1
                else:
                    transition_job_status(
                        self.session,
                        job,
                        JobStatus.APPLYING,
                        reason="Full-auto application dispatch",
                        actor="orchestrator",
                    )
                    apply_res = await self.engine.submit_easy_apply(job.url, plan.answers)
                    app_row.status = apply_res.status
                    app_row.dry_run = apply_res.dry_run
                    app_row.submitted_at = apply_res.submitted_at
                    if apply_res.status in ("submitted", "dry_run"):
                        job.application_source = "applied_by_app"
                        transition_job_status(
                            self.session,
                            job,
                            JobStatus.APPLIED,
                            reason=apply_res.message,
                            actor="orchestrator",
                        )
                        summary.applied += 1
                    else:
                        app_row.error_message = apply_res.message
                        transition_job_status(
                            self.session,
                            job,
                            JobStatus.FAILED,
                            reason=apply_res.message,
                            actor="orchestrator",
                        )
                        summary.failed += 1

            self._emit("info", "saving", "Saving scan results...")
            scan_run.jobs_new = summary.jobs_new
            scan_run.status = "completed"
            scan_run.finished_at = utcnow()
            self.session.commit()
            if self.tracker is not None:
                self.tracker.finish(
                    self.user_id,
                    status="completed",
                    message=(
                        f"Scan completed: {summary.jobs_found} found, "
                        f"{summary.jobs_new} new"
                    ),
                )
            return summary
        except Exception as exc:
            self._emit("error", "failed", f"Scan failed: {exc}")
            if self.tracker is not None:
                self.tracker.finish(
                    self.user_id,
                    status="failed",
                    error_message=str(exc),
                )
            raise
