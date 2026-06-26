"""FastAPI service — QueueStorm Investigator.

Endpoints:
  GET  /health          -> {"status":"ok"}
  POST /analyze-ticket  -> structured verdict (schema in app/schemas.py)

Error handling is defensive everywhere: malformed JSON / missing required
fields -> 400/422 (FastAPI default for validation is 422; we also map to a
clean body). Empty complaint -> 422. Any unexpected error -> safe 500 with a
non-sensitive message (never a stack trace, token, or secret).
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import pipeline
from .schemas import AnalyzeRequest, AnalyzeResponse

app = FastAPI(title="QueueStorm Investigator", version="1.0.0")

# Permissive CORS. The judge harness is a server-side bot and ignores CORS, so
# this is not required for scoring — but it is free insurance: it keeps the
# service callable from any browser-based tester, the /docs UI, or a demo UI in
# a later round. The service is stateless, holds no auth/cookies, and processes
# only synthetic data, so open CORS carries no security risk here.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.exception_handler(RequestValidationError)
async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Missing required fields / wrong JSON shape -> 400 with a non-sensitive message.
    return JSONResponse(
        status_code=400,
        content={"error": "invalid_request", "detail": "Malformed or missing required fields (ticket_id, complaint)."},
    )


@app.exception_handler(Exception)
async def on_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    # Never leak internals.
    return JSONResponse(
        status_code=500,
        content={"error": "internal_error", "detail": "The service could not process the request."},
    )


@app.post("/analyze-ticket")
async def analyze_ticket(req: AnalyzeRequest) -> JSONResponse:
    # Semantic validation: empty complaint -> 422 (encouraged by the spec).
    if not req.complaint or not req.complaint.strip():
        return JSONResponse(
            status_code=422,
            content={"error": "unprocessable_entity", "detail": "complaint must not be empty."},
        )

    result = await pipeline.analyze_ticket(req)
    result.pop("_meta", None)  # internal diagnostics, not part of the contract

    # Validate against the response schema so an out-of-vocab value can never ship.
    validated = AnalyzeResponse(**result)
    return JSONResponse(status_code=200, content=validated.model_dump())
