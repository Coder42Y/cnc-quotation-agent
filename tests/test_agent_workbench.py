from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook
from pypdf import PdfReader

from quotation_agent.config import Settings
from quotation_agent.graph import run_quotation_workflow
from quotation_agent.normalizer import normalize_and_merge_sources
from quotation_agent.pdf_generator import build_quotation_pdf_bytes
from quotation_agent.pricing_engine import price_canonical_rfq

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / 'sample_inputs'


@pytest.fixture
def settings(tmp_path):
    return Settings(execution_mode='local', local_memory_path=str(tmp_path / 'memory.json'))


def test_custom_excel_headers_and_alphanumeric_part(tmp_path):
    wb = Workbook()
    wb.active.append(['Item', 'Part ID', 'Alloy', 'Quantity', 'Tolerance (mm)', 'Weight (kg)', 'Machining Time (min)'])
    wb.active.append([1, 'AB12_X.9', 'AL6061', 100, '+/-0.05', 0.5, 2])
    path = tmp_path / 'new-rfq.xlsx'
    wb.save(path)
    rfq = normalize_and_merge_sources([path])
    assert [p.part_no for p in rfq.parts] == ['AB12_X.9']
    assert price_canonical_rfq(rfq).grand_total == 2067.0


def test_free_form_pdf_falls_back_with_validated_document_provenance(monkeypatch, tmp_path):
    from reportlab.pdfgen import canvas
    from quotation_agent.llm_client import BedrockLLMClient
    from quotation_agent.models import SourceFormat

    path = tmp_path / 'free-form.pdf'
    pdf = canvas.Canvas(str(path))
    pdf.drawString(40, 700, 'Please quote 20 pieces of bracket Z18 made of AL6061.')
    pdf.save()
    client = BedrockLLMClient(Settings(execution_mode='pi'))
    monkeypatch.setattr(client, '_invoke_pi', lambda _: '''{"parts": [{"part_no": "Z18", "qty_raw": "20 pcs", "material": "AL6061"}]}''')
    assert not normalize_and_merge_sources([path]).parts
    rfq = normalize_and_merge_sources([path], email_extractor=client)
    assert [(p.part_no, p.qty, p.source_format, p.source_file) for p in rfq.parts] == [('Z18', 20, SourceFormat.PDF, path.name)]
    assert client.usage_records[-1]['task'] == 'extract_rfq_from_document'


def test_custom_policy_what_if(settings):
    from quotation_agent.models import PricingPolicy

    rfq = normalize_and_merge_sources([SAMPLES / 'rfq_email.txt'])
    policy = PricingPolicy(material_prices_myr_per_kg={'AL6061': 20, 'SS304': 22},
                           cnc_3axis_rate_myr_per_min=3, target_gross_margin=0.2,
                           high_value_approval_threshold_myr=100_000, max_standard_discount_pct=4)
    result = price_canonical_rfq(rfq, settings, policy=policy)
    line = result.quoted_lines[0]
    assert (line.unit_cost, line.list_unit_price, line.final_unit_price) == (28.0, 35.0, 33.6)
    assert any('cap' in rule for rule in line.rule_trace)
    assert not any(f.category == 'HIGH_VALUE_APPROVAL' for f in result.review_flags)


