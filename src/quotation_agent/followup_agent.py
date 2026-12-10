"""Operator-attested quote amendments; only the Gateway computes prices."""
from __future__ import annotations

import re

from quotation_agent.config import Settings
from quotation_agent.gateway_adapter import GatewayToolAdapter
from quotation_agent.llm_client import BedrockLLMClient, render_deterministic_reply_email, summarize_usage
from quotation_agent.memory_adapter import MemoryAdapter
from quotation_agent.models import CanonicalRFQ, FollowupAction, PricingPolicy, QuotationResult

NUMBER = r'-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
PCS = r'(?:pcs?\b|pieces?\b|units?\b)'
APPROVE = r'\bapprov(?:e|ed|es)\b|\bsigned off(?: on)?\b|\bauthoriz(?:e|ed|es)\b'
REJECT = r'\b(?:reject(?:ed|s)?|declin(?:e|ed|es)|den(?:y|ied|ies))\b'
MANAGER = r'\b(?:sales\s+)?manager\b'
ENGINEERING = r'\bengineer(?:ing)?\b'
UNCERTAIN = (r"\b(?:not|never|maybe|pending|awaiting|whether|would|could|can|might|should\s+we|unless|if|unapproved)\b"
             r"|\b(?:ask|request|need|want)(?:ed|s)?\s+(?:for|to|(?:the\s+)?(?:sales\s+)?manager)\b|n['’]t\b")


def _part_in(text: str, part_no: str) -> bool:
    return bool(re.search(rf'(?<![\w./-]){re.escape(part_no)}(?![\w/-]|\.[\w])', text, re.I))


def _clauses(message: str) -> list[str]:
    return [clause.strip() for clause in re.split(r'\s*(?:;|\n|\band\b|,(?!\d))\s*|(?<=[.!?])\s+', message, flags=re.I) if clause.strip()]


def _percentages(clause: str) -> list[float]:
    return [float(value.replace(',', '')) for value in re.findall(rf'({NUMBER})\s*(?:%|percent\b)', clause, re.I)]


def _decision(clause: str) -> bool | None:
    approved = bool(re.search(APPROVE, clause, re.I))
    rejected = bool(re.search(REJECT, clause, re.I))
    return approved if approved != rejected else None


def _read_only(clause: str) -> bool:
    return ('?' in clause or bool(re.search(UNCERTAIN, clause, re.I)) or
            bool(re.match(r'^(?:why|how|what|when|where|who|explain|show|is|does|did)\b', clause, re.I)))


def _local_actions(message: str, rfq: CanonicalRFQ) -> list[FollowupAction]:
    actions = []
    for clause in _clauses(message):
        parts = [part.part_no for part in rfq.parts if _part_in(clause, part.part_no)]
        part_no = parts[0] if len(parts) == 1 else None
        percentages = _percentages(clause)
        margin = re.search(r'\bmargin\b', clause, re.I)
        if margin and len(percentages) == 1 and re.match(r'^(?:what if\b|set\b|update\b|change\b|use\b|reprice\b|(?:target |gross )?margin\b)', clause, re.I):
            actions.append(FollowupAction(action='update_margin', margin_pct=percentages[0], evidence=clause))
            continue
        if _read_only(clause):
            continue
        if re.search(MANAGER, clause, re.I) and _decision(clause) is not None and len(percentages) == 1:
            actions.append(FollowupAction(action='set_manager_discount', discount_pct=percentages[0],
                                          approved=_decision(clause), evidence=clause))
            continue
        amounts = re.findall(rf'\bMYR\s*({NUMBER})(?![\d.,])', clause, re.I)
        if re.search(ENGINEERING, clause, re.I) and len(amounts) == 1 and part_no:
            actions.append(FollowupAction(action='set_engineering_price', part_no=part_no,
                                          unit_price_myr=float(amounts[0].replace(',', '')), evidence=clause))
            continue
        if part_no:
            # Accept part-first confirmations and quantity-first instructions, not arbitrary numbers in the part ID.
            remainder = re.sub(re.escape(part_no), ' ', clause, flags=re.I)
            qty = (re.search(rf'(?<![\w.])({NUMBER})\s*{PCS}', remainder, re.I)
                   or re.search(rf'(?:\bqty\b|\bquantity\b|=)\s*(?:is\s+|to\s+|[:=]\s*)?({NUMBER})(?![\d.,])', remainder, re.I))
            if qty and ('%' not in remainder and not re.search(r'\bMYR\b', remainder, re.I)):
                count = float(qty[1].replace(',', ''))
                actions.append(FollowupAction(action='update_part_qty', part_no=part_no, qty=count, evidence=clause))
    return actions


