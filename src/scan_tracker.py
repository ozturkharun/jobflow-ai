"""Thread-safe live scan progress tracker and diagnostic event log."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from src.event_bus import get_event_bus

MAX_SCAN_EVENTS = 250


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _default_progress() -> dict[str, int]:
    return {
        "found": 0,
        "processed": 0,
        "new_jobs": 0,
        "duplicates": 0,
        "recommended": 0,
        "low_match": 0,
        "warnings": 0,
        "errors": 0,
        "stalls": 0,
        "ai_pending": 0,
        "ai_completed": 0,
    }


def _scan_log_dir() -> Path:
    return Path(os.getenv("JOBFLOW_SCAN_LOG_DIR", "data/scan_logs"))


def _run_log_path(run_id: int) -> Path:
    return _scan_log_dir() / f"run_{run_id}.json"


@dataclass
class ScanEvent:
    """Single structured diagnostic event emitted during a scan run."""

    ts: str
    level: str
    stage: str
    message: str
    url: str = ""
    job_title: str = ""
    duration_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "level": self.level,
            "stage": self.stage,
            "message": self.message,
            "url": self.url,
            "job_title": self.job_title,
            "duration_ms": self.duration_ms,
        }


@dataclass
class ScanLiveState:
    """Live state of a user's active or most recent scan run."""

    user_id: str
    run_id: int | None = None
    status: Literal["idle", "running", "completed", "failed", "cancelled"] = "idle"
    stage: str = "idle"
    cancel_requested: bool = False
    current_step: str = ""
    current_url: str = ""
    current_job_title: str = ""
    current_company: str = ""
    progress: dict[str, int] = field(default_factory=_default_progress)
    started_at: datetime | None = None
    updated_at: datetime | None = None
    last_url_changed_at: datetime | None = None
    finished_at: datetime | None = None
    error_message: str | None = None
    events: list[ScanEvent] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        now = _utcnow()
        elapsed_seconds = 0
        if self.started_at is not None:
            end_ts = self.finished_at if self.finished_at is not None else now
            elapsed_seconds = max(0, int((end_ts - self.started_at).total_seconds()))

        page_dwell_seconds = 0
        if self.status == "running" and self.last_url_changed_at is not None:
            page_dwell_seconds = max(
                0, int((now - self.last_url_changed_at).total_seconds())
            )

        return {
            "user_id": self.user_id,
            "run_id": self.run_id,
            "status": self.status,
            "stage": self.stage,
            "cancel_requested": self.cancel_requested,
            "current_step": self.current_step,
            "current_url": self.current_url,
            "current_job_title": self.current_job_title,
            "current_company": self.current_company,
            "progress": dict(self.progress),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "last_url_changed_at": (
                self.last_url_changed_at.isoformat()
                if self.last_url_changed_at
                else None
            ),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "error_message": self.error_message,
            "elapsed_seconds": elapsed_seconds,
            "page_dwell_seconds": page_dwell_seconds,
            "stall_warning": self.status == "running" and page_dwell_seconds >= 20,
            "events": [ev.to_dict() for ev in self.events],
        }


