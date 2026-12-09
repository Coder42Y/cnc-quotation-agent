"""Streamlit 3-tab demo UI for the CNC AI Quotation Agent."""

from __future__ import annotations

from dataclasses import replace
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from quotation_agent.config import get_settings
from quotation_agent.graph import run_quotation_workflow
from quotation_agent.pdf_generator import build_quotation_pdf_bytes

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_inputs"

st.set_page_config(
    page_title="CNC AI Quotation Agent · Amazon Bedrock AgentCore",
    layout="wide",
)

base_cfg = get_settings()

with st.sidebar:
    st.header("Runtime Settings")
    mode_options = ["pi", "local", "agentcore"]
    default_idx = mode_options.index(base_cfg.execution_mode) if base_cfg.execution_mode in mode_options else 1
    selected_mode = st.selectbox(
        "Execution Mode",
        options=mode_options,
        index=default_idx,
        help="local: instant deterministic (<0.1s) · pi: live LLM via server-18 pi (~25s) · agentcore: AWS Bedrock AgentCore",
    )
    cfg = replace(base_cfg, execution_mode=selected_mode)
    st.caption(
        f"Inference: `{cfg.aws_region}`  \n"
        f"Data Residency: `{cfg.data_residency_region}`"
    )

active_model_label = (
    cfg.bedrock_model_id
    if cfg.execution_mode == "agentcore"
    else (f"pi-runtime ({cfg.pi_model or 'default'})" if cfg.execution_mode == "pi" else "local-deterministic")
)

st.title("CNC AI Quotation Agent")
st.caption(
    f"Mode: `{cfg.execution_mode}` · Inference Region: `{cfg.aws_region}` · "
    f"Data Residency: `{cfg.data_residency_region}` · Model: `{active_model_label}`"
)

tab1, tab2, tab3 = st.tabs(
    [
        "1. Live Quote Runner",
        "2. Multi-Format Idempotency Check",
        "3. Observability & Cost Trace",
    ]
)


def _render_result(result, label_prefix: str) -> None:
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Quote No.", result.quote_no)
    c2.metric("Grand Total (MYR)", f"MYR {result.grand_total:,.2f}")
    c3.metric("Quoted / On Hold", f"{len(result.quoted_lines)} / {len(result.hold_lines)}")
    c4.metric("Approval Status", result.approval_status.value)

    st.subheader("Quoted Line Items")
    quoted_df = pd.DataFrame(
        [
            {
                "Line": l.line_no,
                "Part No": l.part_no,
                "Description": l.description,
                "Material": l.material,
                "Qty": l.qty_display,
                "Machine": l.machine_type,
                "Unit Cost (MYR)": l.unit_cost,
                "List Price": l.list_unit_price,
                "Discount %": l.discount_pct,
                "Unit Price": l.final_unit_price,
                "Line Total (MYR)": l.line_total,
                "Status": l.status.value,
            }
            for l in result.quoted_lines
        ]
    )
    st.dataframe(quoted_df, use_container_width=True, hide_index=True)

    if result.hold_lines:
        st.subheader("Lines Placed ON HOLD")
        hold_df = pd.DataFrame(
            [
                {
                    "Line": h.line_no,
                    "Part No": h.part_no,
                    "Description": h.description,
                    "Material": h.material,
                    "Qty": h.qty_display,
                    "Hold Reason": h.hold_reason,
                }
                for h in result.hold_lines
            ]
        )
        st.dataframe(hold_df, use_container_width=True, hide_index=True)

    st.subheader("Human Review List & Rule Traceability")
    flags_df = pd.DataFrame(
        [
            {
                "Severity": f.severity,
                "Category": f.category,
                "Part": f.part_no or "RFQ-level",
                "Owner": f.owner,
                "Summary": f.summary,
                "Details": f.details,
                "Recommended Action": f.recommended_action,
            }
            for f in result.review_flags
        ]
    )
    st.dataframe(flags_df, use_container_width=True, hide_index=True)

    with st.expander("Per-Line Deterministic Rule Trace (Audit Log)"):
        for line in result.quoted_lines + result.hold_lines:
            st.markdown(f"**Line {line.line_no} — {line.part_no} ({line.status.value})**")
            for step in line.rule_trace:
                st.text(f"  • {step}")

    col_left, col_right = st.columns([2, 1])
    with col_left:
        st.subheader("Buyer Reply Email Draft")
        st.text_area(
            "Draft",
            value=result.reply_email_draft,
            height=320,
            key=f"email_{label_prefix}",
            label_visibility="collapsed",
        )
    with col_right:
        st.subheader("Quotation PDF Export")
        pdf_bytes = build_quotation_pdf_bytes(result)
        st.download_button(
            label=f"Download {result.quote_no}.pdf",
            data=pdf_bytes,
            file_name=f"{result.quote_no}.pdf",
            mime="application/pdf",
            type="primary",
            key=f"pdf_{label_prefix}",
        )
        st.markdown("**Commercial Assumptions**")
        for a in result.assumptions:
            st.markdown(f"- {a}")


