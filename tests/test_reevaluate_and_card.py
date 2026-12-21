"""Tests for job description exposure, skills serialization, and re-evaluate endpoints."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
import pytest

from src.companies.qualifier import CompanyQualificationResult
from src.db.base import Base
from src.db.models import CandidateProfile, Company, CompanyPolicy, Job, JobEvaluation
from src.db.session import create_db_engine, get_session_factory
from src.matching.evaluator import EvaluationResult
from src.resume.schemas import CanonicalResume
from src.web.app import create_app, get_db_session, get_llm_dep
from src.workflow.state_machine import JobStatus


class _StubReevalLLM:
    """Deterministic stub LLM that handles both job evaluation and company qualification."""

    def __init__(self) -> None:
        self.job_eval_calls = 0
        self.company_calls = 0
        self.translate_calls = 0

    async def generate_text(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> str:
        self.translate_calls += 1
        return (
            "Pozisyon Özeti:\n\n\n"
            "• Modern web servisleri geliştirin\n\n"
            "▪ SQL sorgularını optimize edin"
        )

    async def generate_json(
        self,
        prompt: str,
        schema: type[Any],
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ) -> Any:
        if schema is EvaluationResult:
            self.job_eval_calls += 1
            return EvaluationResult(
                match_score=91,
                reasoning="Updated strong Python and analytics alignment.",
                matched_skills=["Python", "SQL"],
                missing_skills=["Kubernetes"],
                recommended_action="apply",
            )
        if schema is CompanyQualificationResult:
            self.company_calls += 1
            return CompanyQualificationResult(
                decision="whitelist",
                confidence=88,
                company_score=94,
                reasoning="Global product company matching whitelist criteria.",
                extracted_profile={
                    "industry": "Software & Cloud",
                },
            )
        raise AssertionError(f"Unexpected schema: {schema}")


def _make_client_and_db(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, _StubReevalLLM, Any]:
    db_path = tmp_path / "reeval.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = get_session_factory(engine)
    app = create_app()
    stub_llm = _StubReevalLLM()

    def _override_db() -> Any:
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_llm_dep] = lambda: stub_llm
    client = TestClient(app)
    return client, stub_llm, session_factory


def _seed_confirmed_profile(session: Any, user_id: str = "default_user") -> None:
    resume = CanonicalResume(
        full_name="Test Candidate",
        email="candidate@example.com",
        location="Istanbul",
        years_of_experience=5.0,
        summary="Senior data and Python engineer.",
        skills=["Python", "SQL", "FastAPI"],
    )
    session.add(
        CandidateProfile(
            user_id=user_id,
            is_confirmed=True,
            parsed_resume_json=resume.model_dump(mode="json"),
        )
    )


def test_list_jobs_exposes_description_and_skills(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    with session_factory() as session:
        comp = Company(
            user_id="default_user",
            name="Acme Tech",
            list_status="neutral",
            enrichment_status="completed",
            company_profile_json={"company_size": "201-500", "locations": ["Istanbul"]},
        )
        session.add(comp)
        session.flush()
        job = Job(
            user_id="default_user",
            company_id=comp.id,
            source="linkedin",
            external_job_id="1001",
            title="Senior Python Developer",
            company_name="Acme Tech",
            location="Istanbul",
            description="Full role details:\n- Build APIs\n- Optimize SQL queries",
            url="https://www.linkedin.com/jobs/view/1001/",
            apply_type="easy_apply",
            status=JobStatus.OPEN.value,
        )
        session.add(job)
        session.flush()
        session.add(
            JobEvaluation(
                user_id="default_user",
                job_id=job.id,
                score=75.0,
                passed_prefilter=True,
                decision="match",
                reasoning="Good backend fit.",
                details_json={
                    "matched_skills": ["Python", "FastAPI"],
                    "missing_skills": ["Go"],
                    "recommended_action": "apply",
                },
            )
        )
        session.commit()

    resp = client.get("/api/jobs")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["count"] == 1
    item = payload["jobs"][0]
    assert "Build APIs" in item["description"]
    assert item["matched_skills"] == ["Python", "FastAPI"]
    assert item["missing_skills"] == ["Go"]
    assert item["recommended_action"] == "apply"


def test_reevaluate_single_job_company_and_both_preserves_profile(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    with session_factory() as session:
        session.add(
            CompanyPolicy(
                user_id="default_user",
                filter_mode="auto_qualify",
                whitelist_prompt="Global tech or product companies.",
                blacklist_prompt="Gambling or crypto scams.",
                auto_add=True,
            )
        )
        comp = Company(
            user_id="default_user",
            name="Bupa Türkiye",
            list_status="neutral",
            enrichment_status="completed",
            company_profile_json={
                "company_size": "1001-5000",
                "locations": ["Istanbul"],
                "about": "Healthcare & insurance leader.",
            },
        )
        session.add(comp)
        session.flush()
        job = Job(
            user_id="default_user",
            company_id=comp.id,
            source="linkedin",
            external_job_id="2002",
            title="Growth Engineer",
            company_name="Bupa Türkiye",
            location="Istanbul",
            description="Own acquisition funnels using Python and SQL.",
            url="https://www.linkedin.com/jobs/view/2002/",
            apply_type="easy_apply",
            status=JobStatus.OPEN.value,
        )
        session.add(job)
        session.flush()
        job_id = job.id
        session.commit()

    # Without CV: scope="company" must succeed, scope="job" must return 422
    r_comp_only = client.post(
        f"/api/jobs/{job_id}/reevaluate", json={"scope": "company"}
    )
    assert r_comp_only.status_code == 200
    comp_data = r_comp_only.json()["job"]["company"]
    assert comp_data["ai_score"] == 94
    assert comp_data["ai_confidence"] == 88
    assert comp_data["list_status"] == "whitelist"
    # Existing LinkedIn fields preserved alongside newly extracted industry
    assert comp_data["company_profile_json"]["company_size"] == "1001-5000"
    assert comp_data["company_profile_json"]["about"] == "Healthcare & insurance leader."
    assert comp_data["company_profile_json"]["industry"] == "Software & Cloud"
    assert llm.company_calls == 1
    assert llm.job_eval_calls == 0

    r_job_no_cv = client.post(f"/api/jobs/{job_id}/reevaluate", json={"scope": "job"})
    assert r_job_no_cv.status_code == 422

    # Seed confirmed CV, then re-evaluate job & both
    with session_factory() as session:
        _seed_confirmed_profile(session)
        session.commit()

    r_both = client.post(
        f"/api/jobs/{job_id}/reevaluate", json={"scope": "both", "min_score": 70}
    )
    assert r_both.status_code == 200
    updated = r_both.json()["job"]
    assert updated["score"] == 91.0
    assert updated["eval_decision"] == "match"
    assert updated["matched_skills"] == ["Python", "SQL"]
    assert updated["missing_skills"] == ["Kubernetes"]
    assert llm.company_calls == 2
    assert llm.job_eval_calls == 1


def test_reevaluate_batch_deduplicates_company_calls(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    with session_factory() as session:
        _seed_confirmed_profile(session)
        session.add(
            CompanyPolicy(
                user_id="default_user",
                filter_mode="auto_qualify",
                whitelist_prompt="Tech product companies.",
                blacklist_prompt="",
                auto_add=True,
            )
        )
        j1 = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="3001",
            title="Data Analyst",
            company_name="Trendyol Group",
            location="Istanbul",
            description="SQL and Python analytics.",
            url="https://www.linkedin.com/jobs/view/3001/",
            apply_type="easy_apply",
            status=JobStatus.OPEN.value,
        )
        j2 = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="3002",
            title="Growth Analyst",
            company_name="trendyol group",
            location="Istanbul",
            description="Growth experiments and BI.",
            url="https://www.linkedin.com/jobs/view/3002/",
            apply_type="external",
            status=JobStatus.OPEN.value,
        )
        session.add_all([j1, j2])
        session.flush()
        ids = [j1.id, j2.id]
        session.commit()

    resp = client.post(
        "/api/jobs/reevaluate-batch",
        json={"scope": "both", "job_ids": ids, "min_score": 60},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 2
    assert body["failed"] == 0
    # Company qualification ran only ONCE for both jobs sharing the same company
    assert llm.company_calls == 1
    assert llm.job_eval_calls == 2
    assert all(j["score"] == 91.0 for j in body["jobs"])
    assert all(j["company"]["ai_score"] == 94 for j in body["jobs"])


def test_normalize_job_description_cleans_spacing_and_bullets() -> None:
    from src.core.text_utils import normalize_job_description

    raw = (
        "  About   the role:\u00a0\r\n\r\n\r\n\r\n"
        "First paragraph.\u200b   \n\n\n"
        "Responsibilities:\n\n"
        "• Build APIs\n\n"
        "▪ Optimize SQL\n\n"
        "* Mentor juniors\n\n\n"
        "End note.   "
    )
    cleaned = normalize_job_description(raw)
    assert cleaned == (
        "About the role:\n\n"
        "First paragraph.\n\n"
        "Responsibilities:\n\n"
        "- Build APIs\n"
        "- Optimize SQL\n"
        "- Mentor juniors\n\n"
        "End note."
    )


def test_detect_text_language_and_translator_feature() -> None:
    from src.core.text_utils import detect_text_language
    from src.llm.factory import TASK_ALIASES
    from src.llm.settings_store import AI_FEATURE_PIPELINE_ORDER

    assert "translator" in AI_FEATURE_PIPELINE_ORDER
    assert TASK_ALIASES["translate"] == "translator"
    assert TASK_ALIASES["translator"] == "translator"

    tr_text = (
        "Pozisyon Özeti: Ekibimiz ile birlikte çalışacak deneyimli veri analisti aranmaktadır. "
        "SQL ve Python bilgisi tercih sebebidir."
    )
    en_text = (
        "About the role: We are looking for a strong engineer with experience in Python and SQL. "
        "Responsibilities include working with our team."
    )
    assert detect_text_language(tr_text) == "tr"
    assert detect_text_language(en_text) == "en"
    assert detect_text_language("Short") is None
    assert detect_text_language("") is None


def test_translate_job_description_caches_in_metadata(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    with session_factory() as session:
        job = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="4001",
            title="Backend Engineer",
            company_name="Global Corp",
            location="Remote",
            description=(
                "About the role: We are looking for a Backend Engineer with Python experience. "
                "Responsibilities include building APIs and working with our team."
            ),
            url="https://www.linkedin.com/jobs/view/4001/",
            apply_type="easy_apply",
            status=JobStatus.OPEN.value,
        )
        session.add(job)
        session.flush()
        job_id = job.id
        session.commit()

    # Check GET /api/jobs exposes detected language and empty translations
    list_resp = client.get("/api/jobs")
    assert list_resp.status_code == 200
    listed_job = list_resp.json()["jobs"][0]
    assert listed_job["description_lang"] == "en"
    assert listed_job["translations"] == {}

    # First translate invokes LLM and caches normalized result
    r1 = client.post(f"/api/jobs/{job_id}/translate", json={"target_lang": "tr"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cached"] is False
    assert llm.translate_calls == 1
    assert "- Modern web servisleri geliştirin\n- SQL sorgularını optimize edin" in d1["translated_text"]
    assert d1["job"]["translations"]["tr"] == d1["translated_text"]

    # Second translate returns cached result with 0 extra LLM calls
    r2 = client.post(f"/api/jobs/{job_id}/translate", json={"target_lang": "tr"})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["cached"] is True
    assert d2["translated_text"] == d1["translated_text"]
    assert llm.translate_calls == 1


def test_parse_posted_date_and_api_days_since_posted(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timedelta, timezone

    from src.core.text_utils import parse_posted_date

    ref = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    assert parse_posted_date("2026-12-18T08:00:00Z", reference_dt=ref) == "2026-12-18"
    assert parse_posted_date("3 days ago", reference_dt=ref) == "2026-12-18"
    assert parse_posted_date("Reposted 1 day ago", reference_dt=ref) == "2026-12-20"
    assert parse_posted_date("2 weeks ago", reference_dt=ref) == "2026-12-07"
    assert parse_posted_date("5 hours ago", reference_dt=ref) == "2026-12-21"
    assert parse_posted_date("3 gün önce", reference_dt=ref) == "2026-12-18"
    assert parse_posted_date("2 hafta önce", reference_dt=ref) == "2026-12-07"
    assert parse_posted_date("dün", reference_dt=ref) == "2026-12-20"
    assert parse_posted_date("bugün", reference_dt=ref) == "2026-12-21"
    assert parse_posted_date("", reference_dt=ref) is None
    assert parse_posted_date("Unknown text", reference_dt=ref) is None

    client, _llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    four_days_ago = (datetime.now(timezone.utc).date() - timedelta(days=4)).isoformat()
    with session_factory() as session:
        session.add(
            Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="5001",
                title="Data Engineer",
                company_name="Acme",
                location="Istanbul",
                url="https://www.linkedin.com/jobs/view/5001/",
                apply_type="easy_apply",
                metadata_json={"posted_date": four_days_ago},
                status=JobStatus.OPEN.value,
            )
        )
        session.add(
            Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="5002",
                title="Product Analyst",
                company_name="Acme",
                location="Istanbul",
                url="https://www.linkedin.com/jobs/view/5002/",
                apply_type="easy_apply",
                metadata_json={"posted_at_raw": "1 day ago"},
                status=JobStatus.OPEN.value,
            )
        )
        session.commit()

    resp = client.get("/api/jobs")
    assert resp.status_code == 200
    by_ext = {j["external_job_id"]: j for j in resp.json()["jobs"]}
    assert by_ext["5001"]["posted_date"] == four_days_ago
    assert by_ext["5001"]["days_since_posted"] == 4
    assert by_ext["5002"]["days_since_posted"] == 1


def test_linkedin_resumes_store_and_sync_and_approve_modes(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.linkedin_resumes import load_linkedin_resumes, save_linkedin_resumes
    from src.web.app import get_engine_dep

    resumes_file = tmp_path / "linkedin_resumes.json"
    monkeypatch.setenv("JOBFLOW_LINKEDIN_RESUMES_PATH", str(resumes_file))

    save_linkedin_resumes(["Harun_EN.pdf", "harun_en.pdf", "Harun_TR.pdf"])
    loaded = load_linkedin_resumes()
    assert [r.name for r in loaded.resumes] == ["Harun_EN.pdf", "Harun_TR.pdf"]

    save_linkedin_resumes(["Harun_Growth.pdf"], merge=True)
    merged = load_linkedin_resumes()
    assert [r.name for r in merged.resumes] == [
        "Harun_Growth.pdf",
        "Harun_EN.pdf",
        "Harun_TR.pdf",
    ]

    class _StubEngine:
        async def fetch_linkedin_resumes(self) -> list[dict[str, str]]:
            return [
                {"name": "Growth_EN_2026.pdf", "uploaded_at": ""},
                {"name": "Data_TR_2026.pdf", "uploaded_at": ""},
            ]

        async def close(self) -> None:
            return None

    client, _llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    client.app.dependency_overrides[get_engine_dep] = lambda: _StubEngine()  # type: ignore[attr-defined]

    sync_resp = client.post("/api/linkedin/resumes/sync")
    assert sync_resp.status_code == 200
    assert sync_resp.json()["count"] == 2
    get_resp = client.get("/api/linkedin/resumes")
    assert get_resp.status_code == 200
    assert [r["name"] for r in get_resp.json()["resumes"]] == [
        "Growth_EN_2026.pdf",
        "Data_TR_2026.pdf",
    ]

    with session_factory() as session:
        j1 = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="6001",
            title="Growth Lead",
            company_name="Acme",
            location="Istanbul",
            url="https://www.linkedin.com/jobs/view/6001/",
            apply_type="easy_apply",
            status=JobStatus.OPEN.value,
        )
        j2 = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="6002",
            title="Data Lead",
            company_name="Acme",
            location="Istanbul",
            url="https://www.linkedin.com/jobs/view/6002/",
            apply_type="easy_apply",
            status=JobStatus.OPEN.value,
        )
        session.add_all([j1, j2])
        session.flush()
        j1_id, j2_id = j1.id, j2.id
        session.commit()

    # Default LinkedIn CV
    a1 = client.post(f"/api/jobs/{j1_id}/approve", json={"resume_source": "linkedin_default"})
    assert a1.status_code == 200
    assert a1.json()["resume_source"] == "linkedin_default"
    assert a1.json()["resume_version_id"] is None

    # Named LinkedIn CV validation & success
    a2_bad = client.post(f"/api/jobs/{j2_id}/approve", json={"resume_source": "linkedin_named"})
    assert a2_bad.status_code == 422
    a2_ok = client.post(
        f"/api/jobs/{j2_id}/approve",
        json={"resume_source": "linkedin_named", "linkedin_resume_name": "Data_TR_2026.pdf"},
    )
    assert a2_ok.status_code == 200
    assert a2_ok.json()["resume_source"] == "linkedin_named"
    assert a2_ok.json()["linkedin_resume_name"] == "Data_TR_2026.pdf"


def test_docx_preview_libreoffice_missing_is_localized(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    from src.db.models import ResumeVersion

    web_app = importlib.import_module("src.web.app")

    docx_file = tmp_path / "sample.docx"
    docx_file.write_bytes(b"PK\x03\x04fake-docx")
    monkeypatch.setattr(web_app, "convert_docx_to_pdf_bytes", lambda _b: None)

    client, _llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    with session_factory() as session:
        rv = ResumeVersion(
            user_id="default_user",
            name="Sample DOCX",
            pdf_path=None,
            source_file_path=str(docx_file),
        )
        session.add(rv)
        session.flush()
        rv_id = rv.id
        session.commit()

    r_tr = client.get(f"/api/cv/preview/{rv_id}", headers={"Accept-Language": "tr"})
    assert r_tr.status_code == 422
    assert "LibreOffice" in r_tr.json()["detail"]
    assert "Docker'sız" in r_tr.json()["detail"]

    r_en = client.get(f"/api/cv/preview/{rv_id}", headers={"Accept-Language": "en"})
    assert r_en.status_code == 422
    assert "LibreOffice" in r_en.json()["detail"]
    assert "non-Docker" in r_en.json()["detail"]


def test_mark_and_unmark_job_applied_toggle(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _llm, session_factory = _make_client_and_db(tmp_path, monkeypatch)
    with session_factory() as session:
        j_ext = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="9901",
            title="External Role",
            company_name="Acme",
            location="Istanbul",
            url="https://www.linkedin.com/jobs/view/9901/",
            apply_type="external",
            status=JobStatus.OPEN.value,
        )
        j_app = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="9902",
            title="App Applied Role",
            company_name="Acme",
            location="Istanbul",
            url="https://www.linkedin.com/jobs/view/9902/",
            apply_type="easy_apply",
            status=JobStatus.APPLIED.value,
            application_source="applied_by_app",
        )
        session.add_all([j_ext, j_app])
        session.flush()
        ext_id, app_id = j_ext.id, j_app.id
        session.commit()

    r_mark = client.post(f"/api/jobs/{ext_id}/mark-applied")
    assert r_mark.status_code == 200
    assert r_mark.json()["status"] == "APPLIED"
    assert r_mark.json()["application_source"] == "applied_by_user"

    r_unmark = client.post(f"/api/jobs/{ext_id}/unmark-applied")
    assert r_unmark.status_code == 200
    assert r_unmark.json()["status"] == "OPEN"
    assert r_unmark.json()["application_source"] == "not_applied"

    # Non-manual applied job must NOT be undone via unmark-applied
    r_forbidden = client.post(f"/api/jobs/{app_id}/unmark-applied")
    assert r_forbidden.status_code == 409






