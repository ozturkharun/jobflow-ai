"""End-to-end sample CV lifecycle tests (PDF, DOCX, TXT extraction -> upload -> confirm -> preview -> rename -> tailor -> delete)."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from src.db.base import Base
from src.db.models import Job
from src.db.session import create_db_engine, get_session_factory
from src.resume.parser import extract_resume_text
from src.storage import LocalStorageBackend
from src.web.app import create_app, get_db_session, get_llm_dep, get_storage_dep
from src.workflow.state_machine import JobStatus

T = TypeVar("T", bound=BaseModel)


def _create_sample_cvs(target_dir: Path) -> tuple[Path, Path, Path]:
    lines = [
        "Deniz Kaya",
        "Senior Python Backend Engineer",
        "Email: deniz.kaya@example.com | Phone: +90 555 234 5678 | Location: Istanbul, Turkey",
        "SUMMARY: Backend engineer with 7+ years in FastAPI, PostgreSQL, Docker.",
        "EXPERIENCE: Senior Backend Engineer at FinTech Core (2021 - Present)",
        "EDUCATION: B.Sc. Computer Engineering, ITU (2014 - 2018)",
        "SKILLS: Python, FastAPI, SQLAlchemy, PostgreSQL, Docker",
        "LANGUAGES: Turkish (Native), English (Fluent)",
    ]
    txt_path = target_dir / "Deniz_Kaya_Senior_Python_CV.txt"
    txt_path.write_text("\n".join(lines), encoding="utf-8")

    pdf_path = target_dir / "Deniz_Kaya_Senior_Python_CV.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=A4)
    y = 800
    for line in lines:
        c.drawString(48, y, line)
        y -= 18
    c.showPage()
    c.save()

    docx_path = target_dir / "Deniz_Kaya_Senior_Python_CV.docx"
    doc = Document()
    doc.add_heading("Deniz Kaya", level=0)
    for line in lines[1:]:
        doc.add_paragraph(line)
    doc.save(str(docx_path))
    return pdf_path, docx_path, txt_path


class _SampleCVFakeLLM:
    model = "fake-sample-cv-llm"

    async def generate_text(self, prompt: str, *, system: str | None = None, temperature: float = 0.2) -> str:
        return "ok"

    async def generate_json(
        self, prompt: str, schema: type[T], *, system: str | None = None, temperature: float = 0.1
    ) -> T:
        if schema.__name__ == "CanonicalResume":
            assert "Deniz Kaya" in prompt
            assert "FastAPI" in prompt
            return schema.model_validate(
                {
                    "full_name": "Deniz Kaya",
                    "email": "deniz.kaya@example.com",
                    "phone": "+90 555 234 5678",
                    "location": "Istanbul, Turkey",
                    "summary": "Backend engineer with 7+ years in FastAPI, PostgreSQL, Docker.",
                    "years_of_experience": 7,
                    "skills": ["Python", "FastAPI", "SQLAlchemy", "PostgreSQL", "Docker"],
                }
            )
        return schema.model_validate(
            {
                "summary": "Tailored summary for Senior Python Backend Engineer.",
                "highlighted_skills": ["Python", "FastAPI", "Docker"],
                "tailored_experiences": [],
                "notes": "Grounded in Deniz Kaya CV.",
            }
        )


def _build_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, int]:
    db_url = f"sqlite:///{(tmp_path / 'sample_e2e.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))
    monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))

    engine = create_db_engine(db_url)
    Base.metadata.create_all(bind=engine)
    factory = get_session_factory(engine)
    with factory() as s:
        job = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="99001",
            title="Senior Python Backend Engineer",
            company_name="CloudScale Labs",
            location="Istanbul",
            url="https://www.linkedin.com/jobs/view/99001/",
            description="FastAPI, PostgreSQL, Docker",
            status=JobStatus.AWAITING_APPROVAL.value,
        )
        s.add(job)
        s.commit()
        job_id = job.id

    storage = LocalStorageBackend(tmp_path / "storage")
    app = create_app()

    def _override_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_llm_dep] = lambda: _SampleCVFakeLLM()
    app.dependency_overrides[get_storage_dep] = lambda: storage
    return TestClient(app), job_id


class TestSampleCVLifecycleE2E:
    def test_pdf_docx_txt_extraction(self, tmp_path: Path) -> None:
        pdf_path, docx_path, txt_path = _create_sample_cvs(tmp_path)
        for path in (pdf_path, docx_path, txt_path):
            extracted = extract_resume_text(path)
            assert "Deniz Kaya" in extracted and "FastAPI" in extracted

    def test_upload_confirm_preview_rename_tailor_delete_all(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pdf_path, docx_path, txt_path = _create_sample_cvs(tmp_path)
        client, job_id = _build_client(tmp_path, monkeypatch)
        with client:
            # 1. PDF upload + confirm + preview (200 application/pdf) + tailor -> PDF preview 200
            r = client.post("/api/cv/upload", files={"file": (pdf_path.name, pdf_path.read_bytes(), "application/pdf")})
            assert r.status_code == 200, r.text
            c = client.post("/api/cv/confirm", json={"overrides": {"skills": ["Python", "FastAPI", "Kubernetes"]}})
            assert c.status_code == 200, c.text
            pdf_ver_id = c.json()["resume_version_id"]

            prev_pdf = client.get(f"/api/cv/preview/{pdf_ver_id}")
            assert prev_pdf.status_code == 200
            assert "application/pdf" in prev_pdf.headers.get("content-type", "")
            assert prev_pdf.content.startswith(b"%PDF")

            # Tailor against seeded job while PDF base is active -> 200 + PDF preview 200
            tail = client.post(f"/api/cv/tailor/{job_id}")
            assert tail.status_code == 200, tail.text
            tailored_id = tail.json()["resume_version_id"]
            assert client.get(f"/api/cv/preview/{tailored_id}").status_code == 200

            # 2. DOCX upload + confirm + smart naming + rename
            r2 = client.post(
                "/api/cv/upload",
                files={"file": (docx_path.name, docx_path.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            )
            assert r2.status_code == 200, r2.text
            c2 = client.post("/api/cv/confirm", json={})
            assert c2.status_code == 200, c2.text
            docx_ver_id = c2.json()["resume_version_id"]
            versions_now = client.get("/api/cv/versions").json()["versions"]
            names_by_id = {v["id"]: v["name"] for v in versions_now}
            assert names_by_id[docx_ver_id] != names_by_id[pdf_ver_id]

            ren = client.patch(f"/api/cv/versions/{docx_ver_id}", json={"name": "Deniz_Kaya_Ozel_CV"})
            assert ren.status_code == 200, ren.text
            assert ren.json()["name"] == "Deniz_Kaya_Ozel_CV"

            # 4. TXT upload + confirm -> preview returns 422 (not 200/500)
            r3 = client.post("/api/cv/upload", files={"file": (txt_path.name, txt_path.read_bytes(), "text/plain")})
            assert r3.status_code == 200, r3.text
            c3 = client.post("/api/cv/confirm", json={})
            assert c3.status_code == 200, c3.text
            txt_ver_id = c3.json()["resume_version_id"]
            prev_txt = client.get(f"/api/cv/preview/{txt_ver_id}")
            assert prev_txt.status_code == 422, prev_txt.text

            # 5. Delete all versions -> profile is_confirmed resets to False
            versions = client.get("/api/cv/versions").json()["versions"]
            assert len(versions) == 4
            for v in versions:
                d = client.delete(f"/api/cv/versions/{v['id']}")
                assert d.status_code == 200, d.text

            assert client.get("/api/cv/versions").json()["versions"] == []
            status_after = client.get("/api/cv/status").json()
            assert status_after["is_confirmed"] is False
