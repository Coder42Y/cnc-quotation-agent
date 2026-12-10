"""Streamlit operator console for intake, quote revisions, and deterministic pricing previews."""
from __future__ import annotations

from dataclasses import replace
from html import escape
from pathlib import Path
import tempfile

import pandas as pd
import streamlit as st

from quotation_agent.config import Settings, get_settings
from quotation_agent.followup_agent import apply_followup_message
from quotation_agent.gateway_adapter import GatewayToolAdapter
from quotation_agent.graph import run_quotation_workflow
from quotation_agent.models import CanonicalRFQ, PricingPolicy, QuotationResult
from quotation_agent.pdf_generator import build_quotation_pdf_bytes

ROOT = Path(__file__).resolve().parent
SAMPLE_DIR = ROOT / 'sample_inputs'
DESIGN_CSS = ROOT / 'docs/design/quotation-workbench/design.src/styles.css'
SAMPLES = {
    'Custom intake': (),
    'Email only': ('rfq_email.txt',),
    'Excel + PowerPoint': ('part_list.xlsx', 'part_spec.pptx'),
    'Full package · drawing conflict': ('rfq_email.txt', 'part_list.xlsx', 'part_spec.pptx', 'drawing_CVR-310_RevB.pdf'),
}
STATUS_TONE = {
    'QUOTED': 'success', 'AUTO_APPROVED': 'success', 'CONFLICT_FLAGGED': 'warning',
    'PENDING_SALES_MANAGER': 'warning', 'PENDING_ENGINEERING': 'warning', 'ON_HOLD': 'danger',
}


def money(value: float | None) -> str:
    return '—' if value is None else f'MYR {value:,.2f}'


def badge(label: str, tone: str = 'neutral') -> str:
    return f'<span class="badge badge-{tone}">{escape(label)}</span>'


def kpis(cells: list[tuple[str, str, str]]) -> None:
    # Only pre-rendered badges and escaped content go into the value field.
    html = ''.join(f'<div class="kpi-cell"><div class="kpi-label">{escape(label)}</div>'
                   f'<div class="kpi-value num">{value}</div><div class="kpi-sub">{escape(hint)}</div></div>'
                   for label, value, hint in cells)
    st.html(f'<div class="kpi-strip">{html}</div>')


def apply_theme(dark: bool) -> None:
    design = DESIGN_CSS.read_text(encoding='utf-8')
    if dark:
        design = design.replace('[data-theme="dark"] {', ':root {', 1)
    st.html(f'''<style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap');
    {design}
    .stApp, [data-testid="stHeader"] {{ background: var(--bg); color: var(--ink); }}
    .stApp :is(p, h1, h2, h3, h4, label, button, input, textarea) {{ font-family: var(--font-sans); }}
    .stApp :is(h1, h2, h3, label, p) {{ color: var(--ink); }}
    .stApp h1 {{font-size: 1.55rem; padding-bottom: .2rem;}}
    .stApp h2 {{font-size: 1.12rem;}}
    .stApp h3 {{font-size: 1rem;}}
    [data-testid="stMainBlockContainer"] {{ padding-top: 3.15rem; }}
    [data-testid="stSidebar"], [data-testid="stChatMessage"] {{ background: var(--surface); border: 1px solid var(--border); color: var(--ink); }}
    [data-testid="stChatMessage"] * {{ color: var(--ink); }}
    .brand-title {{ color: var(--ink); }}
    .brand-sub {{ color: var(--ink-muted); }}
    [data-testid="stFileUploaderDropzone"], [data-testid="stVerticalBlockBorderWrapper"], details {{
        background-color: var(--surface); border-color: var(--border); box-shadow: none; color: var(--ink); }}
    .stApp :is(button[kind="secondary"], button[data-testid="stBaseButton-secondary"], button[data-testid="stBaseButton-secondaryFormSubmit"]) {{
        background: var(--surface); border: 1px solid var(--border-strong); color: var(--ink); }}
    .stApp :is(button[kind="secondary"], button[data-testid="stBaseButton-secondary"], button[data-testid="stBaseButton-secondaryFormSubmit"]) * {{
        color: var(--ink); }}
    .stApp [data-testid="stAlert"] {{ background: var(--success-soft); border: 1px solid var(--border); color: var(--ink); }}
    .stApp [data-testid="stAlert"] * {{ color: var(--ink); }}
    .stApp :is([data-baseweb="textarea"], [data-baseweb="input"], [data-baseweb="select"] > div),
    .stApp [data-testid="stChatInput"] {{ background: var(--surface-subtle); border-color: var(--border); color: var(--ink); }}
    .stApp :is(input, textarea) {{ background: var(--surface-subtle); color: var(--ink); }}
    .stApp :is(button[kind="primary"], button[data-testid="stBaseButton-primary"], button[data-testid="stBaseButton-primaryFormSubmit"]) {{
        background: var(--primary); border-color: var(--primary); }}
    .stApp :is(button[kind="primary"], button[data-testid="stBaseButton-primary"], button[data-testid="stBaseButton-primaryFormSubmit"]) p {{
        color: {'var(--bg)' if dark else 'white'}; }}
    .stApp [role="tab"][aria-selected="true"] p {{ color: var(--primary); }}
    .stApp [data-testid="stMetricValue"] {{ font-family: var(--font-mono); font-variant-numeric: tabular-nums; }}
    .quote-scroll {{ overflow-x:auto; }}
    .quote-scroll .data-table {{ margin:0; font-size: 11.5px; }}
    .quote-scroll :is(th,td) {{ border-left:0; border-right:0; padding: 6px 7px; }}
    .kpi-value {{overflow-wrap:anywhere;}}
    .kpi-value .badge {{white-space:normal;}}
    @media(max-width:850px) {{ .kpi-strip {{grid-template-columns:repeat(2, minmax(0,1fr));}} }}
    @media(max-width:600px) {{ .flag-list {{grid-template-columns:1fr;}} }}
    </style>''')


