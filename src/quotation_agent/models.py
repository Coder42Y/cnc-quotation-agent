from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Annotated, Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator


NonNegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class PricingPolicy(BaseModel):
    """Shop rates and explicitly authorized commercial exceptions for one quote."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)

    material_prices_myr_per_kg: dict[str, NonNegative] = Field(default_factory=lambda: {"AL6061": 18.0, "SS304": 22.0})
    cnc_3axis_rate_myr_per_min: NonNegative = 2.0
    cnc_5axis_rate_myr_per_min: NonNegative = 3.5
    anodise_cost_per_part_myr: NonNegative = 1.5
    setup_cost_per_line_myr: NonNegative = 250.0
    target_gross_margin: float = Field(default=0.25, ge=0, lt=1)
    max_standard_discount_pct: Percent = 8.0
    high_value_approval_threshold_myr: NonNegative = 50_000.0
    manual_unit_prices_myr: dict[str, NonNegative] = Field(default_factory=dict)
    approved_discount_pct: Optional[Percent] = None
    rejected_discount_pct: Optional[Percent] = None
    revision: int = Field(default=1, ge=1)

    @field_validator("material_prices_myr_per_kg", "manual_unit_prices_myr")
    @classmethod
    def normalize_keys(cls, rates: dict[str, float], info) -> dict[str, float]:
        normal = {}
        for key, value in rates.items():
            name = key.strip().upper()
            if info.field_name == "material_prices_myr_per_kg":
                name = "".join(name.split())
            if not name or name in normal:
                raise ValueError(f"Blank or duplicate pricing key: {key!r}")
            normal[name] = value
        return normal


class FollowupAction(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    action: Literal["update_part_qty", "resolve_conflict", "set_engineering_price", "set_manager_discount", "update_margin", "answer_question"]
    part_no: str | None = None
    qty: Annotated[int, Field(gt=0)] | None = None
    unit_price_myr: NonNegative | None = None
    discount_pct: Percent | None = None
    approved: bool | None = None
    margin_pct: Annotated[float, Field(ge=0, lt=100)] | None = None
    evidence: str = ""

    @model_validator(mode="after")
    def require_action_fields(self):
        required = {
            "update_part_qty": ("part_no", "qty"),
            "resolve_conflict": ("part_no", "qty"),
            "set_engineering_price": ("part_no", "unit_price_myr"),
            "set_manager_discount": ("discount_pct", "approved"),
            "update_margin": ("margin_pct",),
            "answer_question": (),
        }
        if any(getattr(self, key) is None or getattr(self, key) == "" for key in required[self.action]):
            raise ValueError(f"Missing required fields for {self.action}")
        return self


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
    tolerance_mm: Optional[float] = Field(default=None, allow_inf_nan=False)
    tolerance_raw: Optional[str] = None
    mass_kg: Optional[float] = Field(default=None, allow_inf_nan=False)
    cycle_min: Optional[float] = Field(default=None, allow_inf_nan=False)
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
    requested_discount_pct: Optional[Percent] = None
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
    conflict_field: str | None = None
    quantity_choices: list[int] = Field(default_factory=list)

    @computed_field
    @property
    def review_id(self) -> str:
        return f"{self.category}:{self.part_no or ''}:{self.conflict_field or ''}"

    @computed_field
    @property
    def input_kind(self) -> Literal["quantity", "quantity_choice", "unit_price", "discount"] | None:
        if self.category == "DATA_CONFLICT" and self.conflict_field == "qty" and self.quantity_choices:
            return "quantity_choice"
        return {"MISSING_QTY": "quantity", "OUT_OF_SPEC": "unit_price",
                "DISCOUNT_APPROVAL": "discount"}.get(self.category)

    summary: str
    details: str
    recommended_action: str
    owner: Literal["Sales Manager", "Estimator", "Manufacturing Engineer", "Buyer"]


class QuotationResult(BaseModel):
    quote_no: str
    rfq_id: str
    revision: int = Field(default=1, ge=1)
    pricing_policy: Optional[PricingPolicy] = None
    rule_trace: list[str] = Field(default_factory=list)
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
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
