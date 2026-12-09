"""LangGraph quotation orchestration workflow running inside AgentCore Runtime."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from quotation_agent.config import Settings, get_settings
from quotation_agent.gateway_adapter import GatewayToolAdapter
from quotation_agent.llm_client import BedrockLLMClient, summarize_usage
from quotation_agent.memory_adapter import MemoryAdapter
from quotation_agent.models import CanonicalRFQ, PricingPolicy, QuotationResult
from quotation_agent.normalizer import normalize_and_merge_sources


class QuotationGraphState(TypedDict, total=False):
    file_paths: list[str]
    raw_email_text: Optional[str]
    quote_date: Optional[str]
    pricing_policy: Optional[PricingPolicy]
    persist: bool
    usage_start: int
    canonical_rfq: CanonicalRFQ
    customer_memory: dict[str, Any]
    quotation_result: QuotationResult
    trace_events: list[dict[str, Any]]


def build_quotation_graph(
    settings: Optional[Settings] = None,
    llm_client: Optional[BedrockLLMClient] = None,
    gateway: Optional[GatewayToolAdapter] = None,
    memory: Optional[MemoryAdapter] = None,
):
    cfg = settings or get_settings()
    llm = llm_client or BedrockLLMClient(cfg)
    gw = gateway or GatewayToolAdapter(cfg)
    mem = memory or MemoryAdapter(cfg)

    def ingest_and_normalize_node(state: QuotationGraphState) -> dict[str, Any]:
        start = time.perf_counter()
        usage_start = len(llm.usage_records)
        paths = [Path(p) for p in state.get("file_paths", [])]
        rfq = normalize_and_merge_sources(
            file_paths=paths,
            raw_email_text=state.get("raw_email_text"),
            email_extractor=llm,
        )
        if not rfq.parts:
            raise ValueError("No RFQ parts found. Supply a part table or readable part specifications; scanned PDFs need a text layer.")
        trace = list(state.get("trace_events", []))
        trace.append(
            {
                "node": "ingest_and_normalize",
                "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                "sources": rfq.sources_used,
                "parts_extracted": len(rfq.parts),
                "conflicts_detected": len(rfq.conflicts),
            }
        )
        return {"canonical_rfq": rfq, "trace_events": trace, "usage_start": usage_start}

    def recall_memory_node(state: QuotationGraphState) -> dict[str, Any]:
        rfq = state["canonical_rfq"]
        context, mem_trace = mem.recall_customer_context(rfq.customer_name, rfq.rfq_id)
        trace = list(state.get("trace_events", []))
        trace.append({"node": "recall_memory", **mem_trace})
        return {"customer_memory": context, "trace_events": trace}

    def price_via_gateway_node(state: QuotationGraphState) -> dict[str, Any]:
        rfq = state["canonical_rfq"]
        policy = state.get("pricing_policy")
        kwargs = {"policy": policy} if policy is not None else {}
        result, gw_trace = gw.invoke_pricing_tool(rfq, quote_date=state.get("quote_date"), **kwargs)
        trace = list(state.get("trace_events", []))
        trace.append({"node": "price_via_gateway", **gw_trace})
        return {"quotation_result": result, "trace_events": trace}

    def draft_and_persist_node(state: QuotationGraphState) -> dict[str, Any]:
        start = time.perf_counter()
        rfq = state["canonical_rfq"]
        result = state["quotation_result"]

        result.reply_email_draft = llm.draft_reply_email(rfq, result)
        persist_trace = mem.persist_quote_event(rfq, result) if state.get("persist", True) else {"operation": "skipped_preview"}

        trace = list(state.get("trace_events", []))
        trace.append(
            {
                "node": "draft_and_persist",
                "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                "memory_persist": persist_trace,
            }
        )

        result.execution_metadata = {
            "execution_mode": cfg.execution_mode,
            "inference_region": cfg.aws_region,
            "data_residency_region": cfg.data_residency_region,
            "model_id": (
                cfg.bedrock_model_id
                if cfg.execution_mode == "agentcore"
                else (f"pi-runtime ({cfg.pi_model or 'default'})" if cfg.execution_mode == "pi" else "local-deterministic-fallback")
            ),
            "sources_used": rfq.sources_used,
            "customer_memory": state.get("customer_memory", {}),
            **summarize_usage(llm.usage_records[state["usage_start"]:]),
            "trace_events": trace,
        }
        return {"quotation_result": result, "trace_events": trace}

    graph = StateGraph(QuotationGraphState)
    graph.add_node("ingest_and_normalize", ingest_and_normalize_node)
    graph.add_node("recall_memory", recall_memory_node)
    graph.add_node("price_via_gateway", price_via_gateway_node)
    graph.add_node("draft_and_persist", draft_and_persist_node)

    graph.add_edge(START, "ingest_and_normalize")
    graph.add_edge("ingest_and_normalize", "recall_memory")
    graph.add_edge("recall_memory", "price_via_gateway")
    graph.add_edge("price_via_gateway", "draft_and_persist")
    graph.add_edge("draft_and_persist", END)

    return graph.compile()


def run_quotation_workflow(
    file_paths: list[Path | str],
    raw_email_text: Optional[str] = None,
    quote_date: Optional[str] = None,
    settings: Optional[Settings] = None,
    policy: Optional[PricingPolicy] = None,
    *,
    persist: bool = True,
) -> tuple[CanonicalRFQ, QuotationResult]:
    compiled = build_quotation_graph(settings=settings)
    final_state = compiled.invoke(
        {
            "file_paths": [str(p) for p in file_paths],
            "raw_email_text": raw_email_text,
            "quote_date": quote_date,
            "pricing_policy": policy,
            "persist": persist,
            "trace_events": [],
        }
    )
    return final_state["canonical_rfq"], final_state["quotation_result"]
