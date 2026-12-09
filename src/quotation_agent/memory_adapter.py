"""AgentCore Memory adapter for customer context and RFQ session history.

Persists customer preferences (delivery location, prior quotes, approval history)
in `.data/memory_store.json` in `local` mode or Amazon Bedrock AgentCore Memory
when `EXECUTION_MODE=agentcore` and `AGENTCORE_MEMORY_ID` is configured.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import boto3

from quotation_agent.config import Settings, get_settings
from quotation_agent.models import CanonicalRFQ, QuotationResult


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "unknown"


class MemoryAdapter:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._local_path = Path(self.settings.local_memory_path)

    def _use_agentcore(self) -> bool:
        return (
            self.settings.execution_mode == "agentcore"
            and bool(self.settings.agentcore_memory_id)
        )

    def _read_local_db(self) -> dict[str, Any]:
        if not self._local_path.exists():
            return {"customers": {}}
        return json.loads(self._local_path.read_text(encoding="utf-8"))

    def _write_local_db(self, db: dict[str, Any]) -> None:
        self._local_path.parent.mkdir(parents=True, exist_ok=True)
        self._local_path.write_text(json.dumps(db, indent=2), encoding="utf-8")

    def recall_customer_context(
        self, customer_name: str, rfq_id: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        start = time.perf_counter()
        actor_id = _slugify(customer_name)

        if self._use_agentcore():
            client = boto3.client("bedrock-agentcore", region_name=self.settings.aws_region)
            resp = client.list_events(
                memoryId=self.settings.agentcore_memory_id,
                actorId=actor_id,
                sessionId=_slugify(rfq_id),
                maxResults=10,
            )
            events = resp.get("events", [])
            context = {
                "actor_id": actor_id,
                "prior_events_count": len(events),
                "is_returning_customer": len(events) > 0,
                "history": events[:5],
            }
            backend = f"agentcore-memory ({self.settings.agentcore_memory_id})"
        else:
            db = self._read_local_db()
            rec = db.get("customers", {}).get(actor_id, {})
            quotes = rec.get("quotes", [])
            context = {
                "actor_id": actor_id,
                "prior_quotes_count": len(quotes),
                "is_returning_customer": len(quotes) > 0,
                "known_delivery_location": rec.get("delivery_location", ""),
                "recent_quotes": quotes[-3:],
            }
            backend = f"local-memory ({self._local_path})"

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        return context, {
            "operation": "recall_customer_context",
            "backend": backend,
            "actor_id": actor_id,
            "duration_ms": duration_ms,
        }

    def persist_quote_event(
        self, rfq: CanonicalRFQ, result: QuotationResult
    ) -> dict[str, Any]:
        start = time.perf_counter()
        actor_id = _slugify(rfq.customer_name)
        summary_payload = {
            "quote_no": result.quote_no,
            "rfq_id": result.rfq_id,
            "quote_date": result.quote_date,
            "grand_total_myr": result.grand_total,
            "approval_status": result.approval_status.value,
            "sources_used": rfq.sources_used,
            "hold_parts": [h.part_no for h in result.hold_lines],
            "conflict_parts": [c.part_no for c in rfq.conflicts],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if self._use_agentcore():
            client = boto3.client("bedrock-agentcore", region_name=self.settings.aws_region)
            client.create_event(
                memoryId=self.settings.agentcore_memory_id,
                actorId=actor_id,
                sessionId=_slugify(rfq.rfq_id),
                eventTimestamp=datetime.now(timezone.utc),
                payload=[
                    {
                        "conversational": {
                            "content": {"text": json.dumps(summary_payload)},
                            "role": "ASSISTANT",
                        }
                    }
                ],
            )
            backend = f"agentcore-memory ({self.settings.agentcore_memory_id})"
        else:
            db = self._read_local_db()
            customers = db.setdefault("customers", {})
            entry = customers.setdefault(
                actor_id,
                {
                    "customer_name": rfq.customer_name,
                    "contact_email": rfq.contact_email,
                    "delivery_location": rfq.delivery_location,
                    "quotes": [],
                },
            )
            if rfq.delivery_location:
                entry["delivery_location"] = rfq.delivery_location
            if rfq.contact_email:
                entry["contact_email"] = rfq.contact_email
            entry["quotes"].append(summary_payload)
            self._write_local_db(db)
            backend = f"local-memory ({self._local_path})"

        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "operation": "persist_quote_event",
            "backend": backend,
            "actor_id": actor_id,
            "duration_ms": duration_ms,
        }