def render_intake(cfg: Settings) -> None:
    with st.container(border=True):
        st.subheader('RFQ Intake')
        left, right = st.columns([3, 2])
        raw_email = left.text_area('Buyer email or RFQ text', placeholder='Paste the request, part list, and delivery requirements…',
                                   height=126, key='rfq_email')
        uploads = right.file_uploader('Add attachments', type=['txt', 'xlsx', 'xlsm', 'pptx', 'pdf'], accept_multiple_files=True)
        right.caption('Excel, PowerPoint, and PDF tables parse without model tokens.')
        main, secondary = st.columns([3, 2], vertical_alignment='bottom')
        preset = secondary.selectbox('Load Sample RFQ', SAMPLES, key='sample_preset')
        run = main.button('Run Quotation Agent', type='primary', key='run_quote')
    if not run:
        return
    if not raw_email.strip() and not uploads and not SAMPLES[preset]:
        st.warning('Paste a buyer email, upload a file, or choose a sample.')
        return
    try:
        with st.spinner('Extracting parts and running deterministic Gateway pricing…'):
            with tempfile.TemporaryDirectory() as temp_dir:
                paths = [SAMPLE_DIR / name for name in SAMPLES[preset]]
                names = {path.name for path in paths}
                if raw_email.strip():
                    names.add('email_body.txt')
                for upload in uploads:
                    name = Path(upload.name.replace('\\', '/')).name
                    if name in names:
                        raise ValueError(f'Duplicate input name: {name}. Rename the attachment before running.')
                    names.add(name)
                    path = Path(temp_dir) / name
                    path.write_bytes(upload.getvalue())
                    paths.append(path)
                rfq, result = run_quotation_workflow(paths, raw_email_text=raw_email.strip() or None, settings=cfg,
                                                     policy=st.session_state.get('intake_policy'))
        st.session_state['last_rfq'] = rfq
        st.session_state['last_result'] = result
        st.session_state['generation'] = st.session_state.get('generation', 0) + 1
        st.session_state['chat'] = []
        st.session_state.pop('quick_action', None)
        st.session_state.pop('preview', None)
        st.success(f'{result.quote_no} created · {money(result.grand_total)}')
    except Exception as exc:
        st.error(f'Quote run failed: {exc}')