def test_followups_lift_holds_clear_conflict_and_persist(settings):
    from quotation_agent.followup_agent import apply_followup_message
    from quotation_agent.memory_adapter import MemoryAdapter
    from quotation_agent.models import PricingPolicy

    rfq, result = run_quotation_workflow(sorted(SAMPLES.glob('*.*')), settings=settings)
    policy = PricingPolicy()
    for revision, (message, removed) in enumerate([
        ('SPC-050 qty is 300 pcs', 'MISSING_QTY'),
        ('proceed with 800 pcs for CVR-310', 'DATA_CONFLICT'),
        ('engineering priced HSG-400 at MYR 320 per unit', 'OUT_OF_SPEC'),
        ('sales manager approved 10% discount', 'DISCOUNT_APPROVAL'),
    ], start=2):
        previous_total = result.grand_total
        rfq, result, reply, actions = apply_followup_message(rfq, result, message, policy, settings)
        assert result.quote_no == f'QT-2026-118-R{revision}'
        assert actions and f'{previous_total:,.2f}' in reply
        assert all(f.category != removed for f in result.review_flags)
    lines = {line.part_no: line for line in result.quoted_lines}
    assert lines['SPC-050'].qty == 300
    assert lines['CVR-310'].qty == 800
    assert lines['HSG-400'].list_unit_price == 320
    assert lines['HSG-400'].final_unit_price == 288
    assert lines['HSG-400'].unit_cost is None
    assert any('Engineering' in entry for entry in lines['HSG-400'].rule_trace)
    assert 'QT-2026-118-R5' in result.reply_email_draft
    assert 'under Sales Manager review' not in result.reply_email_draft
    pdf = PdfReader(BytesIO(build_quotation_pdf_bytes(result)))
    assert 'QT-2026-118-R5' in pdf.pages[0].extract_text()
    context, _ = MemoryAdapter(settings).recall_customer_context(rfq.customer_name, rfq.rfq_id)
    assert context['recent_quotes'][-1]['quote_no'] == result.quote_no


def test_manager_counter_offer_revises_once_and_question_does_not(settings):
    from quotation_agent.followup_agent import apply_followup_message
    from quotation_agent.models import PricingPolicy

    rfq, baseline = run_quotation_workflow([SAMPLES / 'rfq_email.txt'], settings=settings)
    policy = PricingPolicy()
    rfq, result, _, _ = apply_followup_message(rfq, baseline, 'sales manager approved 10% discount', policy, settings)
    assert result.quote_no == 'QT-2026-118-R2'
    assert result.grand_total == 71794
    assert all(line.discount_pct == 10 for line in result.quoted_lines)
    assert any(flag.category == 'HIGH_VALUE_APPROVAL' for flag in result.review_flags)
    _, same, reply, actions = apply_followup_message(rfq, result, 'Why is HSG-400 on hold?', policy, settings)
    assert same == result and not actions and 'Ti Gr5' in reply


def test_structured_pptx_never_calls_model(monkeypatch, tmp_path):
    from pptx import Presentation
    from pptx.util import Inches
    from quotation_agent.llm_client import BedrockLLMClient

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    table = slide.shapes.add_table(2, 6, Inches(0), Inches(0), Inches(8), Inches(1)).table
    for i, values in enumerate([
        ('Part #', 'Material', 'Quantity', 'Tolerance', 'Weight (g)', 'Cycle (sec)'),
        ('AX72', 'AL6061', '100 pcs', '±0.05', '500', '120'),
    ]):
        for j, value in enumerate(values):
            table.cell(i, j).text = value
    path = tmp_path / 'parts.pptx'
    deck.save(path)
    client = BedrockLLMClient(Settings(execution_mode='pi'))
    monkeypatch.setattr(client, '_invoke_pi', lambda _: pytest.fail('structured tables must not call pi'))
    rfq = normalize_and_merge_sources([path], email_extractor=client)
    assert rfq.parts[0].part_no == 'AX72'
    assert price_canonical_rfq(rfq).grand_total == 2067
    assert not client.usage_records


def test_rejection_and_margin_are_separate_revisions(settings):
    from quotation_agent.followup_agent import apply_followup_message

    rfq, baseline = run_quotation_workflow([SAMPLES / 'rfq_email.txt'], settings=settings)
    rfq, revised, _, _ = apply_followup_message(
        rfq, baseline, 'Manager rejected the requested 15% discount', baseline.pricing_policy, settings,
    )
    assert revised.revision == 2 and revised.grand_total == 74684
    assert 'could not approve the requested 15%' in revised.reply_email_draft
    assert not any(f.category == 'DISCOUNT_APPROVAL' for f in revised.review_flags)
    _, what_if, reply, _ = apply_followup_message(
        rfq, revised, 'What if margin is 20%?', revised.pricing_policy, settings,
    )
    assert what_if == revised and 'What-if at 20%' in reply
    _, committed, reply, _ = apply_followup_message(
        rfq, revised, 'Set target margin to 20%', revised.pricing_policy, settings,
    )
    assert committed.revision == 3 and committed.quoted_lines[0].list_unit_price == 26.50
    assert '25% → 20%' in reply


