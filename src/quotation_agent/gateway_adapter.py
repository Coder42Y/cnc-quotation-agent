"""AgentCore Gateway adapter for deterministic pricing and rule tools.

In `local` mode, tools execute in-process against the exact same Python functions
packaged as AgentCore Gateway Lambda/MCP targets in `agentcore` mode.
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional
import urllib.request

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import NoCredentialsError

from quotation_agent.config import Settings, get_settings
from quotation_agent.models import CanonicalRFQ, PricingPolicy, QuotationResult
from quotation_agent.pricing_engine import price_canonical_rfq


class GatewayToolAdapter:
    """Unified client for deterministic quotation tools via AgentCore Gateway."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def invoke_pricing_tool(
        self, rfq: CanonicalRFQ, quote_date: Optional[str] = None, policy: Optional[PricingPolicy] = None
    ) -> tuple[QuotationResult, dict[str, Any]]:
        start = time.perf_counter()

        if self.settings.execution_mode == "agentcore":
            if not self.settings.agentcore_gateway_url:
                raise ValueError("AGENTCORE_GATEWAY_URL is required in agentcore mode")
            target = self.settings.agentcore_gateway_target
            payload = {
                "jsonrpc": "2.0",
                "id": "price-rfq-1",
                "method": "tools/call",
                "params": {
                    "name": f"{target}___price_canonical_rfq" if target else "price_canonical_rfq",
                    "arguments": {
                        "rfq": rfq.model_dump(mode="json"),
                        "quote_date": quote_date,
                        **({"policy": policy.model_dump(mode="json")} if policy is not None else {}),
                    },
                },
            }
            data = json.dumps(payload).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            }
            if target:
                credentials = boto3.Session().get_credentials()
                if credentials is None:
                    raise NoCredentialsError()
                signed = AWSRequest(method="POST", url=self.settings.agentcore_gateway_url, data=data, headers=headers)
                SigV4Auth(credentials.get_frozen_credentials(), "bedrock-agentcore", self.settings.aws_region).add_auth(signed)
                headers = dict(signed.headers)
            req = urllib.request.Request(
                self.settings.agentcore_gateway_url,
                data=data,
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            if "error" in body:
                raise RuntimeError(f"AgentCore Gateway tool error: {body['error']}")
            result_data = body["result"]["structuredContent"]
            result = QuotationResult.model_validate(result_data)
            if policy is not None and result.pricing_policy != policy:
                raise RuntimeError("Gateway did not apply the requested pricing policy; deploy the matching tool version.")
            transport = f"agentcore-gateway-mcp ({self.settings.agentcore_gateway_url})"
        else:
            result = price_canonical_rfq(rfq, settings=self.settings, quote_date=quote_date, policy=policy)
            transport = "local-gateway-inprocess"

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        trace = {
            "tool": "price_canonical_rfq",
            "transport": transport,
            "duration_ms": duration_ms,
            "quoted_lines": len(result.quoted_lines),
            "hold_lines": len(result.hold_lines),
            "flags_emitted": len(result.review_flags),
            "grand_total_myr": result.grand_total,
        }
        return result, trace