class ScanRunTracker:
    """Thread-safe tracker for per-user live scan progress and event logs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[str, ScanLiveState] = {}

    def is_running(self, user_id: str) -> bool:
        with self._lock:
            state = self._states.get(user_id)
            return state is not None and state.status == "running"

    def request_cancel(self, user_id: str) -> bool:
        with self._lock:
            state = self._states.get(user_id)
            if state is None or state.status != "running":
                return False
            state.cancel_requested = True
            state.updated_at = _utcnow()
            return True

    def is_cancelled(self, user_id: str) -> bool:
        with self._lock:
            state = self._states.get(user_id)
            return state is not None and state.cancel_requested

    def start_run(
        self,
        user_id: str,
        *,
        run_id: int | None = None,
        step: str = "Starting scan...",
    ) -> ScanLiveState:
        now = _utcnow()
        with self._lock:
            state = ScanLiveState(
                user_id=user_id,
                run_id=run_id,
                status="running",
                stage="starting",
                current_step=step,
                started_at=now,
                updated_at=now,
                last_url_changed_at=now,
            )
            state.events.append(
                ScanEvent(
                    ts=now.isoformat(),
                    level="info",
                    stage="starting",
                    message=step,
                )
            )
            self._states[user_id] = state
            if run_id is not None:
                self._persist_locked(state)
            return state

    def set_run_id(self, user_id: str, run_id: int) -> None:
        with self._lock:
            state = self._states.get(user_id)
            if state is not None:
                state.run_id = run_id
                state.updated_at = _utcnow()
                self._persist_locked(state)

    def emit(
        self,
        user_id: str,
        level: str,
        stage: str,
        message: str,
        *,
        url: str = "",
        job_title: str = "",
        company: str = "",
        duration_ms: int | None = None,
    ) -> None:
        now = _utcnow()
        norm_level = level if level in {"info", "warn", "stall", "error"} else "info"
        with self._lock:
            state = self._states.get(user_id)
            if state is None:
                state = self.start_run(user_id, step=message)

            if url and url != state.current_url:
                state.current_url = url
                state.last_url_changed_at = now
            elif not url and message != state.current_step:
                state.last_url_changed_at = now

            state.updated_at = now
            state.stage = stage or state.stage
            state.current_step = message
            if job_title:
                state.current_job_title = job_title
            if company:
                state.current_company = company

            if norm_level == "warn":
                state.progress["warnings"] += 1
            elif norm_level == "error":
                state.progress["errors"] += 1
            elif norm_level == "stall":
                state.progress["stalls"] += 1

            state.events.append(
                ScanEvent(
                    ts=now.isoformat(),
                    level=norm_level,
                    stage=stage,
                    message=message,
                    url=url or state.current_url,
                    job_title=job_title or state.current_job_title,
                    duration_ms=duration_ms,
                )
            )
            if len(state.events) > MAX_SCAN_EVENTS:
                state.events = state.events[-MAX_SCAN_EVENTS:]

            if state.run_id is not None and (
                len(state.events) % 10 == 0 or norm_level in {"warn", "stall", "error"}
            ):
                self._persist_locked(state)
            snapshot = state.to_dict()
        get_event_bus().publish("scan_progress", snapshot, user_id=user_id)

    def update_progress(self, user_id: str, **counts: int) -> None:
        with self._lock:
            state = self._states.get(user_id)
            if state is None:
                return
            for key, val in counts.items():
                if key in state.progress:
                    state.progress[key] = int(val)
            state.updated_at = _utcnow()
            snapshot = state.to_dict()
        get_event_bus().publish("scan_progress", snapshot, user_id=user_id)

    def increment_progress(self, user_id: str, **deltas: int) -> None:
        with self._lock:
            state = self._states.get(user_id)
            if state is None:
                return
            for key, delta in deltas.items():
                if key in state.progress:
                    state.progress[key] += int(delta)
            state.updated_at = _utcnow()
            snapshot = state.to_dict()
        get_event_bus().publish("scan_progress", snapshot, user_id=user_id)

    def finish(
        self,
        user_id: str,
        *,
        status: Literal["completed", "failed", "cancelled"] = "completed",
        message: str = "",
        error_message: str | None = None,
    ) -> dict[str, Any]:
        now = _utcnow()
        with self._lock:
            state = self._states.get(user_id)
            if state is None:
                state = ScanLiveState(user_id=user_id, started_at=now)
                self._states[user_id] = state
            state.status = status
            state.stage = status
            state.finished_at = now
            state.updated_at = now
            if error_message is not None:
                state.error_message = error_message
            if message:
                final_msg = message
            elif status == "failed" and error_message:
                final_msg = f"Scan failed: {error_message}"
            elif status == "cancelled":
                final_msg = "Scan cancelled by user."
            elif status == "completed":
                final_msg = "Scan completed"
            else:
                final_msg = "Scan failed"
            state.current_step = final_msg
            state.events.append(
                ScanEvent(
                    ts=now.isoformat(),
                    level=(
                        "error"
                        if status == "failed"
                        else ("warn" if status == "cancelled" else "info")
                    ),
                    stage=status,
                    message=final_msg,
                    url=state.current_url,
                    job_title=state.current_job_title,
                )
            )
            if len(state.events) > MAX_SCAN_EVENTS:
                state.events = state.events[-MAX_SCAN_EVENTS:]
            if state.run_id is not None:
                self._persist_locked(state)
            result = state.to_dict()
        get_event_bus().publish("scan_progress", result, user_id=user_id)
        return result

    def get_live_dict(self, user_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._states.get(user_id)
            if state is None:
                return ScanLiveState(user_id=user_id).to_dict()
            return state.to_dict()

    def _persist_locked(self, state: ScanLiveState) -> None:
        if state.run_id is None:
            return
        try:
            path = _run_log_path(state.run_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(state.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass


_TRACKER: ScanRunTracker | None = None
_TRACKER_LOCK = threading.Lock()


def get_scan_tracker() -> ScanRunTracker:
    """Return the process-wide singleton ScanRunTracker."""
    global _TRACKER
    with _TRACKER_LOCK:
        if _TRACKER is None:
            _TRACKER = ScanRunTracker()
        return _TRACKER


def load_run_events(run_id: int) -> dict[str, Any] | None:
    """Load persisted diagnostic JSON for a scan run if present on disk."""
    path = _run_log_path(run_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None
