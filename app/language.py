"""Language detection for complaint text.

Returns one of: 'en', 'bn', 'mixed'. Used to pick the reply template language
(the customer_reply must be in the customer's language) and as a hint to the LLM.
"""
from __future__ import annotations

import re

# Bangla Unicode block: U+0980 .. U+09FF
_BANGLA_RE = re.compile(r"[ঀ-৿]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# Common romanized-Bangla (Banglish) tokens. Presence of several of these in
# otherwise-Latin text signals 'mixed' rather than 'en'.
_BANGLISH_TOKENS = {
    "taka", "tk", "tka", "vul", "bhul", "pathaisi", "pathiyechi", "pathালাম",
    "kete", "katche", "katlo", "nai", "nei", "ase", "ashe", "asheni", "aseni",
    "ekhono", "ekhon", "amar", "ami", "amake", "korte", "korechi", "koreche",
    "diye", "diyechi", "tader", "tar", "number", "nambar", "double", "duibar",
    "felse", "feleche", "hoyni", "hoynai", "kal", "raate", "shokal", "agent",
    "balance", "byalance", "refund", "ferot", "ferat",
}


def detect_language(text: str, declared: str | None = None) -> str:
    """Detect language. Trust a valid declared value if present."""
    if declared in ("en", "bn", "mixed"):
        return declared  # type: ignore[return-value]

    if not text:
        return "en"

    has_bangla = bool(_BANGLA_RE.search(text))
    has_latin = bool(_LATIN_RE.search(text))

    if has_bangla and has_latin:
        return "mixed"
    if has_bangla:
        return "bn"

    # Pure-Latin text: check for romanized Bangla (Banglish)
    lowered = text.lower()
    words = set(re.findall(r"[a-z]+", lowered))
    banglish_hits = len(words & _BANGLISH_TOKENS)
    if banglish_hits >= 2:
        return "mixed"

    return "en"
