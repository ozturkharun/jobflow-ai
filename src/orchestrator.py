"""End-to-end Phase 2 scan, evaluation, form-prep, and dispatch orchestrator."""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.apply.form_filler import FormFiller
from src.companies.qualifier import CompanyQualifier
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
from src.workflow.handlers import HandlerRegistry, create_default_registry
from src.workflow.state_machine import JobStatus, transition_job_status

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

        summary = ScanSummary(scan_run_id=scan_run.id, healthy=True, dry_run=self.dry_run)

        status = await self.engine.health_check()
        if not status.healthy or status.requires_captcha:
            scan_run.status = "failed"
            scan_run.error_message = status.message
            scan_run.finished_at = utcnow()
            self.session.commit()
            summary.healthy = False
            summary.error = status.message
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
        postings = await self.engine.search_jobs(effective_criteria)
        summary.jobs_found = len(postings)
        scan_run.jobs_found = len(postings)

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

        for posting in postings:
            existing = self.session.scalars(
                select(Job).where(
                    Job.user_id == self.user_id,
                    Job.source == posting.source,
                    Job.external_job_id == posting.external_job_id,
                )
            ).first()
            if existing is not None:
                summary.jobs_skipped_duplicate += 1
                continue

            summary.jobs_new += 1
            company_id: int | None = None
            comp_name_clean = posting.company.strip()
            if comp_name_clean:
                comp_row = self.session.scalars(
                    select(Company).where(
                        Company.user_id == self.user_id,
                        func.lower(Company.name) == comp_name_clean.lower(),
                    )
                ).first()
                if comp_row is None:
                    comp_row = Company(
                        user_id=self.user_id,
                        name=comp_name_clean,
                        linkedin_url=posting.company_url or None,
                        enrichment_status="pending",
                    )
                    self.session.add(comp_row)
                    self.session.flush()
                elif posting.company_url and not comp_row.linkedin_url:
                    comp_row.linkedin_url = posting.company_url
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
                        decision="prefiltered_out",
                        reasoning=reason,
                    )
                )
                transition_job_status(
                    self.session,
                    job,
                    JobStatus.PRE_FILTERED_OUT,
                    reason=reason,
                    actor="pre_filter",
                )
                summary.pre_filtered_out += 1
                continue

            eval_res, _ = await evaluator.evaluate_and_save(
                self.session, job, canonical
            )
            if eval_res.match_score < self.min_match_score:
                transition_job_status(
                    self.session,
                    job,
                    JobStatus.EVALUATED_REJECTED,
                    reason=f"Score {eval_res.match_score} < {self.min_match_score}",
                    actor="evaluator",
                )
                summary.evaluated_rejected += 1
                continue

            if apply_type == "external":
                transition_job_status(
                    self.session,
                    job,
                    JobStatus.NEEDS_EXTERNAL_APPLY,
                    reason="External application posting",
                    actor="orchestrator",
                )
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
                    JobStatus.NOTIFIED,
                    reason="External apply notification created",
                    actor="orchestrator",
                )
                summary.notified_external += 1
                continue

            # Easy Apply flow
            transition_job_status(
                self.session,
                job,
                JobStatus.PREPARING_FORM,
                reason="Inspecting Easy Apply modal",
                actor="orchestrator",
            )
            spec = await self.engine.inspect_apply_flow(job.url)
            if spec.already_applied:
                job.application_source = "already_applied_external"
                transition_job_status(
                    self.session,
                    job,
                    JobStatus.ALREADY_APPLIED,
                    reason=spec.notes or "Already applied on LinkedIn",
                    actor="engine",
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
                apply_channel="linkedin_easy_apply",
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
            elif self.mode == "semi_auto":
                transition_job_status(
                    self.session,
                    job,
                    JobStatus.AWAITING_APPROVAL,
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

        scan_run.jobs_new = summary.jobs_new
        scan_run.status = "completed"
        scan_run.finished_at = utcnow()
        self.session.commit()
        return summary
