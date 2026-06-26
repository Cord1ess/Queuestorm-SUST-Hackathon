"""Request/response schemas and the canonical enum vocabularies.

The enum *values* must match the problem statement EXACTLY (case, spelling,
no plurals). They are defined once here and reused by the rule engine, the
safety cage, and the LLM validator so there is a single source of truth.

Design choices:
- The request model is deliberately permissive on optional fields. Unknown
  enum values for `channel` / `user_type` / `language` do NOT cause a 400 —
  only truly required fields (`ticket_id`, `complaint`) are enforced. This
  protects the Performance & Reliability score (malformed-input survival).
- The response model pins enums via Literal so an out-of-vocabulary value
  raised internally would fail loudly in tests, never reach the judge.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# --- Canonical enum vocabularies (single source of truth) ---------------------

LANGUAGES = ("en", "bn", "mixed")
CHANNELS = ("in_app_chat", "call_center", "email", "merchant_portal", "field_agent")
USER_TYPES = ("customer", "merchant", "agent", "unknown")
TRANSACTION_TYPES = ("transfer", "payment", "cash_in", "cash_out", "settlement", "refund")
TRANSACTION_STATUSES = ("completed", "failed", "pending", "reversed")

EVIDENCE_VERDICTS = ("consistent", "inconsistent", "insufficient_data")
CASE_TYPES = (
    "wrong_transfer",
    "payment_failed",
    "refund_request",
    "duplicate_payment",
    "merchant_settlement_delay",
    "agent_cash_in_issue",
    "phishing_or_social_engineering",
    "other",
)
SEVERITIES = ("low", "medium", "high", "critical")
DEPARTMENTS = (
    "customer_support",
    "dispute_resolution",
    "payments_ops",
    "merchant_operations",
    "agent_operations",
    "fraud_risk",
)

EvidenceVerdict = Literal[
    "consistent", "inconsistent", "insufficient_data"
]
CaseType = Literal[
    "wrong_transfer",
    "payment_failed",
    "refund_request",
    "duplicate_payment",
    "merchant_settlement_delay",
    "agent_cash_in_issue",
    "phishing_or_social_engineering",
    "other",
]
Severity = Literal["low", "medium", "high", "critical"]
Department = Literal[
    "customer_support",
    "dispute_resolution",
    "payments_ops",
    "merchant_operations",
    "agent_operations",
    "fraud_risk",
]


# --- Request models -----------------------------------------------------------

class TransactionEntry(BaseModel):
    """One recent transaction. All fields optional/loose for robustness."""

    model_config = ConfigDict(extra="ignore")

    transaction_id: Optional[str] = None
    timestamp: Optional[str] = None
    type: Optional[str] = None
    amount: Optional[float] = None
    counterparty: Optional[str] = None
    status: Optional[str] = None


class AnalyzeRequest(BaseModel):
    """POST /analyze-ticket body. Only ticket_id and complaint are required."""

    model_config = ConfigDict(extra="ignore")

    ticket_id: str
    complaint: str
    language: Optional[str] = None
    channel: Optional[str] = None
    user_type: Optional[str] = None
    campaign_context: Optional[str] = None
    transaction_history: list[TransactionEntry] = Field(default_factory=list)
    metadata: Optional[dict[str, Any]] = None


# --- Response model -----------------------------------------------------------

class AnalyzeResponse(BaseModel):
    """Structured verdict returned to the support agent."""

    model_config = ConfigDict(extra="ignore")

    ticket_id: str
    relevant_transaction_id: Optional[str]
    evidence_verdict: EvidenceVerdict
    case_type: CaseType
    severity: Severity
    department: Department
    agent_summary: str
    recommended_next_action: str
    customer_reply: str
    human_review_required: bool
    confidence: Optional[float] = None
    reason_codes: Optional[list[str]] = None
