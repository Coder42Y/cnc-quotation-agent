<h1 align="center">CNC Quotation Agent</h1>

<p align="center"><strong>Axrail AI Engineer take-home submission</strong></p>
<p align="center">Turn a buyer’s email, parts list, and drawing into a quotation PDF, a reply draft, and an internal review list. Every quoted line shows how its price was calculated.</p>

<p align="center">
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB" alt="Python 3.11 or newer"></a>
  <a href="src/quotation_agent/graph.py"><img src="https://img.shields.io/badge/Workflow-LangGraph-245C57" alt="LangGraph workflow"></a>
  <a href="#agentcore-capabilities"><img src="https://img.shields.io/badge/AWS-Bedrock%20AgentCore-895520" alt="Amazon Bedrock AgentCore"></a>
  <a href="tests/"><img src="https://img.shields.io/badge/pytest-10%20passed-267044" alt="10 local pytest tests passed"></a>
</p>

<p align="center"><a href="#quickstart">Quickstart</a> · <a href="#sample-quotation">Sample quotation</a> · <a href="#architecture">Architecture</a> · <a href="docs/SPEC.md">Technical specification</a></p>

## Quickstart

From the repository root, use Python 3.11 or newer. The local workflow runs offline after installation and requires no AWS credentials.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
export EXECUTION_MODE=local
```

### Generate the sample quote

Run all four inputs together to see how the agent handles a drawing that contradicts the buyer’s order quantity.

```bash
python -m quotation_agent.cli \
  sample_inputs/rfq_email.txt \
  sample_inputs/part_list.xlsx \
  sample_inputs/part_spec.pptx \
  sample_inputs/drawing_CVR-310_RevB.pdf \
  --quote-date 2026-11-02 --out-dir outputs/full_package
```

```text
Quote No:        QT-2026-118
Approval Status: PENDING_SALES_MANAGER
Grand Total:     MYR 74,684.00 (3 quoted, 2 on hold)
Review Flags:    6
```

Open `outputs/full_package/QT-2026-118.pdf` for the buyer’s quotation. The same directory contains `QT-2026-118_reply_email.txt` and `QT-2026-118_review.json`, including rule traces and review owners.

### Streamlit UI

```bash
streamlit run app.py
```

Choose **Full Package** in **Live Quote Runner** to inspect the lines and download the PDF. The other tabs compare email-only pricing with Excel + PowerPoint and show token usage, estimated cost, and workflow timings.

### AgentCore Runtime HTTP entry point

Start the FastAPI server locally from the repository root.

```bash
uvicorn quotation_agent.runtime_app:app --host 127.0.0.1 --port 8080
```

In a second terminal, check health and submit an RFQ. File paths resolve on the server. Set `include_pdf_base64` to `true` to include the PDF alongside the canonical RFQ and quotation result.

```bash
curl -sS http://127.0.0.1:8080/ping
curl -sS http://127.0.0.1:8080/invocations \
  -H 'Content-Type: application/json' \
  -d '{"file_paths":["sample_inputs/rfq_email.txt"],"quote_date":"2026-11-02"}'