def _quick_action(rfq: CanonicalRFQ, result: QuotationResult) -> str | None:
    buttons = ('Buyer qty confirmation', 'Engineering override', 'Manager decision')
    for name in buttons:
        if st.button(name, key=f'chip_{name}'):
            st.session_state['quick_action'] = name
    choice = st.session_state.get('quick_action')
    if not choice:
        return None
    with st.form(f'quick_{choice}_{st.session_state["generation"]}_{result.revision}'):
        if choice == buttons[2]:
            decision = st.selectbox('Manager decision', ['approved', 'rejected'])
            pct = st.number_input('Discount %', min_value=0.0, max_value=100.0,
                                  value=float(rfq.requested_discount_pct or 0), step=0.5)
            message = f'Sales Manager {decision} {pct:g}% discount'
        else:
            focus = {'MISSING_QTY', 'DATA_CONFLICT'} if choice == buttons[0] else {'OUT_OF_SPEC'}
            preferred = {flag.part_no for flag in result.review_flags if flag.category in focus}
            parts = sorted((part.part_no for part in rfq.parts), key=lambda part: (part not in preferred, part))
            part_no = st.selectbox('Part number', parts)
            if choice == buttons[0]:
                qty = st.number_input('Confirmed quantity', min_value=1, step=1, value=None)
                message = f'Buyer confirmed {part_no} qty is {qty:d} pcs' if qty is not None else None
            else:
                unit = st.number_input('Engineering list unit price (MYR)', min_value=0.0, step=0.5, value=None)
                message = f'Engineering priced {part_no} at MYR {unit:.2f} per unit' if unit is not None else None
        confirmed = st.checkbox('I confirm this decision was made by the stated party.')
        if st.form_submit_button('Record confirmed change'):
            if confirmed and message:
                st.session_state.pop('quick_action', None)
                return message
            st.warning('Enter a value and confirm the decision before recording it.')
    return None


def render_chat(cfg: Settings) -> None:
    st.subheader('Agent Follow-Up & Approval Chat')
    result = st.session_state.get('last_result')
    if result is None:
        st.info('Run an RFQ to unlock quote revisions.')
        return
    rfq = st.session_state['last_rfq']
    st.caption('Record buyer, engineering, or manager decisions. Roles are operator-attested, not verified here.')
    feed = st.container(height=305, border=True)
    message = st.chat_input('Confirm quantity, record a decision, or ask about a line…', key='followup_chat')
    chip_message = _quick_action(rfq, result)
    if message or chip_message:
        message = message or chip_message
        try:
            with st.spinner('Processing follow-up…'):
                updated_rfq, updated, reply, actions = apply_followup_message(
                    rfq, result, message, result.pricing_policy or PricingPolicy(), cfg,
                )
            st.session_state['last_rfq'] = updated_rfq
            st.session_state['last_result'] = updated
            if actions:
                st.session_state.pop('preview', None)
            st.session_state['chat'].extend([('user', message), ('assistant', reply)])
        except Exception as exc:
            st.error(f'Follow-up not applied: {exc}')
    with feed:
        if not st.session_state['chat']:
            st.chat_message('assistant').text(f'{result.quote_no} · {money(result.grand_total)}\n'
                                             f'{len(result.hold_lines)} held lines · {len(result.review_flags)} review flags')
        for role, text in st.session_state['chat']:
            st.chat_message(role).text(text)


