"""Tests for i18n locale parity, translator helpers, and /api/i18n/* endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.i18n import DEFAULT_LOCALE, get_supported_locales, load_locale, t
from src.web.app import create_app, get_db_session


def _flatten_keys(data: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for k, v in data.items():
        if k == "_meta":
            continue
        full = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            keys |= _flatten_keys(v, full)
        else:
            keys.add(full)
    return keys


class TestI18nLocalesAndTranslator:
    """Verify en.json / tr.json key parity, fallback, and interpolation."""

    def test_en_and_tr_have_exact_key_parity(self) -> None:
        locales_dir = (
            Path(__file__).resolve().parent.parent / "src" / "i18n" / "locales"
        )
        en_data = json.loads((locales_dir / "en.json").read_text(encoding="utf-8"))
        tr_data = json.loads((locales_dir / "tr.json").read_text(encoding="utf-8"))

        en_keys = _flatten_keys(en_data)
        tr_keys = _flatten_keys(tr_data)

        assert en_keys == tr_keys
        assert len(en_keys) > 0

    def test_translator_supported_locales_and_fallback(self) -> None:
        assert DEFAULT_LOCALE == "en"
        supported = get_supported_locales()
        codes = {item["code"] for item in supported}
        assert {"en", "tr"}.issubset(codes)

        en_msg = t("backend.health.db_ok", lang="en")
        tr_msg = t("backend.health.db_ok", lang="tr")
        assert en_msg != tr_msg
        assert t("backend.health.db_ok", lang="xx-unknown") == en_msg

        # Unknown key returns key itself cleanly
        assert t("nonexistent.key", lang="tr") == "nonexistent.key"

        # load_locale merges over English fallback
        loaded = load_locale("xx-unknown")
        assert loaded == load_locale("en")


class TestI18nWebEndpoints:
    """Verify public /api/i18n/* endpoints and X-Lang header localization."""

    def test_i18n_endpoints_and_health_check_x_lang(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "i18n_web.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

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

        with TestClient(app) as client:
            locales_res = client.get("/api/i18n/locales")
            assert locales_res.status_code == 200
            loc_data = locales_res.json()
            assert loc_data["default"] == "en"
            assert {s["code"] for s in loc_data["supported"]} >= {"en", "tr"}

            en_res = client.get("/api/i18n/en")
            tr_res = client.get("/api/i18n/tr")
            assert en_res.status_code == 200 and en_res.json()["lang"] == "en"
            assert tr_res.status_code == 200 and tr_res.json()["lang"] == "tr"
            assert en_res.json()["messages"]["backend"]["health"]["db_ok"] != tr_res.json()["messages"]["backend"]["health"]["db_ok"]

            db_en = client.post("/api/system/health-check/db", headers={"X-Lang": "en"})
            db_tr = client.post("/api/system/health-check/db", headers={"X-Lang": "tr"})
            assert db_en.status_code == 200
            assert db_tr.status_code == 200
            assert db_en.json()["detail"] == t("backend.health.db_ok", lang="en")
            assert db_tr.json()["detail"] == t("backend.health.db_ok", lang="tr")

        engine.dispose()
