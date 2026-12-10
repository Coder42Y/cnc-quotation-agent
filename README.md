# CNC Quotation Agent

An estimator can paste a buyer's email or upload a CNC request for quotation (RFQ), inspect the price of each part and export a quotation PDF, a buyer email draft and an internal review list. For the supplied five-part order, the email and the Excel + PowerPoint package both produce **MYR 74,684.00**. Three lines have a price. Two need a person to supply missing information.

**Demo and deployment status.** The accompanying 7:41 English recording uses Pi for language extraction and local Python tools for pricing. The offline walkthrough below runs without model credentials. The required Amazon Bedrock AgentCore deployment and live verification of Runtime, Gateway and Memory are pending AWS account access.

## Run the workbench

From a clone of this repository, using Python 3.11 or later:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
EXECUTION_MODE=local python -m uvicorn quotation_agent.runtime_app:app --host 127.0.0.1 --port 8080
```

Open **[the workbench](http://127.0.0.1:8080/)** and select **Load Full Package (4 files)**. Open the quote card to inspect the line breakdown. Expand a part number to see its material rate, machine rate, setup charge and rounding. The same panel contains **Download PDF**, **Review JSON** and the buyer reply draft.

![The Pi workbench showing the email-only estimate, two held parts and the per-line price breakdown](docs/assets/quotation-workbench.png)

### Reproduce the two-format comparison

| Run in a new quote | What to look for |
|---|---|
| Paste the contents of `rfq_email.txt`, or select **Email only** | Three priced lines, two held lines and MYR 74,684.00. The email also contains delivery terms and a 15% discount request. |
| Upload `part_list.xlsx` and `part_spec.pptx` together, or select **Excel + PowerPoint** | The same quantities, pricing decisions, unit prices and line totals. Commercial terms depend on the supplied documents. |
| Add `drawing_CVR-310_RevB.pdf` to the email conversation | The drawing specifies 800 pump covers. The commercial RFQ specifies 1,000. The quote retains 1,000 provisionally and shows the 800-piece alternative for confirmation. |

**Parity & Trace → Run parity test** compares the two commercial input packages with a common policy and quote date. To generate files directly, run the CLI from the repository root with the virtual environment active:

```bash
python -m quotation_agent.cli sample_inputs/rfq_email.txt --out-dir outputs/email
python -m quotation_agent.cli sample_inputs/part_list.xlsx sample_inputs/part_spec.pptx --out-dir outputs/office
```

Each directory contains `QT-2026-118.pdf`, `QT-2026-118_reply_email.txt` and `QT-2026-118_review.json`. The fictional source files are included in [sample_inputs](sample_inputs/).

## Pricing and human decisions

For **BRK-100**, material costs `0.40 × 18.00 = 7.20` ringgit. Machining adds `6 × 2.00 = 12.00`, anodising adds `1.50` and setup adds `250 / 500 = 0.50`. **Unit cost is MYR 21.20.** At the assumed 25% target gross margin, the list price is `round(21.20 / 0.75, 2) = 28.27`. A 5% quantity discount yields MYR 26.86 per piece, or **MYR 13,430.00** for the line. The tool rounds the selling price before multiplying by quantity. [Pricing implementation](src/quotation_agent/pricing_engine.py) · [Pricing tests](tests/test_pricing_engine.py)

| Sample issue | Decision and owner |
|---|---|
| CVR-310 quantity conflict | The estimator records the buyer's confirmation. At 800 pieces, the discount moves from 8% to 5%, the unit price rises from MYR 50.35 to MYR 52.07, and the whole quote falls to MYR 65,990.00. |
| SPC-050 quantity pending | Hold the spacer and ask the buyer for a quantity so the setup cost can be allocated. |
| HSG-400 in titanium at ±0.005 mm | Hold for engineering review. An engineer can provide a list price. Overall gross margin remains unknown if the underlying cost is missing. |
| 15% new-customer discount | Quote at the standard tiers pending a sales-manager decision. A preview shows the proposed impact. Recording an approved percentage or a rejection revises the quote. |
| Large order and six-week delivery | The assumed sign-off threshold is MYR 50,000, inclusive. Approval of a discount leaves the large-order gate in effect when the total still meets that threshold. The delivery target also needs a capacity check. |

The recording continues with **237 spacers**, an engineering list price of **MYR 320.00 per housing**, and a manager-approved **10% flat discount**. The revised total is **MYR 78,147.06**, with all five lines priced. The PDF is valid for 30 days. [Commercial assumptions and revision behavior](docs/SPEC.md)

## Architecture

LangGraph normalizes the inputs into a `CanonicalRFQ`, recalls quote history, invokes the pricing tool and produces buyer documents and a trace. Python owns the rates, arithmetic and approval rules. The model extracts structured facts from free-form inputs. [Workflow](src/quotation_agent/graph.py) · [Normalizer](src/quotation_agent/normalizer.py) · [Web entry point](src/quotation_agent/runtime_app.py)

| AgentCore capability | Role in the target design |
|---|---|
| Runtime | Host the LangGraph workflow in the runtime container behind `/invocations` and `/ping`. |
| Gateway | Expose deterministic pricing over MCP. The workflow invokes `price_canonical_rfq`. The tool server also exposes single-part pricing and discount simulation. |
| Memory | Store opaque references to quote-event summaries. The adapter writes the commercial summary to the configured S3 data bucket. |
| Observability | Inspect node timings, tool transport, memory operations and reported model usage. AWS-side traces still require live validation. |
| Identity | Planned for authenticated approval. The demo records the operator's account of a buyer, engineer or manager decision. |
| Code Interpreter | Unneeded for this workflow. Tested Python functions implement the fixed rules. |
| Browser | Unneeded by the agent. Buyers supply their files directly. Chromium is used by the acceptance test. |

For a Malaysian customer, the proposed data region is **Malaysia (`ap-southeast-5`)** for commercial records. The proposed region for AgentCore and inference is **Singapore (`ap-southeast-1`)**. The cross-region data flow needs customer review before deployment. [Data template](scripts/agentcore-data.yaml) · [Runtime, Gateway and Memory template](scripts/agentcore.yaml)

**Cost per quote.** Supported structured tables, pricing and document rendering use no model tokens. Pi or Bedrock handles language extraction. The trace distinguishes reported usage from incomplete telemetry. Pi did not return token counts in the recording, so its per-quote model cost is unavailable. The Bedrock estimator applies the rates defined in the adapter to reported input and output tokens. [Usage and cost calculation](src/quotation_agent/llm_client.py)

## Reproduce the recorded mode and run tests

To use Pi, configure a working, authenticated `pi` CLI on the machine running inference. Start the same web server with `EXECUTION_MODE=pi`. For a remote Pi CLI, export `PI_SSH_HOST` and `PI_SSH_KEY` first. Configuration is read from process environment variables. [Example settings](.env.example)

- **Pricing or full Python suite** — run `python -m pytest -q tests/test_pricing_engine.py` for the pricing rules, or `python -m pytest -q` for pricing, parsing, revisions and API contracts.
- **Browser interaction tests** — with Node.js 18+ and npm, run `npm ci` followed by `npm test`.
- **Real Pi browser acceptance** — start a Pi workbench with a separate `LOCAL_MEMORY_PATH`, then run the commands below in another terminal. The test pastes an email, uploads Office files and a drawing, revises the quote, and checks the downloaded PDFs, drafts and JSON.

```bash
python -m pip install -e '.[e2e]'
python -m playwright install chromium
python tests/workbench_browser_e2e.py --url http://127.0.0.1:8080 --out outputs/browser-acceptance
```

## Known limits

- Local mode supports the structured examples and the deterministic email format. Free-form language extraction uses Pi or Bedrock. Image-only drawings need OCR before ingestion.
- The workbench stores its session and revision snapshots in browser storage. Local and Pi modes write quote-event summaries to a local JSON file. Shared multi-user revision control and authenticated sign-off are production work.
- Buyer replies are drafts. Sending through SMTP and external approval callbacks are outside the current workflow.