def test_model_cannot_turn_a_question_into_manager_approval(settings, monkeypatch):
    from dataclasses import replace
    from quotation_agent.followup_agent import apply_followup_message
    from quotation_agent.llm_client import BedrockLLMClient

    rfq, baseline = run_quotation_workflow([SAMPLES / 'rfq_email.txt'], settings=settings)
    config = replace(settings, execution_mode='pi')
    client = BedrockLLMClient(config)
    monkeypatch.setattr(client, '_invoke_pi', lambda _: '''{"actions": [{"action": "set_manager_discount", "approved": true,
        "discount_pct": 10, "evidence": "manager approved 10% discount"}]}''')
    with pytest.raises(ValueError, match='not an explicit confirmation'):
        apply_followup_message(rfq, baseline, 'What if manager approved 10% discount?', baseline.pricing_policy,
                               config, llm_client=client)
    _, revised, _, _ = apply_followup_message(rfq, baseline, 'Sales manager approved 10% discount', baseline.pricing_policy,
                                              config, llm_client=client)
    assert revised.revision == 2 and revised.grand_total == 71794
    assert not revised.execution_metadata['usage_complete']


def test_gateway_round_trips_custom_policy_and_revision():
    from fastapi.testclient import TestClient
    from quotation_agent.gateway_server import app as gateway
    from quotation_agent.models import PricingPolicy

    rfq = normalize_and_merge_sources([SAMPLES / 'rfq_email.txt'])
    policy = PricingPolicy(approved_discount_pct=10, revision=2)
    response = TestClient(gateway).post('/mcp', json={
        'jsonrpc': '2.0', 'id': 'price', 'method': 'tools/call',
        'params': {'name': 'price_canonical_rfq', 'arguments': {
            'rfq': rfq.model_dump(mode='json'), 'policy': policy.model_dump(mode='json'),
        }},
    })
    quote = response.json()['result']['structuredContent']
    assert (quote['quote_no'], quote['grand_total']) == ('QT-2026-118-R2', 71794)
    assert quote['pricing_policy'] == policy.model_dump()


def test_workbench_raw_intake_and_live_revision(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv('EXECUTION_MODE', 'local')
    monkeypatch.setenv('LOCAL_MEMORY_PATH', str(tmp_path / 'ui-memory.json'))
    app = AppTest.from_file(str(ROOT / 'app.py')).run()
    assert not app.exception
    assert [tab.label for tab in app.tabs] == [
        'Quotation Workbench', 'Pricing Policy & What-If Studio', 'Multi-Format Parity & Observability',
    ]
    app.text_area(key='rfq_email').set_value((SAMPLES / 'rfq_email.txt').read_text())
    app.button(key='run_quote').click().run()
    assert not app.exception and app.session_state['last_result'].grand_total == 74684
    app.chat_input[0].set_value('SPC-050 qty is 300 pcs').run()
    assert not app.exception and app.session_state['last_result'].quote_no == 'QT-2026-118-R2'
    active = app.session_state['last_result']
    next(widget for widget in app.number_input if widget.label == 'Target Gross Margin (%)').set_value(20)
    next(button for button in app.button if button.label == 'Recalculate What-If').click().run()
    assert not app.exception and not app.error
    assert app.session_state['preview'].grand_total < active.grand_total
    assert app.session_state['last_result'] == active
    next(button for button in app.button if button.label == 'Run Email vs Excel + PowerPoint').click().run()
    assert not app.exception and not app.error
    assert [res.grand_total for _, res in app.session_state['parity_runs'][1]] == [74684, 74684]
