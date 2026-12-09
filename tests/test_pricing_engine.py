"""Unit tests for the deterministic CNC pricing and approval engine."""

from quotation_agent.models import ApprovalStatus, CanonicalRFQ, LineStatus, PartSpecInput, SourceFormat
from quotation_agent.pricing_engine import (
    price_canonical_rfq,
    price_single_part,
    resolve_machine_rate,
    resolve_volume_discount_pct,
    simulate_discount_margin_impact,
)


def _make_part(**overrides) -> PartSpecInput:
    base = dict(
        line_no=1,
        part_no="BRK-100",
        description="Mounting bracket",
        material="AL6061",
        qty=500,
        qty_raw="500 pcs",
        tolerance_mm=0.10,
        tolerance_raw="±0.10 mm",
        mass_kg=0.40,
        cycle_min=6.0,
        finish="Anodise",
        source_format=SourceFormat.EXCEL,
        source_file="part_list.xlsx",
    )
    base.update(overrides)
    return PartSpecInput(**base)


def test_worked_example_line1_unit_cost_is_exact_21_20():
    part = _make_part()
    line, flags = price_single_part(part, line_no=1)
    assert flags == []
    assert line.status == LineStatus.QUOTED
    assert line.unit_cost == 21.20
    # 25% gross margin: 21.20 / 0.75 = 28.27
    assert line.list_unit_price == 28.27
    # 500 pcs -> 5% discount: round(28.27 * 0.95, 2) = 26.86
    assert line.discount_pct == 5.0
    assert line.final_unit_price == 26.86
    assert line.line_total == 13430.00
    assert any("Material table [AL6061]" in t for t in line.rule_trace)


def test_tolerance_boundaries():
    assert resolve_machine_rate(0.10)[:2] == ("CNC 3-axis", 2.00)
    assert resolve_machine_rate(0.05)[:2] == ("CNC 3-axis", 2.00)
    assert resolve_machine_rate(0.049)[:2] == ("CNC 5-axis", 3.50)
    assert resolve_machine_rate(0.02)[:2] == ("CNC 5-axis", 3.50)
    assert resolve_machine_rate(0.019) is None
    assert resolve_machine_rate(0.005) is None


def test_volume_discount_tiers():
    assert resolve_volume_discount_pct(200)[0] == 0.0
    assert resolve_volume_discount_pct(499)[0] == 0.0
    assert resolve_volume_discount_pct(500)[0] == 5.0
    assert resolve_volume_discount_pct(999)[0] == 5.0
    assert resolve_volume_discount_pct(1000)[0] == 8.0


def test_missing_qty_puts_line_on_hold():
    spacer = _make_part(
        line_no=4,
        part_no="SPC-050",
        description="Spacer",
        material="SS304",
        qty=None,
        qty_raw="TBC",
        tolerance_mm=0.10,
        mass_kg=0.05,
        cycle_min=2.0,
        finish="None",
    )
    line, flags = price_single_part(spacer, line_no=4)
    assert line.status == LineStatus.ON_HOLD
    assert line.line_total is None
    assert len(flags) == 1
    assert flags[0].category == "MISSING_QTY"


def test_out_of_spec_titanium_and_tight_tolerance_on_hold():
    housing = _make_part(
        line_no=5,
        part_no="HSG-400",
        description="Valve housing",
        material="Ti Gr5",
        qty=50,
        qty_raw="50",
        tolerance_mm=0.005,
        mass_kg=1.20,
        cycle_min=40.0,
        finish="None",
    )
    line, flags = price_single_part(housing, line_no=5)
    assert line.status == LineStatus.ON_HOLD
    assert "Ti Gr5" in (line.hold_reason or "")
    assert "±0.02" in (line.hold_reason or "")
    assert any(f.category == "OUT_OF_SPEC" and f.owner == "Manufacturing Engineer" for f in flags)


def test_non_standard_discount_and_high_value_route_to_sales_manager():
    rfq = CanonicalRFQ(
        rfq_id="RFQ-2026-118",
        customer_name="Example Customer Sdn Bhd",
        requested_discount_pct=15.0,
        requested_discount_reason="new customer",
        parts=[
            _make_part(line_no=1, part_no="BRK-100", qty=500),
            _make_part(
                line_no=2,
                part_no="SHF-220",
                description="Drive shaft Ø20x150",
                material="SS304",
                qty=200,
                tolerance_mm=0.02,
                mass_kg=0.37,
                cycle_min=9.0,
                finish="None",
            ),
            _make_part(
                line_no=3,
                part_no="CVR-310",
                description="Pump cover",
                material="AL6061",
                qty=1000,
                tolerance_mm=0.05,
                mass_kg=0.85,
                cycle_min=12.0,
                finish="Anodise",
            ),
        ],
    )
    res = price_canonical_rfq(rfq, quote_date="2026-11-02")
    assert res.approval_status == ApprovalStatus.PENDING_SALES_MANAGER
    assert res.grand_total == 74684.00
    categories = {f.category for f in res.review_flags}
    assert "DISCOUNT_APPROVAL" in categories
    assert "HIGH_VALUE_APPROVAL" in categories

    sim = simulate_discount_margin_impact(res.quoted_lines, 15.0)
    assert sim["requested_gross_margin_pct"] < sim["standard_gross_margin_pct"]
    assert sim["revenue_delta_myr"] < 0
