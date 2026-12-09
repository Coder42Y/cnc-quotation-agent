"""End-to-end workflow, idempotency, PDF generation, and AgentCore Runtime tests."""

from pathlib import Path

from quotation_agent.config import Settings
from quotation_agent.graph import run_quotation_workflow
from quotation_agent.models import ApprovalStatus, LineStatus
from quotation_agent.pdf_generator import build_quotation_pdf_bytes

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_inputs"


def test_e2e_idempotency_email_vs_excel_pptx(tmp_path):
    settings = Settings(
        execution_mode="local",
        local_memory_path=str(tmp_path / "memory.json"),
    )

    _, res_email = run_quotation_workflow(
        [SAMPLE_DIR / "rfq_email.txt"], quote_date="2026-11-02", settings=settings
    )
    _, res_docs = run_quotation_workflow(
        [SAMPLE_DIR / "part_list.xlsx", SAMPLE_DIR / "part_spec.pptx"],
        quote_date="2026-11-02",
        settings=settings,
    )

    assert res_email.grand_total == res_docs.grand_total == 74684.00
    assert [
        (l.part_no, l.qty, l.unit_cost, l.discount_pct, l.final_unit_price, l.line_total)
        for l in res_email.quoted_lines
    ] == [
        (l.part_no, l.qty, l.unit_cost, l.discount_pct, l.final_unit_price, l.line_total)
        for l in res_docs.quoted_lines
    ]
    assert [h.part_no for h in res_email.hold_lines] == ["SPC-050", "HSG-400"]
    assert [h.part_no for h in res_docs.hold_lines] == ["SPC-050", "HSG-400"]


def test_e2e_full_package_flags_all_5_sample_issues_and_builds_pdf(tmp_path):
    settings = Settings(
        execution_mode="local",
        local_memory_path=str(tmp_path / "memory.json"),
    )

    _, res = run_quotation_workflow(
        [
            SAMPLE_DIR / "rfq_email.txt",
            SAMPLE_DIR / "part_list.xlsx",
            SAMPLE_DIR / "part_spec.pptx",
            SAMPLE_DIR / "drawing_CVR-310_RevB.pdf",
        ],
        quote_date="2026-11-02",
        settings=settings,
    )

    assert res.approval_status == ApprovalStatus.PENDING_SALES_MANAGER
    categories = {f.category for f in res.review_flags}
    assert {
        "DATA_CONFLICT",
        "MISSING_QTY",
        "OUT_OF_SPEC",
        "DISCOUNT_APPROVAL",
        "HIGH_VALUE_APPROVAL",
        "DELIVERY_RISK",
    }.issubset(categories)

    cvr = next(l for l in res.quoted_lines if l.part_no == "CVR-310")
    assert cvr.status == LineStatus.CONFLICT_FLAGGED
    assert "800 pcs" in res.reply_email_draft
    assert "SPC-050" in res.reply_email_draft
    assert "15%" in res.reply_email_draft

    pdf_bytes = build_quotation_pdf_bytes(res)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1500
