"""Tests for smart iterative CV naming, DOCX template tailoring, page-count guard, and rename API."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import TypeVar

import pytest
from alembic import command
from alembic.config import Config
from docx import Document
from docx.shared import Pt, RGBColor
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import inspect

from src.db.base import Base
from src.db.models import ResumeVersion
from src.db.session import create_db_engine, get_session_factory
from src.resume.naming import suggest_resume_name
from src.resume.schemas import CanonicalResume, ExperienceEntry
from src.resume.template_tailor import (
    apply_docx_slots,
    extract_docx_slots,
    tailor_docx_template_with_page_guard,
)
from src.web.app import create_app, get_db_session

T = TypeVar("T", bound=BaseModel)


def _build_styled_docx() -> bytes:
    """Create a synthetic .docx with Calibri 11pt RGB bold run, bullet item, and table cell."""
    doc = Document()

    p0 = doc.add_paragraph()
    r0 = p0.add_run("Senior Python Developer")
    r0.bold = True
    r0.font.name = "Calibri"
    r0.font.size = Pt(11)
    r0.font.color.rgb = RGBColor(0x1E, 0x40, 0xAF)

    p1 = doc.add_paragraph(style="List Bullet")
    r1 = p1.add_run("Built FastAPI microservices")
    r1.font.name = "Calibri"
    r1.font.size = Pt(11)

    table = doc.add_table(rows=1, cols=2)
    c0_run = table.cell(0, 0).paragraphs[0].add_run("Skills")
    c0_run.bold = True
    c1_run = table.cell(0, 1).paragraphs[0].add_run("Python, SQLAlchemy")
    c1_run.font.name = "Calibri"

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestAlembicAndCVNaming:
    """Verify Alembic resume_versions columns and suggest_resume_name()."""

    def test_alembic_adds_source_file_path_and_page_count(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "rv_cols.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)

        alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
        cfg = Config(str(alembic_ini))
        cfg.set_main_option("sqlalchemy.url", db_url)
        command.upgrade(cfg, "head")

        engine = create_db_engine(db_url)
        try:
            cols = {c["name"] for c in inspect(engine).get_columns("resume_versions")}
            assert {"source_file_path", "page_count"}.issubset(cols)
        finally:
            engine.dispose()

    def test_suggest_resume_name_infers_and_increments(self) -> None:
        canonical = CanonicalResume(
            full_name="Ada Lovelace",
            experiences=[ExperienceEntry(title="Growth Manager", company="Acme")],
        )
        assert suggest_resume_name(canonical, "my_cv_v1.pdf", []) == "Growth Manager"
        assert (
            suggest_resume_name(canonical, None, ["Growth Manager"])
            == "Growth Manager v2"
        )
        assert (
            suggest_resume_name(
                canonical, None, ["growth manager", "Growth Manager v2"]
            )
            == "Growth Manager v3"
        )
        assert (
            suggest_resume_name(canonical, None, [], job_company="Acme Corp")
            == "Growth Manager — Acme Corp"
        )
        assert (
            suggest_resume_name(
                canonical, None, ["Growth Manager — Acme Corp"], job_company="Acme Corp"
            )
            == "Growth Manager — Acme Corp v2"
        )

        # Fallback to cleaned filename when no experience title exists
        empty_canon = CanonicalResume(full_name="")
        assert suggest_resume_name(empty_canon, "backend_resume_2026.docx", []) == "backend resume 2026"


class TestDocxTemplatePreservationAndPageGuard:
    """Verify DOCX slot extraction/application and automatic page-count adjustment."""

    def test_extract_and_apply_docx_slots_preserves_formatting(self) -> None:
        original_bytes = _build_styled_docx()
        slots = extract_docx_slots(original_bytes)
        slot_map = {s.slot_id: s.text for s in slots}

        assert "p_0" in slot_map
        assert "p_1" in slot_map
        assert any(k.startswith("t_0_") and v == "Python, SQLAlchemy" for k, v in slot_map.items())

        table_val_id = next(k for k, v in slot_map.items() if v == "Python, SQLAlchemy")
        updated_bytes = apply_docx_slots(
            original_bytes,
            {
                "p_0": "Staff Python Engineer",
                "p_1": "Led distributed FastAPI services",
                table_val_id: "Python, FastAPI, PostgreSQL",
            },
        )

        doc = Document(BytesIO(updated_bytes))
        assert doc.paragraphs[0].text == "Staff Python Engineer"
        r0 = doc.paragraphs[0].runs[0]
        assert r0.bold is True
        assert r0.font.name == "Calibri"
        assert r0.font.size == Pt(11)
        assert r0.font.color.rgb == RGBColor(0x1E, 0x40, 0xAF)

        assert doc.paragraphs[1].style.name == "List Bullet"
        assert doc.paragraphs[1].text == "Led distributed FastAPI services"
        assert doc.tables[0].cell(0, 1).text == "Python, FastAPI, PostgreSQL"

    async def test_tailor_docx_template_page_guard_triggers_adjustment_round(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original_bytes = _build_styled_docx()
        llm_calls: list[str] = []

        class _PageGuardLLM:
            model = "mock-guard-llm"

            async def generate_text(
                self, prompt: str, *, system: str | None = None, temperature: float = 0.2
            ) -> str:
                return "OK"

            async def generate_json(
                self,
                prompt: str,
                schema: type[T],
                *,
                system: str | None = None,
                temperature: float = 0.1,
            ) -> T:
                llm_calls.append(prompt)
                if len(llm_calls) == 1:
                    return schema.model_validate(
                        {"updates": {"p_0": "Very Long Senior Python Engineer Title"}}
                    )
                return schema.model_validate({"updates": {"p_0": "Python Engineer"}})

        pdf_call_count = 0

        def _fake_convert_pdf(docx_bytes: bytes) -> bytes:
            nonlocal pdf_call_count
            pdf_call_count += 1
            return b"%PDF-fake"

        def _fake_page_count(pdf_bytes: bytes) -> int:
            return 2 if pdf_call_count == 1 else 1

        import src.resume.template_tailor as tt_mod

        monkeypatch.setattr(tt_mod, "convert_docx_to_pdf_bytes", _fake_convert_pdf)
        monkeypatch.setattr(tt_mod, "get_pdf_page_count", _fake_page_count)

        tailored_docx, pdf_bytes, page_count, updates = (
            await tailor_docx_template_with_page_guard(
                original_bytes,
                "Python Engineer",
                "Acme",
                "Build APIs",
                _PageGuardLLM(),
                target_pages=1,
                max_adjust_rounds=2,
            )
        )

        assert len(llm_calls) == 2
        assert "1" in llm_calls[1] and "2" in llm_calls[1]
        assert pdf_bytes == b"%PDF-fake"
        assert page_count == 1
        assert updates["p_0"] == "Python Engineer"
        assert Document(BytesIO(tailored_docx)).paragraphs[0].text == "Python Engineer"


class TestResumeVersionRenameAPI:
    """Verify PATCH /api/cv/versions/{id} endpoint."""

    def test_patch_cv_version_rename_and_validation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "rename_api.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)

        s = session_factory()
        try:
            rv_own = ResumeVersion(user_id="default_user", name="Growth Manager")
            rv_other = ResumeVersion(user_id="other_user", name="Other CV")
            s.add_all([rv_own, rv_other])
            s.commit()
            own_id = rv_own.id
            other_id = rv_other.id
        finally:
            s.close()

        app = create_app()

        def _override_db():
            sess = session_factory()
            try:
                yield sess
            finally:
                sess.close()

        app.dependency_overrides[get_db_session] = _override_db

        with TestClient(app) as client:
            ok_res = client.patch(
                f"/api/cv/versions/{own_id}",
                json={"name": "  Staff Growth Lead  "},
            )
            assert ok_res.status_code == 200
            assert ok_res.json()["name"] == "Staff Growth Lead"

            blank_res = client.patch(
                f"/api/cv/versions/{own_id}",
                json={"name": "   "},
            )
            assert blank_res.status_code in (400, 422)

            other_res = client.patch(
                f"/api/cv/versions/{other_id}",
                json={"name": "Hijack"},
            )
            assert other_res.status_code == 404

            missing_res = client.patch(
                "/api/cv/versions/999999",
                json={"name": "Missing"},
            )
            assert missing_res.status_code == 404

        engine.dispose()
