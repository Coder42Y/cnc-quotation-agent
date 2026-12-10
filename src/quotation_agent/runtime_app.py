"""Amazon Bedrock AgentCore Runtime HTTP entrypoint (/ping, /invocations)."""

from __future__ import annotations

import base64
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, Literal, Optional
from urllib.parse import quote
from zipfile import BadZipFile

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pptx.exc import PackageNotFoundError
from pypdf.errors import PdfReadError
from pydantic import BaseModel, Field

from quotation_agent.config import Settings, get_settings
from quotation_agent.followup_agent import apply_followup_message
from quotation_agent.gateway_adapter import GatewayToolAdapter
from quotation_agent.graph import run_quotation_workflow
from quotation_agent.llm_client import BedrockLLMClient, summarize_usage
from quotation_agent.normalizer import normalize_and_merge_sources
from quotation_agent.models import CanonicalRFQ, FollowupAction, NonNegative, PricingPolicy, QuotationResult
from quotation_agent.pricing_engine import simulate_discount_margin_impact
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
        "status": "Healthy",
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


STATIC = Path(__file__).with_name("static")
# Wheels place the repository's sample_inputs directory inside the package.
SAMPLES = Path(__file__).with_name("sample_inputs")
if not SAMPLES.is_dir():
    SAMPLES = Path(__file__).resolve().parents[2] / "sample_inputs"

PRESETS = {
    "full": ("Load Full Package (4 files)", [
        "rfq_email.txt", "part_list.xlsx", "part_spec.pptx", "drawing_CVR-310_RevB.pdf",
    ]),
    "email": ("Email only", ["rfq_email.txt"]),
    "docs": ("Excel + PowerPoint", ["part_list.xlsx", "part_spec.pptx"]),
}
Mode = Literal["local", "pi", "agentcore"]
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def workbench() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
def web_config():
    cfg = get_settings()
    return {
        "execution_mode": cfg.execution_mode,
        "aws_region": cfg.aws_region,
        "data_residency_region": cfg.data_residency_region,
        "pi_model": cfg.pi_model,
        "default_policy": PricingPolicy(target_gross_margin=cfg.target_gross_margin,
                                        high_value_approval_threshold_myr=cfg.high_value_approval_threshold_myr),
        "sample_presets": {key: {"label": label, "files": files} for key, (label, files) in PRESETS.items()},
    }


def settings_for(mode: Mode | None) -> Settings:
    cfg = get_settings()
    return replace(cfg, execution_mode=mode) if mode else cfg


def upload_paths(files: list[UploadFile], folder: Path, names: set[str]) -> list[Path]:
    paths = []
    for upload in files:
        name = upload.filename or ""
        if (not name or "/" in name or "\\" in name or "\0" in name
                or Path(name).suffix.lower() not in {".txt", ".xlsx", ".pptx", ".pdf", ".xlsm"}):
            raise HTTPException(422, f"Unsupported RFQ filename: {name}")
        if name.casefold() in names:
            raise HTTPException(422, f"Duplicate filename: {name}")
        names.add(name.casefold())
        path = folder / name
        with path.open("wb") as target:
            shutil.copyfileobj(upload.file, target)
        paths.append(path)
    return paths


@app.post("/api/quote")
def web_quote(
    files: Annotated[list[UploadFile], File()] = [],
    raw_email_text: Annotated[str, Form()] = "",
    sample_preset: Annotated[Literal["", "full", "email", "docs"], Form()] = "",
    execution_mode: Annotated[Mode | None, Form()] = None,
    policy_json: Annotated[str | None, Form()] = None,
):
    paths = [SAMPLES / name for name in PRESETS[sample_preset][1]] if sample_preset else []
    if not (paths or files or raw_email_text.strip()):
        raise HTTPException(422, "Add an RFQ file, paste a buyer email, or choose a sample.")
    names = {path.name.casefold() for path in paths}
    if raw_email_text.strip():
        names.add("email_body.txt")
    with TemporaryDirectory() as folder:
        paths.extend(upload_paths(files, Path(folder), names))
        try:
            policy = PricingPolicy.model_validate_json(policy_json) if policy_json is not None else None
            rfq, result = run_quotation_workflow(paths, raw_email_text, settings=settings_for(execution_mode), policy=policy)
        except (ValueError, BadZipFile, PdfReadError, PackageNotFoundError) as exc:
            raise HTTPException(422, str(exc)) from exc
    return {"canonical_rfq": rfq, "quotation_result": result, "trace_events": result.execution_metadata["trace_events"]}


class RuntimeSelection(BaseModel):
    execution_mode: Mode


class RepriceRequest(RuntimeSelection):
    canonical_rfq: CanonicalRFQ
    policy: PricingPolicy


class FollowupRequest(RepriceRequest):
    quotation_result: QuotationResult
    message: str


@app.post("/api/followup")
def web_followup(req: FollowupRequest):
    try:
        rfq, result, reply, actions = apply_followup_message(
            req.canonical_rfq, req.quotation_result, req.message, req.policy, settings_for(req.execution_mode),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"canonical_rfq": rfq, "quotation_result": result, "assistant_reply": reply, "actions_taken": actions}


class ReviewDecision(RuntimeSelection):
    canonical_rfq: CanonicalRFQ
    quotation_result: QuotationResult
    base_revision: int
    review_id: str
    operation: Literal["confirm_qty", "record_price", "approve_discount", "decline_discount", "preview_discount"]
    value: NonNegative