def render_quote(result: QuotationResult) -> None:
    lines = sorted(result.quoted_lines + result.hold_lines, key=lambda line: line.line_no)
    margin = result.pricing_policy.target_gross_margin if result.pricing_policy else 0.25
    kpis([
        ('Quotation Ref', escape(result.quote_no), f'R{result.revision} · valid {result.validity_days} days'),
        ('Quoted Grand Total', money(result.grand_total), f'{margin:.1%} target GM · excludes held lines'),
        ('Line Coverage', f'{len(result.quoted_lines)} quoted / {len(result.hold_lines)} hold',
         f'{sum(line.status.value == "CONFLICT_FLAGGED" for line in lines)} provisional'),
        ('Approval Gate', badge(result.approval_status.value, STATUS_TONE[result.approval_status.value]),
         f'{len(result.review_flags)} review flags'),
    ])
    st.subheader('Deterministic Quotation Breakdown')
    exp1, exp2 = st.columns(2)
    try:
        exp1.download_button('Download quotation PDF', build_quotation_pdf_bytes(result),
                             f'{result.quote_no}.pdf', 'application/pdf', type='primary')
    except Exception as exc:
        exp1.error(f'PDF export failed: {exc}')
    exp2.download_button('Export internal review JSON', result.model_dump_json(indent=2), f'{result.quote_no}-review.json', 'application/json')
    headers = ('Line', 'Part & spec', 'Material', 'Qty', 'Unit cost', 'Disc.', 'Unit price', 'Line total', 'Status')
    rows = []
    for line in lines:
        status = line.status.value
        cols = [f'<td class="num">{line.line_no}</td>',
                f'<td><strong>{escape(line.part_no)}</strong><br>{escape(line.description)}</td>',
                f'<td class="mono">{escape(line.material)}</td>']
        numeric = [line.qty_display, money(line.unit_cost), f'{line.discount_pct:g}%' if line.line_total is not None else '—',
                   money(line.final_unit_price), money(line.line_total)]
        cols.extend(f'<td class="align-right num">{escape(value)}</td>' for value in numeric)
        cols.append(f'<td>{badge(status, STATUS_TONE[status])}</td>')
        cls = 'row-hold' if status == 'ON_HOLD' else ''
        rows.append(f'<tr class="{cls}">{"".join(cols)}</tr>')
    head = ''.join(f'<th scope="col">{label}</th>' for label in headers)
    st.html(f'<div class="panel quote-scroll"><table class="data-table"><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')
    with st.expander('Deterministic rule trace · quote and per line'):
        selection = st.selectbox('Inspect a rule trace', [None, *range(len(lines))],
                                 format_func=lambda i: 'Quote totals and approval gates' if i is None else f'Line {lines[i].line_no} · {lines[i].part_no}')
        trace = result.rule_trace if selection is None else lines[selection].rule_trace
        st.html('<div class="trace-drawer">' + '<br>'.join(escape(step) for step in trace) + '</div>')
    st.subheader('Review flags')
    cards = []
    for flag in result.review_flags:
        tone = {'HIGH': 'danger', 'MEDIUM': 'warning', 'INFO': 'info'}[flag.severity]
        cards.append(f'<article class="flag-card sev-{flag.severity.lower()}"><div class="flag-meta">'
                     f'{badge(f"{flag.severity} · {flag.category}", tone)} {badge(flag.owner)}</div>'
                     f'<div class="flag-title">{escape(flag.summary)}</div><div class="flag-desc">{escape(flag.details)}</div>'
                     f'<div class="flag-action">Action: {escape(flag.recommended_action)}</div></article>')
    st.html('<div class="flag-list">' + ''.join(cards) + '</div>' if cards else badge('No review flags', 'success'))
    with st.expander('Buyer reply email draft', expanded=True):
        st.text_area('Draft email', result.reply_email_draft, height=230,
                     key=f'draft_{st.session_state["generation"]}_{result.revision}', disabled=True, label_visibility='collapsed')
        st.download_button('Download draft email', result.reply_email_draft, f'{result.quote_no}-email.txt', 'text/plain')