def _validate_evidence(action: FollowupAction, message: str) -> None:
    """Never treat generated actions as independent authority for commercial overrides."""
    if action.action == 'answer_question':
        return
    evidence = action.evidence.strip()
    if not evidence or evidence.casefold() not in message.casefold():
        raise ValueError('Follow-up action lacks explicit evidence in the operator message.')
    # Check the whole clause, so extracted substrings cannot omit qualifiers or a question mark.
    clause = next((item for item in _clauses(message) if evidence.casefold() in item.casefold()), evidence)
    if action.action != 'update_margin' and _read_only(clause):
        raise ValueError('Follow-up is not an explicit confirmation. No changes applied.')
    if action.part_no and not _part_in(evidence, action.part_no):
        raise ValueError(f'No explicit part identifier in follow-up evidence: {action.part_no}')
    if action.action == 'set_manager_discount':
        if (not re.search(MANAGER, evidence, re.I) or _decision(evidence) != action.approved
                or _percentages(evidence) != [action.discount_pct]):
            raise ValueError('State the Sales Manager’s explicit approval or rejection and discount percentage.')
    elif action.action == 'set_engineering_price':
        amounts = re.findall(rf'\bMYR\s*({NUMBER})(?![\d.,])', evidence, re.I)
        if not re.search(ENGINEERING, evidence, re.I) or [float(a.replace(',', '')) for a in amounts] != [action.unit_price_myr]:
            raise ValueError('State the engineering-confirmed part number and MYR unit price.')
    elif action.action == 'update_margin':
        if not re.search(r'\bmargin\b', evidence, re.I) or _percentages(evidence) != [action.margin_pct]:
            raise ValueError('State the desired gross margin as a percentage.')
    else:
        remaining = re.sub(re.escape(action.part_no), ' ', evidence, flags=re.I)
        amounts = [float(a.replace(',', '')) for a in re.findall(NUMBER, remaining)]
        if amounts != [action.qty] or '%' in remaining or re.search(r'\bMYR\b', remaining, re.I):
            raise ValueError('State exactly one confirmed quantity for the part.')


def _answer_from_quote(result: QuotationResult, message: str) -> str:
    lines = result.quoted_lines + result.hold_lines
    named = [line for line in lines if _part_in(message, line.part_no)]
    text = [f'{result.quote_no} · Grand Total MYR {result.grand_total:,.2f} · {result.approval_status.value}.']
    if named:
        for line in named:
            text.append(f'{line.part_no} ({line.status.value}): ' + (line.hold_reason or '; '.join(line.rule_trace)))
    elif re.search(r'\b(?:breakdown|calculat\w*|cost|pricing|subtotal)\b', message, re.I):
        text.extend(result.rule_trace)
    else:
        text.extend(f'{flag.category}: {flag.summary}. {flag.details}' for flag in result.review_flags)
        if not result.review_flags:
            text.append('No review flags on this quote.')
    if named:
        text.extend(f'{flag.category}: {flag.details}' for flag in result.review_flags if flag.part_no in {p.part_no for p in named})
    return '\n\n'.join(text)


