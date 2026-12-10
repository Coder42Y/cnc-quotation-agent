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
    PricingPolicy,
    QuotationResult,
    ReviewFlag,
)

# ---------------------------------------------------------------------------
# Standard Reference Tables (MYR)
# ---------------------------------------------------------------------------

_STANDARD = PricingPolicy()
MATERIAL_PRICE_TABLE_MYR_PER_KG = _STANDARD.material_prices_myr_per_kg.copy()
SETUP_COST_PER_LINE_MYR = _STANDARD.setup_cost_per_line_myr
ANODISE_COST_PER_PART_MYR = _STANDARD.anodise_cost_per_part_myr
MAX_STANDARD_DISCOUNT_PCT = _STANDARD.max_standard_discount_pct


def resolve_material_price(material: Optional[str], policy: PricingPolicy = _STANDARD) -> Optional[tuple[str, float]]:
    if not material:
        return None
    key = "".join(material.upper().split())
    if key in policy.material_prices_myr_per_kg:
        return key, policy.material_prices_myr_per_kg[key]
    return None


def resolve_machine_rate(tolerance_mm: Optional[float], policy: PricingPolicy = _STANDARD) -> Optional[tuple[str, float, str]]:
    """Return (machine_type, rate_myr_per_min, rule_description) or None if out of spec."""
    if tolerance_mm is None:
        return None
    tol = abs(tolerance_mm)
    if tol >= 0.05:
        rate = policy.cnc_3axis_rate_myr_per_min
        return "CNC 3-axis", rate, f"Tolerance ±{tol:.3g} mm >= ±0.05 mm -> CNC 3-axis @ MYR {rate:.2f}/min"
    if tol >= 0.02:
        rate = policy.cnc_5axis_rate_myr_per_min
        return "CNC 5-axis", rate, f"Tolerance ±{tol:.3g} mm in [±0.02, ±0.05) mm -> CNC 5-axis @ MYR {rate:.2f}/min"
    return None


def resolve_finish_cost(finish: Optional[str], policy: PricingPolicy = _STANDARD) -> tuple[str, float, str]:
    normalized = (finish or "None").strip()
    lower = normalized.lower()
    if lower in ("", "none", "no finish", "n/a", "-"):
        return "None", 0.00, "Finish: None -> MYR 0.00/part"
    if "anodis" in lower:
        label = "Clear anodise" if "clear" in lower else "Anodise"
        return (
            label,
            policy.anodise_cost_per_part_myr,
            f"Finish: {label} -> standard Anodise rate MYR {policy.anodise_cost_per_part_myr:.2f}/part",
        )
    raise ValueError(f"Unsupported finish specification: {finish}")


def resolve_volume_discount_pct(qty: int) -> tuple[float, str]:
    if qty >= 1000:
        return 8.0, f"Qty {qty:,} >= 1,000 pcs -> 8.0% standard volume discount"
    if qty >= 500:
        return 5.0, f"Qty {qty:,} >= 500 pcs -> 5.0% standard volume discount"
    return 0.0, f"Qty {qty:,} < 500 pcs -> 0.0% standard volume discount"


def _price_after_discount(qty: int, listed: float, policy: PricingPolicy, trace: list[str]) -> tuple[float, float, float]:
    tier, rule = resolve_volume_discount_pct(qty)
    if policy.approved_discount_pct is not None:
        discount = policy.approved_discount_pct
        trace.append(f"Sales Manager approved flat {discount:g}% discount instead of the {tier:g}% volume tier")
    else:
        discount = min(tier, policy.max_standard_discount_pct)
        trace.append(rule)
        if discount < tier:
            trace.append(f"Policy cap limits {tier:g}% tier to {discount:g}%")
    final = round(listed * (1 - discount / 100), 2)
    total = round(final * qty, 2)
    trace.extend([
        f"Final unit price = MYR {listed:.2f} x (1 - {discount:g}%) = MYR {final:.2f}",
        f"Line total = {qty:,} x MYR {final:.2f} = MYR {total:,.2f}",
    ])
    return discount, final, total


