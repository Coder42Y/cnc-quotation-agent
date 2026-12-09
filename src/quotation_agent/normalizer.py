"""Multi-format RFQ ingestion, normalization, and cross-file conflict detection.

Structured formats (Excel, PowerPoint, PDF) are parsed deterministically (0 LLM tokens).
Unstructured Email text uses Bedrock LLM structured extraction in agentcore mode,
with a deterministic regex parser fallback in local mode.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional, Protocol

from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

from quotation_agent.models import (
    CanonicalRFQ,
    ConflictRecord,
    PartSpecInput,
    SourceFormat,
)


class EmailExtractorProtocol(Protocol):
    def extract_rfq_from_email(self, email_text: str, source_file: str) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
        ...


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------


def normalize_material(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = re.sub(r"\s+", " ", str(raw).strip())
    upper_compact = cleaned.upper().replace(" ", "")
    if upper_compact == "AL6061":
        return "AL6061"
    if upper_compact == "SS304":
        return "SS304"
    if upper_compact in ("TIGR5", "TI-GR5", "TI6AL4V"):
        return "Ti Gr5"
    return cleaned


def normalize_finish(raw: Optional[str]) -> str:
    if not raw:
        return "None"
    cleaned = re.sub(r"\s+", " ", str(raw).strip())
    lower = cleaned.lower()
    if lower in ("", "none", "no finish", "n/a", "-"):
        return "None"
    if "clear" in lower and "anodis" in lower:
        return "Clear anodise"
    if "anodis" in lower:
        return "Anodise"
    return cleaned


def normalize_description(raw: Optional[str]) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"\s+", " ", str(raw).strip())
    # Harmonize "D20x150" (ASCII email) with "Ø20x150" (Excel)
    cleaned = re.sub(r"\bD(\d+x\d+)\b", r"Ø\1", cleaned)
    return cleaned


def parse_qty(raw: Any) -> tuple[Optional[int], str]:
    if raw is None:
        return None, "TBC"
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw), str(int(raw))
    text = str(raw).strip()
    m = re.search(r"(-?\d[\d,]*)", text)
    if m and not re.search(r"\b(tbc|follow|tbd)\b", text, re.IGNORECASE):
        return int(m.group(1).replace(",", "")), text
    return None, text or "TBC"


def parse_tolerance_mm(raw: Any) -> tuple[Optional[float], str]:
    if raw is None:
        return None, ""
    text = str(raw).strip()
    m = re.search(r"(\d+(?:\.\d+)?)", text)
    if not m:
        return None, text
    return float(m.group(1)), text


def parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    m = re.search(r"(\d+(?:\.\d+)?)", str(raw))
    return float(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Format-specific parsers
# ---------------------------------------------------------------------------


def parse_email_deterministic(
    email_text: str, source_file: str = "rfq_email.txt"
) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
    """Deterministic parser for semi-structured RFQ email bodies."""
    meta: dict[str, Any] = {}
    notes: list[str] = []

    rfq_m = re.search(r"\b(RFQ-\d{4}-\d+)\b", email_text)
    if rfq_m:
        meta["rfq_id"] = rfq_m.group(1)

    from_m = re.search(r"^From:\s*([^<\n]+?)(?:\s*<([^>\n]+)>)?\s*$", email_text, re.MULTILINE)
    if from_m:
        meta["contact_name"] = from_m.group(1).strip()
        if from_m.group(2):
            meta["contact_email"] = from_m.group(2).strip()

    cust_m = re.search(r"Procurement,\s*(.+)", email_text)
    if cust_m:
        meta["customer_name"] = cust_m.group(1).strip()

    deliv_m = re.search(
        r"delivery(?:\s+needed)?\s+in\s+(\d+)\s+weeks\s+to\s+our\s+([^\.\n]+)",
        email_text,
        re.IGNORECASE,
    ) or re.search(r"delivery(?:\s+needed)?\s+in\s+(\d+)\s+weeks", email_text, re.IGNORECASE)
    if deliv_m:
        meta["delivery_weeks"] = int(deliv_m.group(1))
        if deliv_m.lastindex and deliv_m.lastindex >= 2 and deliv_m.group(2):
            meta["delivery_location"] = deliv_m.group(2).strip()

    disc_m = re.search(r"(\d+(?:\.\d+)?)%\s*off(?:\s+as\s+([^\?\.\n]+))?", email_text, re.IGNORECASE)
    if disc_m:
        meta["requested_discount_pct"] = float(disc_m.group(1))
        if disc_m.group(2):
            meta["requested_discount_reason"] = disc_m.group(2).strip()

    parts: list[PartSpecInput] = []
    line_pattern = re.compile(
        r"^\s*(\d+)\.\s+([A-Z]{2,5}-\d+)\s+(.+?),\s+([^,]+?),\s+(.+?),\s+tol\s+(.+?),\s+(.+?),\s+(.+?),\s+(.+?)\s*$",
        re.MULTILINE,
    )
    for m in line_pattern.finditer(email_text):
        line_no = int(m.group(1))
        part_no = m.group(2).strip().upper()
        desc = normalize_description(m.group(3))
        material = normalize_material(m.group(4))
        qty, qty_raw = parse_qty(m.group(5))
        tol, tol_raw = parse_tolerance_mm(m.group(6))
        mass = parse_float(m.group(7))
        cycle = parse_float(m.group(8))
        finish = normalize_finish(m.group(9))

        parts.append(
            PartSpecInput(
                line_no=line_no,
                part_no=part_no,
                description=desc,
                material=material,
                qty=qty,
                qty_raw=qty_raw,
                tolerance_mm=tol,
                tolerance_raw=tol_raw,
                mass_kg=mass,
                cycle_min=cycle,
                finish=finish,
                source_format=SourceFormat.EMAIL,
                source_file=source_file,
            )
        )

    return meta, parts, notes


def parse_excel_file(path: Path) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
    wb = load_workbook(path, data_only=True)
    ws = wb.active
    meta: dict[str, Any] = {}
    parts: list[PartSpecInput] = []
    notes: list[str] = []

    header_idx: Optional[int] = None
    headers: list[str] = []

    rows = list(ws.iter_rows(values_only=True))
    for i, row in enumerate(rows):
        cells = [str(c).strip() if c is not None else "" for c in row]
        joined = " ".join(c for c in cells if c)
        if not joined:
            continue
        rfq_m = re.search(r"\b(RFQ-\d{4}-\d+)\b", joined)
        if rfq_m and "rfq_id" not in meta:
            meta["rfq_id"] = rfq_m.group(1)
        if " - " in joined and "customer_name" not in meta and "Part list" in joined:
            meta["customer_name"] = joined.split(" - ", 1)[1].strip()

        lower_cells = [c.lower() for c in cells]
        if "part no" in lower_cells and "material" in lower_cells:
            header_idx = i
            headers = lower_cells
            continue

        if header_idx is not None:
            col_map = {h: idx for idx, h in enumerate(headers) if h}
            part_no_val = cells[col_map["part no"]] if "part no" in col_map else ""
            if not re.match(r"^[A-Z]{2,5}-\d+$", part_no_val.upper()):
                if joined and "sample data" not in joined.lower():
                    notes.append(joined)
                continue

            line_raw = row[col_map["line"]] if "line" in col_map else None
            qty_val, qty_raw = parse_qty(row[col_map["qty"]] if "qty" in col_map else None)
            tol_key = next((k for k in col_map if "tolerance" in k), "")
            mass_key = next((k for k in col_map if "mass" in k), "")
            cycle_key = next((k for k in col_map if "cycle" in k), "")
            tol_val, tol_raw = parse_tolerance_mm(row[col_map[tol_key]] if tol_key else None)

            parts.append(
                PartSpecInput(
                    line_no=int(line_raw) if line_raw is not None else None,
                    part_no=part_no_val.upper(),
                    description=normalize_description(row[col_map.get("description", 2)]),
                    material=normalize_material(row[col_map["material"]]),
                    qty=qty_val,
                    qty_raw=qty_raw,
                    tolerance_mm=tol_val,
                    tolerance_raw=tol_raw,
                    mass_kg=parse_float(row[col_map[mass_key]] if mass_key else None),
                    cycle_min=parse_float(row[col_map[cycle_key]] if cycle_key else None),
                    finish=normalize_finish(row[col_map.get("finish", 8)]),
                    source_format=SourceFormat.EXCEL,
                    source_file=path.name,
                )
            )

    return meta, parts, notes


def parse_pptx_file(path: Path) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
    prs = Presentation(path)
    meta: dict[str, Any] = {}
    parts: list[PartSpecInput] = []
    notes: list[str] = []

    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                txt = shape.text_frame.text.strip()
                rfq_m = re.search(r"\b(RFQ-\d{4}-\d+)\b", txt)
                if rfq_m and "rfq_id" not in meta:
                    meta["rfq_id"] = rfq_m.group(1)
                if "notes:" in txt.lower():
                    for line in txt.splitlines():
                        if line.strip() and "sample data" not in line.lower():
                            notes.append(line.strip())

            if shape.has_table:
                tbl = shape.table
                headers = [cell.text.strip().lower() for cell in tbl.rows[0].cells]
                col_map = {h: idx for idx, h in enumerate(headers) if h}
                tol_key = next((k for k in col_map if "tolerance" in k), "")
                mass_key = next((k for k in col_map if "mass" in k), "")
                cycle_key = next((k for k in col_map if "cycle" in k), "")

                for r_idx in range(1, len(tbl.rows)):
                    row_vals = [cell.text.strip() for cell in tbl.rows[r_idx].cells]
                    part_no_val = row_vals[col_map["part no"]].upper()
                    if not re.match(r"^[A-Z]{2,5}-\d+$", part_no_val):
                        continue
                    line_no = int(row_vals[col_map["line"]]) if "line" in col_map and row_vals[col_map["line"]].isdigit() else None
                    qty_val, qty_raw = parse_qty(row_vals[col_map["qty"]])
                    tol_val, tol_raw = parse_tolerance_mm(row_vals[col_map[tol_key]] if tol_key else None)

                    part_notes = [n for n in notes if ("housing" in n.lower() and "housing" in row_vals[col_map["description"]].lower()) or ("spacer" in n.lower() and "spacer" in row_vals[col_map["description"]].lower())]

                    parts.append(
                        PartSpecInput(
                            line_no=line_no,
                            part_no=part_no_val,
                            description=normalize_description(row_vals[col_map["description"]]),
                            material=normalize_material(row_vals[col_map["material"]]),
                            qty=qty_val,
                            qty_raw=qty_raw,
                            tolerance_mm=tol_val,
                            tolerance_raw=tol_raw,
                            mass_kg=parse_float(row_vals[col_map[mass_key]] if mass_key else None),
                            cycle_min=parse_float(row_vals[col_map[cycle_key]] if cycle_key else None),
                            finish=normalize_finish(row_vals[col_map["finish"]]),
                            notes=part_notes,
                            source_format=SourceFormat.PPTX,
                            source_file=path.name,
                        )
                    )

    # Attach slide notes to matching parts if notes shape appeared after table
    for part in parts:
        for n in notes:
            if (
                ("valve housing" in n.lower() and "valve housing" in part.description.lower())
                or ("spacer" in n.lower() and "spacer" in part.description.lower())
            ) and n not in part.notes:
                part.notes.append(n)

    return meta, parts, notes


def parse_pdf_file(path: Path) -> tuple[dict[str, Any], list[PartSpecInput], list[str]]:
    reader = PdfReader(str(path))
    full_text = "\n".join(page.extract_text() or "" for page in reader.pages)

    meta: dict[str, Any] = {}
    notes: list[str] = []

    rfq_m = re.search(r"\b(RFQ-\d{4}-\d+)\b", full_text)
    if rfq_m:
        meta["rfq_id"] = rfq_m.group(1)

    cust_m = re.search(r"^(.+?)\s*-\s*Drawing spec sheet", full_text, re.MULTILINE)
    if cust_m:
        meta["customer_name"] = cust_m.group(1).strip()

    def extract_field(label: str) -> Optional[str]:
        m = re.search(rf"{re.escape(label)}\s+([^\n]+)", full_text, re.IGNORECASE)
        return m.group(1).strip() if m else None

    part_no_raw = extract_field("Part no")
    if not part_no_raw:
        return meta, [], notes

    qty_val, qty_raw = parse_qty(extract_field("Order quantity"))
    tol_val, tol_raw = parse_tolerance_mm(extract_field("General tolerance"))
    mass_val = parse_float(extract_field("Mass (approx.)"))
    finish_val = normalize_finish(extract_field("Finish"))
    rev_val = extract_field("Drawing rev")

    note_m = re.search(r"Notes:\s*(.+)", full_text, re.IGNORECASE)
    if note_m:
        notes.append(note_m.group(1).strip())

    part = PartSpecInput(
        line_no=None,
        part_no=part_no_raw.upper(),
        description=normalize_description(extract_field("Description")),
        material=normalize_material(extract_field("Material")),
        qty=qty_val,
        qty_raw=qty_raw,
        tolerance_mm=tol_val,
        tolerance_raw=tol_raw,
        mass_kg=mass_val,
        cycle_min=None,
        finish=finish_val,
        drawing_rev=rev_val,
        notes=list(notes),
        source_format=SourceFormat.PDF,
        source_file=path.name,
    )
    return meta, [part], notes


# ---------------------------------------------------------------------------
# Cross-file Merger & Conflict Detector
# ---------------------------------------------------------------------------

# Commercial RFQ sources take provisional precedence for order quantity over engineering drawing sheets.
QTY_SOURCE_PRIORITY: dict[SourceFormat, int] = {
    SourceFormat.EXCEL: 3,
    SourceFormat.EMAIL: 2,
    SourceFormat.PPTX: 2,
    SourceFormat.PDF: 1,
}


def normalize_and_merge_sources(
    file_paths: list[Path],
    raw_email_text: Optional[str] = None,
    email_extractor: Optional[EmailExtractorProtocol] = None,
) -> CanonicalRFQ:
    """Ingest one or more RFQ files / email text into a single canonical, conflict-checked RFQ."""
    merged_meta: dict[str, Any] = {}
    all_parts: list[PartSpecInput] = []
    all_notes: list[str] = []
    sources_used: list[str] = []

    def absorb(meta: dict[str, Any], parts: list[PartSpecInput], notes: list[str], source_label: str) -> None:
        sources_used.append(source_label)
        for k, v in meta.items():
            if v is not None and v != "" and k not in merged_meta:
                merged_meta[k] = v
        all_parts.extend(parts)
        for n in notes:
            if n not in all_notes:
                all_notes.append(n)

    if raw_email_text:
        if email_extractor is not None:
            m, p, n = email_extractor.extract_rfq_from_email(raw_email_text, "email_body.txt")
        else:
            m, p, n = parse_email_deterministic(raw_email_text, "email_body.txt")
        absorb(m, p, n, "email_body.txt")

    for path in file_paths:
        ext = path.suffix.lower()
        if ext == ".txt":
            text = path.read_text(encoding="utf-8")
            if email_extractor is not None:
                m, p, n = email_extractor.extract_rfq_from_email(text, path.name)
            else:
                m, p, n = parse_email_deterministic(text, path.name)
            absorb(m, p, n, path.name)
        elif ext in (".xlsx", ".xlsm"):
            m, p, n = parse_excel_file(path)
            absorb(m, p, n, path.name)
        elif ext == ".pptx":
            m, p, n = parse_pptx_file(path)
            absorb(m, p, n, path.name)
        elif ext == ".pdf":
            m, p, n = parse_pdf_file(path)
            absorb(m, p, n, path.name)
        else:
            raise ValueError(f"Unsupported RFQ input format: {path.name}")

    # Group by part_no and resolve overlaps / detect conflicts
    grouped: dict[str, list[PartSpecInput]] = {}
    for part in all_parts:
        grouped.setdefault(part.part_no, []).append(part)

    canonical_parts: list[PartSpecInput] = []
    conflicts: list[ConflictRecord] = []

    for part_no, entries in grouped.items():
        # Sort by commercial priority descending so primary fields come from Excel/Email/PPTX first
        entries_sorted = sorted(
            entries,
            key=lambda e: (QTY_SOURCE_PRIORITY.get(e.source_format, 0), e.line_no is not None),
            reverse=True,
        )
        base = entries_sorted[0].model_copy(deep=True)

        # Merge complementary metadata from secondary sources (e.g., drawing rev, clear anodise, notes)
        qty_by_source: dict[str, int] = {}
        for entry in entries_sorted:
            if entry.qty is not None:
                qty_by_source[entry.source_file] = entry.qty
            if base.line_no is None and entry.line_no is not None:
                base.line_no = entry.line_no
            if not base.description and entry.description:
                base.description = entry.description
            if base.material is None and entry.material is not None:
                base.material = entry.material
            if base.tolerance_mm is None and entry.tolerance_mm is not None:
                base.tolerance_mm = entry.tolerance_mm
                base.tolerance_raw = entry.tolerance_raw
            if base.mass_kg is None and entry.mass_kg is not None:
                base.mass_kg = entry.mass_kg
            if base.cycle_min is None and entry.cycle_min is not None:
                base.cycle_min = entry.cycle_min
            if base.drawing_rev is None and entry.drawing_rev is not None:
                base.drawing_rev = entry.drawing_rev
            # Prefer more specific finish (e.g. "Clear anodise" over "Anodise")
            if entry.finish and len(entry.finish) > len(base.finish or "") and "anodis" in entry.finish.lower():
                base.finish = entry.finish
            for note in entry.notes:
                if note not in base.notes:
                    base.notes.append(note)

        # Detect cross-file quantity conflicts
        distinct_qtys = set(qty_by_source.values())
        if len(distinct_qtys) > 1:
            conflicts.append(
                ConflictRecord(
                    part_no=part_no,
                    field="qty",
                    values_by_source=qty_by_source,
                    chosen_value=base.qty,
                    resolution_note=f"commercial RFQ source ({base.source_file}) prioritized provisionally over drawing sheet",
                )
            )

        canonical_parts.append(base)

    canonical_parts.sort(key=lambda p: (p.line_no if p.line_no is not None else 999, p.part_no))

    return CanonicalRFQ(
        rfq_id=merged_meta.get("rfq_id", "RFQ-UNKNOWN"),
        customer_name=merged_meta.get("customer_name", "Example Customer Sdn Bhd"),
        contact_name=merged_meta.get("contact_name", ""),
        contact_email=merged_meta.get("contact_email", ""),
        delivery_weeks=merged_meta.get("delivery_weeks"),
        delivery_location=merged_meta.get("delivery_location", ""),
        requested_discount_pct=merged_meta.get("requested_discount_pct"),
        requested_discount_reason=merged_meta.get("requested_discount_reason", ""),
        parts=canonical_parts,
        conflicts=conflicts,
        raw_notes=all_notes,
        sources_used=sources_used,
    )
