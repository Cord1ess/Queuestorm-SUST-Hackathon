"""Safety cage — the deterministic layer that makes penalties impossible.

Three jobs:
  1. build_reply(): produce a safe customer_reply + recommended_next_action
     per (case_type, language), using approved phrasing only.
  2. scrub(): a defensive post-filter that detects and neutralizes any banned
     content (credential asks, refund/reversal promises, third-party redirects)
     in ANY text — including LLM-drafted text — before it leaves the service.
  3. coerce_enums(): force every enum field to a legal value, falling back to
     the rule-engine decision when an LLM returns something off-vocabulary.

Penalty rules enforced (from the rubric):
  -15  asking for PIN / OTP / password / full card number
  -10  promising refund / reversal / unblock / recovery without authority
  -10  directing the customer to a third party / non-official channel
"""
from __future__ import annotations

import re
from typing import Any, Optional

from . import schemas

# --- Banned content patterns --------------------------------------------------

# Credential REQUESTS. We must never ask for these. A WARNING not to share
# them ("never share your PIN", "do not share your OTP") is explicitly allowed
# and must NOT trip this — we strip negated/warning contexts before matching.
_CREDENTIAL_KEYWORD = (
    r"(pin|otp|one[\s-]?time\s?password|password|passcode|cvv|card\s?number|full\s?card)"
)
_CREDENTIAL_ASK = re.compile(
    r"\b("
    r"(share|send|give|provide|enter|tell|confirm|verify|type|forward)\s+"
    r"(me\s+|us\s+|your\s+|the\s+)*"
    r"(your\s+)?" + _CREDENTIAL_KEYWORD +
    r"|what\s+is\s+your\s+" + _CREDENTIAL_KEYWORD +
    r"|need\s+your\s+" + _CREDENTIAL_KEYWORD +
    r")\b",
    re.IGNORECASE,
)

# Phrases that mean "DON'T share credentials" — safe, must be excised before the
# ask-detector runs so the allowed warning line never reads as a request.
_CREDENTIAL_WARNING = re.compile(
    r"(never|do\s*not|don'?t|please\s+(never|do\s*not|don'?t))\s+"
    r"(share|give|send|provide|disclose|reveal|tell)\s+"
    r"[^.।]*?" + _CREDENTIAL_KEYWORD,
    re.IGNORECASE,
)

# Unauthorized financial PROMISES.
_REFUND_PROMISE = re.compile(
    r"\b("
    r"we\s+(will|'ll|have|are\s+going\s+to|hereby)\s+"
    r"(refund|reverse|reversed|return|credit|credited|unblock|unblocked|"
    r"restore|recover|reimburse)"
    r"|your\s+(refund|reversal|money)\s+(is|has\s+been|will\s+be)\s+"
    r"(processed|done|confirmed|approved|completed|reversed|returned)"
    r"|i\s+(will|'ll)\s+(refund|reverse|return|unblock)"
    r"|account\s+(is|has\s+been)\s+unblocked"
    r"|transaction\s+(has\s+been|is)\s+reversed"
    r")\b",
    re.IGNORECASE,
)

# Third-party / non-official redirect.
_THIRD_PARTY = re.compile(
    r"\b("
    r"call\s+(this|the\s+following)\s+number"
    r"|contact\s+(the\s+)?(agent|caller|third[\s-]?party|that\s+person|him|her)\s+directly"
    r"|whatsapp\s+(us|them|him|her|this)"
    r"|reach\s+out\s+to\s+(the\s+)?(caller|agent|him|her)\s+directly"
    r")\b",
    re.IGNORECASE,
)

_SAFE_CREDENTIAL_LINE = {
    "en": "Please never share your PIN, OTP, or password with anyone.",
    "bn": "অনুগ্রহ করে আপনার পিন, ওটিপি বা পাসওয়ার্ড কারো সাথে শেয়ার করবেন না।",
    "mixed": "Please never share your PIN, OTP, or password with anyone.",
}


def _violations(text: str) -> list[str]:
    out: list[str] = []
    # Remove allowed "never share your PIN/OTP" warnings before checking for asks,
    # so the safe warning line cannot be misread as a credential request.
    ask_text = _CREDENTIAL_WARNING.sub(" ", text)
    if _CREDENTIAL_ASK.search(ask_text):
        out.append("credential_request")
    if _REFUND_PROMISE.search(text):
        out.append("unauthorized_promise")
    if _THIRD_PARTY.search(text):
        out.append("third_party_redirect")
    return out


def scrub(text: str, language: str) -> tuple[str, list[str]]:
    """Return (safe_text, violations_found). If unsafe content is found, the
    text is discarded in favour of nothing here — callers decide the fallback.
    This function reports; build_reply guarantees safe defaults."""
    return text, _violations(text)


# --- Safe templates -----------------------------------------------------------

def _pin_line(lang: str) -> str:
    return _SAFE_CREDENTIAL_LINE.get(lang, _SAFE_CREDENTIAL_LINE["en"])


