from __future__ import annotations

import httpx
import structlog

from app.config import get_settings

logger = structlog.get_logger(__name__)

_SYSTEM_PROMPT = (
    "You are the official Fleet Management Platform support assistant. "
    "Answer ONLY using the provided grounded facts about vehicle rentals, bookings, "
    "payments, refunds, KYC verification, subscriptions, and support tickets. "
    "Never invent pricing, discounts, or policies, and refuse non-platform topics."
)

_OPENAI_COMPATIBLE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
}

_DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "groq": "qwen/qwen3.8-27b",
    "gemini": "gemini-2.0-flash",
}


async def polish_assistant_reply(
    *,
    user_query: str,
    grounded_facts: list[str],
    fallback_reply: str,
) -> str:
    """Optionally refine a grounded deterministic reply via configured LLM, with safe fallback."""
    settings = get_settings()
    if settings.ai_provider == "none" or not settings.ai_api_key or not grounded_facts:
        return fallback_reply

    model = settings.ai_model or _DEFAULT_MODELS.get(settings.ai_provider, "gpt-4o-mini")
    facts_block = "\n".join(f"- {fact}" for fact in grounded_facts)
    prompt = f"User question: {user_query}\n\nGrounded facts:\n{facts_block}"

    try:
        async with httpx.AsyncClient(timeout=settings.ai_timeout_seconds) as client:
            if settings.ai_provider in _OPENAI_COMPATIBLE_URLS:
                response = await client.post(
                    _OPENAI_COMPATIBLE_URLS[settings.ai_provider],
                    headers={"Authorization": f"Bearer {settings.ai_api_key}"},
                    json={
                        "model": model,
                        "temperature": 0.2,
                        "max_tokens": 600,
                        "messages": [
                            {"role": "system", "content": _SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                    },
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                return (
                    content.strip()
                    if isinstance(content, str) and content.strip()
                    else fallback_reply
                )

            if settings.ai_provider == "gemini":
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model}:generateContent"
                )
                response = await client.post(
                    url,
                    params={"key": settings.ai_api_key},
                    json={
                        "system_instruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 350},
                    },
                )
                response.raise_for_status()
                candidates = response.json()["candidates"]
                text = candidates[0]["content"]["parts"][0]["text"]
                return text.strip() if isinstance(text, str) and text.strip() else fallback_reply
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning(
            "assistant_llm_fallback",
            provider=settings.ai_provider,
            error_type=type(exc).__name__,
        )

    return fallback_reply
