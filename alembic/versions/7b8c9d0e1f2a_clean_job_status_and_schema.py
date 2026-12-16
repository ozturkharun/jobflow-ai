"""clean_job_status_and_schema

Revision ID: 7b8c9d0e1f2a
Revises: 6fd0b0cad686
Create Date: 2026-12-16 06:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "7b8c9d0e1f2a"
down_revision: Union[str, Sequence[str], None] = "6fd0b0cad686"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema and normalize legacy company/job states."""
    with op.batch_alter_table("companies", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "list_status",
                sa.String(length=20),
                server_default="neutral",
                nullable=False,
            )
        )
        batch_op.alter_column(
            "enrichment_status",
            existing_type=sa.String(length=20),
            server_default="idle",
            existing_nullable=False,
        )

    with op.batch_alter_table("candidate_profiles", schema=None) as batch_op:
        batch_op.create_unique_constraint(
            "uq_candidate_profiles_user_id", ["user_id"]
        )

    # Resolve conflicting boolean pairs (blacklist wins) and backfill list_status.
    op.execute(
        sa.text(
            "UPDATE companies SET is_whitelisted = FALSE "
            "WHERE is_blacklisted AND is_whitelisted"
        )
    )
    op.execute(
        sa.text(
            "UPDATE companies SET list_status = CASE "
            "WHEN is_blacklisted THEN 'blacklist' "
            "WHEN is_whitelisted THEN 'whitelist' "
            "ELSE 'neutral' END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE companies SET enrichment_status = CASE "
            "WHEN company_profile_json IS NOT NULL THEN 'completed' "
            "ELSE 'idle' END "
            "WHERE enrichment_status = 'pending'"
        )
    )

    # Normalize overloaded job statuses into the 7-state workflow model.
    op.execute(
        sa.text(
            "UPDATE jobs SET status = 'APPLIED', "
            "application_source = 'already_applied_external' "
            "WHERE status = 'ALREADY_APPLIED'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE jobs SET status = 'OPEN' "
            "WHERE status IN ("
            "'AWAITING_APPROVAL', 'EVALUATED_REJECTED', "
            "'PRE_FILTERED_OUT', 'NEEDS_EXTERNAL_APPLY', 'NOTIFIED'"
            ")"
        )
    )

    # Backfill missing jobs.company_id links from companies by (user_id, lower(name)).
    op.execute(
        sa.text(
            "UPDATE jobs SET company_id = ("
            "  SELECT c.id FROM companies c "
            "  WHERE c.user_id = jobs.user_id "
            "  AND lower(c.name) = lower(jobs.company_name) "
            "  LIMIT 1"
            ") "
            "WHERE company_id IS NULL "
            "AND company_name IS NOT NULL "
            "AND trim(company_name) != ''"
        )
    )


def downgrade() -> None:
    """Revert schema additions."""
    with op.batch_alter_table("candidate_profiles", schema=None) as batch_op:
        batch_op.drop_constraint("uq_candidate_profiles_user_id", type_="unique")

    with op.batch_alter_table("companies", schema=None) as batch_op:
        batch_op.alter_column(
            "enrichment_status",
            existing_type=sa.String(length=20),
            server_default="pending",
            existing_nullable=False,
        )
        batch_op.drop_column("list_status")