```

### Run the tests

```bash
python -m pytest -q
```

The 10 tests cover pricing boundaries, holds and approvals, equivalent line prices from email and Excel + PowerPoint, the drawing conflict, and PDF generation.

## Sample quotation

In `RFQ-2026-118`, the commercial RFQ requests **1,000 pump covers** and the revision B drawing specifies **800**. The agent prices the commercial quantity provisionally. At 800 pieces, the discount falls from 8% to 5% and the setup cost is spread across fewer parts. The buyer sees the alternative in the PDF notes and email draft.

| Part | Quantity | Unit cost (MYR) | List / unit (MYR) | Discount | Final / unit (MYR) | Line total (MYR) |
|---|---:|---:|---:|---:|---:|---:|
| BRK-100 · Mounting bracket | 500 | 21.20 | 28.27 | 5% | 26.86 | 13,430.00 |
| SHF-220 · Drive shaft | 200 | 40.89 | 54.52 | 0% | 54.52 | 10,904.00 |
| CVR-310 · Pump cover (provisional) | 1,000 | 41.05 | 54.73 | 8% | 50.35 | 50,350.00 |
| **Grand total** | | | | | | **74,684.00** |

The spacer and valve housing remain on hold and contribute nothing to the total. At the drawing quantity, the pump cover alone would cost **MYR 52.07 per unit**, or **MYR 41,656.00** for 800.

<details>
<summary><strong>Buyer email draft</strong> · excerpt from the local run</summary>

> Subject: Quotation QT-2026-118 for RFQ-2026-118 - Example Customer Sdn Bhd
>
> Dear Alex,
>
> Thank you for your enquiry (RFQ-2026-118). Please find attached our quotation (QT-2026-118) for the standard-specification items, valid for 30 days from 2026-11-02.

The discount and delivery passages read:

> New-Customer 15% Discount Request: The attached quotation reflects our standard volume-tier pricing (5% from 500 pcs, 8% from 1,000 pcs). Your request for 15% off has been escalated to our Sales Manager for approval, and we will issue a revised quote once reviewed.
>
> Target Delivery: 6 weeks to Shah Alam plant (subject to production slot confirmation and resolution of the items above).

</details>

<details>
<summary><strong>Line 1 rule trace</strong> · BRK-100, from material rate to line total</summary>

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

## Deterministic pricing and exception handling

The pricing engine owns every MYR amount. It rounds material, machining, and per-unit setup components to four decimal places, then rounds the unit cost, list price, and discounted unit price to cents. Multiplying the displayed final unit price by the quantity reproduces the quoted line total.

| Pricing rule | Default policy |
|---|---|
| Material | AL6061 at MYR 18.00/kg or SS304 at MYR 22.00/kg |
| Machining | Tolerance magnitude ≥ 0.05 mm uses 3-axis at MYR 2.00/min. From 0.02 mm up to 0.05 mm (exclusive), use 5-axis at MYR 3.50/min. Tighter tolerances require review. |
| Finish and setup | Anodise or clear anodise costs MYR 1.50 per part. No finish costs MYR 0.00. Setup costs MYR 250.00 per line, divided by quantity. |
| Unit cost | `mass_kg × material_rate + cycle_min × machine_rate + finish + setup_per_unit` |
| List unit price | `round(unit_cost / (1 - 0.25), 2)` targets 25% gross margin before discounts. |
| Volume discount | Apply per line. Below 500 pieces, 0%. From 500 to 999, 5%. From 1,000, 8%. |

| Sample exception | Decision and owner | Review flag |
|---|---|---|
| CVR-310 quantity differs across files | **Estimator** requests confirmation. The 1,000-piece line stays in the total as `CONFLICT_FLAGGED`. | `DATA_CONFLICT` |
| SPC-050 quantity is “to follow” | **Buyer** supplies the quantity needed to allocate setup. Line stays `ON_HOLD`. | `MISSING_QTY` |
| HSG-400 uses Ti Gr5 at ±0.005 mm | **Manufacturing Engineer** reviews material sourcing and machining capability. Line stays `ON_HOLD`. | `OUT_OF_SPEC` |
| Buyer requests 15% off | **Sales Manager** reviews requests above 8%. The PDF uses standard tiers. A flat 15% would lower sample gross margin from 19.9% to 11.8%. | `DISCOUNT_APPROVAL` |
| Quoted total ≥ MYR 50,000 | **Sales Manager** must sign off. Either this threshold or a discount request above 8% sets `PENDING_SALES_MANAGER`. | `HIGH_VALUE_APPROVAL` |
| Buyer requests six weeks to Shah Alam | **Estimator** checks shop capacity, anodising turnaround, and unresolved lines before confirming delivery. | `DELIVERY_RISK` |

## Architecture

The CLI, Streamlit UI, and HTTP entry point call the same four-node LangGraph workflow. The normalizer merges sources by part number. Bedrock can extract email fields and polish the reply in AWS mode. Document parsing and pricing run in Python.

```mermaid
flowchart TD
    inputs["Buyer email, Excel, PowerPoint, PDF"] --> ingest
    subgraph workflow["LangGraph quotation workflow"]
        direction TB
        ingest["Ingest and normalize"] --> recall["Recall customer history"]
        recall --> price["Price lines and evaluate approvals"]
        price --> draft["Draft reply and persist quote"]
    end
    recall -.-> memory["Memory adapter"]
    price -.-> gateway["Pricing tool (local or Gateway)"]
    draft -.-> memory
    ingest -.-> model["Bedrock (AWS mode)"]
    draft -.-> model
    draft --> outputs["Quotation PDF, buyer draft, internal review"]
