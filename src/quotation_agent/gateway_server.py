"""Stateless Streamable HTTP MCP target for the deterministic quotation tools."""

from __future__ import annotations

import json
from typing import Any, ClassVar, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from quotation_agent import pricing_engine
from quotation_agent.config import get_settings
from quotation_agent.models import CanonicalRFQ, PartSpecInput, PricedLine, PricingPolicy

app = FastAPI(title="Quotation pricing tools")
PROTOCOL_VERSION = "2025-06-18"


class Tool(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: ClassVar[str]

    def run(self) -> dict[str, Any]:
        raise NotImplementedError


class PriceRFQ(Tool):
    """Price a canonical RFQ and evaluate its approval and review rules."""

    name = "price_canonical_rfq"
    rfq: CanonicalRFQ
    quote_date: str | None = None
    policy: PricingPolicy | None = None

    def run(self) -> dict[str, Any]:
        return pricing_engine.price_canonical_rfq(self.rfq, quote_date=self.quote_date, policy=self.policy).model_dump(mode="json")


class SimulateDiscount(Tool):
    """Calculate the margin impact of a proposed flat discount on priced lines."""

    name = "simulate_discount_margin_impact"
    quoted_lines: list[PricedLine]
    requested_discount_pct: float = Field(ge=0, le=100)

    def run(self) -> dict[str, Any]:
        return pricing_engine.simulate_discount_margin_impact(self.quoted_lines, self.requested_discount_pct)


class PricePart(Tool):
    """Price one part and return its priced line and review flags."""

    name = "price_single_part"
    part: PartSpecInput
    line_no: int = Field(ge=1)

    def run(self) -> dict[str, Any]:
        line, flags = pricing_engine.price_single_part(self.part, self.line_no, get_settings().target_gross_margin)
        return {"line": line.model_dump(mode="json"), "review_flags": [f.model_dump(mode="json") for f in flags]}


TOOLS: dict[str, type[Tool]] = {tool.name: tool for tool in (PriceRFQ, SimulateDiscount, PricePart)}


class RpcRequest(BaseModel):
    model_config = ConfigDict(strict=True)
    jsonrpc: Literal["2.0"]
    id: int | str | None = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


class ToolCall(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


def error(request_id: int | str | None, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


@app.get("/ping")
def ping() -> dict[str, str]:
    return {"status": "Healthy"}


@app.post("/mcp")
async def mcp(request: Request) -> Response:
    # This service-to-service target does not accept browser origins.
    if "origin" in request.headers:
        return Response(status_code=403)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return error(None, -32700, "Parse error")
    try:
        rpc = RpcRequest.model_validate(body)
    except ValidationError:
        return error(None, -32600, "Invalid Request")
    if "id" not in rpc.model_fields_set:
        return Response(status_code=202)

    result: dict[str, Any]
    if rpc.method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "quotation-pricing", "version": "0.1.0"},
        }
    elif rpc.method == "ping":
        result = {}
    elif rpc.method == "tools/list":
        result = {"tools": [
            {"name": tool.name, "description": tool.__doc__, "inputSchema": tool.model_json_schema()}
            for tool in TOOLS.values()
        ]}
    elif rpc.method == "tools/call":
        try:
            call = ToolCall.model_validate(rpc.params)
            tool = TOOLS.get(call.name)
            if tool is None:
                return error(rpc.id, -32602, "Unknown tool")
            arguments = tool.model_validate(call.arguments)
        except ValidationError as exc:
            return error(rpc.id, -32602, exc.json(include_input=False, include_url=False))
        output = arguments.run()
        result = {"content": [{"type": "text", "text": json.dumps(output)}], "structuredContent": output}
    else:
        return error(rpc.id, -32601, "Method not found")
    return JSONResponse({"jsonrpc": "2.0", "id": rpc.id, "result": result})