def render_studio(cfg: Settings) -> None:
    st.subheader('Deterministic pricing policy')
    st.caption('Preview changes against the active revision. A preview does not change the buyer PDF, email, or Memory.')
    result = st.session_state.get('last_result')
    default = PricingPolicy(target_gross_margin=cfg.target_gross_margin, high_value_approval_threshold_myr=cfg.high_value_approval_threshold_myr)
    baseline = (result.pricing_policy if result else st.session_state.get('intake_policy')) or default
    if st.button('Reset shop rates to defaults'):
        st.session_state['studio_reset'] = st.session_state.get('studio_reset', 0) + 1
        st.session_state.pop('preview', None)
        st.session_state['reset_for_quote'] = (st.session_state.get('generation'), result.revision if result else 0)
    quote_key = (st.session_state.get('generation'), result.revision if result else 0)
    base_rates = default if st.session_state.get('reset_for_quote') == quote_key else baseline
    form_key = f'policy_{quote_key}_{st.session_state.get("studio_reset", 0)}'
    with st.form(form_key, border=True):
        rates = pd.DataFrame(list(base_rates.material_prices_myr_per_kg.items()), columns=['Material', 'MYR/kg'])
        edited = st.data_editor(rates, num_rows='dynamic', hide_index=True, key=f'{form_key}_materials', column_config={
            'Material': st.column_config.TextColumn(required=True),
            'MYR/kg': st.column_config.NumberColumn(min_value=0.0, required=True, format='MYR %.2f'),
        })
        left, middle, right = st.columns(3)
        three = left.number_input('CNC 3-axis (MYR/min)', min_value=0.0, value=base_rates.cnc_3axis_rate_myr_per_min, step=0.1)
        five = middle.number_input('CNC 5-axis (MYR/min)', min_value=0.0, value=base_rates.cnc_5axis_rate_myr_per_min, step=0.1)
        target = right.number_input('Target Gross Margin (%)', min_value=0.0, max_value=99.99,
                                    value=base_rates.target_gross_margin * 100, step=0.1)
        threshold = left.number_input('Approval Threshold (MYR)', min_value=0.0,
                                      value=base_rates.high_value_approval_threshold_myr, step=100.0)
        preview = middle.form_submit_button('Recalculate What-If', type='primary', disabled=result is None)
        next_quote = right.form_submit_button('Use for next RFQ')
    if preview or next_quote:
        try:
            raw_rates = list(edited.itertuples(index=False, name=None))
            if any(not isinstance(key, str) or not key.strip() or not pd.notna(rate) for key, rate in raw_rates):
                raise ValueError('Enter a material code and numeric rate for every row.')
            if len({''.join(key.upper().split()) for key, _ in raw_rates}) != len(raw_rates):
                raise ValueError('Material codes must be unique.')
            policy = PricingPolicy.model_validate({
                **baseline.model_dump(), 'material_prices_myr_per_kg': dict(raw_rates),
                'cnc_3axis_rate_myr_per_min': three, 'cnc_5axis_rate_myr_per_min': five,
                'target_gross_margin': target / 100, 'high_value_approval_threshold_myr': threshold,
            })
            if next_quote:
                st.session_state['intake_policy'] = policy.model_copy(update={
                    'revision': 1, 'approved_discount_pct': None, 'rejected_discount_pct': None, 'manual_unit_prices_myr': {},
                })
                st.success('Shop rates saved for the next RFQ in this session. Quote-specific overrides are not carried over.')
            else:
                with st.spinner('Recalculating preview via Gateway…'):
                    projected, _ = GatewayToolAdapter(cfg).invoke_pricing_tool(st.session_state['last_rfq'], result.quote_date, policy=policy)
                st.session_state['preview'] = projected
        except Exception as exc:
            st.error(f'Policy not applied: {exc}')
    if result and 'preview' in st.session_state:
        projected = st.session_state['preview']
        kpis([
            ('Baseline total', money(result.grand_total), f'{baseline.target_gross_margin:.1%} target GM'),
            ('What-If total', money(projected.grand_total), f'{projected.pricing_policy.target_gross_margin:.1%} target GM'),
            ('Revenue delta', f'MYR {projected.grand_total - result.grand_total:+,.2f}', 'Preview minus baseline'),
            ('What-If approval gate', badge(projected.approval_status.value, STATUS_TONE[projected.approval_status.value]),
             f'{len(projected.hold_lines)} held lines'),
        ])
        before = {line.part_no: line.line_total for line in result.quoted_lines + result.hold_lines}
        st.dataframe([{'Part': line.part_no, 'Baseline': money(before[line.part_no]), 'What-If': money(line.line_total),
                       'Revenue delta': money((line.line_total or 0) - (before[line.part_no] or 0)), 'Status': line.status.value}
                      for line in sorted(projected.quoted_lines + projected.hold_lines, key=lambda line: line.line_no)], hide_index=True)
    elif not result:
        st.info('Run a quotation to enable baseline vs What-If comparison.')


def parity_signature(rfq: CanonicalRFQ, result: QuotationResult) -> tuple:
    specs = {'line_no', 'part_no', 'description', 'material', 'qty', 'tolerance_mm', 'mass_kg', 'cycle_min', 'finish'}
    price_fields = {'line_no', 'part_no', 'qty', 'status', 'unit_cost', 'list_unit_price', 'discount_pct', 'final_unit_price', 'line_total'}
    return (rfq.rfq_id, [p.model_dump(include=specs) for p in rfq.parts],
            [line.model_dump(include=price_fields) for line in result.quoted_lines + result.hold_lines], result.grand_total)


