"""ReportLab Quotation PDF generator producing clean, auditable B2B CNC quotations."""

from __future__ import annotations

from html import escape
from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from quotation_agent.models import ApprovalStatus, LineStatus, QuotationResult


def build_quotation_pdf_bytes(result: QuotationResult) -> bytes:
    """Render a QuotationResult into a formatted PDF document and return raw bytes."""
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )

    styles = getSampleStyleSheet()
    navy = colors.HexColor("#1B365D")
    slate = colors.HexColor("#4A5568")
    light_bg = colors.HexColor("#F4F6F9")
    amber_bg = colors.HexColor("#FEF3C7")
    red_bg = colors.HexColor("#FEE2E2")

    title_style = ParagraphStyle(
        "QuoteTitle",
        parent=styles["Heading1"],
        fontSize=18,
        textColor=navy,
        spaceAfter=2,
    )
    subtitle_style = ParagraphStyle(
        "QuoteSub",
        parent=styles["Normal"],
        fontSize=9,
        textColor=slate,
        spaceAfter=10,
    )
    section_style = ParagraphStyle(
        "SectionHeading",
        parent=styles["Heading3"],
        fontSize=11,
        textColor=navy,
        spaceBefore=10,
        spaceAfter=4,
    )
    cell_style = ParagraphStyle(
        "CellText",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11,
    )
    bullet_style = ParagraphStyle(
        "BulletText",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11.5,
        leftIndent=10,
        spaceAfter=2,
    )

    story = [
        Paragraph("QUOTATION", title_style),
        Paragraph("Precision CNC Machining Services · Malaysia (MYR)", subtitle_style),
    ]

    # Approval status banner when sign-off is required
    if result.approval_status != ApprovalStatus.AUTO_APPROVED:
        banner_tbl = Table(
            [[f"APPROVAL STATUS: {result.approval_status.value} — Internal sign-off required prior to final dispatch"]],
            colWidths=[178 * mm],
        )
        banner_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), amber_bg),
                    ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#92400E")),
                    ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#D97706")),
                    ("PADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(banner_tbl)
        story.append(Spacer(1, 8))

    # Header metadata table
    meta_rows = [
        ["Quotation No.:", result.quote_no, "Quote Date:", result.quote_date],
        ["Customer RFQ:", result.rfq_id, "Validity:", f"{result.validity_days} days"],
        ["Customer:", result.customer_name, "Currency:", result.currency],
        ["Attention:", result.contact_name or "Procurement", "Target Delivery:", result.delivery_terms],
    ]
    meta_tbl = Table(meta_rows, colWidths=[30 * mm, 64 * mm, 30 * mm, 54 * mm])
    meta_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), light_bg),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#1A202C")),
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#CBD5E0")),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(meta_tbl)
    story.append(Spacer(1, 8))

    # Quoted line items table
    flat = result.pricing_policy.approved_discount_pct if result.pricing_policy else None
    pricing_label = "Standard Volume-Tier Pricing" if flat is None else f"Approved {flat:g}% Flat Discount"
    story.append(Paragraph(f"1. Quoted Line Items ({pricing_label})", section_style))
    quoted_rows = [
        [
            "Line",
            "Part No. & Description",
            "Material",
            "Qty",
            "List Price",
            "Disc.",
            "Unit Price",
            "Line Total (MYR)",
        ]
    ]
    for line in result.quoted_lines:
        status_tag = " [QTY CONFLICT]" if line.status == LineStatus.CONFLICT_FLAGGED else ""
        desc_para = Paragraph(
            f"<b>{escape(line.part_no)}</b>{status_tag}<br/>{escape(line.description)} ({escape(line.finish)})",
            cell_style,
        )
        quoted_rows.append(
            [
                str(line.line_no),
                desc_para,
                line.material,
                line.qty_display,
                f"{line.list_unit_price:,.2f}" if line.list_unit_price is not None else "-",
                f"{line.discount_pct:g}%",
                f"{line.final_unit_price:,.2f}" if line.final_unit_price is not None else "-",
                f"{line.line_total:,.2f}" if line.line_total is not None else "-",
            ]
        )

    quoted_rows.append(
        [
            "",
            "",
            "",
            "",
            "",
            "",
            "Grand Total:",
            f"MYR {result.grand_total:,.2f}",
        ]
    )

    quoted_tbl = Table(
        quoted_rows,
        colWidths=[11 * mm, 55 * mm, 18 * mm, 16 * mm, 19 * mm, 13 * mm, 20 * mm, 26 * mm],
        repeatRows=1,
    )
    quoted_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), navy),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -2), 0.35, colors.HexColor("#CBD5E0")),
                ("LINEABOVE", (0, -1), (-1, -1), 1.0, navy),
                ("FONTNAME", (6, -1), (7, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, -1), (-1, -1), light_bg),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(quoted_tbl)

    # Lines on hold
    if result.hold_lines:
        story.append(Spacer(1, 8))
        story.append(Paragraph("2. Lines Placed ON HOLD (Excluded from Total)", section_style))
        hold_rows = [["Line", "Part No. & Description", "Material", "Qty", "Reason for Hold"]]
        for h in result.hold_lines:
            hold_rows.append(
                [
                    str(h.line_no),
                    Paragraph(f"<b>{escape(h.part_no)}</b><br/>{escape(h.description)}", cell_style),
                    h.material,
                    h.qty_display,
                    Paragraph(escape(h.hold_reason or "Pending clarification"), cell_style),
                ]
            )
        hold_tbl = Table(hold_rows, colWidths=[11 * mm, 44 * mm, 19 * mm, 24 * mm, 80 * mm])
        hold_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#991B1B")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("BACKGROUND", (0, 1), (-1, -1), red_bg),
                    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                    ("ALIGN", (0, 0), (0, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#FCA5A5")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(hold_tbl)

    # Assumptions & Notes
    story.append(Spacer(1, 8))
    story.append(Paragraph("3. Commercial Assumptions & Notes", section_style))
    for assumption in result.assumptions:
        story.append(Paragraph(f"• {escape(assumption)}", bullet_style))

    doc.build(story)
    return buf.getvalue()


def save_quotation_pdf(result: QuotationResult, output_path: Path | str) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_quotation_pdf_bytes(result))
    return path
