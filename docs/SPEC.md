# Technical Specification — AI Quotation Agent (Axrail Take-home Task)

> Status: Confirmed  
> Target Platform: Amazon Bedrock AgentCore (Runtime, Gateway, Memory) + LangGraph  
> Current workbench runtime: Pi for language extraction with local deterministic tools and local quote-event storage. AWS Bedrock AgentCore is the target deployment; cloud execution is pending account access.

---

## 1. System Overview

An agentic CNC machining quotation system that ingests customer RFQs across mixed formats (Email, Excel, PowerPoint, PDF), normalizes them into a single canonical schema (`CanonicalRFQ`), prices all eligible parts via deterministic tools (zero LLM math), flags exceptions/conflicts for human review, routes approvals, and generates:
1. **Quotation PDF** (ReportLab)
2. **Buyer Reply Email Draft**
3. **Internal Review List** with full per-line rule traceability and approval status

---

## 2. Confirmed Business Rules & Assumptions

### 2.1 Deterministic Pricing Tables (Code-Only, Never in Prompts)

- **Material Price List (MYR/kg)**:
  - `AL6061`: `18.00`
  - `SS304`: `22.00`
  - Any other material (e.g., `Ti Gr5`): no standard price → **ON_HOLD**
- **Machine & Labour Rate Table (MYR/min)**:
  - Tolerance `>= ±0.05 mm` (looser or equal): `CNC 3-axis`, `2.00/min`
  - Tolerance `±0.02 mm <= tol < ±0.05 mm`: `CNC 5-axis`, `3.50/min`
  - Tolerance `< ±0.02 mm` (tighter than `±0.02 mm`): no standard rate → **ON_HOLD**
- **Additional Costs**:
  - Setup cost: `MYR 250.00` per line, amortized across line quantity (`250 / qty`)
  - Finish (`Anodise` / `Clear anodise`): `MYR 1.50/part`; `None`: `MYR 0.00/part`

### 2.2 Cost-to-Selling-Price & Discount Formula

- **Unit Cost**:
  $$\text{unit\_cost} = \text{mass} \times \text{material\_price} + \text{cycle} \times \text{machine\_rate} + \text{finish\_cost} + \frac{250.00}{\text{qty}}$$
  - Worked example check (Line 1 `BRK-100`): `0.40 * 18.00 + 6 * 2.00 + 1.50 + 250 / 500 = 21.20 MYR`
- **Target Gross Margin (25%)**:
  $$\text{list\_unit\_price} = \text{round}\left(\frac{\text{unit\_cost}}{1 - 0.25},\ 2\right)$$
- **Volume Discount (Per-Line Quantity)**:
  - `qty < 500`: `0%`
  - `500 <= qty < 1000`: `5%`
  - `qty >= 1000`: `8%`
- **Final Unit Price & Line Total**:
  - `final_unit_price = round(list_unit_price * (1 - discount_pct), 2)`
  - `line_total = round(final_unit_price * qty, 2)`
  - Rounding `final_unit_price` to 2 decimal places before multiplying by `qty` ensures every PDF row satisfies `qty × unit_price == line_total` exactly for auditability.
- **Reference Sample Totals (`RFQ-2026-118`, standard tier pricing)**:
  - Line 1 `BRK-100` (500 pcs): cost `21.20` → list `28.27` → 5% off → `26.86` → total `13,430.00`
  - Line 2 `SHF-220` (200 pcs): cost `40.89` → list `54.52` → 0% off → `54.52` → total `10,904.00`
  - Line 3 `CVR-310` (1,000 pcs): cost `41.05` → list `54.73` → 8% off → `50.35` → total `50,350.00`
  - **Grand Total**: `MYR 74,684.00` (exact values locked by unit tests)

### 2.3 Exception Handling & Approval Routing

1. **Cross-File Quantity Conflict (`CVR-310`: Email/Excel `1,000 pcs` vs PDF Drawing `800 pcs`)**:
   - Quote provisionally using the commercial RFQ quantity (`1,000 pcs`) so single-email and multi-file commercial runs remain aligned.
   - Mark line status as `CONFLICT_FLAGGED`, emit a `HIGH` `DATA_CONFLICT` Review Flag, and include a deterministic `800 pcs` reference quote (`5%` tier) in both PDF notes and the buyer reply email for confirmation.
2. **Missing Quantity (`SPC-050`: `TBC` / `qty to follow`)**:
   - Mark `ON_HOLD` (cannot amortize setup cost without quantity), emit `HIGH` `MISSING_QTY` flag, and request confirmation in reply email.
