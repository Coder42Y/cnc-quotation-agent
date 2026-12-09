# CNC AI Quotation Agent (Amazon Bedrock AgentCore + LangGraph)

An agentic quotation assistant for a precision CNC contract manufacturer. It ingests multi-format RFQs (Email, Excel, PowerPoint, PDF), normalizes them into a single canonical schema, calculates prices strictly through deterministic tools (zero LLM arithmetic), flags exceptions and cross-file conflicts, routes approvals, and generates a Quotation PDF, buyer reply email draft, and auditable internal review list.

---

## Architecture Overview

```mermaid
flowchart LR
    Inputs["Mixed RFQ Inputs\n(Email / XLSX / PPTX / PDF)"] --> Norm["Multi-Format Normalizer\n(Deterministic tables + LLM Email Extractor)"]
    Norm --> Runtime["AgentCore Runtime\n(LangGraph 4-Node Workflow)"]
    Runtime <--> Memory["AgentCore Memory\n(Customer Profile & RFQ Session)"]
    Runtime <--> Gateway["AgentCore Gateway\n(Deterministic Pricing & Rule Tools)"]
    Runtime --> Bedrock["Amazon Bedrock\n(Nova Lite · Email Extract & Draft Polish)"]
    Runtime --> Outputs["Outputs\n(Quotation PDF · Email Draft · Review List · Trace)"]
```

### Amazon Bedrock AgentCore Capability Mapping

| AgentCore Capability | Used? | Role & Rationale |
|---|---|---|
| **Runtime** | **Yes** | Hosts the LangGraph workflow behind `/ping` and `/invocations` with session isolation. |
| **Gateway** | **Yes** | Exposes deterministic Python pricing and approval tools (`price_canonical_rfq`) as governed targets, keeping all math out of LLM prompts. |
| **Memory** | **Yes** | Stores short-term RFQ session state (follow-up attachments/clarifications) and long-term customer context (delivery plant, quote history). |
| **Observability** | **Yes** | Records per-node latency, Gateway calls, Memory reads/writes, token usage, and estimated USD/MYR cost per quote. |
| **Identity** | **Not yet (Prod Roadmap)** | Single-tenant demo does not need enterprise IdP federation; in production, maps Sales Rep and Sales Manager roles for approval gating. |
| **Code Interpreter** | **No** | Pricing rules are fixed, auditable, and unit-tested; deterministic Gateway tools are faster, cheaper, and safer than dynamic sandbox code generation. |
| **Browser** | **No** | RFQ inputs arrive via email and document attachments with no web browsing required. |

### Production AWS Region & Cost Control

- **Production Region (Malaysian Customer Data)**: Persist customer data, RFQ files, Quotation PDFs, and audit logs in **`ap-southeast-5` (Malaysia / Kuala Lumpur)** for PDPA data residency and low latency to Shah Alam. Route stateless Bedrock/AgentCore inference to **`ap-southeast-1` (Singapore)** where model/service coverage requires it (AWS does not retain inference data for model training).
- **Keeping Cost per Quote Low**:
  1. **0-token deterministic parsing** for Excel, PowerPoint, and PDF tables.
  2. **0-token deterministic pricing** via Gateway Python tools.
  3. **Amazon Nova Lite** (`amazon.nova-lite-v1:0`) used only for unstructured email extraction and optional reply polishing (`< $0.002` USD / `< MYR 0.01` per quote).
  4. **AgentCore Memory** reuses customer metadata across follow-ups instead of re-sending full email threads.

---

## Commercial Rules & Assumptions

See [docs/SPEC.md](docs/SPEC.md) for the complete specification. Key rules:
- **Unit Cost**: `mass × material_price + cycle × machine_rate + finish + 250 / qty` (Line 1 `BRK-100` verified exact at `MYR 21.20`).
- **Gross Margin (25%)**: `list_unit_price = round(unit_cost / (1 - 0.25), 2)`.
- **Per-Line Volume Discounts**: `<500 pcs: 0%`, `500–999 pcs: 5%`, `>=1,000 pcs: 8%`.
- **Approval Routing**: Quotes `>= MYR 50,000` or requesting `> 8%` discount route to `PENDING_SALES_MANAGER`. Unapproved discounts are never applied to the customer PDF; instead a deterministic margin-impact simulation is attached to the internal Review List.
- **Cross-File Conflicts (`CVR-310`: 1,000 vs 800 pcs)**: Provisionally quoted at the commercial RFQ quantity (`1,000 pcs`) with status `CONFLICT_FLAGGED`, plus a deterministic `800 pcs` reference price in both PDF assumptions and the buyer reply email.

---

## Quickstart

### 1. Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. Run Automated Tests
```bash
pytest -v
```

### 3. Run via CLI
```bash
# Format A: Email only
python -m quotation_agent.cli sample_inputs/rfq_email.txt --out-dir outputs/email_only

# Format B: Excel + PowerPoint (produces identical quote totals)
python -m quotation_agent.cli sample_inputs/part_list.xlsx sample_inputs/part_spec.pptx --out-dir outputs/excel_pptx

# Full 4-file package (detects CVR-310 1,000 vs 800 pcs PDF conflict)
python -m quotation_agent.cli sample_inputs/rfq_email.txt sample_inputs/part_list.xlsx sample_inputs/part_spec.pptx sample_inputs/drawing_CVR-310_RevB.pdf --out-dir outputs/full_package
```

### 4. Launch Streamlit Demo UI
```bash
streamlit run app.py
```

### 5. Launch AgentCore Runtime HTTP Server
```bash
uvicorn quotation_agent.runtime_app:app --host 0.0.0.0 --port 8080
```

### 6. Switch to AWS Bedrock AgentCore Mode
Copy `.env.example` to `.env`, set `EXECUTION_MODE=agentcore`, configure AWS credentials (`AWS_REGION`, `BEDROCK_MODEL_ID`, `AGENTCORE_GATEWAY_URL`, `AGENTCORE_MEMORY_ID`), and run the same CLI/UI/Runtime entrypoint without code changes.

---

## Known Limits
- Scanned image-only PDFs (without embedded text) require an OCR step (e.g., Amazon Textract or Bedrock multimodal vision) before table extraction.
- Email-only vs Excel+PPTX parity requires customer metadata (delivery weeks, 15% discount request) to be present when running without the email body; part-level pricing totals remain 100% identical across formats.
- Approval workflow currently outputs `PENDING_SALES_MANAGER` state and review flags; production deployment should integrate AgentCore Identity + Slack/email approval callbacks.
