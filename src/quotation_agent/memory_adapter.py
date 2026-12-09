"""AgentCore Memory adapter for customer context and RFQ session history.

Persists customer preferences (delivery location, prior quotes, approval history)
in `.data/memory_store.json` in `local` mode or Amazon Bedrock AgentCore Memory
with opaque references to region-local S3 records in agentcore mode.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

import boto3
from boto3.resources.base import ServiceResource

from quotation_agent.config import Settings, get_settings
from quotation_agent.models import CanonicalRFQ, QuotationResult


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "unknown"


class MemoryAdapter:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self._local_path = Path(self.settings.local_memory_path)

    def _use_agentcore(self) -> bool:
        if self.settings.execution_mode == "agentcore" and not self.settings.agentcore_memory_id:
            raise ValueError("AGENTCORE_MEMORY_ID is required in agentcore mode")
        return self.settings.execution_mode == "agentcore"

    @cached_property
    def _reference_key(self) -> bytes:
        secrets = boto3.client("secretsmanager", region_name=self.settings.data_residency_region)
        secret = secrets.get_secret_value(SecretId=os.environ["MEMORY_REFERENCE_SECRET_ARN"])
        return secret["SecretString"].encode()

    def _memory_ids(self, customer: str, rfq: str) -> dict[str, str]:
        # Names and commercial RFQ IDs must never become Singapore Memory keys.
        def reference(*parts: str) -> str:
            value = json.dumps(parts, ensure_ascii=False).encode()
            return hmac.digest(self._reference_key, value, "sha256").hex()

        customer = customer.strip().casefold()
        return {"actorId": reference(customer), "sessionId": reference(customer, rfq)}

    @cached_property
    def _records(self) -> ServiceResource:
        return boto3.resource("s3", region_name=self.settings.data_residency_region).Bucket(os.environ["QUOTATION_DATA_BUCKET"])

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
                **self._memory_ids(customer_name, rfq_id),
                includePayloads=True,
                maxResults=10,
            )
            events = resp.get("events", [])
            context = {
                "actor_id": actor_id,
                "prior_events_count": len(events),
                "is_returning_customer": len(events) > 0,
                "history": [
                    json.loads(self._records.Object(event["payload"][0]["blob"]["record"]).get()["Body"].read())
                    for event in events[:5]
                ],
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
            "revision": result.revision,
            "rfq_id": result.rfq_id,
            "quote_date": result.quote_date,
            "grand_total_myr": result.grand_total,
            "approval_status": result.approval_status.value,
            "sources_used": rfq.sources_used,
            "hold_parts": [h.part_no for h in result.hold_lines],
            "conflict_parts": [c.part_no for c in rfq.conflicts],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **({"followup": result.execution_metadata["followup"]} if "followup" in result.execution_metadata else {}),
        }

        if self._use_agentcore():
            client = boto3.client("bedrock-agentcore", region_name=self.settings.aws_region)
            key = f"quotes/{uuid4()}.json"
            self._records.put_object(Key=key, Body=json.dumps(summary_payload).encode(), ContentType="application/json")
            client.create_event(
                memoryId=self.settings.agentcore_memory_id,
                **self._memory_ids(rfq.customer_name, rfq.rfq_id),
                eventTimestamp=datetime.now(timezone.utc),
                payload=[{"blob": {"record": key}}],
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
