# Engineering Lessons Learned

1. **Never Guess LinkedIn DOM Selectors or Phrases**: Always inspect the live DOM (or verified user screenshots) before writing or changing LinkedIn scraping/apply selectors. Never assume English-only or static class names.
2. **SQLite Concurrency in FastAPI**: Cache the SQLAlchemy `Engine` and `sessionmaker` per `database_url` under a lock, enable `WAL` mode + `busy_timeout`, and run `Base.metadata.create_all()` once per URL — never per request.
3. **Isolate Runtime Settings in Tests**: Always isolate `JOBFLOW_LLM_SETTINGS_PATH` (via `monkeypatch` + `tmp_path`) in tests so test runs never read or overwrite `data/llm_settings.json`.
4. **Cross-Provider API Key Isolation**: Never send one provider's saved API key (e.g., Gemini) to a different provider's endpoint (e.g., OpenAI) when the user switches providers without entering a new key.
5. **Card-Level Deduplication Before Detail Fetches**: Exclude known `(user_id, source, external_job_id)` records at the search card-list level *before* navigating to job detail pages (`fetch_job_details()`), and paginate (`start=25`, `50`, ...) to fill `criteria.limit` with unseen jobs.
6. **Docker Build Hygiene**: Maintain `.dockerignore` to exclude `browser_profile/`, `data/`, `.venv/`, and local artifacts, preventing host/container permission conflicts.
7. **Ubuntu Noble Docker `pip` Compatibility**: Use `--ignore-installed typing-extensions` in `Dockerfile` `pip install` on Ubuntu 24.04 Noble base images so `pip` does not fail trying to uninstall system-managed `typing-extensions`.
8. **LLM Schema Null-Coercion**: Pydantic schemas passed to `LLMProvider.generate_json()` MUST coerce LLM-emitted `null` values (`None` -> `""`, `[]`, `{}`, `False`) via `@model_validator(mode="before")` so real-world partial LLM outputs never fail validation.
9. **Gemini Thought Parts & Thinking Fallback**: Exclude `part.get("thought") is True` parts when joining Gemini response text (falling back only if non-thought text is empty), and retry without `thinkingConfig` if a model returns HTTP 400 mentioning `"thinking"`.
10. **HTTPX Error Wrapping**: All HTTPX-based LLM providers (`GeminiProvider`, `OpenAICompatibleProvider`, `AnthropicProvider`) MUST catch `httpx.HTTPError` and raise `LLMError` so network/timeout failures never surface as unhandled HTTP 500s.
