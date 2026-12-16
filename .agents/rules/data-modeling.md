# Data Modeling & Integrity Rules

1. **Single Source of Truth**: `Job.status` and `Job.application_source` MUST stay strictly synchronized via `sync_application_source(job)` inside `transition_job_status()` — they must never contradict or duplicate each other.
   - `JobStatus.APPLIED` -> `application_source = "applied_by_app"`
   - `JobStatus.ALREADY_APPLIED` -> `application_source = "already_applied_external"`
   - Any other status -> `application_source = "not_applied"`
2. **Extensible Multi-Tenant Schemas**: Always include `user_id` scoping on user-owned tables, keep source/platform fields generic (`source`, `external_job_id`, `apply_type`) with zero hardcoded platform assumptions, and support both SQLite (local) and PostgreSQL/Supabase (`DATABASE_URL`) cleanly.
3. **Alembic-First Schema Evolution**: Every ORM column or table change MUST have a corresponding Alembic migration verified with `alembic upgrade head` on a fresh temporary SQLite database.
4. **Safe Cascading & Referential Integrity**: When deleting user artifacts (e.g., `ResumeVersion`), explicitly null out or clean up referencing foreign keys (`Application.resume_version_id = None`) before deletion.
5. **Cascade State Reconciliation on Delete**: Deleting the last child resource (e.g., deleting the last `ResumeVersion`) MUST reconcile any parent readiness/confirmation flags (e.g., resetting `CandidateProfile.is_confirmed = False`). Never leave orphaned `is_confirmed = True` flags when 0 records exist.
6. **No Overloaded Status Columns**: `Job.status` MUST represent ONLY true application workflow stages (`DISCOVERED`, `OPEN`, `NEEDS_HUMAN_INPUT`, `APPLYING`, `APPLIED`, `SKIPPED_BY_USER`, `FAILED`). Never overload `Job.status` with channel (`apply_type`), evaluation score/filter (`JobEvaluation`), notification state (`Notification`), or application origin (`Job.application_source`).
7. **No Conflicting Boolean Pairs**: Never rely on independent `is_whitelisted` + `is_blacklisted` booleans without a single-source-of-truth enum/string (`Company.list_status`: `neutral` | `whitelist` | `blacklist`) updated atomically via `set_company_list_status()`.
8. **Always Link Foreign Keys**: When persisting child records (e.g., `Job` -> `Company`), always resolve and link `company_id` via `get_or_create_company()` instead of leaving orphaned text-only references.
9. **PostgreSQL-Safe Boolean `server_default`**: Always use `server_default=text("false")` / `text("true")` on SQLAlchemy `Boolean` columns (never `"0"` / `"1"` strings) so Alembic migrations run identically on SQLite and Supabase/PostgreSQL.
10. **Platform-Agnostic Channels & Idle Async State**: Use generic defaults (`apply_channel="in_platform"`, `f"{job.source}_{job.apply_type}"`) instead of hardcoded platform names, and default async background-job columns like `enrichment_status` to `"idle"` (never `"pending"` when no worker is queued).
