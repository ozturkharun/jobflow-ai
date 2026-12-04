"""Tests for live persistent System Runtime Settings (/api/settings/system)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.system_settings import (
    SystemRuntimeSettings,
    load_system_runtime_settings,
    save_system_runtime_settings,
)
from src.web.app import create_app, get_db_session


def _build_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_url = f"sqlite:///{(tmp_path / 'sys.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "system_settings.json"))
    monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm_settings.json"))

    engine = create_db_engine(db_url)
    Base.metadata.create_all(bind=engine)
    session_factory = get_session_factory(engine)
    app = create_app()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


PAYLOAD = {
    "dry_run": False,
    "application_mode": "full_auto",
    "daily_apply_limit": 25,
    "active_hours_start": "09:30",
    "active_hours_end": "18:45",
    "scheduler_enabled": False,
    "scan_interval_minutes": 60,
}


class TestSystemRuntimeSettings:
    def test_module_save_and_load_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        assert load_system_runtime_settings(path) is None
        saved = save_system_runtime_settings(SystemRuntimeSettings(**PAYLOAD), path)
        assert saved.daily_apply_limit == 25
        loaded = load_system_runtime_settings(path)
        assert loaded is not None
        assert loaded.model_dump() == PAYLOAD
        assert json.loads(path.read_text(encoding="utf-8"))["application_mode"] == "full_auto"

    def test_get_put_persist_and_health_reflects_live(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _build_client(tmp_path, monkeypatch) as client:
            res = client.get("/api/settings/system")
            assert res.status_code == 200
            assert res.json()["dry_run"] is True
            assert res.json()["application_mode"] == "semi_auto"

            res = client.put("/api/settings/system", json=PAYLOAD)
            assert res.status_code == 200, res.text
            for key, value in PAYLOAD.items():
                assert res.json()[key] == value

            res = client.get("/api/settings/system")
            for key, value in PAYLOAD.items():
                assert res.json()[key] == value

            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["dry_run"] is False

        persisted = json.loads((tmp_path / "system_settings.json").read_text(encoding="utf-8"))
        for key, value in PAYLOAD.items():
            assert persisted[key] == value

    @pytest.mark.parametrize(
        "override",
        [
            {"active_hours_start": "25:99"},
            {"active_hours_end": "7pm"},
            {"daily_apply_limit": 0},
            {"daily_apply_limit": 101},
            {"scan_interval_minutes": 14},
            {"scan_interval_minutes": 1441},
            {"application_mode": "yolo"},
        ],
    )
    def test_invalid_values_return_422_and_do_not_persist(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: dict
    ) -> None:
        with _build_client(tmp_path, monkeypatch) as client:
            res = client.put("/api/settings/system", json={**PAYLOAD, **override})
            assert res.status_code == 422, res.text
            assert client.get("/api/settings/system").json()["dry_run"] is True
        assert not (tmp_path / "system_settings.json").exists()
