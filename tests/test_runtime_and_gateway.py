import base64
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from quotation_agent.gateway_server import app as gateway
from quotation_agent.runtime_app import app as runtime

SAMPLES = Path(__file__).resolve().parents[1] / "sample_inputs"
EMAIL = (SAMPLES / "rfq_email.txt").read_text()
PART = {
    "part_no": "BRK-100", "qty": 500, "material": "AL6061", "mass_kg": 0.40,
    "cycle_min": 6, "tolerance_mm": 0.10, "finish": "anodise",
    "source_format": "email", "source_file": "rfq.txt",
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("EXECUTION_MODE", "local")
    monkeypatch.setenv("LOCAL_MEMORY_PATH", str(tmp_path / "memory.json"))
    return TestClient(runtime)


def test_ping(client: TestClient) -> None:
    response = client.get("/ping")
    assert response.status_code == 200
    assert response.json()["status"] == "Healthy"
    assert response.json()["execution_mode"] == "local"


def test_invocations_deduplicate_across_files(client: TestClient) -> None:
    files = ["rfq_email.txt", "part_list.xlsx", "part_spec.pptx", "drawing_CVR-310_RevB.pdf"]
    response = client.post("/invocations", json={"file_paths": [str(SAMPLES / f) for f in files]})
    assert response.status_code == 200
    body = response.json()
    assert len(body["canonical_rfq"]["parts"]) == 5
    quote = body["quotation_result"]
    assert [line["part_no"] for line in quote["quoted_lines"]] == ["BRK-100", "SHF-220", "CVR-310"]
    assert quote["quoted_lines"][2]["status"] == "CONFLICT_FLAGGED"
    assert quote["grand_total"] == 74684.00
    assert "quotation_pdf_base64" not in body


def test_raw_email_with_pdf(client: TestClient) -> None:
    response = client.post("/invocations", json={
        "raw_email_text": EMAIL, "include_pdf_base64": True, "quote_date": "2026-11-02",
    })
    assert response.status_code == 200
    body = response.json()
    assert body["quotation_result"]["grand_total"] == 74684.00
    assert body["quotation_result"]["quote_date"] == "2026-11-02"
    pdf = PdfReader(BytesIO(base64.b64decode(body["quotation_pdf_base64"], validate=True)))
    assert "74,684.00" in " ".join(page.extract_text() for page in pdf.pages)


@pytest.mark.parametrize("qty", [0, -5])
def test_invalid_email_quantity_on_hold(client: TestClient, qty: int) -> None:
    response = client.post("/invocations", json={"raw_email_text": EMAIL.replace("500 pcs", f"{qty} pcs")})
    assert response.status_code == 200
    quote = response.json()["quotation_result"]
    held = next(line for line in quote["hold_lines"] if line["part_no"] == "BRK-100")
    assert held["qty"] == qty
    assert held["line_total"] is None
    assert quote["grand_total"] == 61254.00
    assert any(f["part_no"] == "BRK-100" and f["category"] == "MISSING_QTY" for f in quote["review_flags"])


def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
    response = TestClient(gateway).post("/mcp", json={
        "jsonrpc": "2.0", "id": "req-1", "method": method, "params": params,
    })
    assert response.status_code == 200
    body = response.json()
    assert (body["jsonrpc"], body["id"]) == ("2.0", "req-1")
    return body


def call(name: str, **arguments: Any) -> dict[str, Any]:
    result = rpc("tools/call", {"name": name, "arguments": arguments})["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def test_mcp_discovery() -> None:
    assert rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]["capabilities"] == {"tools": {}}
    notification = TestClient(gateway).post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert notification.status_code == 202
    assert notification.content == b""
    tools = rpc("tools/list", {})["result"]["tools"]
    assert {tool["name"]: tool["inputSchema"]["required"] for tool in tools} == {
        "price_canonical_rfq": ["rfq"], "price_single_part": ["part", "line_no"],
        "simulate_discount_margin_impact": ["quoted_lines", "requested_discount_pct"],
    }


def test_mcp_pricing_tools() -> None:
    quote = call("price_canonical_rfq", rfq={"rfq_id": "Q1", "customer_name": "Test", "parts": [PART]},
                 quote_date="2026-11-02")
    assert quote["grand_total"] == 13430
    assert quote["quote_date"] == "2026-11-02"
    part = call("price_single_part", part=PART, line_no=1)
    assert part["line"] == quote["quoted_lines"][0]
    assert part["review_flags"] == []
    impact = call("simulate_discount_margin_impact", quoted_lines=quote["quoted_lines"], requested_discount_pct=15)
    assert impact["standard_revenue_myr"] == 13430
    assert impact["requested_revenue_myr"] == 12015


@pytest.mark.parametrize(("method", "params", "code"), [
    ("unknown", {}, -32601),
    ("tools/call", {"name": "absent"}, -32602),
    ("tools/call", {"name": "price_single_part", "arguments": {"line_no": 1}}, -32602),
])
def test_rpc_errors(method: str, params: dict[str, Any], code: int) -> None:
    assert rpc(method, params)["error"]["code"] == code


def test_rpc_parse_error() -> None:
    body = TestClient(gateway).post("/mcp", content=b"{").json()
    assert body["id"] is None
    assert body["error"]["code"] == -32700


def test_managed_gateway_signs_and_routes_pricing(monkeypatch: pytest.MonkeyPatch) -> None:
    from urllib.request import Request

    from quotation_agent.config import Settings
    from quotation_agent.gateway_adapter import GatewayToolAdapter
    from quotation_agent.models import CanonicalRFQ

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    target = TestClient(gateway)

    def forward(request: Request, timeout: int) -> BytesIO:
        assert "/ap-southeast-1/bedrock-agentcore/aws4_request" in request.get_header("Authorization")
        assert timeout > 0
        message = json.loads(request.data)
        assert message["params"]["name"] == "pricing___price_canonical_rfq"
        message["params"]["name"] = "price_canonical_rfq"
        return BytesIO(target.post("/mcp", json=message).content)

    monkeypatch.setattr("urllib.request.urlopen", forward)
    adapter = GatewayToolAdapter(Settings(execution_mode="agentcore", aws_region="ap-southeast-1",
                                         agentcore_gateway_url="https://gateway.test/mcp", agentcore_gateway_target="pricing"))
    rfq = CanonicalRFQ.model_validate({"rfq_id": "Q1", "customer_name": "Test", "parts": [PART]})
    result, _ = adapter.invoke_pricing_tool(rfq)
    assert result.grand_total == 13430


def test_agentcore_memory_keeps_commercial_records_in_malaysia(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from quotation_agent.config import Settings
    from quotation_agent.memory_adapter import MemoryAdapter
    from quotation_agent.models import CanonicalRFQ
    from quotation_agent.pricing_engine import price_canonical_rfq

    monkeypatch.setenv("MEMORY_REFERENCE_SECRET_ARN", "test-secret")
    monkeypatch.setenv("QUOTATION_DATA_BUCKET", "test-bucket")
    secrets, events, storage = Mock(), Mock(), Mock()
    secrets.get_secret_value.return_value = {"SecretString": "local-test-key"}

    def regional_client(service: str, region_name: str) -> Mock:
        return {("secretsmanager", "ap-southeast-5"): secrets, ("bedrock-agentcore", "ap-southeast-1"): events}[
            service, region_name
        ]

    monkeypatch.setattr("boto3.client", regional_client)
    resource = Mock(return_value=storage)
    monkeypatch.setattr("boto3.resource", resource)
    rfq = CanonicalRFQ(rfq_id="RFQ-PRIVATE", customer_name="Private buyer")
    memory = MemoryAdapter(Settings(execution_mode="agentcore", agentcore_memory_id="test-memory"))
    memory.persist_quote_event(rfq, price_canonical_rfq(rfq))
    resource.assert_called_once_with("s3", region_name="ap-southeast-5")
    bucket = storage.Bucket.return_value
    write = bucket.put_object.call_args.kwargs
    assert json.loads(write["Body"])["rfq_id"] == rfq.rfq_id
    event = events.create_event.call_args.kwargs
    assert event["payload"] == [{"blob": {"record": write["Key"]}}]
    assert all(len(event[k]) == 64 for k in ("sessionId", "actorId"))
    assert rfq.rfq_id not in repr(event) and rfq.customer_name not in repr(event)

    events.list_events.return_value = {"events": [{"payload": event["payload"]}]}
    bucket.Object.return_value.get.return_value = {"Body": BytesIO(write["Body"])}
    context, _ = memory.recall_customer_context(rfq.customer_name, rfq.rfq_id)
    bucket.Object.assert_called_once_with(write["Key"])
    assert context["history"][0]["rfq_id"] == rfq.rfq_id
    assert events.list_events.call_args.kwargs["actorId"] == event["actorId"]
    assert events.list_events.call_args.kwargs["sessionId"] == event["sessionId"]
