"""Global pytest fixtures isolating runtime settings and local logs."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_runtime_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from reading or overwriting real runtime files in data/."""
    runtime_dir = tmp_path / "_runtime_isolated"
    monkeypatch.setenv(
        "JOBFLOW_SYSTEM_SETTINGS_PATH", str(runtime_dir / "system_settings.json")
    )
    monkeypatch.setenv(
        "JOBFLOW_LLM_SETTINGS_PATH", str(runtime_dir / "llm_settings.json")
    )
    monkeypatch.setenv(
        "JOBFLOW_LINKEDIN_RESUMES_PATH", str(runtime_dir / "linkedin_resumes.json")
    )
    monkeypatch.setenv("JOBFLOW_SCAN_LOG_DIR", str(runtime_dir / "scan_logs"))
    monkeypatch.setenv("JOBFLOW_JWT_SECRET_PATH", str(runtime_dir / ".jwt_secret"))
    monkeypatch.setenv("JOBFLOW_LLM_USAGE_PATH", str(runtime_dir / "llm_usage.json"))
