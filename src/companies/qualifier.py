"""AI-driven company qualification and whitelist/blacklist persistence."""

from __future__ import annotations

import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.companies.schemas import CompanyQualificationResult
from src.config import get_settings
from src.db.models import Company, CompanyPolicy
from src.llm.base import LLMProvider

_QUALIFY_SYSTEM_PROMPT = (
    "You are an objective company research analyst. Evaluate a company against the "
    "candidate's free-text whitelist and blacklist criteria prompts using the provided "
    "context (if any), web search / Google Search Grounding (if enabled on the model), "
    "and verified company knowledge (sector, size, headquarters/offices, business model, "
    "work culture). Return 'whitelist' if it clearly matches whitelist criteria, "
    "'blacklist' if it clearly matches blacklist criteria (blacklist takes precedence on "
    "conflict), or 'neutral' if neither clearly applies or information is insufficient. "
    "Also populate extracted_profile with any observed facts (e.g., company_type, "
    "estimated_size, work_model, industry, headquarters, summary)."
)


def load_whitelisted_companies(
    session: Session, user_id: str = "default_user"
) -> set[str]:
    """Load whitelisted company names (lowercased) from the companies table."""
    stmt = select(Company).where(
        Company.user_id == user_id,
        Company.is_whitelisted.is_(True),
    )
    companies = session.scalars(stmt).all()
    return {comp.name.strip().lower() for comp in companies if comp.name}


class CompanyQualifier:
    """Evaluates companies against free-text user whitelist/blacklist prompts."""

    def __init__(
        self, llm: LLMProvider, *, summary_lang: str | None = None
    ) -> None:
        self.llm = llm
        self.summary_lang = (
            summary_lang or get_settings().preferred_summary_lang or "tr"
        ).strip()

    async def qualify_company(
        self,
        session: Session,
        company_name: str,
        context_text: str = "",
        policy: CompanyPolicy | None = None,
        *,
        user_id: str | None = None,
        commit: bool = False,
    ) -> CompanyQualificationResult:
        """Evaluate `company_name` using `policy` prompts and optionally persist."""
        effective_user = user_id or (policy.user_id if policy else "default_user")
        whitelist_prompt = (policy.whitelist_prompt or "").strip() if policy else ""
        blacklist_prompt = (policy.blacklist_prompt or "").strip() if policy else ""

        if not whitelist_prompt and not blacklist_prompt:
            return CompanyQualificationResult(
                decision="neutral",
                confidence=0,
                reasoning="No whitelist or blacklist AI criteria prompts configured.",
                extracted_profile={},
            )

        effective_context = (context_text or "").strip()
        if not effective_context:
            existing_company = session.scalars(
                select(Company).where(
                    Company.user_id == effective_user,
                    func.lower(Company.name) == company_name.strip().lower(),
                )
            ).first()
            if existing_company is not None:
                parts: list[str] = []
                if existing_company.company_profile_json:
                    parts.append(
                        json.dumps(
                            existing_company.company_profile_json, ensure_ascii=False
                        )
                    )
                if existing_company.notes:
                    parts.append(existing_company.notes.strip())
                effective_context = "\n".join(p for p in parts if p)

        if not effective_context:
            effective_context = (
                "No job snippet was provided; research and evaluate this company "
                "directly by name using web search (if enabled) and your knowledge."
            )

        prompt = (
            f"Write the 'reasoning' field in language '{self.summary_lang}' "
            "(e.g., Turkish if 'tr', English if 'en'). Keep 'reasoning' very short "
            "and concise (1 short sentence, max 120 characters).\n\n"
            f"Company Name: {company_name.strip()}\n\n"
            f"Whitelist Criteria Prompt:\n{whitelist_prompt or '(none)'}\n\n"
            f"Blacklist Criteria Prompt:\n{blacklist_prompt or '(none)'}\n\n"
            f"Available Company / Job Context:\n{effective_context[:6000]}"
        )

        result = await self.llm.generate_json(
            prompt,
            CompanyQualificationResult,
            system=_QUALIFY_SYSTEM_PROMPT,
            temperature=0.1,
        )

        if policy is not None and policy.auto_add and result.decision in {
            "whitelist",
            "blacklist",
        }:
            self._upsert_company_decision(
                session,
                user_id=effective_user,
                company_name=company_name.strip(),
                result=result,
                commit=commit,
            )

        return result

    @staticmethod
    def _upsert_company_decision(
        session: Session,
        *,
        user_id: str,
        company_name: str,
        result: CompanyQualificationResult,
        commit: bool = False,
    ) -> Company:
        stmt = select(Company).where(
            Company.user_id == user_id,
            func.lower(Company.name) == company_name.lower(),
        )
        company = session.scalars(stmt).first()
        is_white = result.decision == "whitelist"
        is_black = result.decision == "blacklist"

        if company is None:
            company = Company(
                user_id=user_id,
                name=company_name,
                is_whitelisted=is_white,
                is_blacklisted=is_black,
                company_profile_json=result.extracted_profile or None,
                notes=result.reasoning or None,
            )
            session.add(company)
        else:
            company.is_whitelisted = is_white
            company.is_blacklisted = is_black
            if result.extracted_profile:
                company.company_profile_json = result.extracted_profile
            if result.reasoning:
                company.notes = result.reasoning

        session.flush()
        if commit:
            session.commit()
        return company
