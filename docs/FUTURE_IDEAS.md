# Future Ideas (Backlog)

This file stores optional future feature ideas **outside** `.agents/rules/` so it is never auto-loaded into agent prompts and consumes zero idle tokens.

---

## Structured AI Job Summary (Zero Extra LLM Calls)

- **Goal:** Alongside the deterministically normalized full job description (`src/core/text_utils.py`), show a concise, scannable summary inside each job card so users can grasp any role in seconds regardless of how the source job board formatted the posting.
- **How to implement without extra cost:**
  - Extend `EvaluationResult` in `src/matching/evaluator.py` with optional fields populated during the existing `JobEvaluator` call:
    - `role_summary: str` (1–2 sentences describing what the role does)
    - `key_responsibilities: list[str]` (3–5 short bullets)
    - `core_requirements: list[str]` (3–5 short bullets)
    - `nice_to_have: list[str]` (optional short bullets)
  - Persist them inside `JobEvaluation.details_json` (no DB migration required).
  - Render them above or as a toggle inside the **Job Description** tab while always keeping the full cleaned job text accessible.
- **Trade-off:** Slightly larger output tokens on the existing evaluation call; old jobs only get the summary when re-evaluated.