def price_single_part(
    part: PartSpecInput,
    line_no: int,
    target_gross_margin: float = 0.25,
    override_qty: Optional[int] = None,
    has_conflict: bool = False,
    policy: Optional[PricingPolicy] = None,
) -> tuple[PricedLine, list[ReviewFlag]]:
    """Deterministically price one part or place it ON_HOLD with auditable reasons."""
    policy = policy or PricingPolicy(target_gross_margin=target_gross_margin)
    target_gross_margin = policy.target_gross_margin
    qty = override_qty if override_qty is not None else part.qty
    flags: list[ReviewFlag] = []
    hold_reasons: list[str] = []
    rule_trace: list[str] = []
    if has_conflict:
        rule_trace.append(f"Unresolved source conflict: using provisional quantity {qty}")

    finish_label = (part.finish or "None").strip()
    qty_display = f"{qty:,}" if qty is not None else (part.qty_raw or "TBC")

    # 1. Check quantity
    if qty is None or qty <= 0:
        reason = f"Quantity missing ({part.qty_raw or 'TBC'}); cannot amortize MYR {policy.setup_cost_per_line_myr:.2f} setup cost."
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

    manual = policy.manual_unit_prices_myr.get(part.part_no.strip().upper())
    if manual is not None:
        listed = round(manual, 2)
        rule_trace.append(f"Engineering override: MYR {listed:.2f}/unit list price; standard cost and margin not inferred")
        if qty is None or qty <= 0:
            discount, final, total = 0.0, None, None
            status = LineStatus.ON_HOLD
            rule_trace.extend(f"HOLD: {reason}" for reason in hold_reasons)
        else:
            discount, final, total = _price_after_discount(qty, listed, policy, rule_trace)
            status = LineStatus.CONFLICT_FLAGGED if has_conflict else LineStatus.QUOTED
        return PricedLine(
            line_no=line_no, part_no=part.part_no, description=part.description,
            material=part.material or "Unknown", qty=qty, qty_display=qty_display,
            tolerance_mm=part.tolerance_mm, mass_kg=part.mass_kg, cycle_min=part.cycle_min,
            finish=finish_label, status=status, hold_reason=" ".join(hold_reasons) or None,
            list_unit_price=listed, discount_pct=discount, final_unit_price=final,
            line_total=total, rule_trace=rule_trace,
        ), flags

    # 2. Check material
    mat_lookup = resolve_material_price(part.material, policy)
    if mat_lookup is None:
        reason = f"Material '{part.material}' is not in the standard price list ({', '.join(policy.material_prices_myr_per_kg) or 'empty'})."
        hold_reasons.append(reason)
    else:
        mat_code, mat_price = mat_lookup
        rule_trace.append(f"Material table [{mat_code}]: MYR {mat_price:.2f}/kg")

    # 3. Check tolerance / machine rate
    machine_lookup = resolve_machine_rate(part.tolerance_mm, policy)
    if machine_lookup is None:
        reason = (f"Tolerance ±{part.tolerance_mm} mm is tighter than ±0.02 mm (no standard CNC machine rate)."
                  if part.tolerance_mm is not None else "Tolerance unspecified (no standard CNC machine rate).")
        hold_reasons.append(reason)
    else:
        machine_type, machine_rate, machine_rule = machine_lookup
        rule_trace.append(machine_rule)

    # 4. Check mass & cycle time
    if part.mass_kg is None or part.cycle_min is None:
        hold_reasons.append("Missing mass (kg) or cycle time (min).")
    elif part.mass_kg < 0 or part.cycle_min < 0:
        hold_reasons.append("Negative mass or cycle time is invalid.")

    # 5. Check finish
    finish_cost = 0.0
    try:
        finish_label, finish_cost, finish_rule = resolve_finish_cost(part.finish, policy)
        rule_trace.append(finish_rule)
    except ValueError as exc:
        hold_reasons.append(str(exc))

    # Emit an engineering flag for specifications that block standard pricing.
    spec_reasons = [r for r in hold_reasons if not r.startswith("Quantity missing")]
    if spec_reasons:
        extra_note = f" Notes: {'; '.join(part.notes)}" if part.notes else ""
        flags.append(
            ReviewFlag(
                severity="HIGH",
                category="OUT_OF_SPEC",
                part_no=part.part_no,
                summary=f"{part.part_no}: Non-standard or incomplete specification — engineering review required",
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
    setup_per_unit = round(policy.setup_cost_per_line_myr / qty, 4)
    unit_cost = round(material_cost + machining_cost + finish_cost + setup_per_unit, 2)

    list_unit_price = round(unit_cost / (1.0 - target_gross_margin), 2)
    rule_trace.extend(
        [
            f"Material cost: {part.mass_kg:.2f} kg x MYR {mat_price:.2f}/kg = MYR {material_cost:.2f}",
            f"Machining cost: {part.cycle_min:.2g} min x MYR {machine_rate:.2f}/min = MYR {machining_cost:.2f}",
            f"Setup amortization: MYR {policy.setup_cost_per_line_myr:.2f} / {qty:,} = MYR {setup_per_unit:.2f}/unit",
            f"Unit cost = MYR {unit_cost:.2f}",
            f"Gross margin ({target_gross_margin * 100:g}%): MYR {unit_cost:.2f} / (1 - {target_gross_margin:g}) = MYR {list_unit_price:.2f}",
        ]
    )
    discount_pct, final_unit_price, line_total = _price_after_discount(qty, list_unit_price, policy, rule_trace)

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
) -> dict[str, float | None]:
    """Compute revenue; portfolio cost and margin are unknown if any quoted cost is unknown."""
    has_unknown_cost = False
    total_cost = 0.0
    standard_revenue = 0.0
    requested_revenue = 0.0

    for line in quoted_lines:
        if line.qty is None or line.list_unit_price is None or line.line_total is None:
            continue
        has_unknown_cost |= line.unit_cost is None
        total_cost += (line.unit_cost or 0) * line.qty
        standard_revenue += line.line_total
        sim_unit = round(line.list_unit_price * (1.0 - requested_discount_pct / 100.0), 2)
        requested_revenue += round(sim_unit * line.qty, 2)

    std_margin_pct = ((standard_revenue - total_cost) / standard_revenue * 100.0) if standard_revenue else 0.0
    req_margin_pct = ((requested_revenue - total_cost) / requested_revenue * 100.0) if requested_revenue else 0.0

    return {
        "total_cost_myr": None if has_unknown_cost else round(total_cost, 2),
        "standard_revenue_myr": round(standard_revenue, 2),
        "requested_revenue_myr": round(requested_revenue, 2),
        "revenue_delta_myr": round(requested_revenue - standard_revenue, 2),
        "standard_gross_margin_pct": None if has_unknown_cost or not standard_revenue else round(std_margin_pct, 2),
        "requested_gross_margin_pct": None if has_unknown_cost or not requested_revenue else round(req_margin_pct, 2),
    }


def price_canonical_rfq(
    rfq: CanonicalRFQ,
    settings: Optional[Settings] = None,
    quote_date: Optional[str] = None,
    policy: Optional[PricingPolicy] = None,
) -> QuotationResult:
    """Run full deterministic pricing, conflict annotation, and approval routing on a CanonicalRFQ."""
    cfg = settings or get_settings()
    policy = PricingPolicy.model_validate(policy.model_dump()) if policy is not None else PricingPolicy(
        target_gross_margin=cfg.target_gross_margin,
        high_value_approval_threshold_myr=cfg.high_value_approval_threshold_myr,
    )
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
            policy=policy,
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
                        policy=policy,
                        override_qty=val,
                    )
                    if alt_line.final_unit_price is not None and alt_line.line_total is not None:
                        note = (
                            f"Reference price for {conflict.part_no} at {val:,} pcs ({src}): "
                            f"MYR {alt_line.final_unit_price:.2f}/unit "
                            f"({alt_line.discount_pct:g}% {'approved flat discount' if policy.approved_discount_pct is not None else 'volume tier'}), "
                            f"line total MYR {alt_line.line_total:,.2f}."
                        )
                        alt_qty_notes.append(note)
                        details += " " + note

        review_flags.append(
            ReviewFlag(
                severity="HIGH",
                category="DATA_CONFLICT",
                part_no=conflict.part_no,
                conflict_field=conflict.field,
                quantity_choices=list(dict.fromkeys(v for v in conflict.values_by_source.values()
                                                    if conflict.field == "qty" and type(v) is int and v > 0)),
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

    request = rfq.requested_discount_pct
    cap = policy.max_standard_discount_pct
    if request is not None and request > cap and policy.approved_discount_pct is None and request != policy.rejected_discount_pct:
        needs_sales_manager = True
        sim = simulate_discount_margin_impact(quoted_lines, request)
        impact = (
            f"Gross margin {sim['standard_gross_margin_pct']:.1f}% → {sim['requested_gross_margin_pct']:.1f}%."
            if sim['standard_gross_margin_pct'] is not None and sim['requested_gross_margin_pct'] is not None
            else "Overall gross margin unavailable because cost is unknown or revenue is zero."
        )
        review_flags.append(
            ReviewFlag(
                severity="HIGH",
                category="DISCOUNT_APPROVAL",
                part_no=None,
                summary=f"Non-standard {request:g}% discount requested (exceeds {cap:g}% cap)",
                details=(
                    f"Buyer requested {request:g}% off ({rfq.requested_discount_reason or 'no reason given'}). "
                    f"PDF issued at standard volume-tier pricing (MYR {sim['standard_revenue_myr']:,.2f}). "
                    f"At {request:g}% flat discount, revenue would be MYR {sim['requested_revenue_myr']:,.2f} "
                    f"(change {sim['revenue_delta_myr']:+,.2f} MYR). {impact}"
                ),
                recommended_action=f"Sales Manager to approve, counter-offer, or decline the {request:g}% discount.",
                owner="Sales Manager",
            )
        )

    threshold = policy.high_value_approval_threshold_myr
    if grand_total >= threshold:
        needs_sales_manager = True
        review_flags.append(
            ReviewFlag(
                severity="MEDIUM",
                category="HIGH_VALUE_APPROVAL",
                part_no=None,
                summary=f"Large quote MYR {grand_total:,.2f} meets MYR {threshold:,.2f} approval threshold",
                details=(
                    f"Quoted subtotal MYR {grand_total:,.2f} (excluding {len(hold_lines)} held lines) "
                    f"is at or above the MYR {threshold:,.2f} approval threshold."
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
        f"Standard list prices target a {policy.target_gross_margin * 100:g}% gross margin: Unit Cost / (1 - {policy.target_gross_margin:g}).",
        (f"Sales Manager approved a flat {policy.approved_discount_pct:g}% discount in place of standard volume tiers."
         if policy.approved_discount_pct is not None else
         f"Standard discounts per line: 0% (<500 pcs), {min(5, cap):g}% (500-999 pcs), {min(8, cap):g}% (>=1,000 pcs)."),
        f"Setup cost (MYR {policy.setup_cost_per_line_myr:.2f}/line) is amortized over each standard line's quantity.",
        f"Clear anodise is priced at the standard Anodise rate (MYR {policy.anodise_cost_per_part_myr:.2f}/part).",
        f"Quotation validity: 30 calendar days from issue date. Target delivery: {delivery_terms} (subject to capacity & drawing confirmation).",
        "Held items (ON HOLD) are excluded from the quoted grand total until missing/custom specifications are resolved.",
    ]
    assumptions.extend(alt_qty_notes)

    suffix = f"-R{policy.revision}" if policy.revision > 1 else ""
    quote_no = f"QT-{rfq.rfq_id.removeprefix('RFQ-')}{suffix}"
    trace = [
        f"Revision R{policy.revision}: {quote_no}",
        f"Subtotal: sum of list unit prices × quantities = MYR {subtotal_before_discount:,.2f}",
        f"Grand total: sum of {len(quoted_lines)} quoted line totals = MYR {grand_total:,.2f}; {len(hold_lines)} held lines excluded",
        f"Total discount: MYR {subtotal_before_discount:,.2f} - MYR {grand_total:,.2f} = MYR {total_discount_amount:,.2f}",
        f"High-value gate: MYR {grand_total:,.2f} {'≥' if grand_total >= threshold else '<'} MYR {threshold:,.2f}; {approval_status.value}",
    ]
    if policy.rejected_discount_pct is not None:
        trace.append(f"Sales Manager rejected {policy.rejected_discount_pct:g}% discount")
    trace.extend(f"{flag.category}: {flag.details}" for flag in review_flags if flag.category == "DISCOUNT_APPROVAL")

    return QuotationResult(
        quote_no=quote_no,
        revision=policy.revision,
        pricing_policy=policy,
        rule_trace=trace,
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