3. **Out-of-Spec Material / Tolerance (`HSG-400`: `Ti Gr5` + `±0.005 mm` + new design)**:
   - Mark `ON_HOLD`, emit `HIGH` `OUT_OF_SPEC` flag assigned to `Manufacturing Engineer` for custom material sourcing and precision machining review.
4. **Non-Standard Discount (`15% off` new-customer request)**:
   - Never auto-apply unapproved discounts to the customer PDF. Issue the PDF at standard volume-tier pricing.
   - Set quote `approval_status = PENDING_SALES_MANAGER`, emit `HIGH` `DISCOUNT_APPROVAL` flag with a deterministic margin-impact simulation showing gross margin drop (~21% → ~11.8%) if 15% is approved, and state in the email draft that the 15% request is under Sales Manager review.
5. **Large Quote Approval Threshold**:
   - Any quote with `grand_total >= MYR 50,000.00` triggers a `MEDIUM`-severity `HIGH_VALUE_APPROVAL` and requires `Sales Manager` sign-off (`PENDING_SALES_MANAGER`).
6. **Commercial Assumptions (Printed on PDF & Review List)**:
   - Currency: `MYR`, Validity: `30 days`, Delivery target: `6 weeks` to `Shah Alam plant` (flagged as `INFO` `DELIVERY_RISK` pending shop capacity & held-line confirmation), `Clear anodise` priced at standard `Anodise` rate (`MYR 1.50/part`), Gross margin formula `cost / (1 - 0.25)`.

---

## 3. Multi-Format Ingestion & Idempotency

| Format | Parser Strategy | Cost / Determinism |
|---|---|---|
| Excel (`.xlsx`) | Deterministic `openpyxl` table parser | 0 tokens, deterministic |
| PowerPoint (`.pptx`) | Deterministic `python-pptx` table + notes parser | 0 tokens, deterministic |
| PDF (`.pdf`) | Text-layer PDF parser with model fallback for free-form text in Pi/AgentCore | Structured input uses zero tokens; image-only PDFs require OCR |
| Email (`.txt` / raw text) | Pi or Bedrock extraction validated by Pydantic. Local mode uses the deterministic email parser. | Minimal tokens, schema-validated |

- **Normalization**: All extracted parts pass through a single canonicalizer (trim whitespace, normalize material codes, parse tolerance floats, normalize finish strings, strip thousands separators, deduplicate/merge by `part_no` sorted by `line_no`).
- **Idempotency Guarantee**: Running `rfq_email.txt` alone vs `part_list.xlsx + part_spec.pptx` produces identical `CanonicalRFQ` part specs and identical `QuotationResult` line totals (`pytest` verified).

---

## 4. Amazon Bedrock AgentCore Architecture

### 4.1 Target capability mapping

The recording uses Pi. Live AWS verification of this design is pending account access.

| AgentCore Capability | Used? | Role / Rationale |
|---|---|---|
| **Runtime** | **Yes** | Hosts the LangGraph quotation workflow behind standard `/invocations` and `/ping` endpoints with session isolation. |
| **Gateway** | **Yes** | Exposes deterministic Python tools (`price_canonical_rfq`, `price_single_part`, `simulate_discount_margin_impact`) as governed tool targets, strictly separating LLM orchestration from pricing math. |
| **Memory** | **Yes** | Stores opaque references to quote-event summaries in the configured data-region S3 bucket. The web workbench keeps its conversation and version snapshots in browser storage. |
| **Observability** | **Yes** | Captures per-node latency, Gateway tool invocations, Memory reads/writes, token counts, and estimated USD/MYR cost per quote. |
| **Identity** | **No (Prod Roadmap)** | Single-tenant take-home demo does not require enterprise IdP federation; in production, maps sales reps & Sales Manager roles for approval gating. |
| **Code Interpreter** | **No** | Pricing rules are fixed, auditable, and unit-tested; executing them as deterministic Gateway tools is faster, cheaper, and safer than dynamic sandbox code generation. |
| **Browser** | **No** | All RFQ inputs arrive as email text or document attachments with no web browsing or external portal scraping required. |

