"""Runtime configuration, loaded from environment variables.

No secrets are hard-coded. If LLM_API_KEY is empty or LLM_ENABLED is false,
the service runs in rules-only mode and never attempts an LLM call.
"""
from __future__ import annotations

import os

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # dotenv is optional at runtime
    pass


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
LLM_API_KEY: str = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL: str = os.getenv("LLM_MODEL", "llama-3.3-70b-versatile").strip()

try:
    LLM_TIMEOUT_S: float = float(os.getenv("LLM_TIMEOUT_S", "8"))
except ValueError:
    LLM_TIMEOUT_S = 8.0

LLM_ENABLED: bool = _as_bool(os.getenv("LLM_ENABLED"), True)

PORT: int = int(os.getenv("PORT", "8000"))


def llm_available() -> bool:
    """True only when an LLM call should be attempted."""
    return LLM_ENABLED and bool(LLM_API_KEY)
