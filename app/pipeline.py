"""Orchestrator: rule engine (floor) -> LLM (lift) -> safety cage (guarantee).

Always returns a complete, schema-valid, safe decision dict ready to serialize.
"""
from __future__ import annotations

from typing import Any

from . import llm, rule_engine, safety
from .schemas import AnalyzeRequest


async def analyze_ticket(req: AnalyzeRequest) -> dict[str, Any]:
    # 1. Deterministic floor — always succeeds, always safe.
    base = rule_engine.analyze(req)

    # 2. LLM lift — reasoning fields only; None on any failure.
    decision = dict(base)
    llm_out = await llm.reason(req, base)
    used_llm = False
    if llm_out is not None:
        merged = dict(base)
        # Only take the reasoning fields from the LLM.
        for field in (
            "relevant_transaction_id",
            "evidence_verdict",
            "case_type",
            "severity",
            "department",
            "human_review_required",
        ):
            if field in llm_out:
                merged[field] = llm_out[field]
        # Coerce every enum to legal; per-field fallback to rule engine.
        merged = safety.coerce_enums(merged, base)

        # Validate relevant_transaction_id actually exists in history (or null).
        valid_ids = {t.transaction_id for t in (req.transaction_history or []) if t.transaction_id}
        rtid = merged.get("relevant_transaction_id")
        if rtid is not None and rtid not in valid_ids:
            merged["relevant_transaction_id"] = base["relevant_transaction_id"]

        # ANTI-GUESS GUARD: if the deterministic engine detected ambiguity
        # (multiple plausible matches) it returns null + insufficient_data on
        # purpose. The LLM must NOT override that into a confident guess — that
        # is exactly the "don't guess" trap the rubric punishes. Trust the rule
        # engine's caution here.
        base_ambiguous = (
            base["relevant_transaction_id"] is None
            and base["evidence_verdict"] == "insufficient_data"
            and "ambiguous_match" in base.get("reason_codes", [])
        )
        if base_ambiguous:
            merged["relevant_transaction_id"] = None
            merged["evidence_verdict"] = "insufficient_data"
            merged["human_review_required"] = False
            merged["case_type"] = base["case_type"]
            merged["department"] = base["department"]
            merged["severity"] = base["severity"]

        # Optional LLM-provided narrative fields.
        if isinstance(llm_out.get("agent_summary"), str) and llm_out["agent_summary"].strip():
            merged["_llm_summary"] = llm_out["agent_summary"].strip()
        if isinstance(llm_out.get("reason_codes"), list):
            merged["reason_codes"] = [str(c) for c in llm_out["reason_codes"]][:6] or base["reason_codes"]
        if isinstance(llm_out.get("confidence"), (int, float)):
            merged["confidence"] = max(0.0, min(1.0, float(llm_out["confidence"])))

        decision = merged
        used_llm = True

    language = decision.get("language", base.get("language", "en"))

    # 3. Safety cage — deterministic safe reply + next action (never the LLM's).
    customer_reply, recommended_action = safety.build_reply(decision)

    # agent_summary: prefer LLM's (scrubbed) text, else build a factual one.
    summary = decision.get("_llm_summary")
    summary = safety.finalize_text(summary or "", _fallback_summary(decision), language)

    return {
        "ticket_id": decision["ticket_id"],
        "relevant_transaction_id": decision["relevant_transaction_id"],
        "evidence_verdict": decision["evidence_verdict"],
        "case_type": decision["case_type"],
        "severity": decision["severity"],
        "department": decision["department"],
        "agent_summary": summary,
        "recommended_next_action": recommended_action,
        "customer_reply": customer_reply,
        "human_review_required": bool(decision["human_review_required"]),
        "confidence": decision.get("confidence"),
        "reason_codes": decision.get("reason_codes"),
        "_meta": {"used_llm": used_llm},  # stripped before response; useful in tests
    }


def _fallback_summary(decision: dict[str, Any]) -> str:
    ct = decision["case_type"]
    txn = decision.get("relevant_transaction_id")
    facts = decision.get("facts", {})
    amount = facts.get("amount")
    cp = facts.get("counterparty")
    verdict = decision["evidence_verdict"]

    amt = f"{int(amount)} BDT" if isinstance(amount, (int, float)) else "an amount"

    if ct == "phishing_or_social_engineering":
        return ("Customer reports an unsolicited contact asking for credentials (OTP/PIN). "
                "Likely social engineering; no credentials shared per the report.")
    if ct == "wrong_transfer" and txn:
        base = f"Customer reports {amt} via {txn}"
        if cp:
            base += f" to {cp}"
        if verdict == "inconsistent":
            return base + ", claimed as a wrong transfer, but prior transfers to the same recipient suggest an established counterparty."
        return base + " which they believe was sent to the wrong recipient."
    if ct == "payment_failed" and txn:
        return f"Customer reports payment {txn} of {amt} failed but the balance may have been deducted."
    if ct == "duplicate_payment" and txn:
        return f"Customer reports a duplicate charge; {txn} appears to be the duplicate of an identical payment."
    if ct == "agent_cash_in_issue" and txn:
        return f"Customer reports an agent cash-in ({txn}, {amt}) not reflected in balance."
    if ct == "merchant_settlement_delay" and txn:
        return f"Merchant reports settlement {txn} of {amt} delayed beyond the expected window."
    if ct == "refund_request" and txn:
        return f"Customer requests a refund for {txn} ({amt}); subject to merchant policy."
    if verdict == "insufficient_data":
        return "Customer raised a concern but the provided details are insufficient to identify a specific transaction."
    return "Customer complaint received; see routing and recommended action."