def render_parity(cfg: Settings) -> None:
    st.subheader('Sample parity · RFQ-2026-118')
    st.caption('Compare canonical specs, quoted and held lines, and grand totals against the same standard pricing policy.')
    if st.button('Run Email vs Excel + PowerPoint', type='primary'):
        try:
            with st.spinner('Running both inputs independently…'):
                runs = [run_quotation_workflow([SAMPLE_DIR / name for name in SAMPLES[preset]],
                                                settings=cfg, policy=PricingPolicy(), persist=False)
                        for preset in ('Email only', 'Excel + PowerPoint')]
            st.session_state['parity_runs'] = (cfg.execution_mode, runs)
        except Exception as exc:
            st.session_state.pop('parity_runs', None)
            st.error(f'Parity run failed: {exc}')
    runs = []
    if 'parity_runs' in st.session_state:
        mode, runs = st.session_state['parity_runs']
        passed = parity_signature(*runs[0]) == parity_signature(*runs[1])
        st.html(badge(f'{"PASS · identical" if passed else "FAIL · mismatch"} · {mode}', 'success' if passed else 'danger'))
        for col, label, (_, result) in zip(st.columns(2), ('Email Only', 'Excel + PowerPoint'), runs):
            col.metric(label, money(result.grand_total))
            col.dataframe([{'Part': line.part_no, 'Qty': line.qty_display, 'Line total': money(line.line_total), 'Status': line.status.value}
                           for line in result.quoted_lines + result.hold_lines], hide_index=True)
    st.subheader('Execution trace & telemetry')
    reports = dict(zip(('Parity · Email', 'Parity · Excel + PowerPoint'), (result for _, result in runs)))
    if st.session_state.get('last_result'):
        reports = {'Live quote': st.session_state['last_result'], **reports}
    if not reports:
        st.info('Run a quotation or parity check to inspect traces.')
        return
    selected = st.selectbox('Trace source', reports)
    meta = reports[selected].execution_metadata
    columns = st.columns(4)
    for col, text, value in zip(columns, ['Input tokens', 'Output tokens', 'Estimated cost (USD)', 'Estimated cost (MYR)'], [
        meta.get('total_input_tokens', 0), meta.get('total_output_tokens', 0),
        f"${meta.get('estimated_cost_usd', 0):.6f}", money(meta.get('estimated_cost_myr', 0)),
    ]):
        col.metric(text, value if meta.get('usage_complete', True) else 'Unavailable')
    if not meta.get('usage_complete', True):
        st.info('Partial telemetry: pi or the model backend did not report usage for at least one call. Complete totals are unavailable.')
    elif meta.get('llm_usage'):
        st.caption(f"Sub-cent estimate: MYR {meta.get('estimated_cost_myr', 0):.4f} at Nova Lite list rates. "
                   'Actual charges depend on the configured model.')
    st.caption(f"{meta.get('execution_mode', '—')} · {meta.get('model_id', '—')} · {meta.get('inference_region', '—')}")
    trace = meta.get('trace_events', [])
    st.dataframe([{'Node': event.get('node'), 'Transport / Backend': event.get('transport', event.get('backend', '—')),
                   'Duration (ms)': event.get('duration_ms')} for event in trace], hide_index=True)
    with st.expander('Execution trace details'):
        st.json(trace)
    with st.expander('Memory context at intake'):
        st.json(meta.get('customer_memory', {}))
    with st.expander('Per-call token usage'):
        st.json(meta.get('llm_usage', []))


st.set_page_config(page_title='CNC AI Quotation Workbench', layout='wide')
base_cfg = get_settings()
with st.sidebar:
    st.html('<div class="brand"><span class="brand-mark">QT</span><div><div class="brand-title">CNC Quotation Agent</div>'
            '<div class="brand-sub">Operator Console</div></div></div>')
    modes = ['local', 'pi', 'agentcore']
    mode = st.selectbox('Execution Mode', modes, index=modes.index(base_cfg.execution_mode) if base_cfg.execution_mode in modes else 0)
    cfg = replace(base_cfg, execution_mode=mode)
    theme = st.selectbox('Console theme', ['Light', 'Dark'])
    st.caption(f'Inference: `{cfg.aws_region}`  \nData residency: `{cfg.data_residency_region}`  \n'
               f'Gateway: {"AgentCore MCP" if mode == "agentcore" else "In-process"}')

apply_theme(theme == 'Dark')
st.title('CNC AI Quotation Workbench')
st.caption('RFQ intake · deterministic pricing · auditable revisions')
workbench, studio, parity = st.tabs(['Quotation Workbench', 'Pricing Policy & What-If Studio', 'Multi-Format Parity & Observability'])
with workbench:
    render_intake(cfg)
    quote, chat = st.columns([2.35, 1])
    with chat:
        render_chat(cfg)
    with quote:
        if result := st.session_state.get('last_result'):
            render_quote(result)
with studio:
    render_studio(cfg)
with parity:
    render_parity(cfg)
