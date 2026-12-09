from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class SourceFormat(str, Enum):
    EMAIL = "email"
    EXCEL = "excel"
    PPTX = "pptx"
    PDF = "pdf"


class LineStatus(str, Enum):
    QUOTED = "QUOTED"
    ON_HOLD = "ON_HOLD"
    CONFLICT_FLAGGED = "CONFLICT_FLAGGED"


class ApprovalStatus(str, Enum):
    AUTO_APPROVED = "AUTO_APPROVED"
    PENDING_SALES_MANAGER = "PENDING_SALES_MANAGER"
    PENDING_ENGINEERING = "PENDING_ENGINEERING"


class PartSpecInput(BaseModel):
    """Normalized part line extracted from any single input source."""

    line_no: Optional[int] = None
    part_no: str
    description: str = ""
    material: Optional[str] = None
    qty: Optional[int] = None
    qty_raw: Optional[str] = None  # e.g. "TBC", "qty to follow", "800 pcs"
    tolerance_mm: Optional[float] = None
    tolerance_raw: Optional[str] = None
    mass_kg: Optional[float] = None
    cycle_min: Optional[float] = None
    finish: Optional[str] = None
    drawing_rev: Optional[str] = None
    notes: list[str] = Field(default_factory=list)
    source_format: SourceFormat
    source_file: str


class ConflictRecord(BaseModel):
    part_no: str
    field: str
    values_by_source: dict[str, Any]
    chosen_value: Any
    resolution_note: str


class CanonicalRFQ(BaseModel):
    """Unified RFQ representation regardless of input file format(s)."""

    rfq_id: str
    customer_name: str
    contact_name: str = ""
    contact_email: str = ""
    delivery_weeks: Optional[int] = None
    delivery_location: str = ""
    requested_discount_pct: Optional[float] = None
    requested_discount_reason: str = ""
    parts: list[PartSpecInput] = Field(default_factory=list)
    conflicts: list[ConflictRecord] = Field(default_factory=list)
    raw_notes: list[str] = Field(default_factory=list)
    sources_used: list[str] = Field(default_factory=list)


class PricedLine(BaseModel):
    line_no: int
    part_no: str
    description: str
    material: str
    qty: Optional[int] = None
    qty_display: str
    tolerance_mm: Optional[float] = None
    mass_kg: Optional[float] = None
    cycle_min: Optional[float] = None
    finish: str
    status: LineStatus
    hold_reason: Optional[str] = None

    # Deterministic pricing breakdown (all MYR)
    material_cost_per_unit: Optional[float] = None
    machine_rate_per_min: Optional[float] = None
    machine_type: Optional[str] = None
    machining_cost_per_unit: Optional[float] = None
    finish_cost_per_unit: Optional[float] = None
    setup_cost_per_unit: Optional[float] = None
    unit_cost: Optional[float] = None
    list_unit_price: Optional[float] = None
    discount_pct: float = 0.0
    final_unit_price: Optional[float] = None
    line_total: Optional[float] = None

    # Full auditability
    rule_trace: list[str] = Field(default_factory=list)


class ReviewFlag(BaseModel):
    severity: Literal["HIGH", "MEDIUM", "INFO"]
    category: Literal[
        "DATA_CONFLICT",
        "MISSING_QTY",
        "OUT_OF_SPEC",
        "DISCOUNT_APPROVAL",
        "HIGH_VALUE_APPROVAL",
        "DELIVERY_RISK",
    ]
    part_no: Optional[str] = None
    summary: str
    details: str
    recommended_action: str
    owner: Literal["Sales Manager", "Estimator", "Manufacturing Engineer", "Buyer"]


class QuotationResult(BaseModel):
    quote_no: str
    rfq_id: str
    quote_date: str = Field(default_factory=lambda: date.today().isoformat())
    validity_days: int = 30
    currency: str = "MYR"
    customer_name: str
    contact_name: str = ""
    delivery_terms: str = ""
    approval_status: ApprovalStatus = ApprovalStatus.AUTO_APPROVED

    quoted_lines: list[PricedLine] = Field(default_factory=list)
    hold_lines: list[PricedLine] = Field(default_factory=list)
    subtotal_before_discount: float = 0.0
    total_discount_amount: float = 0.0
    grand_total: float = 0.0

    assumptions: list[str] = Field(default_factory=list)
    review_flags: list[ReviewFlag] = Field(default_factory=list)
    reply_email_draft: str = ""

    # Observability / cost metrics
    execution_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat() + "Z")