def apply_followup_message(
    rfq: CanonicalRFQ,
    result: QuotationResult,
    message: str,
    policy: PricingPolicy,
    settings: Settings,
    llm_client: BedrockLLMClient | None = None,
    gateway: GatewayToolAdapter | None = None,
    memory: MemoryAdapter | None = None,
    *,
    added_sources: tuple[str, ...] = (),
    review_action: FollowupAction | None = None,
) -> tuple[CanonicalRFQ, QuotationResult, str, list[str]]:
    """Apply one operator turn atomically; neither input RFQ nor input policy is mutated.

    The result's stored policy carries approved changes across turns when the caller
    supplies an older policy. A revision is issued once per changed operator turn.
    Role statements are operator attestations, not authenticated role identities.
    """
    if result.rfq_id != rfq.rfq_id:
        raise ValueError('Follow-up RFQ does not match the current quote.')
    if not message.strip() and not added_sources:
        raise ValueError('Enter a follow-up message.')
    llm = llm_client or BedrockLLMClient(settings)
    usage = getattr(llm, 'usage_records', [])
    usage_start = len(usage)
    if review_action is not None:
        actions = [review_action]
    elif not message.strip():
        actions = []
    elif settings.execution_mode in ('pi', 'agentcore'):
        actions = [FollowupAction.model_validate(action) for action in llm.extract_followup_actions(message, rfq)]
    else:
        actions = _local_actions(message, rfq)
    if review_action is None:
        for action in actions:
            _validate_evidence(action, message)
    metadata = dict(result.execution_metadata)
    if usage[usage_start:]:
        metadata.update(summarize_usage([*metadata.get('llm_usage', []), *usage[usage_start:]]))

    for action in actions:
        if action.action != 'update_margin':
            continue
        clause = next((c for c in _clauses(message) if action.evidence.strip().casefold() in c.casefold()), message)
        if _read_only(clause):
            if added_sources or len(actions) != 1:
                raise ValueError('Run a margin preview separately from quote changes.')
            preview_policy = result.pricing_policy.model_copy(update={'target_gross_margin': action.margin_pct / 100})
            preview, _ = (gateway or GatewayToolAdapter(settings)).invoke_pricing_tool(
                rfq, quote_date=result.quote_date, policy=preview_policy,
            )
            reply = (f'What-if at {action.margin_pct:g}% target margin: MYR {result.grand_total:,.2f} → '
                     f'MYR {preview.grand_total:,.2f}. {result.quote_no} remains current.')
            return rfq, result.model_copy(update={'execution_metadata': metadata}), reply, []

    working_rfq = rfq.model_copy(deep=True)
    working_policy = (result.pricing_policy if result.pricing_policy and policy.revision < result.revision else policy).model_copy(deep=True)
    parts = {part.part_no.upper(): part for part in working_rfq.parts}
    changes = ['Applied RFQ files: ' + ', '.join(added_sources)] if added_sources else []
    for action in actions:
        if action.action == 'answer_question':
            continue
        part = parts.get((action.part_no or '').strip().upper())
        if action.part_no is not None and part is None:
            raise ValueError(f'Unknown part {action.part_no!r}; no changes applied.')
        if action.action in ('update_part_qty', 'resolve_conflict'):
            old_qty = part.qty
            conflicts = [c for c in working_rfq.conflicts if c.part_no == part.part_no and c.field == 'qty']
            if old_qty == action.qty and not conflicts:
                continue
            part.qty = action.qty
            part.qty_raw = f'{action.qty:,} pcs'
            working_rfq.conflicts = [conflict for conflict in working_rfq.conflicts if conflict not in conflicts]
            note = f'{part.part_no}: quantity {old_qty if old_qty is not None else "TBC"} → {action.qty:,} pcs'
            if conflicts:
                note += ' (quantity conflict resolved)'
            changes.append(note)
        elif action.action == 'set_engineering_price':
            if working_policy.manual_unit_prices_myr.get(part.part_no) != action.unit_price_myr:
                working_policy.manual_unit_prices_myr = {**working_policy.manual_unit_prices_myr, part.part_no: action.unit_price_myr}
                changes.append(f'{part.part_no}: engineering list price MYR {action.unit_price_myr:,.2f}/unit')
        elif action.action == 'set_manager_discount':
            if action.approved:
                if working_policy.approved_discount_pct != action.discount_pct:
                    working_policy.approved_discount_pct = action.discount_pct
                    working_policy.rejected_discount_pct = None
                    changes.append(f'Sales Manager approved flat {action.discount_pct:g}% discount')
            elif working_policy.rejected_discount_pct != action.discount_pct or working_policy.approved_discount_pct == action.discount_pct:
                if working_policy.approved_discount_pct == action.discount_pct:
                    working_policy.approved_discount_pct = None
                working_policy.rejected_discount_pct = action.discount_pct
                changes.append(f'Sales Manager rejected {action.discount_pct:g}% discount')
        elif action.action == 'update_margin':
            margin = action.margin_pct / 100
            if margin != working_policy.target_gross_margin:
                changes.append(f'Target margin {working_policy.target_gross_margin * 100:g}% → {action.margin_pct:g}%')
                working_policy.target_gross_margin = margin

    if not changes:
        unchanged = result.model_copy(update={'execution_metadata': metadata}) if metadata != result.execution_metadata else result
        return rfq, unchanged, 'No quote changes. ' + _answer_from_quote(result, message), []

    working_policy.revision = result.revision + 1
    updated, trace = (gateway or GatewayToolAdapter(settings)).invoke_pricing_tool(
        working_rfq, quote_date=result.quote_date, policy=working_policy,
    )
    updated.rule_trace.extend(f'Follow-up: {change}' for change in changes)
    updated.reply_email_draft = render_deterministic_reply_email(working_rfq, updated)
    delta = round(updated.grand_total - result.grand_total, 2)
    previous = {line.part_no: line for line in result.quoted_lines + result.hold_lines}
    line_changes = []
    for line in updated.quoted_lines + updated.hold_lines:
        old = previous.get(line.part_no)
        if old is None:
            line_changes.append(f'{line.part_no}: added ({line.status.value}).')
            continue
        differences = []
        for attr, label, suffix in [('qty', 'qty', ''), ('discount_pct', 'discount', '%'),
                                    ('final_unit_price', 'unit MYR', ''), ('line_total', 'total MYR', '')]:
            before, after = getattr(old, attr), getattr(line, attr)
            if before != after:
                fmt = ',.2f' if attr in ('line_total', 'final_unit_price') else ',g'
                left = '—' if before is None else format(before, fmt) + suffix
                right = '—' if after is None else format(after, fmt) + suffix
                differences.append(f'{label} {left} → {right}')
        if old.status != line.status:
            differences.append(f'{old.status.value} → {line.status.value}')
        if differences:
            line_changes.append(f'{line.part_no}: ' + ', '.join(differences))
    event = {
        'line_changes': line_changes, 'actions_taken': changes, 'previous_quote_no': result.quote_no,
        'previous_total_myr': result.grand_total, 'grand_total_delta_myr': delta,
    }
    updated.execution_metadata = {**metadata, 'execution_mode': settings.execution_mode, 'sources_used': working_rfq.sources_used, 'followup': event}
    persisted = (memory or MemoryAdapter(settings)).persist_quote_event(working_rfq, updated)
    updated.execution_metadata['trace_events'] = [
        *metadata.get('trace_events', []), {'node': 'followup_price_via_gateway', **trace, **event},
        {'node': 'followup_persist', **persisted},
    ]
    reply = (f'{updated.quote_no}: ' + '; '.join(changes) + '.\n\n'
             f'Grand Total: MYR {result.grand_total:,.2f} → MYR {updated.grand_total:,.2f} '
             f'(Δ MYR {delta:+,.2f}). Approval: {updated.approval_status.value}.')
    if line_changes:
        reply += '\n\n' + '\n'.join(line_changes)
    reply += f'\nOpen review items: {len(updated.review_flags)}.'
    return working_rfq, updated, reply, changes