### 4.2 Runtime selection (`EXECUTION_MODE`)
- `EXECUTION_MODE=local`: Runs the same LangGraph graph locally with `GatewayToolAdapter` (in-process deterministic tools), `MemoryAdapter` (`.data/memory_store.json`), and regex/template fallbacks when AWS credentials are unavailable.
- `EXECUTION_MODE=pi`: Uses the existing Pi CLI locally or via `PI_SSH_HOST` and `PI_SSH_KEY` for language extraction. Pricing and event storage use the same adapters as local mode. Pi does not report token counts to this adapter; its cost telemetry is partial.
- `EXECUTION_MODE=agentcore`: Connects Runtime to Bedrock (`BEDROCK_MODEL_ID`, default `amazon.nova-lite-v1:0`), AgentCore Gateway endpoints, and AgentCore Memory APIs.

### 4.3 Production regions and cost control

The proposed data region for a Malaysian customer is `ap-southeast-5` (Malaysia). The cloud memory adapter writes commercial quote-event summaries to S3 there. The proposed region for AgentCore and inference is `ap-southeast-1` (Singapore). Review cross-region processing with the customer before deployment.

Parsing supported structured tables, running the pricing rules and rendering buyer documents require no model call. Free-form extraction and interpretation of typed follow-ups can use Pi or Bedrock. The usage trace reports coverage, token counts when supplied, and model-cost estimates using the adapter's rate assumptions. The recorded Pi run has incomplete token telemetry, so its actual per-quote cost is unknown.

---

## 5. Quotation workbench

The primary UI is the FastAPI workbench at `/`. A conversation accepts pasted buyer emails, mixed attachments and follow-up files. Each priced revision has a quote card, a line-level pricing trace, PDF, internal review list and buyer reply draft. The version selector opens the matching snapshot. Browser history is local to this browser; server-side quote events store summaries.

| Open item | Operator interaction | Result |
|---|---|---|
| Missing quantity | Enter the quantity confirmed by the buyer. The field starts empty. | Reprice the part or retain its other holds. |
| Conflicting quantities | Inspect source values and the provisional quantity, then select the buyer-confirmed value. | Resolve the conflict and recalculate the volume tier. |
| Engineering hold | Enter the engineering-confirmed list price in MYR per unit. | Reprice using the override and retain any pending quantity hold. |
| Discount request | Preview a flat percentage, record the manager-approved percentage, or record rejection of the buyer's request. | A recorded decision updates the quote. High-value sign-off is evaluated independently and remains assigned to the Sales Manager above the threshold. |

Each open item has a stable ID within its RFQ. Structured decisions submit the item ID, displayed base revision and operator value to `POST /api/review`. Typed confirmations use `POST /api/followup`; supplementary files use `POST /api/followup/files`. Both use the same revision and pricing logic. Decisions are operator attestations. The supplied snapshot is the base; the demo has no shared multi-user revision lock or authenticated manager sign-off.

One changed turn produces one revision with the actions, per-line changes, before/after total and remaining items. Questions, discount previews, policy previews and hypothetical margin questions preserve the current PDF and revision. Explicit instructions to change the target margin reprice the quote. The parity view compares the provided email and Excel + PowerPoint samples under the same policy and quote date.

---

## 6. Module Layout & Verification Plan

```text
ForAxrail/
├── docs/SPEC.md                         # This specification
├── sample_inputs/                       # Reconstructed sample RFQ files (.txt, .xlsx, .pptx, .pdf)
├── src/quotation_agent/
│   ├── models.py                        # Canonical Pydantic schemas
│   ├── config.py                        # Settings (EXECUTION_MODE, regions, thresholds)
│   ├── normalizer.py                    # Multi-format parsers (Email/XLSX/PPTX/PDF) + merger + conflict detector
│   ├── pricing_engine.py                # Deterministic pricing, discount, approval & margin simulation
│   ├── gateway_adapter.py               # Local and AgentCore pricing tool adapter
│   ├── memory_adapter.py                # Local JSON and AgentCore Memory client
│   ├── llm_client.py                    # Bedrock Converse client (Nova Lite) + local deterministic fallback
│   ├── graph.py                         # LangGraph 4-node workflow + trace/cost telemetry
│   ├── pdf_generator.py                 # ReportLab Quotation PDF builder
│   ├── static/                         # Primary web workbench assets
│   ├── runtime_app.py                   # AgentCore Runtime entrypoint (/invocations, /ping)
│   └── cli.py                           # CLI runner for quick tests & batch runs
├── app.py                               # Secondary Streamlit demo UI
└── tests/
    ├── test_pricing_engine.py           # Worked example, tolerances, discounts, approvals, holds
    ├── test_normalizer.py               # Multi-format parsing, conflict detection, idempotency
    └── test_workflow_e2e.py             # End-to-end Email vs Excel+PPTX parity & 4-file PDF conflict
```
