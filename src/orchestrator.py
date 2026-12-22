"""End-to-end Phase 2 scan, evaluation, form-prep, and dispatch orchestrator."""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from src.apply.form_filler import FormFiller
from src.companies.qualifier import CompanyQualifier, get_or_create_company
from src.core.engine import JobSourceEngine
from src.core.models import FormAnswers, RawJobPosting, SearchCriteria
from src.core.text_utils import normalize_job_description, parse_posted_date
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
        session_factory: sessionmaker[Session] | None = None,
        ai_concurrency: int = 3,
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
        self.session_factory = session_factory
        self.ai_concurrency = max(1, ai_concurrency)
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

    def _ingest_posting(
        self,
        session: Session,
        posting: RawJobPosting,
        *,
        search_profile_id: int | None,
        seen_external_ids: set[str],
        commit: bool = True,
    ) -> int | None:
        """Upsert Company and insert Job immediately; return job_id or None if duplicate."""
        if posting.external_job_id in seen_external_ids:
            return None
        existing = session.scalars(
            select(Job).where(
                Job.user_id == self.user_id,
                Job.source == posting.source,
                Job.external_job_id == posting.external_job_id,
            )
        ).first()
        if existing is not None:
            seen_external_ids.add(posting.external_job_id)
            return None

        seen_external_ids.add(posting.external_job_id)
        company_id: int | None = None
        comp_name_clean = posting.company.strip()
        if comp_name_clean:
            comp_row = get_or_create_company(
                session,
                self.user_id,
                comp_name_clean,
                linkedin_url=posting.company_url or None,
                logo_url=posting.company_logo_url or None,
            )
            company_id = comp_row.id

        apply_type = "easy_apply" if posting.is_easy_apply else "external"
        already_applied = bool((posting.raw_metadata or {}).get("already_applied"))
        metadata = dict(posting.raw_metadata or {})
        if posting.posted_at:
            metadata["posted_at_raw"] = posting.posted_at
            parsed_date = parse_posted_date(posting.posted_at)
            if parsed_date:
                metadata["posted_date"] = parsed_date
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
            description=normalize_job_description(posting.description),
            metadata_json=metadata,
            status=JobStatus.DISCOVERED.value,
        )
        session.add(job)
        session.flush()
        if already_applied:
            job.application_source = ApplicationSource.ALREADY_APPLIED_EXTERNAL.value
            transition_job_status(
                session,
                job,
                JobStatus.APPLIED,
                reason="Already applied on LinkedIn",
                actor="orchestrator",
            )
        else:
            transition_job_status(
                session,
                job,
                JobStatus.OPEN,
                reason="Job discovered",
                actor="orchestrator",
            )
        job_id = job.id
        if commit:
            session.commit()
        return job_id

    async def _score_job(
        self,
        session: Session,
        job_id: int,
        posting: RawJobPosting,
        *,
        canonical: CanonicalResume,
        evaluator: JobEvaluator,
        effective_pf_config: PreFilterConfig,
        company_qualifier: CompanyQualifier | None,
        policy: CompanyPolicy | None,
        company_locks: dict[str, asyncio.Lock],
        summary: ScanSummary,
        commit: bool = True,
    ) -> int | None:
        """Qualify company (with per-company lock), pre-filter, and AI-score one job.

        Returns ``job_id`` if the job is a recommended ``easy_apply`` candidate for
        ``full_auto`` execution, else ``None``.
        """
        job = session.get(Job, job_id)
        if job is None:
            return None

        if company_qualifier is not None and posting.company.strip():
            comp_key = posting.company.strip().lower()
            lock = company_locks.setdefault(comp_key, asyncio.Lock())
            async with lock:
                existing_comp = session.scalars(
                    select(Company).where(
                        Company.user_id == self.user_id,
                        func.lower(Company.name) == comp_key,
                    )
                ).first()
                already_decided = existing_comp is not None and (
                    existing_comp.is_blacklisted
                    or existing_comp.is_whitelisted
                    or existing_comp.ai_score is not None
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
                        session,
                        posting.company,
                        f"{posting.title}\n{posting.location}\n{posting.description}",
                        policy=policy,
                        user_id=self.user_id,
                    )
                    if commit:
                        session.commit()

        pf = pre_filter_job(
            posting,
            effective_pf_config,
            session=session,
            user_id=self.user_id,
        )
        if not pf.passed:
            reason = "; ".join(pf.reasons)
            session.add(
                JobEvaluation(
                    user_id=self.user_id,
                    job_id=job.id,
                    passed_prefilter=False,
                    decision="filtered_out",
                    reasoning=reason,
                )
            )
            summary.pre_filtered_out += 1
            if commit:
                session.commit()
            self._emit(
                "info",
                "evaluating",
                f"Pre-filtered out ({posting.title}): {reason}",
                url=posting.url,
                job_title=posting.title,
                company=posting.company,
            )
            return None

        self._emit(
            "info",
            "evaluating",
            f"Evaluating match with AI: {posting.title}",
            url=posting.url,
            job_title=posting.title,
            company=posting.company,
        )
        eval_res, eval_row = await evaluator.evaluate_and_save(
            session, job, canonical
        )
        if eval_res.match_score < self.min_match_score:
            eval_row.decision = "low_match"
            summary.evaluated_rejected += 1
            self._inc_progress(low_match=1)
            if commit:
                session.commit()
            self._emit(
                "info",
                "evaluating",
                f"Low match ({eval_res.match_score}% < {self.min_match_score}%): {posting.title}",
                url=posting.url,
                job_title=posting.title,
                company=posting.company,
            )
            return None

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

        if job.status == JobStatus.APPLIED.value:
            if commit:
                session.commit()
            return None

        if job.apply_type == "external":
            if self.registry.has_handler(job.source, "external"):
                handler = self.registry.resolve(job.source, "external")
                await handler.handle(job)
            session.add(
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
            summary.notified_external += 1
            if commit:
                session.commit()
            return None

        if commit:
            session.commit()
        if self.mode == "semi_auto":
            summary.awaiting_approval += 1
            return None
        return job.id

    async def apply_job_batch(
        self,
        job_ids: list[int],
        *,
        preferences_json: dict[str, Any] | None = None,
        session: Session | None = None,
    ) -> dict[str, int]:
        """Pipeline 3: Reusable serial Easy Apply runner for a list of job IDs."""
        canonical, resume_ver_id, resume_pdf = self._load_confirmed_profile()
        filler = FormFiller(self.llm, dry_run=self.dry_run)
        counts = {"applied": 0, "needs_human_input": 0, "failed": 0, "already_applied": 0}

        def _open_session() -> tuple[Session, bool]:
            if session is not None:
                return session, False
            if self.session_factory is not None:
                return self.session_factory(), True
            return self.session, False

        for jid in job_ids:
            if self.tracker is not None and self.tracker.is_cancelled(self.user_id):
                break
            work_session, owns_session = _open_session()
            try:
                job = work_session.get(Job, jid)
                if job is None or job.user_id != self.user_id:
                    continue
                self._emit(
                    "info",
                    "inspecting_form",
                    f"Inspecting Easy Apply form: {job.title}",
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
                        f"Easy Apply form inspection timed out after 60s for {job.title}; continuing.",
                        url=job.url,
                        job_title=job.title,
                        company=job.company_name,
                    )
                    if job.status != JobStatus.OPEN.value:
                        transition_job_status(
                            work_session,
                            job,
                            JobStatus.OPEN,
                            reason="Easy Apply form inspection timed out after 60s",
                            actor="orchestrator",
                        )
                        if owns_session:
                            work_session.commit()
                    continue

                if spec.already_applied:
                    job.application_source = (
                        ApplicationSource.ALREADY_APPLIED_EXTERNAL.value
                    )
                    transition_job_status(
                        work_session,
                        job,
                        JobStatus.APPLIED,
                        reason=spec.notes or "Already applied on LinkedIn",
                        actor="engine",
                    )
                    counts["already_applied"] += 1
                    if owns_session:
                        work_session.commit()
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
                work_session.add(app_row)
                work_session.flush()

                if plan.needs_human_input:
                    transition_job_status(
                        work_session,
                        job,
                        JobStatus.NEEDS_HUMAN_INPUT,
                        reason=f"Unanswered required fields: {plan.unanswered_fields}",
                        actor="form_filler",
                    )
                    counts["needs_human_input"] += 1
                    self._emit(
                        "warn",
                        "inspecting_form",
                        f"Needs human input ({len(plan.unanswered_fields)} fields): {job.title}",
                        url=job.url,
                        job_title=job.title,
                        company=job.company_name,
                    )
                else:
                    transition_job_status(
                        work_session,
                        job,
                        JobStatus.APPLYING,
                        reason="Full-auto application dispatch",
                        actor="orchestrator",
                    )
                    apply_res = await self.engine.submit_easy_apply(
                        job.url, plan.answers
                    )
                    app_row.status = apply_res.status
                    app_row.dry_run = apply_res.dry_run
                    app_row.submitted_at = apply_res.submitted_at
                    if apply_res.status in ("submitted", "dry_run"):
                        job.application_source = "applied_by_app"
                        transition_job_status(
                            work_session,
                            job,
                            JobStatus.APPLIED,
                            reason=apply_res.message,
                            actor="orchestrator",
                        )
                        counts["applied"] += 1
                    else:
                        app_row.error_message = apply_res.message
                        transition_job_status(
                            work_session,
                            job,
                            JobStatus.FAILED,
                            reason=apply_res.message,
                            actor="orchestrator",
                        )
                        counts["failed"] += 1
                if owns_session:
                    work_session.commit()
            finally:
                if owns_session:
                    work_session.close()

        return counts

    async def run_scan(
        self,
        criteria: SearchCriteria,
        *,
        search_profile_id: int | None = None,
        preferences_json: dict[str, Any] | None = None,
    ) -> ScanSummary:
        """Execute one full 3-pipeline scan & evaluation run."""
        canonical, _resume_ver_id, _resume_pdf = self._load_confirmed_profile()

        scan_run = ScanRun(
            user_id=self.user_id,
            search_profile_id=search_profile_id,
            source="linkedin",
            status="running",
        )
        self.session.add(scan_run)
        self.session.flush()
        scan_run_id = scan_run.id
        if self.session_factory is not None:
            self.session.commit()

        if self.tracker is not None:
            if not self.tracker.is_running(self.user_id):
                self.tracker.start_run(
                    self.user_id,
                    run_id=scan_run_id,
                    step="Checking browser session...",
                )
            else:
                self.tracker.set_run_id(self.user_id, scan_run_id)

        summary = ScanSummary(scan_run_id=scan_run_id, healthy=True, dry_run=self.dry_run)

        try:
            self._emit("info", "starting", "Checking LinkedIn session health...")
            status = await self.engine.health_check()
            if not status.healthy or status.requires_captcha:
                scan_run_row = self.session.get(ScanRun, scan_run_id) or scan_run
                scan_run_row.status = "failed"
                scan_run_row.error_message = status.message
                scan_run_row.finished_at = utcnow()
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

            evaluator = JobEvaluator(self.llm, min_match_score=self.min_match_score)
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
            company_locks: dict[str, asyncio.Lock] = {}
            full_auto_job_ids: list[int] = []
            seen_external_ids: set[str] = set(existing_ids)

            self._emit(
                "info",
                "searching",
                f"Searching jobs for '{criteria.keywords}'"
                + (f" in '{criteria.location}'" if criteria.location else "")
                + "...",
            )

            search_sig = inspect.signature(self.engine.search_jobs).parameters
            supports_streaming_kwargs = (
                "on_job_found" in search_sig and "should_stop" in search_sig
            )
            supports_stream_setter = hasattr(self.engine, "set_stream_callbacks")
            should_stop_cb = lambda: bool(
                self.tracker and self.tracker.is_cancelled(self.user_id)
            )

            if self.session_factory is not None:
                queue: asyncio.Queue[tuple[int, RawJobPosting] | None] = asyncio.Queue()
                sem = asyncio.Semaphore(self.ai_concurrency)
                ingest_lock = asyncio.Lock()
                streamed_count = 0

                async def _on_job_found(posting: RawJobPosting) -> None:
                    nonlocal streamed_count
                    streamed_count += 1
                    self._progress(found=streamed_count)
                    async with ingest_lock:
                        with self.session_factory() as prod_session:
                            job_id = self._ingest_posting(
                                prod_session,
                                posting,
                                search_profile_id=search_profile_id,
                                seen_external_ids=seen_external_ids,
                                commit=True,
                            )
                    if job_id is None:
                        summary.jobs_skipped_duplicate += 1
                        self._inc_progress(duplicates=1)
                        return
                    summary.jobs_new += 1
                    self._inc_progress(new_jobs=1, ai_pending=1)
                    self._emit(
                        "info",
                        "fetching_detail",
                        f"Discovered {posting.title} @ {posting.company}",
                        url=posting.url,
                        job_title=posting.title,
                        company=posting.company,
                    )
                    await queue.put((job_id, posting))

                async def _ai_worker() -> None:
                    while True:
                        item = await queue.get()
                        if item is None:
                            queue.task_done()
                            break
                        job_id, posting = item
                        try:
                            async with sem:
                                with self.session_factory() as w_session:
                                    w_policy = w_session.scalars(
                                        select(CompanyPolicy).where(
                                            CompanyPolicy.user_id == self.user_id
                                        )
                                    ).first()
                                    fa_id = await self._score_job(
                                        w_session,
                                        job_id,
                                        posting,
                                        canonical=canonical,
                                        evaluator=evaluator,
                                        effective_pf_config=effective_pf_config,
                                        company_qualifier=company_qualifier,
                                        policy=w_policy,
                                        company_locks=company_locks,
                                        summary=summary,
                                        commit=True,
                                    )
                                    if fa_id is not None:
                                        full_auto_job_ids.append(fa_id)
                        except Exception as worker_exc:
                            logger.exception(
                                "AI worker error for job_id=%s: %s", job_id, worker_exc
                            )
                            self._emit(
                                "error",
                                "evaluating",
                                f"AI scoring error for {posting.title}: {worker_exc}",
                                url=posting.url,
                                job_title=posting.title,
                                company=posting.company,
                            )
                        finally:
                            self._inc_progress(ai_pending=-1, ai_completed=1, processed=1)
                            queue.task_done()

                workers = [
                    asyncio.create_task(_ai_worker())
                    for _ in range(self.ai_concurrency)
                ]
                try:
                    if supports_stream_setter:
                        self.engine.set_stream_callbacks(
                            on_job_found=_on_job_found,
                            should_stop=should_stop_cb,
                        )
                        postings = await self.engine.search_jobs(effective_criteria)
                        summary.jobs_found = max(len(postings), streamed_count)
                    elif supports_streaming_kwargs:
                        postings = await self.engine.search_jobs(
                            effective_criteria,
                            on_job_found=_on_job_found,
                            should_stop=should_stop_cb,
                        )
                        summary.jobs_found = max(len(postings), streamed_count)
                    else:
                        postings = await self.engine.search_jobs(effective_criteria)
                        summary.jobs_found = len(postings)
                        self._progress(found=len(postings))
                        for posting in postings:
                            if should_stop_cb():
                                break
                            await _on_job_found(posting)
                finally:
                    if supports_stream_setter:
                        self.engine.set_stream_callbacks(
                            on_job_found=None, should_stop=None
                        )
                    for _ in range(self.ai_concurrency):
                        await queue.put(None)
                    await asyncio.gather(*workers)
            else:
                # Single-session deterministic path (used by in-memory SQLite unit tests)
                if supports_stream_setter:
                    self.engine.set_stream_callbacks(should_stop=should_stop_cb)
                try:
                    if supports_streaming_kwargs:
                        postings = await self.engine.search_jobs(
                            effective_criteria,
                            should_stop=should_stop_cb,
                        )
                    else:
                        postings = await self.engine.search_jobs(effective_criteria)
                finally:
                    if supports_stream_setter:
                        self.engine.set_stream_callbacks(
                            on_job_found=None, should_stop=None
                        )

                summary.jobs_found = len(postings)
                self._progress(found=len(postings))
                self._emit(
                    "info",
                    "searching",
                    f"Found {len(postings)} job postings",
                )
                for idx, posting in enumerate(postings, start=1):
                    if self.tracker and self.tracker.is_cancelled(self.user_id):
                        break
                    self._progress(processed=idx)
                    job_id = self._ingest_posting(
                        self.session,
                        posting,
                        search_profile_id=search_profile_id,
                        seen_external_ids=seen_external_ids,
                        commit=False,
                    )
                    if job_id is None:
                        summary.jobs_skipped_duplicate += 1
                        self._inc_progress(duplicates=1)
                        continue
                    summary.jobs_new += 1
                    self._inc_progress(new_jobs=1, ai_pending=1)
                    self._emit(
                        "info",
                        "fetching_detail",
                        f"[{idx}/{len(postings)}] Processing {posting.title} @ {posting.company}",
                        url=posting.url,
                        job_title=posting.title,
                        company=posting.company,
                    )
                    fa_id = await self._score_job(
                        self.session,
                        job_id,
                        posting,
                        canonical=canonical,
                        evaluator=evaluator,
                        effective_pf_config=effective_pf_config,
                        company_qualifier=company_qualifier,
                        policy=policy,
                        company_locks=company_locks,
                        summary=summary,
                        commit=False,
                    )
                    self._inc_progress(ai_pending=-1, ai_completed=1)
                    if fa_id is not None:
                        full_auto_job_ids.append(fa_id)

            cancelled = bool(
                self.tracker is not None and self.tracker.is_cancelled(self.user_id)
            )
            if (
                not cancelled
                and self.mode == "full_auto"
                and full_auto_job_ids
            ):
                batch_counts = await self.apply_job_batch(
                    full_auto_job_ids,
                    preferences_json=preferences_json,
                    session=self.session if self.session_factory is None else None,
                )
                summary.applied += batch_counts["applied"]
                summary.needs_human_input += batch_counts["needs_human_input"]
                summary.failed += batch_counts["failed"]

            self._emit("info", "saving", "Saving scan results...")
            scan_run_row = self.session.get(ScanRun, scan_run_id) or scan_run
            scan_run_row.jobs_found = summary.jobs_found
            scan_run_row.jobs_new = summary.jobs_new
            scan_run_row.status = "cancelled" if cancelled else "completed"
            scan_run_row.finished_at = utcnow()
            self.session.commit()
            if self.tracker is not None:
                if cancelled:
                    self.tracker.finish(
                        self.user_id,
                        status="cancelled",
                        message=(
                            f"Scan cancelled: {summary.jobs_found} found, "
                            f"{summary.jobs_new} new saved"
                        ),
                    )
                else:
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
