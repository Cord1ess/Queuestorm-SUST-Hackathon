# QueueStorm Investigator

An internal **support copilot API** for a digital-finance platform (SUST CSE Carnival 2026 · Codex Community Hackathon · Preliminary Round). It reads one customer complaint plus that customer's recent transaction history, **investigates** which transaction the complaint refers to, judges whether the evidence supports the claim, classifies and routes the case, and drafts a **safe** customer reply — without ever asking for credentials or promising refunds it cannot authorize.

It is a copilot for human agents, **not** a financial decision-maker.

---

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Returns `{"status":"ok"}`. |
| `POST` | `/analyze-ticket` | Accepts a ticket, returns the structured verdict (schema below). |

Permissive **CORS** (`*`) is enabled so the API is callable from any browser-based client or the interactive `/docs` UI. The automated judge harness is a server-side bot and ignores CORS; this is enabled purely as no-risk insurance (the service is stateless, no auth/cookies, synthetic data only).

### Example

```bash
curl -X POST http://localhost:8000/analyze-ticket \
  -H "Content-Type: application/json" \
  -d '{
    "ticket_id": "TKT-001",
    "complaint": "I sent 5000 taka to a wrong number around 2pm today.",
    "language": "en",
    "transaction_history": [
      {"transaction_id":"TXN-9101","timestamp":"2026-04-14T14:08:22Z","type":"transfer","amount":5000,"counterparty":"+8801719876543","status":"completed"}
    ]
  }'
```

```json
{
  "ticket_id": "TKT-001",
  "relevant_transaction_id": "TXN-9101",
  "evidence_verdict": "consistent",
  "case_type": "wrong_transfer",
  "severity": "high",
  "department": "dispute_resolution",
  "agent_summary": "Customer reports 5000 BDT via TXN-9101 to +8801719876543 which they believe was sent to the wrong recipient.",
  "recommended_next_action": "Verify TXN-9101 details with the customer and proceed per the wrong-transfer dispute workflow. Flag for human review.",
  "customer_reply": "We have noted your concern about transaction TXN-9101. Our dispute team will review the case carefully and contact you through official support channels. Please never share your PIN, OTP, or password with anyone.",
  "human_review_required": true,
  "confidence": 0.9,
  "reason_codes": ["wrong_transfer"]
}
```

HTTP status codes: `200` success · `400` malformed/missing required fields · `422` empty complaint · `500` internal error (no stack traces, no secrets).

See [`sample_outputs.json`](sample_outputs.json) for outputs on all 10 public sample cases.

---

## Tech stack

- **Python 3.11 + FastAPI + Pydantic + Uvicorn** — Pydantic gives exact schema validation and clean 400/422 handling.
- **httpx** (async) for the optional LLM call, with a hard timeout.
- Single container, **no database, no GPU, no large local model weights**. ~2 vCPU / well under 4 GB RAM.

---

## Architecture: rules-first floor + LLM lift + safety cage

The request flows through three layers. **Every request returns a valid, safe `200` regardless of LLM availability.**

```
POST /analyze-ticket
  │
  ├─ 1. Validate (Pydantic)            → 400 / 422 on bad input, never crash
  │
  ├─ 2. Rule engine (deterministic)    → produces a COMPLETE candidate answer
  │       language detect · txn matching · evidence_verdict · case_type ·
  │       department · severity · escalation        (this is also the fallback)
  │
  ├─ 3. LLM reasoner (Groq, optional)
  │       reasons over the case with the rule answer as a hint;
  │       on timeout / error / bad JSON / no key → discarded, rules kept
  │
  ├─ 4. Safety cage (deterministic, MANDATORY)
  │       • enum coercion: every field forced to a legal value (else rule value)
  │       • customer_reply + recommended_next_action from safe templates only
  │       • banned-phrase scrubber on all outgoing text
  │
  └─ 5. Response-schema validation → 200 JSON
```

**Why this shape:** the rule engine alone is a complete, safe, submittable service (it passes all 10 public samples). The LLM only *improves* reasoning on hard hidden cases (romanized Banglish, fuzzy amounts, "established recipient vs. genuine wrong transfer"). Because safety wording lives in deterministic templates behind a scrubber, the LLM can never trigger a safety penalty.

---

## MODELS

| Model / engine | Where it runs | Role | Why chosen |
|---|---|---|---|
| **Deterministic rule engine** (`app/rule_engine.py`, `app/safety.py`) | In-process, always | Primary classifier + transaction matcher + **safety authority** + **fallback** | Zero cost, ~5 ms latency, never times out, immune to prompt injection. Owns all safety-critical text so penalties are structurally impossible. |
| **Groq `llama-3.3-70b-versatile`** (OpenAI-compatible API) | External API, optional | Evidence-reasoning *lift* for ambiguous/multilingual hidden cases | Free tier (no credit card), ~320 tok/s so it stays inside the ≤5 s latency-credit band, and Llama 3.3 70B reasons well on Bangla/Banglish. Used only for the reasoning fields; its output is validated and forced through the safety cage. |

**LLM usage is optional and degradable.** If `LLM_API_KEY` is empty, `LLM_ENABLED=false`, or the API is unreachable/rate-limited, the service runs **rules-only** and still returns correct, safe responses. The provider is **swappable via `LLM_BASE_URL`** (any OpenAI-compatible endpoint) — Groq is the default; Google Gemini, Cerebras, OpenRouter, or LongCat work by changing three env vars (see [`.env.example`](.env.example)).

