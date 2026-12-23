"""Cross-Lab Tri-Lab LLM Router (OpenRouter + Direct Anthropic/Gemini/OpenAI Failover).

Eliminates single-model groupthink across pzil's specialist real estate desks:
  - Anthropic Lab: Adversarial Bear Critic, Zoning/Building Codes, Deal Structurer
  - OpenAI Lab:    Comps & Valuation, Financial Underwriting, Ownership & Deeds
  - Google Lab:    Location & Traffic, Development Pipeline & Copilot Fast Lookups
"""

from __future__ import annotations

import os

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from pzil.config import Settings

log = logging.getLogger("pzil.ai.llm")

ModelTier = Literal["fast", "reasoning"]


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


# Cross-lab assignment via OpenRouter (live-verified 3-Lab slugs + reliable failover)
TRILAB_DESK_MODELS: dict[str, tuple[str, str]] = {
    # desk_code -> (primary_openrouter_model, fallback_openrouter_model)
    "adversarial_bear":       ("anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5"),
    "zoning_codes":           ("anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5"),
    "deal_structurer":        ("anthropic/claude-sonnet-5.5", "deepseek/deepseek-v3.2"),
    "comps_valuation":        ("openai/gpt-4o-mini",          "deepseek/deepseek-v3.2"),
    "financial_underwriting": ("openai/gpt-4o-mini",          "deepseek/deepseek-v3.2"),
    "ownership_motivation":   ("openai/gpt-4o-mini",          "deepseek/deepseek-v3.2"),
    "location_traffic":       ("deepseek/deepseek-v3.2",      "anthropic/claude-haiku-5.5"),
    "development_pipeline":   ("deepseek/deepseek-v3.2",      "openai/gpt-4o-mini"),
}


