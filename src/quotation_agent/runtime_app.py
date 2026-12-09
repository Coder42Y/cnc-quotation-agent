"""Amazon Bedrock AgentCore Runtime HTTP entrypoint (/ping, /invocations)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI
from pydantic import BaseModel, Field

from quotation_agent.config import get_settings
from quotation_agent.graph import run_quotation_workflow
from quotation_agent.pdf_generator import build_quotation_pdf_bytes

app = FastAPI(title="CNC AI Quotation Agent (AgentCore Runtime)", version="0.1.0")


class InvocationRequest(BaseModel):
    file_paths: list[str] = Field(default_factory=list)
    raw_email_text: Optional[str] = None
    quote_date: Optional[str] = None
    include_pdf_base64: bool = False


@app.get("/ping")
def ping() -> dict[str, str]:
    cfg = get_settings()
    return {
        "status": "healthy",
        "execution_mode": cfg.execution_mode,
        "inference_region": cfg.aws_region,
        "data_residency_region": cfg.data_residency_region,
    }


@app.post("/invocations")
def invocations(req: InvocationRequest) -> dict[str, Any]:
    rfq, result = run_quotation_workflow(
        file_paths=[Path(p) for p in req.file_paths],
        raw_email_text=req.raw_email_text,
        quote_date=req.quote_date,
    )
    payload: dict[str, Any] = {
        "canonical_rfq": rfq.model_dump(mode="json"),
        "quotation_result": result.model_dump(mode="json"),
    }
    if req.include_pdf_base64:
        pdf_bytes = build_quotation_pdf_bytes(result)
        payload["quotation_pdf_base64"] = base64.b64encode(pdf_bytes).decode("ascii")
    return payload
