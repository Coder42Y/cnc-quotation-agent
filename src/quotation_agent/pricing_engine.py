"""Deterministic CNC machining pricing and approval rule engine.

All prices, rates, margins, discounts, and approval thresholds live strictly
in deterministic Python code—never in LLM prompts.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from quotation_agent.config import Settings, get_settings
from quotation_agent.models import (
    ApprovalStatus,
    CanonicalRFQ,
    LineStatus,
    PartSpecInput,
    PricedLine,
    QuotationResult,
    ReviewFlag,
)

# ---------------------------------------------------------------------------
# Standard Reference Tables (MYR)
# ---------------------------------------------------------------------------

MATERIAL_PRICE_TABLE_MYR_PER_KG: dict[str, float] = {
    "AL6061": 18.00,
    "SS304": 22.00,
}

SETUP_COST_PER_LINE_MYR: float = 250.00
ANODISE_COST_PER_PART_MYR: float = 1.50
MAX_STANDARD_DISCOUNT_PCT: float = 8.0


def resolve_material_price(material: Optional[str]) -> Optional[tuple[str, float]]:
    if not material:
        return None
    key = material.strip().upper().replace(" ", "")
    if key in MATERIAL_PRICE_TABLE_MYR_PER_KG:
        return key, MATERIAL_PRICE_TABLE_MYR_PER_KG[key]
    return None


def resolve_machine_rate(tolerance_mm: Optional[float]) -> Optional[tuple[str, float, str]]:
    """Return (machine_type, rate_myr_per_min, rule_description) or None if out of spec."""
    if tolerance_mm is None:
        return None
    tol = abs(tolerance_mm)
    if tol >= 0.05:
        return (
            "CNC 3-axis",
            2.00,
            f"Tolerance ±{tol:.3g} mm >= ±0.05 mm -> CNC 3-axis @ MYR 2.00/min",
        )
    if tol >= 0.02:
        return (
            "CNC 5-axis",
            3.50,
            f"Tolerance ±{tol:.3g} mm in [±0.02, ±0.05) mm -> CNC 5-axis @ MYR 3.50/min",
        )
    return None


def resolve_finish_cost(finish: Optional[str]) -> tuple[str, float, str]:
    normalized = (finish or "None").strip()
    lower = normalized.lower()
    if lower in ("", "none", "no finish", "n/a", "-"):
        return "None", 0.00, "Finish: None -> MYR 0.00/part"
    if "anodis" in lower:
        label = "Clear anodise" if "clear" in lower else "Anodise"
        return (
            label,
            ANODISE_COST_PER_PART_MYR,
            f"Finish: {label} -> standard Anodise rate MYR {ANODISE_COST_PER_PART_MYR:.2f}/part",
        )
    raise ValueError(f"Unsupported finish specification: {finish}")


def resolve_volume_discount_pct(qty: int) -> tuple[float, str]:
    if qty >= 1000:
        return 8.0, f"Qty {qty:,} >= 1,000 pcs -> 8.0% standard volume discount"
    if qty >= 500:
        return 5.0, f"Qty {qty:,} >= 500 pcs -> 5.0% standard volume discount"
    return 0.0, f"Qty {qty:,} < 500 pcs -> 0.0% standard volume discount"


def price_single_part(
    part: PartSpecInput,
    line_no: int,
    target_gross_margin: float = 0.25,
    override_qty: Optional[int] = None,
    has_conflict: bool = False,
) -> tuple[PricedLine, list[ReviewFlag]]:
    """Deterministically price one part or place it ON_HOLD with auditable reasons."""
    qty = override_qty if override_qty is not None else part.qty
    flags: list[ReviewFlag] = []
    hold_reasons: list[str] = []
    rule_trace: list[str] = []

    finish_label = (part.finish or "None").strip()
    qty_display = f"{qty:,}" if qty is not None else (part.qty_raw or "TBC")

    # 1. Check quantity
    if qty is None or qty <= 0:
        reason = f"Quantity missing ({part.qty_raw or 'TBC'}); cannot amortize MYR {SETUP_COST_PER_LINE_MYR:.2f} setup cost."
        hold_reasons.append(reason)
        flags.append(
            ReviewFlag(
                severity="HIGH",
                category="MISSING_QTY",
                part_no=part.part_no,
                summary=f"{part.part_no}: Quantity TBC — line placed ON HOLD",
                details=reason,
                recommended_action="Ask buyer to confirm exact order quantity before issuing a firm price.",
                owner="Buyer",
            )
        )

    # 2. Check material
    mat_lookup = resolve_material_price(part.material)
    if mat_lookup is None:
        reason = f"Material '{part.material}' is not in the standard price list (AL6061, SS304)."
        hold_reasons.append(reason)
    else:
        mat_code, mat_price = mat_lookup
        rule_trace.append(f"Material table [{mat_code}]: MYR {mat_price:.2f}/kg")

    # 3. Check tolerance / machine rate
    machine_lookup = resolve_machine_rate(part.tolerance_mm)
    if machine_lookup is None:
        tol_str = f"±{part.tolerance_mm} mm" if part.tolerance_mm is not None else (part.tolerance_raw or "unspecified")
        reason = f"Tolerance {tol_str} is tighter than ±0.02 mm (no standard CNC machine rate)."
        hold_reasons.append(reason)
    else:
        machine_type, machine_rate, machine_rule = machine_lookup
        rule_trace.append(machine_rule)

    # 4. Check mass & cycle time
    if part.mass_kg is None or part.cycle_min is None:
        hold_reasons.append("Missing mass (kg) or cycle time (min).")

    # 5. Check finish
    finish_cost = 0.0
    try:
        finish_label, finish_cost, finish_rule = resolve_finish_cost(part.finish)
        rule_trace.append(finish_rule)
    except ValueError as exc:
        hold_reasons.append(str(exc))

    # Emit OUT_OF_SPEC engineering flag if material/tolerance failed
    if mat_lookup is None or machine_lookup is None:
        spec_reasons = [r for r in hold_reasons if "Material" in r or "Tolerance" in r]
        extra_note = f" Notes: {'; '.join(part.notes)}" if part.notes else ""
        flags.append(
            ReviewFlag(
                severity="HIGH",
                category="OUT_OF_SPEC",
                part_no=part.part_no,
                summary=f"{part.part_no}: Non-standard material/tolerance — engineering review required",
                details=" ".join(spec_reasons) + extra_note,
                recommended_action="Route to Manufacturing Engineer for custom material sourcing, precision machining feasibility, and manual cost estimate.",
                owner="Manufacturing Engineer",
            )
        )

    if hold_reasons:
        return (
            PricedLine(
                line_no=line_no,
                part_no=part.part_no,
                description=part.description,
                material=part.material or "Unknown",
                qty=qty,
                qty_display=qty_display,
                tolerance_mm=part.tolerance_mm,
                mass_kg=part.mass_kg,
                cycle_min=part.cycle_min,
                finish=finish_label,
                status=LineStatus.ON_HOLD,
                hold_reason=" ".join(hold_reasons),
                rule_trace=rule_trace + [f"HOLD: {r}" for r in hold_reasons],
            ),
            flags,
        )

    # Deterministic cost breakdown
    assert qty is not None and part.mass_kg is not None and part.cycle_min is not None
    assert mat_lookup is not None and machine_lookup is not None
    mat_code, mat_price = mat_lookup
    machine_type, machine_rate, _ = machine_lookup

    material_cost = round(part.mass_kg * mat_price, 4)
    machining_cost = round(part.cycle_min * machine_rate, 4)
    setup_per_unit = round(SETUP_COST_PER_LINE_MYR / qty, 4)
    unit_cost = round(material_cost + machining_cost + finish_cost + setup_per_unit, 2)

    list_unit_price = round(unit_cost / (1.0 - target_gross_margin), 2)
    discount_pct, discount_rule = resolve_volume_discount_pct(qty)
    final_unit_price = round(list_unit_price * (1.0 - discount_pct / 100.0), 2)
    line_total = round(final_unit_price * qty, 2)

    rule_trace.extend(
        [
            f"Material cost: {part.mass_kg:.2f} kg x MYR {mat_price:.2f}/kg = MYR {material_cost:.2f}",
            f"Machining cost: {part.cycle_min:.2g} min x MYR {machine_rate:.2f}/min = MYR {machining_cost:.2f}",
            f"Setup amortization: MYR {SETUP_COST_PER_LINE_MYR:.2f} / {qty:,} = MYR {setup_per_unit:.2f}/unit",
            f"Unit cost = MYR {unit_cost:.2f}",
            f"Gross margin ({int(target_gross_margin * 100)}%): MYR {unit_cost:.2f} / (1 - {target_gross_margin:.2f}) = MYR {list_unit_price:.2f}",
            discount_rule,
            f"Final unit price = MYR {list_unit_price:.2f} x (1 - {discount_pct:.1f}%) = MYR {final_unit_price:.2f}",
            f"Line total = {qty:,} x MYR {final_unit_price:.2f} = MYR {line_total:,.2f}",
        ]
    )

    return (
        PricedLine(
            line_no=line_no,
            part_no=part.part_no,
            description=part.description,
            material=mat_code,
            qty=qty,
            qty_display=qty_display,
            tolerance_mm=part.tolerance_mm,
            mass_kg=part.mass_kg,
            cycle_min=part.cycle_min,
            finish=finish_label,
            status=LineStatus.CONFLICT_FLAGGED if has_conflict else LineStatus.QUOTED,
            material_cost_per_unit=round(material_cost, 2),
            machine_rate_per_min=machine_rate,
            machine_type=machine_type,
            machining_cost_per_unit=round(machining_cost, 2),
            finish_cost_per_unit=round(finish_cost, 2),
            setup_cost_per_unit=round(setup_per_unit, 2),
            unit_cost=unit_cost,
            list_unit_price=list_unit_price,
            discount_pct=discount_pct,
            final_unit_price=final_unit_price,
            line_total=line_total,
            rule_trace=rule_trace,
        ),
        flags,
    )


def simulate_discount_margin_impact(
    quoted_lines: list[PricedLine], requested_discount_pct: float
) -> dict[str, float]:
    """Deterministically compute revenue and gross margin impact of a flat requested discount."""
    total_cost = 0.0
    standard_revenue = 0.0
    requested_revenue = 0.0

    for line in quoted_lines:
        if line.qty is None or line.unit_cost is None or line.list_unit_price is None or line.line_total is None:
            continue
        total_cost += line.unit_cost * line.qty
        standard_revenue += line.line_total
        sim_unit = round(line.list_unit_price * (1.0 - requested_discount_pct / 100.0), 2)
        requested_revenue += round(sim_unit * line.qty, 2)

    std_margin_pct = ((standard_revenue - total_cost) / standard_revenue * 100.0) if standard_revenue else 0.0
    req_margin_pct = ((requested_revenue - total_cost) / requested_revenue * 100.0) if requested_revenue else 0.0

    return {
        "total_cost_myr": round(total_cost, 2),
        "standard_revenue_myr": round(standard_revenue, 2),
        "requested_revenue_myr": round(requested_revenue, 2),
        "revenue_delta_myr": round(requested_revenue - standard_revenue, 2),
        "standard_gross_margin_pct": round(std_margin_pct, 2),
        "requested_gross_margin_pct": round(req_margin_pct, 2),
    }


def price_canonical_rfq(
    rfq: CanonicalRFQ,
    settings: Optional[Settings] = None,
    quote_date: Optional[str] = None,
) -> QuotationResult:
    """Run full deterministic pricing, conflict annotation, and approval routing on a CanonicalRFQ."""
    cfg = settings or get_settings()
    conflict_parts = {c.part_no for c in rfq.conflicts}
    parts_by_no = {p.part_no: p for p in rfq.parts}

    quoted_lines: list[PricedLine] = []
    hold_lines: list[PricedLine] = []
    review_flags: list[ReviewFlag] = []

    for idx, part in enumerate(rfq.parts, start=1):
        line_no = part.line_no if part.line_no is not None else idx
        priced, line_flags = price_single_part(
            part=part,
            line_no=line_no,
            target_gross_margin=cfg.target_gross_margin,
            has_conflict=(part.part_no in conflict_parts),
        )
        review_flags.extend(line_flags)
        if priced.status == LineStatus.ON_HOLD:
            hold_lines.append(priced)
        else:
            quoted_lines.append(priced)

    # Emit conflict flags + deterministic alternative-qty reference calculation
    alt_qty_notes: list[str] = []
    for conflict in rfq.conflicts:
        details = (
            f"Conflicting {conflict.field} across sources: "
            + ", ".join(f"{src}={val}" for src, val in conflict.values_by_source.items())
            + f". Provisionally quoted at {conflict.chosen_value} ({conflict.resolution_note})."
        )
        if conflict.field == "qty" and conflict.part_no in parts_by_no:
            part_obj = parts_by_no[conflict.part_no]
            for src, val in conflict.values_by_source.items():
                if isinstance(val, int) and val != conflict.chosen_value:
                    alt_line, _ = price_single_part(
                        part=part_obj,
                        line_no=part_obj.line_no or 0,
                        target_gross_margin=cfg.target_gross_margin,
                        override_qty=val,
                    )
                    if alt_line.final_unit_price is not None and alt_line.line_total is not None:
                        note = (
                            f"Reference price for {conflict.part_no} at {val:,} pcs ({src}): "
                            f"MYR {alt_line.final_unit_price:.2f}/unit "
                            f"({alt_line.discount_pct:.0f}% volume tier), "
                            f"line total MYR {alt_line.line_total:,.2f}."
                        )
                        alt_qty_notes.append(note)
                        details += " " + note

        review_flags.append(
            ReviewFlag(
                severity="HIGH",
                category="DATA_CONFLICT",
                part_no=conflict.part_no,
                summary=f"{conflict.part_no}: Cross-file {conflict.field} conflict",
                details=details,
                recommended_action="Confirm authoritative quantity with buyer before releasing final purchase order.",
                owner="Estimator",
            )
        )

    subtotal_before_discount = round(
        sum((line.list_unit_price or 0.0) * (line.qty or 0) for line in quoted_lines), 2
    )
    grand_total = round(sum(line.line_total or 0.0 for line in quoted_lines), 2)
    total_discount_amount = round(subtotal_before_discount - grand_total, 2)

    # Approval routing
    needs_sales_manager = False

    if rfq.requested_discount_pct is not None and rfq.requested_discount_pct > MAX_STANDARD_DISCOUNT_PCT:
        needs_sales_manager = True
        sim = simulate_discount_margin_impact(quoted_lines, rfq.requested_discount_pct)
        review_flags.append(
            ReviewFlag(
                severity="HIGH",
                category="DISCOUNT_APPROVAL",
                part_no=None,
                summary=f"Non-standard {rfq.requested_discount_pct:.0f}% discount requested (exceeds {MAX_STANDARD_DISCOUNT_PCT:.0f}% cap)",
                details=(
                    f"Buyer requested {rfq.requested_discount_pct:.0f}% off ({rfq.requested_discount_reason or 'no reason given'}). "
                    f"PDF issued at standard volume-tier pricing (MYR {sim['standard_revenue_myr']:,.2f}, "
                    f"gross margin {sim['standard_gross_margin_pct']:.1f}%). "
                    f"If {rfq.requested_discount_pct:.0f}% flat discount is approved, revenue drops by "
                    f"MYR {abs(sim['revenue_delta_myr']):,.2f} to MYR {sim['requested_revenue_myr']:,.2f} "
                    f"(gross margin compressed to {sim['requested_gross_margin_pct']:.1f}%)."
                ),
                recommended_action="Sales Manager to approve, counter-offer, or decline the 15% new-customer discount.",
                owner="Sales Manager",
            )
        )

    if grand_total >= cfg.high_value_approval_threshold_myr:
        needs_sales_manager = True
        review_flags.append(
            ReviewFlag(
                severity="MEDIUM",
                category="HIGH_VALUE_APPROVAL",
                part_no=None,
                summary=f"Large quote MYR {grand_total:,.2f} exceeds MYR {cfg.high_value_approval_threshold_myr:,.2f} threshold",
                details=(
                    f"Quoted subtotal MYR {grand_total:,.2f} (excluding {len(hold_lines)} held lines) "
                    f"exceeds the MYR {cfg.high_value_approval_threshold_myr:,.2f} auto-approval limit."
                ),
                recommended_action="Route to Sales Manager for standard large-quote sign-off.",
                owner="Sales Manager",
            )
        )

    if rfq.delivery_weeks is not None:
        review_flags.append(
            ReviewFlag(
                severity="INFO",
                category="DELIVERY_RISK",
                part_no=None,
                summary=f"Requested lead time: {rfq.delivery_weeks} weeks"
                + (f" to {rfq.delivery_location}" if rfq.delivery_location else ""),
                details=(
                    f"Lead time of {rfq.delivery_weeks} weeks is contingent on shop capacity confirmation, "
                    "anodising vendor turnaround, and prompt resolution of held/conflicting lines."
                ),
                recommended_action="Confirm production schedule with shop planner before order acceptance.",
                owner="Estimator",
            )
        )

    if needs_sales_manager:
        approval_status = ApprovalStatus.PENDING_SALES_MANAGER
    elif any(f.category == "OUT_OF_SPEC" for f in review_flags):
        approval_status = ApprovalStatus.PENDING_ENGINEERING
    else:
        approval_status = ApprovalStatus.AUTO_APPROVED

    delivery_terms = (
        f"{rfq.delivery_weeks} weeks" + (f" to {rfq.delivery_location}" if rfq.delivery_location else "")
        if rfq.delivery_weeks
        else "To be confirmed"
    )

    assumptions = [
        "All prices are in Malaysian Ringgit (MYR), excluding SST / applicable taxes.",
        f"Selling prices target a {int(cfg.target_gross_margin * 100)}% gross margin using List Price = Unit Cost / (1 - {cfg.target_gross_margin:.2f}).",
        "Standard volume discounts apply per line item: 0% (<500 pcs), 5% (500-999 pcs), 8% (>=1,000 pcs).",
        "Setup cost (MYR 250.00/line) is amortized over each line's order quantity.",
        "Clear anodise is priced at the standard Anodise rate (MYR 1.50/part).",
        f"Quotation validity: 30 calendar days from issue date. Target delivery: {delivery_terms} (subject to capacity & drawing confirmation).",
        "Held items (ON HOLD) are excluded from the quoted grand total until missing/custom specifications are resolved.",
    ]
    assumptions.extend(alt_qty_notes)

    quote_no = f"QT-{rfq.rfq_id.replace('RFQ-', '')}"

    return QuotationResult(
        quote_no=quote_no,
        rfq_id=rfq.rfq_id,
        quote_date=quote_date or date.today().isoformat(),
        validity_days=30,
        currency="MYR",
        customer_name=rfq.customer_name,
        contact_name=rfq.contact_name,
        delivery_terms=delivery_terms,
        approval_status=approval_status,
        quoted_lines=quoted_lines,
        hold_lines=hold_lines,
        subtotal_before_discount=subtotal_before_discount,
        total_discount_amount=total_discount_amount,
        grand_total=grand_total,
        assumptions=assumptions,
        review_flags=review_flags,
    )
