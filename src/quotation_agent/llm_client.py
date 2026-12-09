"""Amazon Bedrock LLM client (Nova Lite default) with local deterministic fallback.

LLM is strictly restricted to:
1. Structured extraction of unstructured email text (never pricing math).
2. Polishing buyer reply email drafts from already-priced QuotationResult facts.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import time
from typing import Any, Optional

import boto3

from quotation_agent.config import Settings, get_settings
from quotation_agent.models import (
    ApprovalStatus,
    CanonicalRFQ,
    PartSpecInput,
    QuotationResult,
    SourceFormat,
)
from quotation_agent.normalizer import (
    normalize_description,
    normalize_finish,
    normalize_material,
    parse_email_deterministic,
    parse_float,
    parse_qty,
    parse_tolerance_mm,
)

# Amazon Nova Lite on-demand pricing (USD per 1M tokens)
NOVA_LITE_INPUT_USD_PER_1M = 0.06
NOVA_LITE_OUTPUT_USD_PER_1M = 0.24
USD_TO_MYR = 4.45


def estimate_bedrock_cost(input_tokens: int, output_tokens: int) -> dict[str, float]:
    usd = (
        input_tokens / 1_000_000 * NOVA_LITE_INPUT_USD_PER_1M
        + output_tokens / 1_000_000 * NOVA_LITE_OUTPUT_USD_PER_1M
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": round(usd, 6),
        "estimated_cost_myr": round(usd * USD_TO_MYR, 4),
    }


def render_deterministic_reply_email(rfq: CanonicalRFQ, result: QuotationResult) -> str:
    """Produce a clear, accurate buyer reply email strictly grounded in QuotationResult."""
    greeting_name = rfq.contact_name.split()[0] if rfq.contact_name else "Team"
    lines: list[str] = [
        f"Subject: Quotation {result.quote_no} for {result.rfq_id} - {result.customer_name}",
        "",
        f"Dear {greeting_name},",
        "",
        f"Thank you for your enquiry ({result.rfq_id}). Please find attached our quotation "
        f"({result.quote_no}) for the standard-specification items, valid for {result.validity_days} days "
        f"from {result.quote_date}.",
        "",
        "Quoted Items Summary (MYR, standard volume-tier pricing):",
    ]

    for item in result.quoted_lines:
        disc_note = f" ({item.discount_pct:.0f}% volume discount)" if item.discount_pct > 0 else ""
        lines.append(
            f"  - Line {item.line_no} | {item.part_no} ({item.description}): "
            f"{item.qty_display} pcs @ MYR {item.final_unit_price:.2f}/unit{disc_note} "
            f"= MYR {item.line_total:,.2f}"
        )

    lines.append(f"  Quoted Subtotal (excluding held items): MYR {result.grand_total:,.2f}")
    lines.append("")

    action_items: list[str] = []

    # 1. Cross-file conflicts (e.g. CVR-310 1000 vs 800 pcs)
    for flag in result.review_flags:
        if flag.category == "DATA_CONFLICT":
            action_items.append(
                f"Quantity Confirmation ({flag.part_no}): {flag.details} "
                "Please confirm which quantity you would like to proceed with."
            )

    # 2. Held lines (missing qty / out-of-spec)
    for held in result.hold_lines:
        if held.qty is None:
            action_items.append(
                f"Missing Quantity ({held.part_no} - {held.description}): Currently placed ON HOLD "
                f"because order quantity is '{held.qty_display}'. Please confirm the required quantity so we can finalize pricing."
            )
        else:
            action_items.append(
                f"Engineering Review ({held.part_no} - {held.description}): Currently placed ON HOLD "
                f"for specialist review ({held.hold_reason}). Our engineering team will revert with a separate quotation."
            )

    # 3. Non-standard discount request
    if rfq.requested_discount_pct is not None and rfq.requested_discount_pct > 8.0:
        action_items.append(
            f"New-Customer {rfq.requested_discount_pct:.0f}% Discount Request: "
            "The attached quotation reflects our standard volume-tier pricing (5% from 500 pcs, 8% from 1,000 pcs). "
            f"Your request for {rfq.requested_discount_pct:.0f}% off has been escalated to our Sales Manager for approval, "
            "and we will issue a revised quote once reviewed."
        )

    if action_items:
        lines.append("Items Requiring Confirmation / Pending Review:")
        for idx, item_text in enumerate(action_items, start=1):
            lines.append(f"  {idx}. {item_text}")
        lines.append("")

    lines.extend(
        [
            f"Target Delivery: {result.delivery_terms} (subject to production slot confirmation and resolution of the items above).",
            "",
            "Please let us know if you have any questions or would like us to proceed with the quoted items.",
            "",
            "Best regards,",
            "Precision CNC Sales & Estimating Team",
        ]
    )

    if result.approval_status == ApprovalStatus.PENDING_SALES_MANAGER:
        lines.append("[INTERNAL NOTE: Hold dispatch until Sales Manager sign-off is completed.]")

    return "\n".join(lines)


class BedrockLLMClient:
    """Dual-mode LLM client: Bedrock Converse API in agentcore mode, deterministic fallback in local mode."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.usage_records: list[dict[str, Any]] = []

    def _use_bedrock(self) -> bool:
        return self.settings.execution_mode == "agentcore"

    def _use_pi(self) -> bool:
        return self.settings.execution_mode == "pi"

    def _invoke_pi(self, prompt: str) -> str:
        pi_args = ["pi", "-p", "--no-session", "--no-tools"]
        if self.settings.pi_model:
            pi_args.extend(["--model", self.settings.pi_model])
        pi_args.append(prompt)

        if self.settings.pi_ssh_host:
            ssh_cmd = ["ssh", "-o", "ClearAllForwardings=yes"]
            if self.settings.pi_ssh_key:
                ssh_cmd.extend(["-i", self.settings.pi_ssh_key])
            remote_cmd = " ".join(shlex.quote(a) for a in pi_args) + " < /dev/null"
            ssh_cmd.extend([self.settings.pi_ssh_host, remote_cmd])
            cmd = ssh_cmd
        else:
            cmd = pi_args

        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
            check=True,
        )
        return proc.stdout.strip()

    def _parse_extracted_email_json(
        self, raw_text: str, source_file: str
    ) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`").removeprefix("json").strip()
        data = json.loads(cleaned)
        meta = {
            k: data.get(k)
            for k in (
                "rfq_id",
                "customer_name",
                "contact_name",
                "contact_email",
                "delivery_weeks",
                "delivery_location",
                "requested_discount_pct",
                "requested_discount_reason",
            )
            if data.get(k) is not None
        }
        parts: list[PartSpecInput] = []
        for item in data.get("parts", []):
            qty_val, qty_raw = parse_qty(item.get("qty_raw"))
            tol_val, tol_raw = parse_tolerance_mm(item.get("tolerance_raw"))
            parts.append(
                PartSpecInput(
                    line_no=item.get("line_no"),
                    part_no=str(item["part_no"]).strip().upper(),
                    description=normalize_description(item.get("description")),
                    material=normalize_material(item.get("material")),
                    qty=qty_val,
                    qty_raw=qty_raw,
                    tolerance_mm=tol_val,
                    tolerance_raw=tol_raw,
                    mass_kg=parse_float(item.get("mass_kg")),
                    cycle_min=parse_float(item.get("cycle_min")),
                    finish=normalize_finish(item.get("finish")),
                    source_format=SourceFormat.EMAIL,
                    source_file=source_file,
                )
            )
        return meta, parts, []

    def extract_rfq_from_email(
        self, email_text: str, source_file: str = "rfq_email.txt"
    ) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
        prompt = (
            "Extract the RFQ metadata and part lines from this email as strict JSON with keys: "
            "rfq_id, customer_name, contact_name, contact_email, delivery_weeks (int|null), "
            "delivery_location, requested_discount_pct (float|null), requested_discount_reason, "
            "parts (list of {line_no, part_no, description, material, qty_raw, tolerance_raw, mass_kg, cycle_min, finish}). "
            "Do NOT calculate any prices. Return ONLY valid JSON.\n\n"
            f"EMAIL:\n{email_text}"
        )

        if self._use_pi():
            start = time.perf_counter()
            raw_text = self._invoke_pi(prompt)
            self.usage_records.append(
                {
                    "task": "extract_rfq_from_email",
                    "model": f"pi-runtime ({self.settings.pi_model or 'default'})",
                    "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                    **estimate_bedrock_cost(0, 0),
                }
            )
            return self._parse_extracted_email_json(raw_text, source_file)

        if not self._use_bedrock():
            start = time.perf_counter()
            meta, parts, notes = parse_email_deterministic(email_text, source_file)
            self.usage_records.append(
                {
                    "task": "extract_rfq_from_email",
                    "model": "local-deterministic-regex",
                    "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                    **estimate_bedrock_cost(0, 0),
                }
            )
            return meta, parts, notes

        start = time.perf_counter()
        client = boto3.client("bedrock-runtime", region_name=self.settings.aws_region)
        resp = client.converse(
            modelId=self.settings.bedrock_model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"temperature": 0.0, "maxTokens": 1200},
        )
        raw_text = resp["output"]["message"]["content"][0]["text"].strip()
        usage = resp.get("usage", {})
        self.usage_records.append(
            {
                "task": "extract_rfq_from_email",
                "model": self.settings.bedrock_model_id,
                "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                **estimate_bedrock_cost(
                    int(usage.get("inputTokens", 0)),
                    int(usage.get("outputTokens", 0)),
                ),
            }
        )
        return self._parse_extracted_email_json(raw_text, source_file)

    def draft_reply_email(self, rfq: CanonicalRFQ, result: QuotationResult) -> str:
        base_draft = render_deterministic_reply_email(rfq, result)
        prompt = (
            "Polish the following B2B CNC quotation reply email for clarity and professionalism. "
            "CRITICAL: Keep EVERY number, part number, MYR price, discount percentage, and hold reason IDENTICAL. "
            "Do not invent or modify any figure. Return ONLY the email text.\n\n"
            f"{base_draft}"
        )

        if self._use_pi():
            start = time.perf_counter()
            polished = self._invoke_pi(prompt)
            self.usage_records.append(
                {
                    "task": "draft_reply_email",
                    "model": f"pi-runtime ({self.settings.pi_model or 'default'})",
                    "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                    **estimate_bedrock_cost(0, 0),
                }
            )
            return polished

        if not self._use_bedrock():
            self.usage_records.append(
                {
                    "task": "draft_reply_email",
                    "model": "local-deterministic-template",
                    "duration_ms": 0.5,
                    **estimate_bedrock_cost(0, 0),
                }
            )
            return base_draft

        start = time.perf_counter()
        client = boto3.client("bedrock-runtime", region_name=self.settings.aws_region)
        resp = client.converse(
            modelId=self.settings.bedrock_model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"temperature": 0.1, "maxTokens": 900},
        )
        polished = resp["output"]["message"]["content"][0]["text"].strip()
        usage = resp.get("usage", {})
        self.usage_records.append(
            {
                "task": "draft_reply_email",
                "model": self.settings.bedrock_model_id,
                "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                **estimate_bedrock_cost(
                    int(usage.get("inputTokens", 0)),
                    int(usage.get("outputTokens", 0)),
                ),
            }
        )
        return polished
