"""Deterministic RFQ parsers, optional text extraction fallback, and source merger."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Optional, Protocol

from openpyxl import load_workbook
from pptx import Presentation
from pypdf import PdfReader

from quotation_agent.models import CanonicalRFQ, ConflictRecord, PartSpecInput, SourceFormat

Extraction = tuple[dict[str, Any], list[PartSpecInput], list[str]]
PART_NUMBER = r"[A-Z0-9][A-Z0-9._/-]*"
RFQ_NUMBER = re.compile(r"\bRFQ-[A-Z0-9]+(?:-[A-Z0-9]+)*\b", re.I)


class EmailExtractorProtocol(Protocol):
    def extract_rfq_from_email(self, email_text: str, source_file: str) -> Extraction: ...

    def extract_rfq_from_document(self, raw_text: str, source_format: SourceFormat, source_file: str) -> Extraction: ...


def normalize_material(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = " ".join(str(raw).split())
    upper = cleaned.upper()
    compact = upper.replace(" ", "").replace("-", "")
    if compact in ("AL6061", "6061T6", "AL6061T6") or (
        "6061" in upper and any(tok in upper for tok in ("AL", "ALUM"))
    ):
        return "AL6061"
    if compact in ("SS304", "304SS", "AISI304") or (
        "304" in upper and any(tok in upper for tok in ("SS", "STAINLESS"))
    ):
        return "SS304"
    if compact in ("TIGR5", "TI6AL4V", "TITANIUMGR5"):
        return "Ti Gr5"
    return cleaned or None


def normalize_finish(raw: Optional[str]) -> str:
    cleaned = " ".join(str(raw or "").split())
    lower = cleaned.lower()
    if lower in ("", "none", "no finish", "n/a", "-"):
        return "None"
    if re.search(r"anodi[sz]", lower):
        return "Clear anodise" if "clear" in lower else "Anodise"
    return cleaned


def normalize_description(raw: Optional[str]) -> str:
    return re.sub(r"\bD(\d+x\d+)\b", r"Ø\1", " ".join(str(raw or "").split()))


def parse_qty(raw: Any) -> tuple[Optional[int], str]:
    if raw is None:
        return None, "TBC"
    text = str(raw).strip()
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return (int(raw), str(int(raw))) if float(raw).is_integer() else (None, text)
    match = re.fullmatch(r"(-?(?:\d{1,3}(?:,\d{3})+|\d+))(?:\.0+)?\s*(?:pcs?\.?|pieces?|units?|ea\.?)?", text, re.I)
    return (int(match[1].replace(",", "")) if match else None, text or "TBC")


def parse_tolerance_mm(raw: Any) -> tuple[Optional[float], str]:
    text = str(raw).strip() if raw is not None else ""
    number = parse_float(re.sub(r"^(?:±|\+\s*/?\s*-|[+-])\s*", "", text))
    return (abs(number) if number is not None else None), text


def parse_float(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    match = re.search(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)?\.\d+|[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)", str(raw))
    return float(match[0].replace(",", "")) if match else None


def _rfq_metadata(text: str) -> dict[str, Any]:
    match = RFQ_NUMBER.search(text)
    return {"rfq_id": match[0].upper()} if match else {}


def parse_email_deterministic(email_text: str, source_file: str = "rfq_email.txt") -> Extraction:
    meta = _rfq_metadata(email_text)
    sender = re.search(r"^From:[ \t]*([^<\n]+?)(?:\s*<([^>\n]+)>)?[ \t]*$", email_text, re.M | re.I)
    if sender:
        meta["contact_name"] = sender[1].strip()
        if sender[2]:
            meta["contact_email"] = sender[2].strip()
    customer = re.search(r"(?:Procurement,\s*|^Customer:[ \t]*)([^\n]+)", email_text, re.M | re.I)
    if customer:
        meta["customer_name"] = customer[1].strip()
    delivery = re.search(r"delivery(?:\s+needed)?\s+in\s+(\d+)\s+weeks(?:\s+to\s+(?:our\s+)?([^\.\n]+))?", email_text, re.I)
    if delivery:
        meta["delivery_weeks"] = int(delivery[1])
        if delivery[2]:
            meta["delivery_location"] = delivery[2].strip()
    discount = re.search(r"(\d+(?:\.\d+)?)%\s*off(?:\s+as\s+([^?.\n]+))?", email_text, re.I)
    if discount:
        meta["requested_discount_pct"] = float(discount[1])
        if discount[2]:
            meta["requested_discount_reason"] = discount[2].strip()

    parts = _parse_table(_text_table_rows(email_text), SourceFormat.EMAIL, source_file)
    if not parts:
        line_pattern = re.compile(
            rf"^[ \t]*(\d+)[.)][ \t]+({PART_NUMBER})[ \t]+([^\n]+?),[ \t]+([^,\n]+),[ \t]+([^\n]+?),"
            r"[ \t]+tol(?:erance)?[ \t]+([^,\n]+),[ \t]+([^,\n]+),[ \t]+([^,\n]+),[ \t]+([^\n]+)$",
            re.M | re.I,
        )
        headers = ('line', 'part no', 'description', 'material', 'qty', 'tolerance', 'mass', 'cycle', 'finish')
        parts = _parse_table([headers, *(m.groups() for m in line_pattern.finditer(email_text))], SourceFormat.EMAIL, source_file)
    return meta, parts, []


HEADERS = {
    'part_no': ('part no', 'part number', 'part #', 'part id', 'part', 'item', 'item no', 'item number', 'item #', 'sku'),
    'line_no': ('line', 'line no', 'line number', 'line #', 'no'),
    'description': ('description', 'part description', 'part name', 'name'),
    'material': ('material', 'material grade', 'alloy'),
    'qty': ('qty', 'quantity', 'order quantity', 'order qty'),
    'tolerance': ('tolerance', 'general tolerance', 'tol'),
    'mass': ('mass', 'weight', 'unit mass', 'unit weight', 'mass approx'),
    'cycle': ('cycle', 'cycle time', 'machining time', 'machine time'),
    'finish': ('finish', 'surface finish', 'surface treatment'),
    'drawing_rev': ('drawing rev', 'drawing revision', 'rev', 'revision'),
}
UNIT_SUFFIX = r"kg|g|mm|pcs?|pieces|units|mins?|minutes?|secs?|seconds?|s"


def _header_key(label: Any) -> str:
    text = re.sub(r"[^a-z0-9#]+", " ", str(label).lower()).strip()
    text = re.sub(r"(?<=\w)#", " #", text)
    return re.sub(rf" (?:{UNIT_SUFFIX})$", "", text)


def _text_table_rows(text: str) -> list[list[str]]:
    return [
        [cell.strip() for cell in (line.strip().strip('|').split('|') if '|' in line else re.split(r'\t+| {2,}', line.strip()))]
        for line in text.splitlines() if line.strip()
    ]


def _quantity_in_base_unit(raw: Any, label: str, short_units: str, divisor: int) -> float | None:
    number = parse_float(raw)
    if number is None:
        return None
    explicit = re.search(r"(?:\d|\s)(kg|g|min|minutes?|s|secs?|seconds?)\b", str(raw), re.I)
    units = explicit[1] if explicit else label
    if re.search(rf"\b(?:{short_units})\b", units, re.I):
        return number / divisor
    return number


def _make_part(fields: dict[str, Any], labels: dict[str, str], fmt: SourceFormat, filename: str) -> PartSpecInput | None:
    part_no = str(fields.get('part_no') or '').strip().upper()
    if not re.fullmatch(PART_NUMBER, part_no):
        return None
    spec_fields = {'qty', 'material', 'description', 'tolerance', 'mass', 'cycle', 'finish', 'drawing_rev'}
    if not any(fields.get(key) not in (None, '') for key in spec_fields):
        return None  # Don't mistake footer labels for part numbers.
    qty, qty_raw = parse_qty(fields.get('qty'))
    tol, tol_raw = parse_tolerance_mm(fields.get('tolerance'))
    line, _ = parse_qty(fields.get('line_no'))
    return PartSpecInput(
        line_no=line if line and line > 0 else None, part_no=part_no,
        description=normalize_description(fields.get('description')),
        material=normalize_material(fields.get('material')), qty=qty, qty_raw=qty_raw,
        tolerance_mm=tol, tolerance_raw=tol_raw,
        mass_kg=_quantity_in_base_unit(fields.get('mass'), labels.get('mass', ''), 'g', 1000),
        cycle_min=_quantity_in_base_unit(fields.get('cycle'), labels.get('cycle', ''), 's|secs?|seconds?', 60),
        finish=normalize_finish(fields.get('finish')) if fields.get('finish') else None,
        drawing_rev=str(fields['drawing_rev']).strip() if fields.get('drawing_rev') else None,
        source_format=fmt, source_file=filename,
    )


def _parse_table(rows, fmt: SourceFormat, filename: str) -> list[PartSpecInput]:
    columns: dict[str, int] = {}
    labels: dict[str, str] = {}
    parts = []
    for row in rows:
        keys = [_header_key(cell) for cell in row]
        candidate = {field: next(keys.index(alias) for alias in aliases if alias in keys)
                     for field, aliases in HEADERS.items() if any(alias in keys for alias in aliases)}
        if 'part_no' in candidate and len(candidate) >= 2:
            columns = candidate
            labels = {field: str(row[i]) for field, i in columns.items()}
            continue
        if columns:
            part = _make_part({field: row[i] if i < len(row) else None for field, i in columns.items()}, labels, fmt, filename)
            if part:
                parts.append(part)
    return parts


def _excel_document(path: Path) -> tuple[Extraction, str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    chunks, parts = [], []
    try:
        for sheet in wb.worksheets:
            rows = list(sheet.values)
            chunks.extend('\t'.join('' if value is None else str(value) for value in row) for row in rows)
            parts.extend(_parse_table(rows, SourceFormat.EXCEL, path.name))
    finally:
        wb.close()
    text = '\n'.join(chunks)
    meta = _rfq_metadata(text)
    if match := re.search(r"Part list\s+-\s+([^\t\n]+)", text, re.I):
        meta['customer_name'] = match[1].strip()
    return (meta, parts, []), text


def _pptx_document(path: Path) -> tuple[Extraction, str]:
    chunks, parts, notes = [], [], []
    for slide in Presentation(path).slides:
        slide_parts, slide_notes = [], []
        for shape in slide.shapes:
            if shape.has_text_frame:
                text = shape.text_frame.text.strip()
                chunks.append(text)
                if 'notes:' in text.lower():
                    slide_notes.extend(line.strip() for line in text.splitlines() if line.strip() and 'sample data' not in line.lower())
            if shape.has_table:
                rows = [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]
                chunks.extend('\t'.join(row) for row in rows)
                slide_parts.extend(_parse_table(rows, SourceFormat.PPTX, path.name))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            if text := slide.notes_slide.notes_text_frame.text.strip():
                chunks.append(text)
                slide_notes.append(text)
        for part in slide_parts:
            part.notes.extend(slide_notes)
        notes.extend(slide_notes)
        parts.extend(slide_parts)
    text = '\n'.join(chunks)
    return (_rfq_metadata(text), parts, notes), text


def _pdf_document(path: Path) -> tuple[Extraction, str]:
    pages = PdfReader(path).pages
    text = '\n'.join(page.extract_text() or '' for page in pages)
    meta = _rfq_metadata(text)
    if customer := re.search(r'^(.+?)\s*-\s*Drawing spec sheet', text, re.M):
        meta['customer_name'] = customer[1].strip()
    notes = [line.strip() for line in re.findall(r'^Notes:[ \t]*(.+)', text, re.M | re.I)]
    parts = _parse_table(_text_table_rows(text), SourceFormat.PDF, path.name)
    if not parts:
        layout = '\n'.join(page.extract_text(extraction_mode='layout') or '' for page in pages)
        parts = _parse_table(_text_table_rows(layout), SourceFormat.PDF, path.name)
    if not parts:
        # Drawing key/value blocks, one or more parts. Recognize either a colon or whitespace delimiter.
        key_patterns = {
            field: '|'.join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True))
            for field, aliases in HEADERS.items() if field != 'line_no'
        }
        current: dict[str, Any] = {}
        labels: dict[str, str] = {}
        for line in text.splitlines():
            for field, pattern in key_patterns.items():
                m = re.match(rf'^\s*((?:{pattern})(?:\s*\((?:{UNIT_SUFFIX}|approx\.)\))?)(?:\s*[:=]\s*|\s+)(.+)$', line, re.I)
                if not m:
                    continue
                if field == 'part_no' and 'part_no' in current:
                    if part := _make_part(current, labels, SourceFormat.PDF, path.name):
                        parts.append(part)
                    current, labels = {}, {}
                current[field], labels[field] = m[2].strip(), m[1]
                break
        if part := _make_part(current, labels, SourceFormat.PDF, path.name):
            parts.append(part)
    for part in parts:
        part.notes.extend(notes)
    return (meta, parts, notes), text


def parse_excel_file(path: Path) -> Extraction:
    return _excel_document(path)[0]


def parse_pptx_file(path: Path) -> Extraction:
    return _pptx_document(path)[0]


def parse_pdf_file(path: Path) -> Extraction:
    return _pdf_document(path)[0]


DOCUMENTS = {
    '.xlsx': (SourceFormat.EXCEL, _excel_document), '.xlsm': (SourceFormat.EXCEL, _excel_document),
    '.pptx': (SourceFormat.PPTX, _pptx_document), '.pdf': (SourceFormat.PDF, _pdf_document),
}
QTY_SOURCE_PRIORITY = {SourceFormat.EXCEL: 3, SourceFormat.EMAIL: 2, SourceFormat.PPTX: 2, SourceFormat.PDF: 1}


def normalize_and_merge_sources(
    file_paths: list[Path], raw_email_text: Optional[str] = None, email_extractor: Optional[EmailExtractorProtocol] = None,
    *, previous: CanonicalRFQ | None = None,
) -> CanonicalRFQ:
    """Try document tables first; invoke an opted-in extractor only for text without rows."""
    meta = previous.model_dump(exclude={'parts', 'conflicts', 'raw_notes', 'sources_used'}) if previous else {}
    grouped: dict[str, list[PartSpecInput]] = {}
    notes = list(previous.raw_notes) if previous else []
    sources = list(previous.sources_used) if previous else []

    def absorb(extraction: Extraction, filename: str) -> None:
        metadata, parts, source_notes = extraction
        if previous:
            if metadata.get('rfq_id') and metadata['rfq_id'].casefold() != previous.rfq_id.casefold():
                raise ValueError(f"{filename} belongs to {metadata['rfq_id']}, not {previous.rfq_id}.")
            if not parts:
                raise ValueError(f"No RFQ parts found in {filename}. Supply a readable part table or drawing with part numbers. Scanned PDFs need a text layer.")
        if filename not in sources:
            sources.append(filename)
        for key, value in metadata.items():
            if value is not None and value != '':
                meta.setdefault(key, value)
        for part in parts:
            normalized = part.model_copy(update={
                'part_no': part.part_no.strip().upper(), 'material': normalize_material(part.material),
                'finish': normalize_finish(part.finish) if part.finish else None,
                'description': normalize_description(part.description),
            })
            grouped.setdefault(normalized.part_no, []).append(normalized)
        notes.extend(n for n in source_notes if n not in notes)

    def ingest_email(text: str, filename: str) -> None:
        if email_extractor is not None:
            absorb(email_extractor.extract_rfq_from_email(text, filename), filename)
        else:
            absorb(parse_email_deterministic(text, filename), filename)

    if raw_email_text and raw_email_text.strip():
        ingest_email(raw_email_text, 'email_body.txt')
    for path in file_paths:
        ext = path.suffix.lower()
        if ext == '.txt':
            ingest_email(path.read_text(encoding='utf-8-sig'), path.name)
            continue
        if ext not in DOCUMENTS:
            raise ValueError(f'Unsupported RFQ input format: {path.name}')
        fmt, parser = DOCUMENTS[ext]
        extraction, text = parser(path)
        if not extraction[1] and text.strip() and email_extractor is not None:
            fallback = getattr(email_extractor, 'extract_rfq_from_document', None)
            if fallback is not None:
                extracted_meta, parts, extracted_notes = fallback(text, fmt, path.name)
                extraction = ({**extracted_meta, **extraction[0]}, parts, extraction[2] + extracted_notes)
        absorb(extraction, path.name)

    parts: list[PartSpecInput] = []
    conflicts: list[ConflictRecord] = []
    old_parts = {p.part_no: p for p in previous.parts} if previous else {}
    old_conflicts = {}
    if previous:
        for conflict in previous.conflicts:
            if conflict.field == 'qty':
                old_conflicts[conflict.part_no] = conflict
            else:
                conflicts.append(conflict)
        for part in previous.parts:
            if part.part_no in grouped:
                # New records win ties against the previous revision of the same source.
                grouped[part.part_no].append(part)
            else:
                parts.append(part)
                if part.part_no in old_conflicts:
                    conflicts.append(old_conflicts[part.part_no])

    for part_no, entries in grouped.items():
        old_part = old_parts.get(part_no)
        entries.sort(key=lambda p: (QTY_SOURCE_PRIORITY[p.source_format], p is not old_part, p.line_no is not None), reverse=True)
        base = entries[0].model_copy(deep=True)
        chosen_qty_source = base.source_file
        prior_conflict = old_conflicts.get(part_no)
        qty_by_source = dict(prior_conflict.values_by_source) if prior_conflict else {}
        replaced_sources = {e.source_file for e in entries if e is not old_part and e.qty is not None}
        for filename in replaced_sources:
            qty_by_source.pop(filename, None)
        for entry in entries:
            if entry.qty is not None and not (entry is old_part and entry.source_file in replaced_sources):
                label = entry.source_file
                if label in qty_by_source and qty_by_source[label] != entry.qty:
                    label = f'{label} (record {len(qty_by_source) + 1})'
                qty_by_source.setdefault(label, entry.qty)
                if base.qty is None and entry.qty > 0 and entry.source_format != SourceFormat.PDF:
                    base.qty, base.qty_raw = entry.qty, entry.qty_raw
                    chosen_qty_source = label
            for field in ('line_no', 'description', 'material', 'mass_kg', 'cycle_min', 'drawing_rev'):
                if getattr(base, field) in (None, ''):
                    setattr(base, field, getattr(entry, field))
            if base.tolerance_mm is None and entry.tolerance_mm is not None:
                base.tolerance_mm, base.tolerance_raw = entry.tolerance_mm, entry.tolerance_raw
            if entry.finish and (base.finish is None or (base.finish == 'Anodise' and entry.finish == 'Clear anodise')):
                base.finish = entry.finish
            base.notes.extend(note for note in entry.notes if note not in base.notes)
        if old_part:
            # A new drawing can carry a later revision than the commercial source.
            base.drawing_rev = next((e.drawing_rev for e in entries if e is not old_part and e.drawing_rev), base.drawing_rev)
        base.finish = base.finish or 'None'
        if len(set(qty_by_source.values())) > 1:
            conflicts.append(ConflictRecord(
                part_no=part_no, field='qty', values_by_source=qty_by_source, chosen_value=base.qty,
                resolution_note=f'commercial RFQ source ({chosen_qty_source}) prioritized provisionally over drawing sheet',
            ))
        parts.append(base)
    parts.sort(key=lambda p: (p.line_no is None, p.line_no or 0, p.part_no))
    if 'rfq_id' not in meta:
        content = '|'.join(f'{p.part_no}:{p.qty}:{p.material}:{p.tolerance_mm}:{p.mass_kg}:{p.cycle_min}:{p.finish}' for p in parts)
        meta['rfq_id'] = 'RFQ-' + hashlib.sha256(content.encode()).hexdigest()[:12].upper() if parts else 'RFQ-UNKNOWN'
    meta.setdefault('customer_name', 'Unspecified customer')
    return CanonicalRFQ(**meta, parts=parts, conflicts=conflicts, raw_notes=notes, sources_used=sources)