**Cost reasoning:** one short completion per ticket (~600 max tokens, temperature 0), on a free tier — **$0**. The rule engine handles everything for free when no key is configured.

---

## Safety logic

Enforced deterministically, independent of the LLM:

1. **Never requests credentials.** No reply asks for PIN/OTP/password/card number. A *warning* not to share them is included and is explicitly distinguished from a request by the scrubber. (Penalty avoided: −15)
2. **Never promises financial action.** Replies use *"any eligible amount will be returned through official channels"*, never *"we will refund you"*. The scrubber checks both `customer_reply` and `recommended_next_action`. (Penalty avoided: −10)
3. **Never redirects to third parties.** Customers are directed only to official support channels. (Penalty avoided: −10)
4. **Prompt-injection resistant.** The complaint is treated strictly as data; instructions embedded in it are never followed. The LLM system prompt states this, and the safety cage is the final authority regardless of LLM output.
5. **Correct escalation.** Disputes, fraud, duplicates, agent cash-in, and ambiguous/inconsistent evidence are flagged `human_review_required: true`. Phishing is always `critical` + `fraud_risk`.

A white-box safety re-check runs over the final output in the test harness (`tests/run_samples.py --safety`), including adversarial prompt-injection and refund-bait probes.

---

## Runbook

### Run locally (Python)

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate     |  Linux/macOS:  source .venv/bin/activate
pip install -r requirements.txt

# Optional: enable the LLM lift
cp .env.example .env        # then set LLM_API_KEY=...   (leave blank for rules-only)

uvicorn app.main:app --host 0.0.0.0 --port 8000
```

`GET http://localhost:8000/health` → `{"status":"ok"}`.

### Run with Docker

```bash
docker build -t queuestorm .
# rules-only:
docker run -p 8000:8000 queuestorm
# with LLM lift (key passed via env, never baked into the image):
docker run -p 8000:8000 -e LLM_API_KEY=YOUR_KEY queuestorm
```

### Run the test suite

```bash
python -m tests.run_samples            # all 10 public samples, rules-only
python -m tests.run_samples --safety   # + adversarial safety probes
```

---

## Environment variables

| Name | Default | Notes |
|---|---|---|
| `LLM_ENABLED` | `true` | Set `false` to force rules-only. |
| `LLM_API_KEY` | *(empty)* | Groq API key (`gsk_...`). Empty ⇒ rules-only. **Never commit.** |
| `LLM_BASE_URL` | `https://api.groq.com/openai/v1` | Any OpenAI-compatible endpoint. |
| `LLM_MODEL` | `llama-3.3-70b-versatile` | |
| `LLM_TIMEOUT_S` | `8` | Hard timeout; on expiry the service falls back to rules. |
| `PORT` | `8000` | |

Secrets are passed via environment only. See [`.env.example`](.env.example). No real secrets are committed; `.env` and `apikey.txt` are git-ignored. Get a free Groq key (no credit card) at <https://console.groq.com>.

---

## Known limitations

- The rule engine matches transactions via keyword/amount/type heuristics across English, Bangla, and common romanized Banglish. Very unusual phrasings or amounts written entirely in words may be classified `other` / `insufficient_data` (a deliberately safe default that asks for clarification rather than guessing). The LLM lift narrows this gap when enabled.
- Native Bangla numerals (e.g. ২০০০) are read for routing but the rule engine's numeric amount-match relies on the transaction history's numeric `amount`, not on parsing Bangla digits from free text.
- LLM reasoning quality depends on the configured provider's availability and quota; the service degrades safely to rules when unavailable.
- All data is synthetic; no real payment system is integrated.

---

## Assumptions

- Timestamps in `transaction_history` are ISO 8601; relative time phrases in the complaint ("around 2pm", "yesterday") are matched heuristically, not by strict parsing.
- When the complaint plausibly matches more than one transaction, the service deliberately returns `relevant_transaction_id: null` + `insufficient_data` and asks for clarification rather than guessing — guessing a transaction is treated as the worse error.
- `ticket_id` and `complaint` are the only truly required input fields; all other fields (including `transaction_history`) are optional and may be missing or empty.
- Optional input enums (`channel`, `user_type`, `language`) are tolerated even if out of vocabulary, to maximise robustness under malformed input.

---

## Submission & compliance

- **Submission paths provided:** Live URL *(add yours)* · Docker image (`docker build`/`docker run` above) · code + this runbook. Any one is sufficient; the repo contains a full runbook so judges can redeploy.
- **Organizer access:** repository shared with GitHub handle **`bipulhf`**.
- **No real customer/payment data:** confirmed — only synthetic data is used; no real payment API is integrated.
- **No secrets committed:** confirmed — `.env` and `apikey.txt` are git-ignored; the repo contains only `.env.example` with placeholder values. Real keys are supplied via hosting-platform environment variables (deployed URL) or the submission form's private field (Docker/code fallback).
- **Deliverables included:** `README.md` (this file), [`requirements.txt`](requirements.txt), [`Dockerfile`](Dockerfile), [`.env.example`](.env.example), [`sample_outputs.json`](sample_outputs.json) (outputs for all 10 public sample cases), [`TEST.md`](TEST.md) (manual test guide), and the test harness in [`tests/`](tests/).

---

## Repository notes

- All code authored during the round. No real customer/payment data used.
- No secrets in the repo at any time (`.env`, `apikey.txt` git-ignored).
- Dependency file: [`requirements.txt`](requirements.txt).