class LLMRouter:
    """Multi-provider LLM router with Tri-Lab desk diversity and automatic failover."""

    def __init__(self, settings: Settings) -> None:
        self._s = settings

    @property
    def has_any_key(self) -> bool:
        return bool(
            self._s.openrouter_api_key
            or self._s.anthropic_api_key
            or self._s.gemini_api_key
            or self._s.openai_api_key
        )

    def _provider_chain(self, tier: ModelTier, *, desk_code: str | None = None) -> list[tuple[str, str]]:
        chain: list[tuple[str, str]] = []
        if desk_code and self._s.openrouter_api_key and desk_code in TRILAB_DESK_MODELS:
            m1, m2 = TRILAB_DESK_MODELS[desk_code]
            chain.append(("openrouter", m1))
            chain.append(("openrouter", m2))

        if tier == "reasoning":
            if self._s.openrouter_api_key:
                chain.append(("openrouter", self._s.openrouter_reasoning_model))
                chain.append(("openrouter", "anthropic/claude-haiku-5.5"))
                chain.append(("openrouter", "deepseek/deepseek-v3.2"))
                chain.append(("openrouter", "openai/gpt-4o-mini"))
            if self._s.anthropic_api_key:
                chain.append(("anthropic", self._s.anthropic_reasoning_model))
            if self._s.openai_api_key:
                chain.append(("openai", "gpt-4o"))
        else:
            if self._s.openrouter_api_key:
                chain.append(("openrouter", self._s.openrouter_fast_model))
                chain.append(("openrouter", "openai/gpt-4o-mini"))
                chain.append(("openrouter", "deepseek/deepseek-v3.2"))
                chain.append(("openrouter", "anthropic/claude-haiku-5.5"))
            if self._s.openai_api_key:
                chain.append(("openai", self._s.openai_fallback_model))
            if self._s.anthropic_api_key:
                chain.append(("anthropic", "claude-3-5-haiku-latest"))

        # Deduplicate while preserving order
        seen: set[tuple[str, str]] = set()
        deduped: list[tuple[str, str]] = []
        for item in chain:
            if item not in seen:
                seen.add(item)
                deduped.append(item)
        return deduped

    def complete(
        self,
        *,
        tier: ModelTier,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 1800,
        temperature: float = 0.1,
        desk_code: str | None = None,
        json_mode: bool = True,
    ) -> LLMResponse:
        chain = self._provider_chain(tier, desk_code=desk_code)
        if not chain:
            raise RuntimeError(
                "No LLM API key configured in pzil .env (set OPENROUTER_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY, or OPENAI_API_KEY)."
            )

        last_err: Exception | None = None
        for provider, model in chain:
            try:
                if provider == "openrouter":
                    return self._call_openrouter(model, system_prompt, user_prompt, max_tokens, temperature, json_mode)
                if provider == "anthropic":
                    return self._call_anthropic(model, system_prompt, user_prompt, max_tokens, temperature)
                if provider == "openai":
                    return self._call_openai(model, system_prompt, user_prompt, max_tokens, temperature, json_mode)
                if provider == "gemini":
                    return self._call_gemini(model, system_prompt, user_prompt, max_tokens, temperature, json_mode)
            except Exception as exc:  # noqa: BLE001
                log.warning("LLM failover %s/%s failed: %s", provider, model, str(exc)[:180])
                last_err = exc
                time.sleep(0.5)
        raise RuntimeError(f"All LLM providers failed for tier={tier} desk={desk_code}: {last_err}")

    def _call_openrouter(
        self, model: str, system_prompt: str, user_prompt: str, max_tokens: int, temperature: float, json_mode: bool
    ) -> LLMResponse:
        low_m = model.lower()
        is_anthropic = low_m.startswith("anthropic/")
        is_sonnet_or_opus = "claude-sonnet" in low_m or "claude-opus" in low_m
        effective_max = max(max_tokens, 4096) if is_sonnet_or_opus else max(max_tokens, 2400)
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": effective_max,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if is_sonnet_or_opus:
            body["reasoning"] = {"max_tokens": 1000}
        if json_mode and not is_anthropic:
            body["response_format"] = {"type": "json_object"}
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._s.openrouter_api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": os.environ.get("PZIL_PUBLIC_BASE_URL", "https://github.com/jdw2111/propzilla"),
                    "X-Title": "pzil NC Property Intelligence",
                },
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        text = str((choice.get("message") or {}).get("content") or "").strip()
        if not text:
            raise RuntimeError(f"Empty OpenRouter completion for {model}")
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            provider="openrouter",
            model=model,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )

    def _call_anthropic(
        self, model: str, system_prompt: str, user_prompt: str, max_tokens: int, temperature: float
    ) -> LLMResponse:
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self._s.anthropic_api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": max(max_tokens, 1600),
                    "temperature": temperature,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        blocks = data.get("content") or []
        text = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
        if not text:
            raise RuntimeError(f"Empty Anthropic completion for {model}")
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            provider="anthropic",
            model=model,
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
        )

    def _call_openai(
        self, model: str, system_prompt: str, user_prompt: str, max_tokens: int, temperature: float, json_mode: bool
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": max(max_tokens, 1600),
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {self._s.openai_api_key}", "Content-Type": "application/json"},
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()
        text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            provider="openai",
            model=model,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )

    def _call_gemini(
        self, model: str, system_prompt: str, user_prompt: str, max_tokens: int, temperature: float, json_mode: bool
    ) -> LLMResponse:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self._s.gemini_api_key}"
        gen_cfg: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max(max_tokens, 1600)}
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        with httpx.Client(timeout=90.0) as client:
            resp = client.post(
                url,
                json={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": gen_cfg,
                },
            )
            resp.raise_for_status()
            data = resp.json()
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise RuntimeError(f"Empty Gemini completion for {model}")
        meta = data.get("usageMetadata") or {}
        return LLMResponse(
            text=text,
            provider="gemini",
            model=model,
            input_tokens=int(meta.get("promptTokenCount") or 0),
            output_tokens=int(meta.get("candidatesTokenCount") or 0),
        )


def parse_json_object(text: str) -> dict[str, Any]:
    """Robustly extracts a JSON object from an LLM completion (tolerates markdown fences)."""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", s, re.S)
    if m:
        obj = json.loads(m.group(0))
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"Could not parse JSON object from LLM response: {s[:200]}")