with tab1:
    preset = st.radio(
        "Select Sample Scenario or Upload Custom Files",
        [
            "Format A: Email Body Only (rfq_email.txt)",
            "Format B: Excel + PowerPoint (part_list.xlsx + part_spec.pptx)",
            "Full Package: All 4 Files (incl. drawing_CVR-310_RevB.pdf conflict)",
            "Custom Upload",
        ],
        horizontal=False,
    )

    uploaded_files = None
    if preset == "Custom Upload":
        uploaded_files = st.file_uploader(
            "Upload RFQ files (.txt, .xlsx, .pptx, .pdf)",
            type=["txt", "xlsx", "pptx", "pdf"],
            accept_multiple_files=True,
        )

    if st.button("Run Quotation Agent", type="primary"):
        try:
            spinner_msg = (
                "Running LangGraph workflow with live pi LLM (~20–30s)..."
                if cfg.execution_mode == "pi"
                else "Running LangGraph quotation workflow..."
            )
            with st.spinner(spinner_msg):
                if preset.startswith("Format A"):
                    paths = [SAMPLE_DIR / "rfq_email.txt"]
                    _, res = run_quotation_workflow(paths, settings=cfg)
                elif preset.startswith("Format B"):
                    paths = [SAMPLE_DIR / "part_list.xlsx", SAMPLE_DIR / "part_spec.pptx"]
                    _, res = run_quotation_workflow(paths, settings=cfg)
                elif preset.startswith("Full Package"):
                    paths = [
                        SAMPLE_DIR / "rfq_email.txt",
                        SAMPLE_DIR / "part_list.xlsx",
                        SAMPLE_DIR / "part_spec.pptx",
                        SAMPLE_DIR / "drawing_CVR-310_RevB.pdf",
                    ]
                    _, res = run_quotation_workflow(paths, settings=cfg)
                else:
                    if not uploaded_files:
                        st.warning("Please upload at least one RFQ file.")
                        st.stop()
                    with tempfile.TemporaryDirectory() as tmpdir:
                        tmp_paths = []
                        for uf in uploaded_files:
                            p = Path(tmpdir) / uf.name
                            p.write_bytes(uf.getvalue())
                            tmp_paths.append(p)
                        _, res = run_quotation_workflow(tmp_paths, settings=cfg)

            st.session_state["last_result"] = res
            st.success(f"Completed {res.quote_no} — Grand Total MYR {res.grand_total:,.2f} ({len(res.review_flags)} review flags)")
        except Exception as exc:
            st.error(f"Workflow execution failed: {exc}")

    if "last_result" in st.session_state:
        _render_result(st.session_state["last_result"], "live")

with tab2:
    st.markdown(
        "Runs the exact same RFQ (`RFQ-2026-118`) independently from **Email only** vs **Excel + PowerPoint** "
        "to verify deterministic multi-format idempotency."
    )
    if st.button("Run Side-by-Side Parity Test", type="primary"):
        try:
            with st.spinner("Running Email-only vs Excel + PowerPoint parity test..."):
                _, res_email = run_quotation_workflow(
                    [SAMPLE_DIR / "rfq_email.txt"], quote_date="2026-11-02", settings=cfg
                )
                _, res_docs = run_quotation_workflow(
                    [SAMPLE_DIR / "part_list.xlsx", SAMPLE_DIR / "part_spec.pptx"],
                    quote_date="2026-11-02",
                    settings=cfg,
                )
        except Exception as exc:
            st.error(f"Parity test failed: {exc}")
            st.stop()

        same_total = res_email.grand_total == res_docs.grand_total
        same_lines = [
            (l.part_no, l.qty, l.unit_cost, l.final_unit_price, l.line_total)
            for l in res_email.quoted_lines
        ] == [
            (l.part_no, l.qty, l.unit_cost, l.final_unit_price, l.line_total)
            for l in res_docs.quoted_lines
        ]
        if same_total and same_lines:
            st.success(
                f"PASS: Identical quotation across both formats — Grand Total MYR {res_email.grand_total:,.2f}"
            )
        else:
            st.error("MISMATCH detected between formats!")

        left, right = st.columns(2)
        with left:
            st.markdown("### Format A: Email Only")
            st.metric("Grand Total", f"MYR {res_email.grand_total:,.2f}")
            st.json([l.model_dump(include={"part_no", "qty", "unit_cost", "discount_pct", "final_unit_price", "line_total"}) for l in res_email.quoted_lines])
        with right:
            st.markdown("### Format B: Excel + PowerPoint")
            st.metric("Grand Total", f"MYR {res_docs.grand_total:,.2f}")
            st.json([l.model_dump(include={"part_no", "qty", "unit_cost", "discount_pct", "final_unit_price", "line_total"}) for l in res_docs.quoted_lines])

with tab3:
    st.markdown("Execution traces, Gateway tool invocations, Memory operations, and estimated LLM cost per quote.")
    if "last_result" not in st.session_state:
        st.info("Run a quote in Tab 1 first to inspect live observability traces.")
    else:
        meta = st.session_state["last_result"].execution_metadata
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Input Tokens", meta.get("total_input_tokens", 0))
        m2.metric("Output Tokens", meta.get("total_output_tokens", 0))
        m3.metric("Est. Cost (USD)", f"${meta.get('estimated_cost_usd', 0.0):.6f}")
        m4.metric("Est. Cost (MYR)", f"MYR {meta.get('estimated_cost_myr', 0.0):.4f}")

        st.subheader("LangGraph / AgentCore Trace Events")
        st.json(meta.get("trace_events", []))

        st.subheader("Customer Memory Context")
        st.json(meta.get("customer_memory", {}))
