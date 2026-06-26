"""Deterministic investigator — the guaranteed-safe floor and LLM fallback.

Given a validated request, it produces a complete decision dict:
    relevant_transaction_id, evidence_verdict, case_type, severity,
    department, human_review_required, confidence, reason_codes, plus
    `language` and a short `summary_facts` blob used by the safety cage.

It never raises on normal input; callers still wrap it defensively.

The complaint is treated strictly as DATA. We only ever scan it for keywords
and numbers — we never execute or follow instructions embedded in it.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from .language import detect_language
from .schemas import AnalyzeRequest, TransactionEntry

# --- Keyword signals (English + Bangla script + romanized Banglish) -----------

_SIGNALS: dict[str, list[str]] = {
    "phishing_or_social_engineering": [
        "otp", "pin", "password", "pass word", "card number", "cvv",
        "someone called", "claiming to be", "claim to be", "asked for my",
        "share my", "verify my account", "account will be blocked", "scam",
        "fraud", "suspicious call", "suspicious sms", "phishing",
        "ওটিপি", "পিন", "পাসওয়ার্ড", "ফোন দিয়ে", "প্রতারণা", "ব্লক হয়ে যাবে",
        "কেউ ফোন", "চেয়েছে", "scam call",
    ],
    "duplicate_payment": [
        "twice", "two times", "double", "duplicate", "charged again",
        "deducted twice", "two times deducted", "double charge",
        "দুইবার", "দুবার", "ডাবল", "দুই বার কেটে",
        "duibar", "dui bar", "double kete", "double katche",
    ],
    "agent_cash_in_issue": [
        "agent", "cash in", "cash-in", "cashin", "deposited", "agent point",
        "এজেন্ট", "ক্যাশ ইন", "ক্যাশইন", "জমা দিয়েছি", "জমা দিলাম",
    ],
    "merchant_settlement_delay": [
        "settlement", "settle", "settled", "payout", "my sales", "merchant account",
        "সেটেলমেন্ট", "সেটল", "পরিশোধ হয়নি",
    ],
    "payment_failed": [
        "failed", "fail", "transaction failed", "payment failed", "recharge failed",
        "but my balance was deducted", "balance deducted", "but balance",
        "ফেইল", "ফেল", "ব্যর্থ", "টাকা কেটে নিয়েছে",
        "fail", "fail hoise", "kete niyeche", "kete niyche",
    ],
    "wrong_transfer": [
        "wrong number", "wrong person", "wrong recipient", "sent to wrong",
        "wrong account", "by mistake", "mistakenly", "typed it wrong",
        "didn't get it", "did not get it", "didn't receive", "did not receive",
        "hasn't received", "has not received", "not received", "never received",
        "didnt get", "didnt receive",
        "ভুল নম্বর", "ভুল মানুষ", "ভুল করে", "ভুল অ্যাকাউন্ট", "পায়নি", "পাইনি",
        "vul number", "bhul number", "vul manush", "vul kore", "paini", "pai nai",
    ],
    "refund_request": [
        "refund", "money back", "return my money", "changed my mind",
        "don't want it", "do not want it", "cancel",
        "রিফান্ড", "টাকা ফেরত", "ফেরত চাই", "মন পরিবর্তন",
        "ferot", "ferat", "taka ferot",
    ],
}

# Order matters: earlier = higher priority when multiple signals fire.
_CASE_PRIORITY = [
    "phishing_or_social_engineering",
    "duplicate_payment",
    "agent_cash_in_issue",
    "merchant_settlement_delay",
    "payment_failed",
    "wrong_transfer",
    "refund_request",
]

# case_type -> (department, base_severity, human_review_required)
_ROUTING: dict[str, tuple[str, str, bool]] = {
    "wrong_transfer": ("dispute_resolution", "high", True),
    "payment_failed": ("payments_ops", "high", False),
    "refund_request": ("customer_support", "low", False),
    "duplicate_payment": ("payments_ops", "high", True),
    "merchant_settlement_delay": ("merchant_operations", "medium", False),
    "agent_cash_in_issue": ("agent_operations", "high", True),
    "phishing_or_social_engineering": ("fraud_risk", "critical", True),
    "other": ("customer_support", "low", False),
}

_VAGUE_MARKERS = [
    "something is wrong", "something wrong", "check my money", "check my account",
    "problem with my", "issue with my", "help me", "please check",
    "কিছু একটা সমস্যা", "টাকা ঠিক নেই", "চেক করুন",
]

_TYPE_HINTS: dict[str, str] = {
    "recharge": "payment", "bill": "payment", "electricity": "payment",
    "mobile": "payment", "payment": "payment", "paid": "payment",
    "sent": "transfer", "transfer": "transfer", "send": "transfer",
    "cash in": "cash_in", "cash-in": "cash_in", "deposit": "cash_in",
    "settlement": "settlement", "settle": "settlement",
    "refund": "refund",
}


# --- Helpers ------------------------------------------------------------------

def _contains_any(text: str, needles: list[str]) -> bool:
    return any(n in text for n in needles)


def _extract_amounts(text: str) -> list[float]:
    """Pull numeric amounts. Handles '5000', '5,000', '5k', 'five thousand' (basic)."""
    amounts: list[float] = []

    # 5k / 2k style
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*k\b", text.lower()):
        amounts.append(float(m.group(1)) * 1000)

    # plain numbers with optional commas, but not the 'k' ones already caught
    for m in re.finditer(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", text):
        raw = m.group(0).replace(",", "")
        try:
            val = float(raw)
        except ValueError:
            continue
        # ignore obvious non-amounts like years
        if 1 <= val <= 10_000_000:
            amounts.append(val)

    # de-dup, keep order
    seen: set[float] = set()
    out: list[float] = []
    for a in amounts:
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def _txn_type_hint(text: str) -> Optional[str]:
    for kw, t in _TYPE_HINTS.items():
        if kw in text:
            return t
    return None


def _classify(text: str) -> str:
    for case in _CASE_PRIORITY:
        if _contains_any(text, _SIGNALS[case]):
            return case
    return "other"


def _is_vague(text: str, amounts: list[float]) -> bool:
    """Vague = a generic worry with no amount, no txn id, no specific signal."""
    stripped = text.strip()
    if len(stripped) <= 60 and _contains_any(text, _VAGUE_MARKERS) and not amounts:
        return True
    return False


def _find_txn_id_mention(text: str, txns: list[TransactionEntry]) -> Optional[str]:
    upper = text.upper()
    for t in txns:
        if t.transaction_id and t.transaction_id.upper() in upper:
            return t.transaction_id
    return None


# --- Main entry ---------------------------------------------------------------

def analyze(req: AnalyzeRequest) -> dict[str, Any]:
    complaint = req.complaint or ""
    text = complaint.lower()
    language = detect_language(complaint, req.language)
    txns = req.transaction_history or []

    amounts = _extract_amounts(complaint)
    type_hint = _txn_type_hint(text)
    case_type = _classify(text)
    reason_codes: list[str] = [case_type]

    # ---- Phishing short-circuit: critical, no txn needed --------------------
    if case_type == "phishing_or_social_engineering":
        dept, sev, review = _ROUTING[case_type]
        return _decision(
            req, language, relevant_txn=None, verdict="insufficient_data",
            case_type=case_type, severity=sev, department=dept,
            human_review=True, confidence=0.95,
            reason_codes=["phishing", "credential_protection", "critical_escalation"],
            facts={"kind": "phishing"},
        )

    # ---- Transaction matching ----------------------------------------------
    explicit_id = _find_txn_id_mention(complaint, txns)
    matched: Optional[TransactionEntry] = None
    ambiguous = False

    if explicit_id:
        matched = next((t for t in txns if t.transaction_id == explicit_id), None)
        reason_codes.append("explicit_txn_id")
    elif txns:
        # Score each txn by amount match, type hint, status signal.
        scored: list[tuple[int, TransactionEntry]] = []
        for t in txns:
            score = 0
            if amounts and t.amount is not None and t.amount in amounts:
                score += 3
            if type_hint and t.type == type_hint:
                score += 2
            if case_type == "payment_failed" and t.status == "failed":
                score += 2
            if case_type == "agent_cash_in_issue" and t.type == "cash_in":
                score += 2
            if case_type == "merchant_settlement_delay" and t.type == "settlement":
                score += 2
            if case_type == "wrong_transfer" and t.type == "transfer":
                score += 1
            scored.append((score, t))

        scored.sort(key=lambda x: x[0], reverse=True)
        best_score = scored[0][0]
        top = [t for s, t in scored if s == best_score and s > 0]

        if best_score == 0:
            matched = None
        elif len(top) == 1:
            matched = top[0]
        else:
            # Multiple equally-plausible matches.
            if case_type == "duplicate_payment":
                # Point at the LATEST (the suspected duplicate).
                matched = _latest(top)
                reason_codes.append("biller_verification_required")
            else:
                ambiguous = True
                matched = None
                reason_codes.append("ambiguous_match")

    # ---- duplicate_payment without explicit multi-match: find the pair ------
    if case_type == "duplicate_payment" and matched is None and txns:
        dup = _find_duplicate(txns, amounts)
        if dup is not None:
            matched = dup
            reason_codes.append("biller_verification_required")
        else:
            ambiguous = True

    # ---- Vague complaint ----------------------------------------------------
    if _is_vague(text, amounts) and matched is None:
        return _decision(
            req, language, relevant_txn=None, verdict="insufficient_data",
            case_type="other", severity="low", department="customer_support",
            human_review=False, confidence=0.6,
            reason_codes=["vague_complaint", "needs_clarification"],
            facts={"kind": "vague"},
        )

    # ---- Evidence verdict ---------------------------------------------------
    verdict = "insufficient_data"
    if matched is not None:
        verdict = "consistent"
        # Inconsistency check for wrong_transfer: established recipient pattern.
        if case_type == "wrong_transfer" and matched.counterparty:
            prior = [
                t for t in txns
                if t is not matched
                and t.counterparty == matched.counterparty
                and t.type == "transfer"
            ]
            if len(prior) >= 2:
                verdict = "inconsistent"
                reason_codes = ["wrong_transfer_claim", "established_recipient_pattern",
                                "evidence_inconsistent"]
    elif ambiguous:
        verdict = "insufficient_data"
        if "ambiguous_match" not in reason_codes:
            reason_codes.append("needs_clarification")

    # ---- Routing / severity / escalation ------------------------------------
    dept, sev, review = _ROUTING.get(case_type, _ROUTING["other"])

    if verdict == "inconsistent" and case_type == "wrong_transfer":
        sev = "medium"          # contested claim, not confirmed
        review = True
    if ambiguous:
        review = False          # ask for clarification, don't escalate a guess yet
        sev = _ROUTING.get(case_type, ("", "medium", False))[1]
        if case_type == "wrong_transfer":
            sev = "medium"

    confidence = _confidence(verdict, matched is not None, ambiguous, explicit_id is not None)

    return _decision(
        req, language, relevant_txn=(matched.transaction_id if matched else None),
        verdict=verdict, case_type=case_type, severity=sev, department=dept,
        human_review=review, confidence=confidence, reason_codes=reason_codes,
        facts={
            "kind": case_type,
            "amount": (matched.amount if matched else (amounts[0] if amounts else None)),
            "counterparty": (matched.counterparty if matched else None),
            "status": (matched.status if matched else None),
            "txn_type": (matched.type if matched else type_hint),
            "user_type": req.user_type,
        },
    )


def _latest(txns: list[TransactionEntry]) -> TransactionEntry:
    def key(t: TransactionEntry) -> str:
        return t.timestamp or ""
    return max(txns, key=key)


def _find_duplicate(
    txns: list[TransactionEntry], amounts: list[float]
) -> Optional[TransactionEntry]:
    """Find a duplicate pair (same amount+counterparty), return the later one."""
    groups: dict[tuple[Any, Any], list[TransactionEntry]] = {}
    for t in txns:
        key = (t.amount, t.counterparty)
        groups.setdefault(key, []).append(t)
    candidates = [g for g in groups.values() if len(g) >= 2]
    if not candidates:
        return None
    # Prefer a group whose amount matches the complaint, else the first dup group.
    chosen = None
    for g in candidates:
        if amounts and g[0].amount in amounts:
            chosen = g
            break
    if chosen is None:
        chosen = candidates[0]
    return _latest(chosen)


def _confidence(verdict: str, matched: bool, ambiguous: bool, explicit: bool) -> float:
    if explicit and matched:
        return 0.93
    if verdict == "consistent" and matched:
        return 0.9
    if verdict == "inconsistent":
        return 0.75
    if ambiguous:
        return 0.65
    return 0.6


def _decision(
    req: AnalyzeRequest,
    language: str,
    *,
    relevant_txn: Optional[str],
    verdict: str,
    case_type: str,
    severity: str,
    department: str,
    human_review: bool,
    confidence: float,
    reason_codes: list[str],
    facts: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ticket_id": req.ticket_id,
        "relevant_transaction_id": relevant_txn,
        "evidence_verdict": verdict,
        "case_type": case_type,
        "severity": severity,
        "department": department,
        "human_review_required": human_review,
        "confidence": round(confidence, 2),
        "reason_codes": reason_codes,
        "language": language,
        "facts": facts,
    }
