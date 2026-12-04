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

from src.companies import CompanyQualificationResult, CompanyQualifier, load_whitelisted_companies
from src.core.models import RawJobPosting
from src.db.base import Base
from src.db.models import Company, CompanyPolicy
from src.db.session import create_db_engine, get_session_factory
from src.matching.pre_filter import PreFilterConfig, pre_filter_job
from src.web.app import create_app, get_db_session, get_llm_dep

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
        assert plain_row is None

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