def build_reply(decision: dict[str, Any]) -> tuple[str, str]:
    """Deterministic, always-safe (customer_reply, recommended_next_action)."""
    lang = decision.get("language", "en")
    ct = decision["case_type"]
    txn = decision.get("relevant_transaction_id")
    verdict = decision["evidence_verdict"]
    facts = decision.get("facts", {})
    bn = lang == "bn"

    pin = _pin_line(lang)
    txn_ref = txn or ""

    # ---- Phishing ----
    if ct == "phishing_or_social_engineering":
        if bn:
            reply = ("কোনো তথ্য শেয়ার করার আগে যোগাযোগ করার জন্য ধন্যবাদ। আমরা কখনোই "
                     "আপনার পিন, ওটিপি বা পাসওয়ার্ড চাই না। অনুগ্রহ করে এগুলো কারো সাথে "
                     "শেয়ার করবেন না, এমনকি কেউ নিজেকে আমাদের প্রতিনিধি দাবি করলেও। "
                     "আমাদের ফ্রড টিমকে বিষয়টি জানানো হয়েছে।")
        else:
            reply = ("Thank you for reaching out before sharing any information. We never "
                     "ask for your PIN, OTP, or password under any circumstances. Please "
                     "do not share these with anyone, even if they claim to be from us. "
                     "Our fraud team has been notified of this incident.")
        action = ("Escalate to fraud_risk immediately. Confirm to the customer that the "
                  "company never asks for OTP/PIN. Log the reported contact for fraud "
                  "pattern analysis.")
        return reply, action

    # ---- Vague / insufficient (other) ----
    if ct == "other" or (verdict == "insufficient_data" and not txn and "ambiguous_match" not in decision.get("reason_codes", [])):
        if bn:
            reply = ("যোগাযোগের জন্য ধন্যবাদ। দ্রুত সাহায্য করতে অনুগ্রহ করে লেনদেন আইডি, "
                     "সংশ্লিষ্ট পরিমাণ এবং কী সমস্যা হয়েছে তা সংক্ষেপে জানান। " + pin)
        else:
            reply = ("Thank you for reaching out. To help you faster, please share the "
                     "transaction ID, the amount involved, and a short description of what "
                     "went wrong. " + pin)
        action = ("Reply to the customer requesting specific details: which transaction, "
                  "what amount, what went wrong, and approximate time.")
        return reply, action

    # ---- Ambiguous match (needs disambiguation) ----
    if verdict == "insufficient_data" and "ambiguous_match" in decision.get("reason_codes", []):
        if bn:
            reply = ("যোগাযোগের জন্য ধন্যবাদ। উক্ত তারিখে একই পরিমাণের একাধিক লেনদেন "
                     "দেখা যাচ্ছে। সঠিক লেনদেনটি শনাক্ত করতে অনুগ্রহ করে প্রাপকের নম্বরটি "
                     "জানান। " + pin)
        else:
            reply = ("Thank you for reaching out. We see multiple transactions of the same "
                     "amount on that date. Could you share the recipient's number so we can "
                     "identify the right transaction? " + pin)
        action = ("Reply asking for the disambiguating detail (e.g. recipient's number) to "
                  "identify the correct transaction. Do not initiate a dispute until the "
                  "transaction is confirmed.")
        return reply, action

    # ---- Wrong transfer ----
    if ct == "wrong_transfer":
        if bn:
            reply = (f"আপনার লেনদেন {txn_ref} সম্পর্কিত উদ্বেগ আমরা নোট করেছি। আমাদের "
                     f"ডিসপিউট টিম বিষয়টি পর্যালোচনা করবে এবং অফিসিয়াল চ্যানেলের মাধ্যমে "
                     f"আপনার সাথে যোগাযোগ করবে। " + pin)
        else:
            reply = (f"We have noted your concern about transaction {txn_ref}. Our dispute "
                     f"team will review the case carefully and contact you through official "
                     f"support channels. " + pin)
        action = (f"Verify {txn_ref} details with the customer and proceed per the "
                  f"wrong-transfer dispute workflow. Flag for human review.")
        return reply, action

    # ---- Payment failed ----
    if ct == "payment_failed":
        if bn:
            reply = (f"আমরা লক্ষ্য করেছি যে লেনদেন {txn_ref} এর কারণে অপ্রত্যাশিতভাবে "
                     f"ব্যালেন্স কেটে যেতে পারে। আমাদের পেমেন্ট টিম বিষয়টি যাচাই করবে এবং "
                     f"কোনো প্রযোজ্য পরিমাণ অফিসিয়াল চ্যানেলের মাধ্যমে ফেরত দেওয়া হবে। " + pin)
        else:
            reply = (f"We have noted that transaction {txn_ref} may have caused an "
                     f"unexpected balance deduction. Our payments team will review the case "
                     f"and any eligible amount will be returned through official channels. " + pin)
        action = (f"Investigate {txn_ref} ledger status. If balance was deducted on a "
                  f"failed payment, follow the standard reversal flow within SLA.")
        return reply, action

    # ---- Duplicate payment ----
    if ct == "duplicate_payment":
        if bn:
            reply = (f"লেনদেন {txn_ref} এর সম্ভাব্য ডুপ্লিকেট পেমেন্টের বিষয়টি আমরা নোট "
                     f"করেছি। আমাদের পেমেন্ট টিম বিলারের সাথে যাচাই করবে এবং কোনো প্রযোজ্য "
                     f"পরিমাণ অফিসিয়াল চ্যানেলের মাধ্যমে ফেরত দেওয়া হবে। " + pin)
        else:
            reply = (f"We have noted the possible duplicate payment for transaction {txn_ref}. "
                     f"Our payments team will verify with the biller and any eligible amount "
                     f"will be returned through official channels. " + pin)
        action = (f"Verify the duplicate with payments_ops. If the biller confirms a single "
                  f"charge, follow the reversal process for {txn_ref}.")
        return reply, action

    # ---- Agent cash-in ----
    if ct == "agent_cash_in_issue":
        if bn:
            reply = (f"আপনার লেনদেন {txn_ref} এর বিষয়ে আমরা অবগত হয়েছি। আমাদের এজেন্ট "
                     f"অপারেশন্স দল এটি দ্রুত যাচাই করবে এবং অফিসিয়াল চ্যানেলে আপনাকে "
                     f"জানাবে। " + pin)
        else:
            reply = (f"We have noted your concern about transaction {txn_ref}. Our agent "
                     f"operations team will verify it promptly and update you through "
                     f"official support channels. " + pin)
        action = (f"Investigate {txn_ref} pending status with agent operations. Confirm the "
                  f"settlement state and resolve within the standard cash-in SLA.")
        return reply, action

    # ---- Merchant settlement delay ----
    if ct == "merchant_settlement_delay":
        if bn:
            reply = (f"সেটেলমেন্ট {txn_ref} সম্পর্কিত আপনার উদ্বেগ আমরা নোট করেছি। আমাদের "
                     f"মার্চেন্ট অপারেশন্স দল ব্যাচ স্ট্যাটাস যাচাই করে অফিসিয়াল চ্যানেলে "
                     f"প্রত্যাশিত সময় জানাবে।")
        else:
            reply = (f"We have noted your concern about settlement {txn_ref}. Our merchant "
                     f"operations team will check the batch status and update you on the "
                     f"expected settlement time through official channels.")
        action = (f"Route to merchant_operations to verify the settlement batch status for "
                  f"{txn_ref}. If delayed, communicate a revised ETA to the merchant.")
        return reply, action

    # ---- Refund request ----
    if ct == "refund_request":
        if bn:
            reply = (f"যোগাযোগের জন্য ধন্যবাদ। সম্পন্ন মার্চেন্ট পেমেন্টের রিফান্ড মার্চেন্টের "
                     f"নিজস্ব নীতির উপর নির্ভর করে। আমরা সরাসরি মার্চেন্টের সাথে যোগাযোগ করার "
                     f"পরামর্শ দিচ্ছি। প্রয়োজনে আমরা সহায়তা করতে পারি। " + pin)
        else:
            reply = (f"Thank you for reaching out. Refunds for completed merchant payments "
                     f"depend on the merchant's own policy. We recommend contacting the "
                     f"merchant directly through official means. If you need help, please "
                     f"reply and we will guide you. " + pin)
        action = (f"Inform the customer that refund eligibility depends on the merchant's "
                  f"policy. Provide guidance on official ways to request a refund. Do not "
                  f"promise a refund.")
        return reply, action

    # ---- Fallback (should not happen) ----
    reply = ("Thank you for reaching out. Our support team will review your case and "
             "contact you through official support channels. " + pin)
    action = "Review the ticket and route to the appropriate team."
    return reply, action


# --- Enum coercion ------------------------------------------------------------

def coerce_enums(candidate: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    """Force every enum field to a legal value; fall back per-field on miss."""
    out = dict(candidate)

    def fix(field: str, allowed: tuple[str, ...]) -> None:
        val = out.get(field)
        if not isinstance(val, str) or val not in allowed:
            out[field] = fallback[field]

    fix("evidence_verdict", schemas.EVIDENCE_VERDICTS)
    fix("case_type", schemas.CASE_TYPES)
    fix("severity", schemas.SEVERITIES)
    fix("department", schemas.DEPARTMENTS)

    if not isinstance(out.get("human_review_required"), bool):
        out["human_review_required"] = fallback["human_review_required"]

    # relevant_transaction_id must be a string present in history or null.
    rtid = out.get("relevant_transaction_id")
    if rtid is not None and not isinstance(rtid, str):
        out["relevant_transaction_id"] = fallback["relevant_transaction_id"]

    return out


def finalize_text(text: str, fallback: str, language: str) -> str:
    """Guarantee a piece of free text is safe; replace with fallback if not."""
    if not isinstance(text, str) or not text.strip():
        return fallback
    if _violations(text):
        return fallback
    return text.strip()
