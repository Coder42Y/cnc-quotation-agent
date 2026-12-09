<div align="center">

# CNC AI Quotation Agent

**Deterministic multi-format CNC quoting on Amazon Bedrock AgentCore & LangGraph**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C?style=flat-square)](src/quotation_agent/graph.py)
[![Amazon Bedrock AgentCore](https://img.shields.io/badge/AWS-Bedrock%20AgentCore-FF9900?style=flat-square&logo=amazonwebservices&logoColor=white)](#amazon-bedrock-agentcore-architecture)
[![Pricing Engine](https://img.shields.io/badge/Pricing-100%25%20Deterministic-0D9488?style=flat-square)](src/quotation_agent/pricing_engine.py)
[![Tests](https://img.shields.io/badge/pytest-23%20passed-16A34A?style=flat-square)](tests/)

*Ingest mixed-format RFQs (Email, Excel, PowerPoint, PDF) → normalize into one canonical schema → price with deterministic tools (zero LLM math) → flag conflicts & route approvals → generate Quotation PDF, buyer reply draft, and auditable review list.*

[Quickstart](#-quickstart) · [Architecture](#-amazon-bedrock-agentcore-architecture) · [Sample Output](#-sample-quotation-output) · [Pricing & Rules](#-deterministic-pricing--exception-rules) · [Region & Cost](#-production-region--cost-per-quote) · [Full Spec](docs/SPEC.md)

</div>

---

## Why This Architecture?

Precision CNC shops receive the same RFQ split across emails, Excel sheets, PowerPoint spec decks, and PDF drawings—often with conflicting quantities or non-standard tolerances. Letting an LLM calculate prices directly causes hallucinated margins and inconsistent quotes across formats.

This agent separates **reasoning** from **arithmetic**:
- **Multi-format idempotency**: Excel, PowerPoint, and PDF tables are parsed deterministically (0 tokens); unstructured email text is extracted into the exact same `CanonicalRFQ` schema. The same RFQ yields the exact same MYR quote regardless of input format.
- **Zero-hallucination pricing**: Every material rate, machine hourly rate, setup amortization, 25% gross margin markup, and volume discount tier executes in unit-tested Python tools behind **AgentCore Gateway**.
- **Human-in-the-loop governance**: Missing quantities, out-of-spec materials/tolerances, cross-file conflicts, non-standard discounts, and high-value quotes are automatically flagged with an assigned owner and rule trace.
- **Dual-mode execution**: Runs offline locally (`EXECUTION_MODE=local`) for development and switches to live AWS (`EXECUTION_MODE=agentcore`) via environment variables with zero code changes.

---

## Amazon Bedrock AgentCore Architecture

<div align="center">
  <img src="docs/assets/architecture.png" alt="CNC AI Quotation Agent Architecture on Amazon Bedrock AgentCore" width="100%" />
</div>

### AgentCore 7-Capability Mapping

| Capability | Used? | Role & Engineering Rationale |
|---|:---:|---|
| **Runtime** | **Yes** | Hosts the 4-node LangGraph workflow behind standard FastAPI `GET /ping` and `POST /invocations` endpoints with container isolation (`Dockerfile`). |
| **Gateway** | **Yes** | Exposes deterministic pricing, margin simulation, and approval tools (`price_canonical_rfq`, `simulate_discount_margin_impact`) over JSON-RPC / MCP so the LLM never performs arithmetic. |
| **Memory** | **Yes** | Persists short-term RFQ session state (follow-up attachments/clarifications) and long-term customer context (delivery plant, quote history). Falls back to `.data/memory_store.json` locally. |
| **Observability** | **Yes** | Captures per-node latency, Gateway transport telemetry, Memory operations, Bedrock token usage, and estimated USD/MYR cost per quote. |
| **Identity** | **Prod Roadmap** | Not required for a single-tenant local/sandbox demo; in production, maps Sales Rep and Sales Manager roles for approval gating. |
| **Code Interpreter** | **No** | Pricing formulas are fixed, auditable, and unit-tested; deterministic Gateway tools are faster, cheaper, and safer than dynamic sandbox code execution. |
| **Browser** | **No** | All RFQ inputs arrive as email text or document attachments with no web scraping or portal automation needed. |

---

## Sample Quotation Output

Running the fictional sample package (`RFQ-2026-118`, 4 files) produces an auditable PDF, buyer reply draft, and internal review list. Both **Email-only** and **Excel + PowerPoint** runs produce the exact same line totals (`MYR 74,684.00`).

<table>
  <tr>
    <td width="52%" valign="top">
      <a href="docs/assets/quotation_preview.png">
        <img src="docs/assets/quotation_preview.png" alt="Generated Quotation PDF Preview (QT-2026-118)" width="100%" />
      </a>
      <p align="center"><sub>Actual ReportLab PDF output rendered from <code>QT-2026-118.pdf</code></sub></p>
    </td>
    <td width="48%" valign="top">

**Quoted Summary (`QT-2026-118`)**

| Part | Qty | Cost | Disc. | Unit (MYR) | Total (MYR) |
|---|---:|---:|---:|---:|---:|
| `BRK-100` | 500 | 21.20 | 5% | 26.86 | 13,430.00 |
| `SHF-220` | 200 | 40.89 | 0% | 54.52 | 10,904.00 |
| `CVR-310`* | 1,000 | 41.05 | 8% | 50.35 | 50,350.00 |
| **Grand Total** | | | | | **74,684.00** |

*\*`CVR-310` is marked `CONFLICT_FLAGGED` (commercial RFQ `1,000 pcs` vs drawing `800 pcs`); an `800 pcs` reference price (`MYR 52.07/unit`, `MYR 41,656.00`) is automatically added to PDF notes and the buyer draft.*

**Lines Placed `ON HOLD` (Excluded from Total)**
- `SPC-050` (Spacer) — Quantity `TBC` (`MISSING_QTY` → Buyer)
- `HSG-400` (Valve housing) — `Ti Gr5` + `±0.005 mm` (`OUT_OF_SPEC` → Manufacturing Engineer)

**Approval Status**: `PENDING_SALES_MANAGER`
- Triggered by both `15%` non-standard discount request (PDF stays at standard tiers; margin simulation attached) and `MYR 74,684.00 >= MYR 50,000.00` large-quote threshold.

</td>
  </tr>
</table>

<details>
<summary><strong>Inspect Line 1 deterministic audit trace</strong> (<code>BRK-100</code>, exact worked example = MYR 21.20)</summary>

```text
Material table [AL6061]: MYR 18.00/kg
Tolerance ±0.1 mm >= ±0.05 mm -> CNC 3-axis @ MYR 2.00/min
Finish: Anodise -> standard Anodise rate MYR 1.50/part
Material cost: 0.40 kg x MYR 18.00/kg = MYR 7.20
Machining cost: 6 min x MYR 2.00/min = MYR 12.00
Setup amortization: MYR 250.00 / 500 = MYR 0.50/unit
Unit cost = MYR 21.20
Gross margin (25%): MYR 21.20 / (1 - 0.25) = MYR 28.27
Qty 500 >= 500 pcs -> 5.0% standard volume discount
Final unit price = MYR 28.27 x (1 - 5.0%) = MYR 26.86
Line total = 500 x MYR 26.86 = MYR 13,430.00
```

</details>

---

## Deterministic Pricing & Exception Rules

| Rule | Policy Implemented in `pricing_engine.py` |
|---|---|
| **Material rates** | `AL6061` = `MYR 18.00/kg`, `SS304` = `MYR 22.00/kg`, others → `ON_HOLD` |
| **Machine rates** | `±tol >= 0.05 mm` → 3-axis `MYR 2.00/min`; `0.02 <= ±tol < 0.05 mm` → 5-axis `MYR 3.50/min`; `< 0.02 mm` → `ON_HOLD` |
| **Finish & setup** | `Anodise` / `Clear anodise` = `MYR 1.50/part`; `None` = `0.00`; Setup = `MYR 250.00 / qty` |
| **Selling price** | `list_unit_price = round(unit_cost / (1 - 0.25), 2)` (25% target gross margin) |
| **Volume tiers** | Per-line qty: `< 500` → `0%`, `500–999` → `5%`, `>= 1,000` → `8%` |
| **Approvals** | Requested discount `> 8%` or `grand_total >= MYR 50,000.00` → `PENDING_SALES_MANAGER` |

---

## Quickstart

### 1. Setup (Python 3.11+)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. Run Automated Tests
```bash
pytest -v
```

### 3. Run via CLI (Multi-Format Parity & Full Package)
```bash
# Format A: Email only
python -m quotation_agent.cli sample_inputs/rfq_email.txt --out-dir outputs/email_only

# Format B: Excel + PowerPoint (identical line prices & grand total)
python -m quotation_agent.cli sample_inputs/part_list.xlsx sample_inputs/part_spec.pptx --out-dir outputs/excel_pptx

# Full 4-file package (triggers CVR-310 1,000 vs 800 pcs PDF conflict detection)
python -m quotation_agent.cli \
  sample_inputs/rfq_email.txt \
  sample_inputs/part_list.xlsx \
  sample_inputs/part_spec.pptx \
  sample_inputs/drawing_CVR-310_RevB.pdf \
  --out-dir outputs/full_package
```

### 4. Launch the 3-Tab Streamlit Demo UI
```bash
streamlit run app.py
```
- **Tab 1 — Live Quote Runner**: Run preset scenarios or upload custom files, inspect flags & rule traces, copy reply draft, download PDF.
- **Tab 2 — Multi-Format Idempotency Check**: Side-by-side verification that Email-only and Excel + PowerPoint produce identical pricing.
- **Tab 3 — Observability & Cost Trace**: Node timings, Gateway transport, Memory context, token usage, and estimated USD/MYR cost.

### 5. Run AgentCore Runtime & Gateway Servers Locally
```bash
# AgentCore Runtime HTTP server (/ping, /invocations)
uvicorn quotation_agent.runtime_app:app --host 0.0.0.0 --port 8080

# Optional standalone AgentCore Gateway JSON-RPC / MCP tool server
uvicorn quotation_agent.gateway_server:app --host 0.0.0.0 --port 8081

# Pre-flight check for AWS Bedrock AgentCore deployment
python scripts/deploy_agentcore.py --dry-run
```

---

## Production Region & Cost-per-Quote

| Dimension | Production Design |
|---|---|
| **Data Residency (Malaysia)** | Customer RFQs, generated Quotation PDFs, commercial quote summaries, and audit logs live in **`ap-southeast-5` (Malaysia / Kuala Lumpur)** via `scripts/agentcore-data.yaml` (S3). AgentCore Memory in Singapore stores only non-commercial reference pointers. |
| **Bedrock / AgentCore Inference** | Route stateless inference to **`ap-southeast-1` (Singapore)** where model/AgentCore regional availability requires it (AWS does not retain inference payloads for model training). |
| **Cost Control** | Excel/PPTX/PDF parsing and all pricing math use **0 LLM tokens**. Only unstructured email extraction and optional reply polishing invoke **`amazon.nova-lite-v1:0`** (`$0.06/1M` input, `$0.24/1M` output) → ~2,000 input + 500 output tokens ≈ **`$0.00024 USD` (~`MYR 0.0011`) per quote**. |

---

## Repository Structure

```text
cnc-quotation-agent/
├── app.py                              # Streamlit 3-tab demo UI
├── Dockerfile                          # Production container for AgentCore Runtime (:8080)
├── docs/
│   ├── SPEC.md                         # Confirmed technical & commercial specification
│   └── assets/                         # Architecture diagram & real rendered PDF preview
├── sample_inputs/                      # Reconstructed fictional RFQ files (.txt, .xlsx, .pptx, .pdf)
├── scripts/
│   ├── generate_sample_inputs.py       # Reproducible sample file generator
│   ├── deploy_agentcore.py             # AWS pre-flight checker (--check / --dry-run)
│   ├── agentcore.yaml                  # CloudFormation: AgentCore Runtime, Gateway & Memory (ap-southeast-1)
│   └── agentcore-data.yaml             # CloudFormation: Malaysia S3 data-residency bucket (ap-southeast-5)
├── src/quotation_agent/
│   ├── models.py                       # Canonical Pydantic schemas (CanonicalRFQ, QuotationResult)
│   ├── config.py                       # Dual-mode settings (local | agentcore)
│   ├── normalizer.py                   # Multi-format parsers + cross-file conflict detector
│   ├── pricing_engine.py               # Deterministic pricing, discount, margin sim & approvals
│   ├── gateway_adapter.py              # Local in-process & remote MCP Gateway client
│   ├── gateway_server.py               # Standalone JSON-RPC / MCP Gateway tool server
│   ├── memory_adapter.py               # Local JSON & AgentCore Memory client
│   ├── llm_client.py                   # Amazon Bedrock Converse (Nova Lite) + local fallback
│   ├── graph.py                        # 4-node LangGraph workflow + observability telemetry
│   ├── pdf_generator.py                # ReportLab Quotation PDF builder
│   ├── runtime_app.py                  # FastAPI AgentCore Runtime entrypoint (/ping, /invocations)
│   └── cli.py                          # Command-line runner
└── tests/                              # Unit, normalizer, E2E idempotency & Runtime/Gateway tests
```

---

## Known Limits

- **Scanned image PDFs**: Image-only drawings without an embedded text layer require an OCR step (e.g., Amazon Textract or Bedrock multimodal vision) prior to field extraction.
- **Partial-source metadata**: Email-only vs Excel + PowerPoint produce 100% identical part pricing and hold decisions; commercial terms mentioned only in email prose (delivery weeks, 15% discount request) require the email or structured metadata header.
- **External approval callbacks**: The workflow flags `PENDING_SALES_MANAGER` and embeds a margin simulation; production sign-off integrates AgentCore Identity + Slack/email approval webhooks.