```

### AgentCore capabilities

| Capability | Submission status | Role |
|---|---|---|
| Runtime | HTTP entry point | FastAPI exposes `GET /ping` and `POST /invocations` for the workflow. |
| Gateway | Configurable adapter | Calls `price_canonical_rfq` through MCP over HTTP when a Gateway URL is configured in AWS mode. Otherwise, the tool runs in-process. |
| Memory | Configurable adapter | Reads and writes quote events by customer and RFQ when a Memory ID is configured in AWS mode. Local mode records customer quote history in `.data/memory_store.json`. |
| Observability | Application traces | Review JSON and Streamlit expose node timings, tool transport, memory operations, token counts, and estimated inference cost. |
| Identity | Planned | Role-based sign-off for sales staff and managers belongs in a production approval flow. |
| Code Interpreter | Unused | Tested Python functions implement the pricing rules directly. |
| Browser | Unused | The workflow reads supplied text and files. |

## Production Region & Cost-per-Quote

| Concern | Design and implementation |
|---|---|
| Data at rest | The production design places RFQs, PDFs, and audit logs in **Malaysia (`ap-southeast-5`)**. The app records `DATA_RESIDENCY_REGION` as metadata. Deployment must configure storage and log destinations to enforce residency. |
| Inference and memory | **Singapore (`ap-southeast-1`)** is the default `AWS_REGION` for Bedrock inference. The AgentCore Memory client also uses this region when enabled, so its persisted quote events need a separate residency decision. |
| Model usage | Local mode uses zero model tokens. In AWS mode, the default model is `amazon.nova-lite-v1:0`. Only email extraction and reply polishing consume model tokens. |
| Cost per quote | Using the code’s fixed assumptions of USD 0.06 per million input tokens, USD 0.24 per million output tokens, and MYR 4.45 per USD, 2,000 input + 500 output tokens cost **USD 0.00024 (about MYR 0.0011)**. This example covers inference only. The review JSON reports the estimate for each run under `execution_metadata`. |

For AWS mode, export `EXECUTION_MODE=agentcore` and configure AWS credentials with access to the selected model. Set `AGENTCORE_GATEWAY_URL` and `AGENTCORE_MEMORY_ID` to use provisioned services. The application reads process environment variables. [Configuration reference](.env.example)

## Repository structure

| Path | Purpose |
|---|---|
| [app.py](app.py) | Streamlit quote runner, format comparison, and execution trace |
| [src/quotation_agent/](src/quotation_agent/) | Workflow, CLI, Runtime HTTP entry point, and PDF generation |
| [normalizer.py](src/quotation_agent/normalizer.py) · [models.py](src/quotation_agent/models.py) | Format parsers, source reconciliation, and canonical schemas |
| [pricing_engine.py](src/quotation_agent/pricing_engine.py) | Rate tables, rounding, volume discounts, and approval rules |
| [gateway_adapter.py](src/quotation_agent/gateway_adapter.py) · [memory_adapter.py](src/quotation_agent/memory_adapter.py) · [llm_client.py](src/quotation_agent/llm_client.py) | Local and AWS integrations |
| [sample_inputs/](sample_inputs/) · [tests/](tests/) | Reconstructed RFQ package and regression tests |
| [docs/SPEC.md](docs/SPEC.md) · [pyproject.toml](pyproject.toml) | Submission specification, Python requirements, and dependencies |

## Known Limits

- **Input coverage.** The local email parser and document parsers expect layouts like the supplied samples. Scanned drawings need OCR before text extraction.
- **Format parity.** Email-only and Excel + PowerPoint produce identical sample line prices and holds. Delivery and discount requests depend on which inputs contain those details.
- **Approval and dispatch.** The workflow records the approval state and prepares a draft. Manager authentication, approval callbacks, and email delivery require external integration.
- **AWS deployment.** The repository supplies application entry points and clients. Managed Runtime hosting, a compatible Gateway target and authentication, Memory, and regional storage require deployment configuration.
