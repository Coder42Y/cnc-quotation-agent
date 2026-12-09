"""Generate the 4 fictional sample RFQ files in sample_inputs/ matching the Candidate Brief."""

from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from pptx import Presentation
from pptx.util import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

OUT_DIR = Path(__file__).resolve().parent.parent / "sample_inputs"


def generate_email() -> None:
    content = """From: Alex Tan <buyer@example-customer.test>
To: sales@example-cnc-shop.test
Date: 2 Nov 2026 09:14 (UTC+8)
Subject: RFQ-2026-118 - CNC parts, delivery in 6 weeks

Hi team,

Please quote the parts below. Our part list (Excel) and spec slides are also attached.
Delivery needed in 6 weeks to our Shah Alam plant.

  1. BRK-100 Mounting bracket, AL6061, 500 pcs, tol +/-0.10 mm, 0.40 kg, approx 6 min, anodise
  2. SHF-220 Drive shaft D20x150, SS304, 200 pcs, tol +/-0.02 mm, 0.37 kg, approx 9 min, no finish
  3. CVR-310 Pump cover, AL6061, 1,000 pcs, tol +/-0.05 mm, 0.85 kg, approx 12 min, anodise
  4. SPC-050 Spacer, SS304, qty to follow, tol +/-0.10 mm, 0.05 kg, approx 2 min, no finish
  5. HSG-400 Valve housing, Ti Gr5, 50 pcs, tol +/-0.005 mm, 1.20 kg, approx 40 min, no finish

Can you also give us 15% off as we are a new customer?

Thanks,
Alex Tan
Procurement, Example Customer Sdn Bhd

[SAMPLE DATA - fictional, for a candidate test only]
"""
    (OUT_DIR / "rfq_email.txt").write_text(content, encoding="utf-8")


def generate_excel() -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Part List"

    ws["A1"] = "RFQ-2026-118 Part list - Example Customer Sdn Bhd"
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"] = "SAMPLE DATA - fictional, for a candidate test only"
    ws["A2"].font = Font(italic=True, size=9, color="666666")

    headers = [
        "Line",
        "Part no",
        "Description",
        "Material",
        "Qty",
        "Tolerance (mm)",
        "Mass (kg)",
        "Cycle (min)",
        "Finish",
    ]
    ws.append([])
    ws.append(headers)
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    for cell in ws[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    rows = [
        [1, "BRK-100", "Mounting bracket", "AL6061", 500, "±0.10", 0.4, 6, "Anodise"],
        [2, "SHF-220", "Drive shaft Ø20x150", "SS304", 200, "±0.02", 0.37, 9, "None"],
        [3, "CVR-310", "Pump cover", "AL6061", 1000, "±0.05", 0.85, 12, "Anodise"],
    ]
    for row in rows:
        ws.append(row)

    ws.append([])
    ws.append(["Lines 4-5: see the part-spec slides."])
    wb.save(OUT_DIR / "part_list.xlsx")


def generate_pptx() -> None:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])

    title_box = slide.shapes.title
    title_box.text = "RFQ-2026-118: additional parts (spec)"
    title_box.text_frame.paragraphs[0].font.size = Pt(24)

    headers = [
        "Line",
        "Part no",
        "Description",
        "Material",
        "Qty",
        "Tolerance (mm)",
        "Mass (kg)",
        "Cycle (min)",
        "Finish",
    ]
    data = [
        ["4", "SPC-050", "Spacer", "SS304", "TBC", "±0.10", "0.05", "2", "None"],
        ["5", "HSG-400", "Valve housing", "Ti Gr5", "50", "±0.005", "1.2", "40", "None"],
    ]

    rows_count = 1 + len(data)
    cols_count = len(headers)
    table_shape = slide.shapes.add_table(
        rows_count, cols_count, Inches(0.4), Inches(1.6), Inches(9.2), Inches(2.2)
    )
    table = table_shape.table

    for c, h in enumerate(headers):
        cell = table.cell(0, c)
        cell.text = h
        cell.text_frame.paragraphs[0].font.size = Pt(11)
        cell.text_frame.paragraphs[0].font.bold = True

    for r, row in enumerate(data, start=1):
        for c, val in enumerate(row):
            cell = table.cell(r, c)
            cell.text = val
            cell.text_frame.paragraphs[0].font.size = Pt(11)

    notes_box = slide.shapes.add_textbox(Inches(0.4), Inches(4.3), Inches(9.2), Inches(1.2))
    tf = notes_box.text_frame
    tf.text = (
        "Notes: spacer quantity to be confirmed. "
        "Valve housing is a new design; please review the tolerance."
    )
    p2 = tf.add_paragraph()
    p2.text = "SAMPLE DATA - fictional, for a candidate test only"
    p2.font.size = Pt(9)

    prs.save(OUT_DIR / "part_spec.pptx")


def generate_pdf() -> None:
    doc = SimpleDocTemplate(str(OUT_DIR / "drawing_CVR-310_RevB.pdf"), pagesize=A4)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Example Customer Sdn Bhd - Drawing spec sheet", styles["Title"]),
        Paragraph("SAMPLE DATA - fictional, for a candidate test only", styles["Italic"]),
        Spacer(1, 16),
    ]

    table_data = [
        ["Field", "Value"],
        ["Part no", "CVR-310"],
        ["Description", "Pump cover"],
        ["Drawing rev", "B"],
        ["Material", "AL6061"],
        ["Order quantity", "800 pcs"],
        ["General tolerance", "±0.05 mm"],
        ["Mass (approx.)", "0.85 kg"],
        ["Finish", "Clear anodise"],
        ["Customer RFQ", "RFQ-2026-118"],
    ]
    tbl = Table(table_data, colWidths=[180, 280])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E78")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(tbl)
    story.append(Spacer(1, 16))
    story.append(
        Paragraph(
            "Notes: dimensions per drawing CVR-310 Rev B. Break all sharp edges.",
            styles["Normal"],
        )
    )
    doc.build(story)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    generate_email()
    generate_excel()
    generate_pptx()
    generate_pdf()
    print(f"Generated 4 sample input files in {OUT_DIR}")


if __name__ == "__main__":
    main()
