"""Lightweight persistent LLM token & estimated cost tracker (data/llm_usage.json)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

DEFAULT_LLM_USAGE_PATH = Path("data/llm_usage.json")

# Conservative estimated USD per 1M tokens (input, output)
_PRICE_TABLE_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash": (0.15, 0.60),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.0),
    "claude-3-5-sonnet": (3.00, 15.0),
    "claude-3-5-haiku": (0.80, 4.00),
}
_DEFAULT_PRICE = (0.30, 1.20)


def resolve_llm_usage_path(path: Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env_path = (os.getenv("JOBFLOW_LLM_USAGE_PATH") or "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_LLM_USAGE_PATH


def _estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    low = (model or "").strip().lower()
    if "ollama" in low or "llama" in low:
        return 0.0
    in_price, out_price = _DEFAULT_PRICE
    for prefix, prices in _PRICE_TABLE_PER_1M.items():
        if prefix in low:
            in_price, out_price = prices
            break
    return round((input_tokens / 1_000_000) * in_price + (output_tokens / 1_000_000) * out_price, 6)


def _load_raw(target: Path) -> dict[str, Any]:
    if not target.exists():
        return {"total_calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0, "by_feature": {}}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("total_calls", 0)
            data.setdefault("input_tokens", 0)
            data.setdefault("output_tokens", 0)
            data.setdefault("estimated_cost_usd", 0.0)
            data.setdefault("by_feature", {})
            return data
    except Exception:
        pass
    return {"total_calls": 0, "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0, "by_feature": {}}


def record_llm_usage(
    feature: str,
    provider: str,
    model: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record a single LLM call and persist atomically."""
    target = resolve_llm_usage_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = _load_raw(target)
    in_tok = max(0, int(input_tokens))
    out_tok = max(0, int(output_tokens))
    cost = _estimate_cost_usd(model, in_tok, out_tok)

    data["total_calls"] = int(data.get("total_calls", 0)) + 1
    data["input_tokens"] = int(data.get("input_tokens", 0)) + in_tok
    data["output_tokens"] = int(data.get("output_tokens", 0)) + out_tok
    data["estimated_cost_usd"] = round(float(data.get("estimated_cost_usd", 0.0)) + cost, 6)

    by_feat = dict(data.get("by_feature") or {})
    entry = dict(
        by_feat.get(feature)
        or {
            "calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "estimated_cost_usd": 0.0,
            "last_provider": "",
            "last_model": "",
        }
    )
    entry["calls"] = int(entry.get("calls", 0)) + 1
    entry["input_tokens"] = int(entry.get("input_tokens", 0)) + in_tok
    entry["output_tokens"] = int(entry.get("output_tokens", 0)) + out_tok
    entry["estimated_cost_usd"] = round(float(entry.get("estimated_cost_usd", 0.0)) + cost, 6)
    entry["last_provider"] = provider
    entry["last_model"] = model
    by_feat[feature] = entry
    data["by_feature"] = by_feat

    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(target.parent), delete=False, suffix=".tmp"
    ) as tmp:
        tmp.write(json.dumps(data, indent=2))
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, target)
    return data


def get_llm_usage_summary(path: Path | None = None) -> dict[str, Any]:
    """Return aggregated LLM call count, token totals, and estimated cost."""
    return _load_raw(resolve_llm_usage_path(path))