@app.post("/api/review")
def web_review(req: ReviewDecision):
    q, rfq = req.quotation_result, req.canonical_rfq
    if req.base_revision != q.revision or q.rfq_id != rfq.rfq_id:
        raise HTTPException(409, "Open the matching quotation revision.")
    flag = next((item for item in q.review_flags if item.review_id == req.review_id), None)
    if flag is None:
        raise HTTPException(409, "This item is no longer open on this revision.")
    value = req.value
    if flag.input_kind in ("quantity", "quantity_choice") and req.operation == "confirm_qty":
        if not value.is_integer() or value < 1:
            raise HTTPException(422, "Enter a positive whole quantity.")
        if flag.input_kind == "quantity_choice" and value not in flag.quantity_choices:
            raise HTTPException(422, "Select a quantity from the conflicting sources.")
        message = f"Buyer confirmed {flag.part_no} = {int(value)} pcs."
        action = FollowupAction(action="update_part_qty", part_no=flag.part_no, qty=int(value), evidence=message)
    elif flag.input_kind == "unit_price" and req.operation == "record_price":
        message = f"Engineering confirmed {flag.part_no} at MYR {value:,.2f} per unit."
        if value != round(value, 2):
            raise HTTPException(422, "Enter the MYR price to two decimal places.")
        action = FollowupAction(action="set_engineering_price", part_no=flag.part_no, unit_price_myr=value, evidence=message)
    elif flag.input_kind == "discount" and req.operation in ("approve_discount", "decline_discount", "preview_discount"):
        if value > 100:
            raise HTTPException(422, "Enter a discount between 0 and 100 percent.")
        if req.operation == "preview_discount":
            return {"discount_preview": simulate_discount_margin_impact(q.quoted_lines, value)}
        approved = req.operation == "approve_discount"
        if not approved and value != rfq.requested_discount_pct:
            raise HTTPException(422, "Decline the percentage requested by the buyer.")
        message = f"Sales Manager {'approved' if approved else 'declined'} {value:g}% discount."
        action = FollowupAction(action="set_manager_discount", discount_pct=value, approved=approved, evidence=message)
    else:
        raise HTTPException(422, "This action does not apply to the selected review item.")
    try:
        rfq, result, reply, changes = apply_followup_message(
            rfq, q, message, q.pricing_policy, settings_for(req.execution_mode), review_action=action,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"canonical_rfq": rfq, "quotation_result": result, "assistant_reply": reply, "actions_taken": changes}


@app.post("/api/followup/files")
def web_followup_files(context: Annotated[str, Form()], files: Annotated[list[UploadFile], File()]):
    with TemporaryDirectory() as folder:
        paths = upload_paths(files, Path(folder), set())
        try:
            req = FollowupRequest.model_validate_json(context)
            settings = settings_for(req.execution_mode)
            extractor = BedrockLLMClient(settings)
            rfq = normalize_and_merge_sources(paths, email_extractor=extractor, previous=req.canonical_rfq)
            metadata = req.quotation_result.execution_metadata
            if extractor.usage_records:
                metadata.update(summarize_usage([*metadata.get("llm_usage", []), *extractor.usage_records]))
            rfq, result, reply, actions = apply_followup_message(
                rfq, req.quotation_result, req.message, req.policy, settings, llm_client=extractor,
                added_sources=tuple(p.name for p in paths),
            )
        except (ValueError, BadZipFile, PdfReadError, PackageNotFoundError) as exc:
            raise HTTPException(422, str(exc)) from exc
    return {"canonical_rfq": rfq, "quotation_result": result, "assistant_reply": reply, "actions_taken": actions}


@app.post("/api/policy-reprice")
def policy_reprice(req: RepriceRequest):
    result, _ = GatewayToolAdapter(settings_for(req.execution_mode)).invoke_pricing_tool(req.canonical_rfq, policy=req.policy)
    return {"quotation_result": result}


def parity_signature(rfq: CanonicalRFQ, result: QuotationResult):
    specs = {"line_no", "part_no", "description", "material", "qty", "tolerance_mm", "mass_kg", "cycle_min", "finish"}
    prices = {"line_no", "part_no", "qty", "status", "unit_cost", "list_unit_price", "discount_pct", "final_unit_price", "line_total"}
    return (rfq.rfq_id, [p.model_dump(include=specs) for p in rfq.parts],
            [p.model_dump(include=prices) for p in result.quoted_lines + result.hold_lines], result.grand_total)


@app.post("/api/parity")
def parity(req: RuntimeSelection):
    settings = settings_for(req.execution_mode)
    email, docs = [
        run_quotation_workflow([SAMPLES / name for name in PRESETS[preset][1]], quote_date="2026-11-02",
                               policy=PricingPolicy(), settings=settings, persist=False)
        for preset in ("email", "docs")
    ]
    return {"passed": parity_signature(*email) == parity_signature(*docs), "email_result": email[1], "docs_result": docs[1]}


class PdfRequest(BaseModel):
    quotation_result: QuotationResult


@app.post("/api/quote/pdf")
def quotation_pdf(req: PdfRequest) -> Response:
    filename = quote(f"{req.quotation_result.quote_no}.pdf", safe="")
    return Response(build_quotation_pdf_bytes(req.quotation_result), media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})
