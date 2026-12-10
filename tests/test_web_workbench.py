import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pypdf import PdfWriter

from quotation_agent.runtime_app import app


SAMPLES = Path(__file__).resolve().parents[1] / "sample_inputs"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("EXECUTION_MODE", "local")
    monkeypatch.setenv("LOCAL_MEMORY_PATH", str(tmp_path / "memory.json"))
    return TestClient(app)


@pytest.fixture
def full(client):
    response = client.post("/api/quote", data={"sample_preset": "full", "execution_mode": "local"})
    assert response.status_code == 200, response.text
    return response.json()


def test_home_and_config(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "Start a quotation" in home.text
    for path in ("/static/app.js", "/static/styles.css"):
        assert path in home.text and client.get(path).status_code == 200
    config = client.get("/api/config").json()
    assert config["execution_mode"] == "local"
    assert {"aws_region", "data_residency_region", "pi_model"} <= config.keys()
    assert config["default_policy"]["material_prices_myr_per_kg"]["AL6061"] == 18
    assert set(config["sample_presets"]) == {"full", "email", "docs"}


def test_sample_and_trace(full):
    result = full["quotation_result"]
    assert result["grand_total"] == 74684.0
    assert len(full["canonical_rfq"]["sources_used"]) == 4
    assert [event["node"] for event in full["trace_events"]] == [
        "ingest_and_normalize", "recall_memory", "price_via_gateway", "draft_and_persist",
    ]


def test_multipart_quote(client):
    names = ("part_list.xlsx", "part_spec.pptx")
    response = client.post("/api/quote", files=[("files", (name, (SAMPLES / name).read_bytes())) for name in names],
                           data={"execution_mode": "local", "policy_json": '{"target_gross_margin":0.20}'})
    assert response.status_code == 200, response.text
    result = response.json()["quotation_result"]
    assert result["grand_total"] < 74684
    assert set(result["execution_metadata"]["sources_used"]) == set(names)
    assert result["pricing_policy"]["target_gross_margin"] == 0.20


@pytest.mark.parametrize(("data", "files"), [
    ({}, []),
    ({"sample_preset": "other"}, []),
    ({"sample_preset": "email", "execution_mode": "unknown"}, []),
    ({"sample_preset": "email", "policy_json": '{"target_gross_margin":1}'}, []),
    ({}, [("files", ("rfq.exe", b"invalid"))]),
    ({}, [("files", ("../rfq.txt", b"invalid"))]),
    ({}, [("files", ("rfq.txt", b"x")), ("files", ("RFQ.txt", b"y"))]),
    ({"sample_preset": "full"}, [("files", ("part_list.xlsx", b"duplicate"))]),
])
def test_invalid_intake(client, data, files):
    assert client.post("/api/quote", data=data, files=files).status_code == 422


def test_followup_releases_hold(client, full):
    q = full["quotation_result"]
    assert "SPC-050" in [line["part_no"] for line in q["hold_lines"]]
    payload = {"canonical_rfq": full["canonical_rfq"], "quotation_result": q, "execution_mode": "local",
               "policy": q["pricing_policy"], "message": "Buyer confirmed SPC-050 = 300 pcs."}
    response = client.post("/api/followup", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    revised = body["quotation_result"]
    assert revised["revision"] == 2 and revised["quote_no"] in body["assistant_reply"]
    assert body["actions_taken"]
    assert next(line for line in revised["quoted_lines"] if line["part_no"] == "SPC-050")["qty"] == 300
    assert all(line["part_no"] != "SPC-050" for line in revised["hold_lines"])


def test_policy_preview(client, full, tmp_path):
    q = full["quotation_result"]
    memory = tmp_path / "memory.json"
    before = memory.read_bytes()
    policy = {**q["pricing_policy"], "cnc_3axis_rate_myr_per_min": 3.0}
    response = client.post("/api/policy-reprice", json={"canonical_rfq": full["canonical_rfq"],
                                                        "policy": policy, "execution_mode": "local"})
    assert response.status_code == 200, response.text
    preview = response.json()["quotation_result"]
    assert preview["grand_total"] > q["grand_total"]
    assert preview["revision"] == q["revision"]
    assert memory.read_bytes() == before


def test_parity(client, tmp_path):
    response = client.post("/api/parity", json={"execution_mode": "local"})
    assert response.status_code == 200, response.text
    parity = response.json()
    assert parity["passed"] is True
    for key in ("email_result", "docs_result"):
        assert parity[key]["grand_total"] == 74684.0
        assert parity[key]["quote_date"] == "2026-11-02"
    assert not (tmp_path / "memory.json").exists()


def test_pdf_attachment(client, full):
    response = client.post("/api/quote/pdf", json={"quotation_result": full["quotation_result"]})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert "attachment" in response.headers["content-disposition"]
    assert "QT-2026-118.pdf" in response.headers["content-disposition"]
    assert response.content.startswith(b"%PDF")

def supplement(client, quote, files, message=""):
    context = {**quote, "message": message, "execution_mode": "local",
               "policy": quote["quotation_result"]["pricing_policy"]}
    return client.post("/api/followup/files", data={"context": json.dumps(context)},
                       files=[("files", item) for item in files])


def test_followup_drawing_and_text_in_one_revision(client, tmp_path):
    first = client.post("/api/quote", data={"sample_preset": "email"}).json()
    drawing = "drawing_CVR-310_RevB.pdf"
    response = supplement(client, first, [(drawing, (SAMPLES / drawing).read_bytes())],
                          "Buyer confirmed SPC-050 = 300 pcs.")
    assert response.status_code == 200, response.text
    revised = response.json()
    rfq, result = revised["canonical_rfq"], revised["quotation_result"]
    assert result["revision"] == 2
    assert rfq["rfq_id"] == first["canonical_rfq"]["rfq_id"]
    assert rfq["sources_used"] == result["execution_metadata"]["sources_used"] == ["rfq_email.txt", drawing]
    assert len(rfq["parts"]) == 5
    assert rfq["conflicts"][0]["values_by_source"] == {"rfq_email.txt": 1000, drawing: 800}
    assert next(p for p in rfq["parts"] if p["part_no"] == "CVR-310")["drawing_rev"] == "B"
    assert next(p for p in result["quoted_lines"] if p["part_no"] == "SPC-050")["qty"] == 300
    events = next(iter(json.loads((tmp_path / "memory.json").read_text())["customers"].values()))["quotes"]
    assert [event["revision"] for event in events] == [1, 2]


def test_revised_workbook_preserves_other_parts_and_flags(client, full):
    workbook = Workbook()
    workbook.active.append(["Part no", "Qty"])
    workbook.active.append(["BRK-100", 750])
    content = BytesIO()
    workbook.save(content)
    response = supplement(client, full, [("part_list.xlsx", content.getvalue())])
    assert response.status_code == 200, response.text
    rfq, result = response.json()["canonical_rfq"], response.json()["quotation_result"]
    before = full["canonical_rfq"]
    assert result["revision"] == 2 and result["quote_date"] == full["quotation_result"]["quote_date"]
    assert rfq["sources_used"] == before["sources_used"] and rfq["conflicts"] == before["conflicts"]
    assert len(rfq["parts"]) == len(before["parts"])
    assert next(p for p in result["quoted_lines"] if p["part_no"] == "BRK-100")["qty"] == 750
    for field in ("material", "cycle_min", "mass_kg", "finish", "tolerance_mm"):
        assert rfq["parts"][0][field] == before["parts"][0][field]


def test_non_rfq_pdf_and_invalid_supplement_leave_quote_intact(client, full, tmp_path):
    blank = BytesIO()
    pdf = PdfWriter()
    pdf.add_blank_page(width=200, height=200)
    pdf.write(blank)
    files = [("scan.pdf", blank.getvalue())]
    before = (tmp_path / "memory.json").read_bytes()
    intake = client.post("/api/quote", files=[("files", files[0])])
    followup = supplement(client, full, [("rfq_email.txt", (SAMPLES / "rfq_email.txt").read_bytes()), *files])
    for response in (intake, followup):
        assert response.status_code == 422
        assert "text layer" in response.json()["detail"]
    assert "scan.pdf" in followup.json()["detail"]
    wrong = (SAMPLES / "rfq_email.txt").read_text().replace("RFQ-2026-118", "RFQ-OTHER")
    assert supplement(client, full, [("wrong.txt", wrong)]).status_code == 422
    assert supplement(client, full, [("drawing.exe", b"invalid")]).status_code == 422
    assert (tmp_path / "memory.json").read_bytes() == before


def test_item_decisions_and_discount_preview(client, full, tmp_path):
    def decide(snapshot, category, operation, value):
        q = snapshot["quotation_result"]
        flag = next(f for f in q["review_flags"] if f["category"] == category)
        return client.post("/api/review", json={**snapshot, "base_revision": q["revision"],
                           "review_id": flag["review_id"], "operation": operation,
                           "value": value, "execution_mode": "pi"})

    assert decide(full, "DATA_CONFLICT", "confirm_qty", 999).status_code == 422
    assert decide(full, "MISSING_QTY", "confirm_qty", 2.5).status_code == 422
    path = tmp_path / "memory.json"
    before = path.read_bytes()
    preview = decide(full, "DISCOUNT_APPROVAL", "preview_discount", 10).json()["discount_preview"]
    assert preview["requested_revenue_myr"] == 71794
    zero = decide(full, "DISCOUNT_APPROVAL", "preview_discount", 100).json()["discount_preview"]
    assert zero["requested_revenue_myr"] == 0 and zero["requested_gross_margin_pct"] is None
    assert path.read_bytes() == before
    revised = decide(full, "DATA_CONFLICT", "confirm_qty", 800).json()
    q = revised["quotation_result"]
    assert q["revision"] == 2 and "discount 8% → 5%" in revised["assistant_reply"]
    assert "Open review items: 5" in revised["assistant_reply"]
    assert "CVR-310" in q["execution_metadata"]["followup"]["line_changes"][0]
    third = decide(revised, "DISCOUNT_APPROVAL", "approve_discount", 10).json()["quotation_result"]
    assert third["revision"] == 3 and third["approval_status"] == "PENDING_SALES_MANAGER"
    assert {f["category"] for f in third["review_flags"]}.isdisjoint({"DATA_CONFLICT", "DISCOUNT_APPROVAL"})
