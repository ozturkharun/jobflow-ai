"""Asynchronous background company enrichment via LinkedIn & AI qualification."""

from __future__ import annotations

import logging
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from src.companies.qualifier import CompanyQualifier
from src.db.models import Company, CompanyPolicy

logger = logging.getLogger(__name__)


async def enrich_pending_companies(
    session_factory: sessionmaker[Session],
    user_id: str,
    engine_factory: Callable[[], Any],
    llm_factory: Callable[[], Any] | None = None,
    *,
    company_ids: list[int] | None = None,
    max_companies: int = 5,
) -> int:
    """Enrich pending Company rows with LinkedIn /about/ data and optional AI evaluation."""
    with session_factory() as session:
        stmt = select(Company).where(Company.user_id == user_id)
        if company_ids:
            stmt = stmt.where(Company.id.in_(company_ids))
        else:
            stmt = stmt.where(
                Company.enrichment_status == "pending",
                Company.linkedin_url.is_not(None),
            )
            if max_companies > 0:
                stmt = stmt.limit(max_companies)
        targets = session.scalars(stmt).all()
        if not targets:
            return 0
        target_ids = [c.id for c in targets]
        for comp in targets:
            comp.enrichment_status = "enriching"
        session.commit()

    enriched_count = 0
    engine = engine_factory()
    try:
        llm = None
        if llm_factory is not None:
            try:
                llm = llm_factory()
            except Exception as exc:
                logger.warning("LLM unavailable during company enrichment: %s", exc)

        for comp_id in target_ids:
            with session_factory() as session:
                comp = session.get(Company, comp_id)
                if comp is None:
                    continue
                try:
                    linkedin_data: dict[str, Any] = {}
                    if comp.linkedin_url and hasattr(engine, "fetch_company_about"):
                        linkedin_data = await engine.fetch_company_about(
                            comp.linkedin_url
                        )

                    ai_data: dict[str, Any] = {}
                    policy = session.scalars(
                        select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
                    ).first()
                    if (
                        llm is not None
                        and policy is not None
                        and (
                            (policy.whitelist_prompt or "").strip()
                            or (policy.blacklist_prompt or "").strip()
                        )
                    ):
                        context_parts = [f"Company: {comp.name}"]
                        if linkedin_data:
                            context_parts.append(f"LinkedIn Info: {linkedin_data}")
                        if comp.notes:
                            context_parts.append(f"Notes: {comp.notes}")
                        q_res = await CompanyQualifier(llm).qualify_company(
                            session,
                            comp.name,
                            "\n".join(context_parts),
                            policy=policy,
                            user_id=user_id,
                            commit=False,
                        )
                        ai_data = q_res.model_dump(mode="json")

                    merged = dict(comp.company_profile_json or {})
                    if linkedin_data:
                        merged["linkedin"] = linkedin_data
                        if linkedin_data.get("industry") and not comp.industry:
                            comp.industry = str(linkedin_data["industry"])[:255]
                        if linkedin_data.get("website") and not comp.website:
                            comp.website = str(linkedin_data["website"])[:500]
                    if ai_data:
                        merged["ai"] = ai_data

                    comp.company_profile_json = merged
                    comp.enrichment_status = "completed"
                    session.commit()
                    enriched_count += 1
                except Exception as exc:
                    logger.warning("Company enrichment failed for id=%s: %s", comp_id, exc)
                    comp.enrichment_status = "failed"
                    session.commit()
    finally:
        if engine is not None and hasattr(engine, "close"):
            try:
                await engine.close()
            except Exception:
                pass

    return enriched_count
