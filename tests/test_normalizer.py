"""Tests for multi-format RFQ ingestion, normalization, and conflict detection."""

from pathlib import Path

from quotation_agent.normalizer import normalize_and_merge_sources

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_inputs"


def test_email_and_excel_pptx_normalize_to_identical_part_specs():
    rfq_email = normalize_and_merge_sources([SAMPLE_DIR / "rfq_email.txt"])
    rfq_docs = normalize_and_merge_sources(
        [SAMPLE_DIR / "part_list.xlsx", SAMPLE_DIR / "part_spec.pptx"]
    )

    assert rfq_email.rfq_id == "RFQ-2026-118"
    assert rfq_docs.rfq_id == "RFQ-2026-118"
    assert len(rfq_email.parts) == 5
    assert len(rfq_docs.parts) == 5

    def key_fields(parts):
        return [
            (p.line_no, p.part_no, p.material, p.qty, p.tolerance_mm, p.mass_kg, p.cycle_min, p.finish)
            for p in parts
        ]

    assert key_fields(rfq_email.parts) == key_fields(rfq_docs.parts)


def test_pdf_drawing_detects_cvr310_quantity_conflict():
    rfq_full = normalize_and_merge_sources(
        [
            SAMPLE_DIR / "rfq_email.txt",
            SAMPLE_DIR / "part_list.xlsx",
            SAMPLE_DIR / "part_spec.pptx",
            SAMPLE_DIR / "drawing_CVR-310_RevB.pdf",
        ]
    )

    assert len(rfq_full.conflicts) == 1
    conflict = rfq_full.conflicts[0]
    assert conflict.part_no == "CVR-310"
    assert conflict.field == "qty"
    assert conflict.chosen_value == 1000
    assert conflict.values_by_source["drawing_CVR-310_RevB.pdf"] == 800

    cvr = next(p for p in rfq_full.parts if p.part_no == "CVR-310")
    assert cvr.drawing_rev == "B"
    assert cvr.finish == "Clear anodise"


def test_real_world_material_aliases_normalize_safely():
    from quotation_agent.normalizer import normalize_material

    assert normalize_material("AL6061 aluminium") == "AL6061"
    assert normalize_material("6061-T6 Aluminum") == "AL6061"
    assert normalize_material("SS 304 stainless steel") == "SS304"
    assert normalize_material("Ti-6Al-4V") == "Ti Gr5"
    assert normalize_material("AL7075-T6") == "AL7075-T6"
