"""Tests for AI Company Blacklist & Whitelist, CompanyPolicy, and Web APIs."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from src.companies import (
    CompanyQualificationResult,
    CompanyQualifier,
    CompanyScoreBreakdown,
    compute_company_score,
    load_whitelisted_companies,
    set_company_list_status,
)
from src.core.models import RawJobPosting
from src.db.base import Base
from src.db.models import Company, CompanyPolicy, Job, JobEvaluation
from src.db.session import create_db_engine, get_session_factory
from src.matching.pre_filter import PreFilterConfig, pre_filter_job
from src.web.app import create_app, get_db_session, get_llm_dep
from src.workflow.state_machine import JobStatus

T = TypeVar("T", bound=BaseModel)


class _MockCompanyLLM:
    """Mock LLMProvider returning deterministic CompanyQualificationResult."""

    model = "mock-company-llm"

    def __init__(self, decision_map: dict[str, str] | None = None) -> None:
        self.decision_map = decision_map or {}

    async def generate_text(
        self, prompt: str, *, system: str | None = None, temperature: float = 0.2
    ) -> str:
        return "ok"

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        decision = "neutral"
        for marker, val in self.decision_map.items():
            if marker.lower() in prompt.lower():
                decision = val
                break
        return schema.model_validate(
            {
                "decision": decision,
                "confidence": 90 if decision != "neutral" else 40,
                "reasoning": f"Evaluated as {decision}",
                "extracted_profile": {"company_type": "product", "work_model": "remote"},
            }
        )


@pytest.fixture()
def migrated_company_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Session:
    """Run `alembic upgrade head` on a temporary SQLite DB and yield a Session."""
    db_file = tmp_path / "company_policy.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session = get_session_factory(engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestCompanyMigrationAndQualifier:
    """Verify Alembic migration, CompanyQualifier, and pre_filter_job modes."""

    def test_alembic_creates_company_policies_and_company_columns(
        self, migrated_company_session: Session
    ) -> None:
        insp = inspect(migrated_company_session.bind)
        tables = set(insp.get_table_names())
        assert "company_policies" in tables

        company_cols = {col["name"] for col in insp.get_columns("companies")}
        assert {"is_whitelisted", "company_profile_json"}.issubset(company_cols)

    async def test_company_qualifier_whitelist_blacklist_neutral(
        self, migrated_company_session: Session
    ) -> None:
        policy = CompanyPolicy(
            user_id="default_user",
            filter_mode="auto_qualify",
            whitelist_prompt="Global product companies with remote work",
            blacklist_prompt="Outsourcing agencies",
            auto_add=True,
        )
        migrated_company_session.add(policy)
        migrated_company_session.commit()

        llm = _MockCompanyLLM(
            decision_map={
                "Acme Product": "whitelist",
                "Bad Agency": "blacklist",
                "Plain Corp": "neutral",
            }
        )
        qualifier = CompanyQualifier(llm, summary_lang="tr")

        res_w = await qualifier.qualify_company(
            migrated_company_session,
            "Acme Product",
            "Global SaaS product company",
            policy,
            commit=True,
        )
        assert res_w.decision == "whitelist"

        res_b = await qualifier.qualify_company(
            migrated_company_session,
            "Bad Agency",
            "Staffing and outsourcing agency",
            policy,
            commit=True,
        )
        assert res_b.decision == "blacklist"

        res_n = await qualifier.qualify_company(
            migrated_company_session,
            "Plain Corp",
            "Minimal info",
            policy,
            commit=True,
        )
        assert res_n.decision == "neutral"

        assert "acme product" in load_whitelisted_companies(migrated_company_session)
        plain_row = migrated_company_session.scalars(
            select(Company).where(Company.name == "Plain Corp")
        ).first()
        assert plain_row is not None
        assert plain_row.is_whitelisted is False
        assert plain_row.is_blacklisted is False
        assert plain_row.ai_score is not None
        assert 45 <= plain_row.ai_score <= 74
        assert plain_row.ai_confidence is not None
        assert plain_row.ai_score_breakdown_json is not None

    def test_pre_filter_across_filter_modes(
        self, migrated_company_session: Session
    ) -> None:
        migrated_company_session.add_all(
            [
                Company(user_id="default_user", name="WhiteCo", is_whitelisted=True),
                Company(user_id="default_user", name="BlackCo", is_blacklisted=True),
            ]
        )
        migrated_company_session.commit()

        white_job = RawJobPosting(
            external_job_id="1",
            title="Python Dev",
            company="WhiteCo",
            url="https://linkedin.com/jobs/view/1/",
        )
        black_job = RawJobPosting(
            external_job_id="2",
            title="Python Dev",
            company="BlackCo",
            url="https://linkedin.com/jobs/view/2/",
        )
        neutral_job = RawJobPosting(
            external_job_id="3",
            title="Python Dev",
            company="NeutralCo",
            url="https://linkedin.com/jobs/view/3/",
        )

        # blacklist_only: allows white & neutral, blocks black
        cfg_bl = PreFilterConfig(filter_mode="blacklist_only")
        assert pre_filter_job(white_job, cfg_bl, session=migrated_company_session).passed is True
        assert pre_filter_job(neutral_job, cfg_bl, session=migrated_company_session).passed is True
        assert pre_filter_job(black_job, cfg_bl, session=migrated_company_session).passed is False

        # whitelist_only: allows white, blocks neutral & black
        cfg_wl = PreFilterConfig(filter_mode="whitelist_only")
        assert pre_filter_job(white_job, cfg_wl, session=migrated_company_session).passed is True
        assert pre_filter_job(neutral_job, cfg_wl, session=migrated_company_session).passed is False
        assert pre_filter_job(black_job, cfg_wl, session=migrated_company_session).passed is False

        # auto_qualify: allows white & neutral, blocks black
        cfg_aq = PreFilterConfig(filter_mode="auto_qualify")
        assert pre_filter_job(white_job, cfg_aq, session=migrated_company_session).passed is True
        assert pre_filter_job(neutral_job, cfg_aq, session=migrated_company_session).passed is True
        assert pre_filter_job(black_job, cfg_aq, session=migrated_company_session).passed is False


class TestCompanyPolicyWebAPIs:
    """Verify /api/companies/* endpoints via FastAPI TestClient."""

    def test_policy_whitelist_patch_and_qualify_endpoints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "company_web.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)
        llm = _MockCompanyLLM(decision_map={"DreamSoft": "whitelist"})

        app = create_app()

        def _override_db():
            s = session_factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_llm_dep] = lambda: llm

        with TestClient(app) as client:
            # 1. GET & PUT /api/companies/policy
            pol_get = client.get("/api/companies/policy")
            assert pol_get.status_code == 200
            assert pol_get.json()["filter_mode"] == "blacklist_only"

            pol_put = client.put(
                "/api/companies/policy",
                json={
                    "filter_mode": "auto_qualify",
                    "whitelist_prompt": "Remote AI product companies",
                    "blacklist_prompt": "Bodyshop agencies",
                    "auto_add": True,
                },
            )
            assert pol_put.status_code == 200
            assert pol_put.json()["filter_mode"] == "auto_qualify"
            assert pol_put.json()["whitelist_prompt"] == "Remote AI product companies"

            # 2. POST /api/companies/whitelist & PATCH /api/companies/{id}
            wl_res = client.post(
                "/api/companies/whitelist",
                json={"name": "TrustedCo", "notes": "Great engineering"},
            )
            assert wl_res.status_code == 200
            cid = wl_res.json()["id"]
            assert wl_res.json()["is_whitelisted"] is True
            assert wl_res.json()["is_blacklisted"] is False

            patch_res = client.patch(
                f"/api/companies/{cid}",
                json={"is_whitelisted": False, "is_blacklisted": True, "notes": "Moved"},
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["is_blacklisted"] is True
            assert patch_res.json()["is_whitelisted"] is False

            # 3. POST /api/companies/qualify
            qual_res = client.post(
                "/api/companies/qualify",
                json={"company_name": "DreamSoft", "context_text": "Remote AI product startup"},
            )
            assert qual_res.status_code == 200
            assert qual_res.json()["decision"] == "whitelist"

            all_companies = client.get("/api/companies").json()["companies"]
            names = {c["name"] for c in all_companies}
            assert {"TrustedCo", "DreamSoft"}.issubset(names)

    def test_qualification_result_normalizes_nulls_and_clamps_confidence(self) -> None:
        res = CompanyQualificationResult.model_validate(
            {
                "decision": " Whitelist ",
                "confidence": 120,
                "reasoning": None,
                "extracted_profile": None,
            }
        )
        assert res.decision == "whitelist"
        assert res.confidence == 100
        assert res.reasoning == ""
        assert res.extracted_profile == {}

    def test_qualify_name_only_returns_used_config_and_rejects_blank_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = f"sqlite:///{(tmp_path / 'qual_name_only.db').as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))
        monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        llm = _MockCompanyLLM(decision_map={"Stripe": "whitelist"})
        llm.thinking_level = "low"
        llm.web_search = True
        app = create_app()

        def _db():
            s = factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _db
        app.dependency_overrides[get_llm_dep] = lambda: llm

        with TestClient(app) as client:
            client.put(
                "/api/companies/policy",
                json={"filter_mode": "auto_qualify", "whitelist_prompt": "Global fintech companies"},
            )
            res = client.post("/api/companies/qualify", json={"company_name": "Stripe"})
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["decision"] == "whitelist"
            assert "confidence" in body and "reasoning" in body and "extracted_profile" in body
            cfg = body["used_config"]
            assert cfg["model"] == "mock-company-llm"
            assert cfg["thinking_level"] == "low"
            assert cfg["web_search"] is True
            assert "provider" in cfg

            bad = client.post("/api/companies/qualify", json={"company_name": "   "})
            assert bad.status_code == 422, bad.text

    async def test_qualifier_uses_stored_company_profile_when_context_empty(
        self, migrated_company_session: Session
    ) -> None:
        migrated_company_session.add(
            Company(
                user_id="default_user",
                name="Acme Robotics",
                company_profile_json={"industry": "Robotics", "headquarters": "Zurich"},
            )
        )
        migrated_company_session.commit()

        seen_prompts: list[str] = []

        class _CapturingLLM(_MockCompanyLLM):
            async def generate_json(self, prompt: str, schema: type[T], *, system: str | None = None, temperature: float = 0.1) -> T:
                seen_prompts.append(prompt)
                return await super().generate_json(prompt, schema, system=system, temperature=temperature)

        policy = CompanyPolicy(
            user_id="default_user",
            filter_mode="auto_qualify",
            whitelist_prompt="Robotics and hardware companies",
        )
        qualifier = CompanyQualifier(_CapturingLLM())
        await qualifier.qualify_company(
            migrated_company_session, "Acme Robotics", context_text="", policy=policy
        )
        assert seen_prompts and "Robotics" in seen_prompts[0] and "Zurich" in seen_prompts[0]

    def test_compute_company_score_formulas_bands_and_fallback(self) -> None:
        bd = CompanyScoreBreakdown(whitelist_fit=90, blacklist_safety=80, profile_clarity=60)
        # Both prompts: round(0.50*90 + 0.35*80 + 0.15*60) = round(45+28+9) = 82
        s_both, info_both = compute_company_score(
            "whitelist", bd, has_whitelist_prompt=True, has_blacklist_prompt=True, confidence=85
        )
        assert s_both == 82 and info_both["formula"] == "wl_50_bl_35_clarity_15"

        # Blacklist-only: round(0.75*80 + 0.25*60) = 75 -> band-locked to neutral (45..74)
        s_bl, info_bl = compute_company_score(
            "neutral", bd, has_whitelist_prompt=False, has_blacklist_prompt=True
        )
        assert s_bl == 74 and info_bl["formula"] == "bl_75_clarity_25"

        # Whitelist-only: round(0.80*90 + 0.20*60) = 84
        s_wl, info_wl = compute_company_score(
            "whitelist", bd, has_whitelist_prompt=True, has_blacklist_prompt=False
        )
        assert s_wl == 84 and info_wl["formula"] == "wl_80_clarity_20"

        # Band locking: blacklist <= 44, whitelist >= 75
        s_b_lock, _ = compute_company_score(
            "blacklist",
            CompanyScoreBreakdown(whitelist_fit=99, blacklist_safety=99, profile_clarity=99),
            has_whitelist_prompt=True,
            has_blacklist_prompt=True,
        )
        assert s_b_lock == 44
        s_w_lock, _ = compute_company_score(
            "whitelist",
            CompanyScoreBreakdown(whitelist_fit=10, blacklist_safety=10, profile_clarity=10),
            has_whitelist_prompt=True,
            has_blacklist_prompt=True,
        )
        assert s_w_lock == 75

        # Fallback when sub-scores omitted
        s_fb, info_fb = compute_company_score(
            "whitelist",
            CompanyScoreBreakdown(),
            has_whitelist_prompt=True,
            has_blacklist_prompt=True,
            confidence=50,
        )
        assert 75 <= s_fb <= 100 and info_fb["formula"] == "band_default_fallback"

    def test_jobs_companies_and_qualify_expose_ai_scores(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = f"sqlite:///{(tmp_path / 'scores_api.db').as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))
        monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        with factory() as s:
            comp = Company(
                user_id="default_user",
                name="Stripe",
                is_whitelisted=True,
                ai_score=91,
                ai_confidence=95,
                ai_score_breakdown_json={"whitelist_fit": 94, "blacklist_safety": 96, "profile_clarity": 85},
            )
            s.add(comp)
            s.flush()
            job = Job(
                user_id="default_user",
                company_id=comp.id,
                source="linkedin",
                external_job_id="777",
                title="Staff Engineer",
                company_name="Stripe",
                url="https://linkedin.com/jobs/view/777/",
            )
            s.add(job)
            s.flush()
            s.add(JobEvaluation(job_id=job.id, score=84, reasoning="Great fit", decision="match"))
            s.commit()

        app = create_app()

        def _db():
            s = factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _db
        app.dependency_overrides[get_llm_dep] = lambda: _MockCompanyLLM(decision_map={"Stripe": "whitelist"})

        with TestClient(app) as client:
            # No prompts -> company_ai_enabled is False
            j1 = client.get("/api/jobs").json()
            assert j1["company_ai_enabled"] is False
            assert j1["jobs"][0]["company"]["ai_score"] == 91
            assert j1["jobs"][0]["company"]["ai_confidence"] == 95
            assert j1["jobs"][0]["company"]["ai_score_breakdown_json"]["whitelist_fit"] == 94

            # Add prompts -> company_ai_enabled is True
            client.put(
                "/api/companies/policy",
                json={"filter_mode": "auto_qualify", "whitelist_prompt": "Fintech product"},
            )
            j2 = client.get("/api/jobs").json()
            assert j2["company_ai_enabled"] is True

            comps = client.get("/api/companies").json()["companies"]
            assert comps[0]["ai_score"] == 91 and comps[0]["ai_confidence"] == 95

            qual = client.post("/api/companies/qualify", json={"company_name": "Stripe"}).json()
            assert "company_score" in qual and qual["company_score"] is not None
            assert "confidence" in qual and "score_breakdown" in qual

    def test_approve_low_match_job_and_enrichment_status_defaults_and_lifespan_recovery(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = f"sqlite:///{(tmp_path / 'low_match_recovery.db').as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")
        monkeypatch.setenv("DRY_RUN", "true")
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))
        monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        with factory() as s:
            # Stale enriching with profile -> completed; without profile -> failed; legacy pending without linkedin_url -> completed
            c_enrich_ok = Company(user_id="default_user", name="EnrichOk", enrichment_status="enriching", company_profile_json={"industry": "SaaS"})
            c_enrich_fail = Company(user_id="default_user", name="EnrichFail", enrichment_status="enriching", company_profile_json=None)
            c_legacy_pending = Company(user_id="default_user", name="LegacyPend", enrichment_status="pending", linkedin_url=None, company_profile_json={"industry": "AI"})
            job = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="888",
                title="Low Match Role",
                company_name="EnrichOk",
                url="https://linkedin.com/jobs/view/888/",
                status=JobStatus.OPEN.value,
            )
            s.add_all([c_enrich_ok, c_enrich_fail, c_legacy_pending, job])
            s.commit()
            job_id = job.id

        app = create_app()

        def _db():
            s = factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _db
        app.dependency_overrides[get_llm_dep] = lambda: _MockCompanyLLM(decision_map={"QualCo": "whitelist"})

        with TestClient(app) as client:
            # 1. Approve OPEN job in DRY_RUN -> 200 & stays OPEN (honest dry-run)
            app_res = client.post(f"/api/jobs/{job_id}/approve")
            assert app_res.status_code == 200, app_res.text
            assert app_res.json()["status"] == JobStatus.OPEN.value
            assert app_res.json()["dry_run"] is True

            # 2. Manual whitelist/blacklist & CompanyQualifier set enrichment_status == "completed"
            wl = client.post("/api/companies/whitelist", json={"name": "ManualWL"})
            bl = client.post("/api/companies/blacklist", json={"name": "ManualBL"})
            assert wl.status_code == 200 and bl.status_code == 200
            client.put("/api/companies/policy", json={"filter_mode": "auto_qualify", "whitelist_prompt": "Tech"})
            q = client.post("/api/companies/qualify", json={"company_name": "QualCo"})
            assert q.status_code == 200

            comps = {c["name"]: c for c in client.get("/api/companies").json()["companies"]}
            assert comps["EnrichOk"]["enrichment_status"] == "completed"
            assert comps["EnrichFail"]["enrichment_status"] == "failed"
            assert comps["LegacyPend"]["enrichment_status"] == "completed"
            assert comps["ManualWL"]["enrichment_status"] == "idle"
            assert comps["ManualBL"]["enrichment_status"] == "idle"
            assert comps["QualCo"]["enrichment_status"] == "completed"

    def test_set_company_list_status_mutually_exclusive_and_mark_applied_endpoint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        comp = Company(user_id="default_user", name="ToggleCo", is_whitelisted=True, is_blacklisted=True)
        set_company_list_status(comp, "whitelist")
        assert comp.list_status == "whitelist" and comp.is_whitelisted is True and comp.is_blacklisted is False
        set_company_list_status(comp, "blacklist")
        assert comp.list_status == "blacklist" and comp.is_whitelisted is False and comp.is_blacklisted is True
        set_company_list_status(comp, "neutral")
        assert comp.list_status == "neutral" and comp.is_whitelisted is False and comp.is_blacklisted is False

        db_url = f"sqlite:///{(tmp_path / 'mark_applied.db').as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))
        monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        with factory() as s:
            job = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="ext1",
                title="External Role",
                company_name="ToggleCo",
                url="https://linkedin.com/jobs/view/ext1/",
                apply_type="external",
                status=JobStatus.OPEN.value,
            )
            s.add(job)
            s.commit()
            job_id = job.id

        app = create_app()

        def _db():
            s = factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _db
        with TestClient(app) as client:
            res = client.post(f"/api/jobs/{job_id}/mark-applied")
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["status"] == JobStatus.APPLIED.value
            assert body["application_source"] == "applied_by_user"

    def test_whitelisted_company_with_no_blacklist_matches_note_passes_prefilter(
        self, migrated_company_session: Session
    ) -> None:
        comp = Company(
            user_id="default_user",
            name="Unilever",
            list_status="whitelist",
            is_whitelisted=True,
            is_blacklisted=False,
            ai_score=100,
            notes="Global corporate firm with no blacklist matches.",
        )
        migrated_company_session.add(comp)
        migrated_company_session.commit()

        posting = RawJobPosting(
            external_job_id="u-1",
            title="Digital Marketing Manager",
            company="Unilever",
            location="Istanbul",
            url="https://www.linkedin.com/jobs/view/u-1/",
            description="Great role",
        )
        pf = pre_filter_job(
            posting,
            PreFilterConfig(filter_mode="auto_qualify"),
            session=migrated_company_session,
            user_id="default_user",
        )
        assert pf.passed is True
        assert pf.reasons == []

    def test_get_or_create_company_deduplicates_turkish_unicode_case(
        self, migrated_company_session: Session
    ) -> None:
        from src.companies.qualifier import get_or_create_company

        c1 = get_or_create_company(
            migrated_company_session, "default_user", "Özak Global Holding"
        )
        c2 = get_or_create_company(
            migrated_company_session, "default_user", "Özak Global Holding"
        )
        c3 = get_or_create_company(
            migrated_company_session, "default_user", "özak global holding"
        )
        assert c1.id == c2.id == c3.id
        rows = migrated_company_session.scalars(
            select(Company).where(Company.user_id == "default_user")
        ).all()
        assert len(rows) == 1
