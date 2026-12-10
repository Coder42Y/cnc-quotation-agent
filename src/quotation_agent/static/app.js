const $ = (id) => document.getElementById(id);
const paths = {
  layers: '<path d="m12 3 10 5.5L12 14 2 8.5 12 3ZM2 12l10 5.5L22 12M2 16l10 5.5L22 16"/>',
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  cpu: '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  'file-lines': '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Zm0 0v6h6M8 13h8m-8 4h6"/>',
  upload: '<path d="M12 16V3m-5 5 5-5 5 5M4 16v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
  clip: '<path d="m21 11-8.5 8.5a6 6 0 0 1-8.5-8.5L13 2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5"/>',
  'arrow-up': '<path d="M12 19V5m-6 6 6-6 6 6"/>',
  download: '<path d="M12 3v13m-5-5 5 5 5-5M4 17v4h16v-4"/>',
  code: '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-14-2 18"/>',
  expand: '<path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5"/>',
  x: '<path d="m6 6 12 12m0-12L6 18"/>', check: '<path d="m4 12 5 5L20 6"/>',
  mail: '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m3 6 9 7 9-7"/>',
  sheets: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 9v12"/>',
  chart: '<path d="M5 20v-7m7 7V4m7 16V9"/>',
  copy: '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V3H3v13h5"/>'
};
const icon = (name) => '<svg class="i" aria-hidden="true" viewBox="0 0 24 24">' + paths[name] + '</svg>';
document.querySelectorAll('[data-icon]').forEach(el => { el.outerHTML = icon(el.dataset.icon); });
const esc = (value) => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const number = new Intl.NumberFormat('en-MY', {minimumFractionDigits:2, maximumFractionDigits:2});
const money = value => 'MYR ' + number.format(value);
const statusText = value => value.replaceAll('_', ' ').toLowerCase();
const historyKey = 'quotation-workbench.v1';
function readState() {
  try {
    const saved = JSON.parse(localStorage.getItem(historyKey));
    if (saved && Array.isArray(saved.sessions)) return saved;
  } catch (error) { notice('error', 'Could not load browser history. ' + error.message); }
  return {sessions:[], current:null};
}
const state = readState();
let config, mode, selected = null, view = 'quotation', attachments = [], draftPreset = '';
let pending = null;
const recoveryFiles = new Map();
let preview = null, parityResult = null, panelEpoch = 0;
const active = () => state.sessions.find(s => s.id === state.current);
const latest = () => active()?.versions.at(-1);
const artifact = () => active()?.versions.find(v => v.quotation_result.revision === selected);
const panelNote = message => notice('panel-status', message);
const currentTheme = () => document.documentElement.dataset.theme;
document.documentElement.dataset.theme = state.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
const narrow = matchMedia('(max-width:860px)');
$('app').toggleAttribute('data-sidebar-hidden', narrow.matches);

function notice(id, message) {
  $(id).querySelector('span').textContent = message;
  $(id).hidden = !message;
}
function save() {
  try { localStorage.setItem(historyKey, JSON.stringify(state)); }
  catch (error) { notice('error', 'Browser storage could not save this session. ' + error.message); }
}
async function api(path, body, pdf = false, signal) {
  const options = body === undefined ? {} : {method:'POST', body};
  if (body !== undefined && !(body instanceof FormData)) {
    options.headers = {'Content-Type':'application/json'};
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/' + path, {...options, signal});
  if (!response.ok) {
    const type = response.headers.get('content-type') || '';
    const detail = type.includes('json') ? (await response.json()).detail : await response.text();
    throw new Error(Array.isArray(detail) ? detail.map(item => item.msg).join(' · ') : detail || response.statusText);
  }
  return pdf ? response.blob() : response.json();
}
function renderRuntime() {
  $('mode').value = mode;
  $('theme').value = currentTheme();
  $('runtime-label').textContent = mode + ' runtime';
  $('runtime').title = [config.aws_region, currentTheme()].join(' · ');
}
function renderHistory() {
  $('history').innerHTML = state.sessions.map(s => {
    const q = s.versions.at(-1)?.quotation_result;
    const name = q ? q.rfq_id + ' · R' + q.revision : s.turns[0].user || 'RFQ upload';
    return `<div class="session-row"><button class="session" data-session="${esc(s.id)}" aria-current="${s === active()}">
      <b>${esc(name)}</b><small>${esc(q?.customer_name || '')}</small><small>${esc(q ? statusText(q.approval_status) : 'Submission failed')}</small></button>
      <button class="iconbtn delete-session" data-delete="${esc(s.id)}" aria-label="Remove ${esc(name)} from history">${icon('x')}</button></div>`;
  }).join('') || '<p>No quotations yet</p>';
  $('clear-history').hidden = !state.sessions.length;
}
function suggestion() {
  if (latest()) return 'Show the pricing breakdown';
  return '1. BRK-100 Mounting bracket, AL6061, 500 pcs, tol +/-0.10 mm, 0.40 kg, approx 6 min, anodise';
}
function showHint() {
  return !pending && !$('message').value.length && !attachments.length && !draftPreset;
}
function resizeMessage() {
  const input = $('message');
  input.style.height = '';
  if (input.value) input.style.height = Math.min(input.scrollHeight, 160) + 'px';
}
function renderComposer() {
  const hint = showHint();
  $('ghost').textContent = hint ? suggestion() : '';
  $('ghost').parentElement.hidden = !hint;
  $('tab-hint').hidden = !hint;
  const chips = attachments.map((f,i) => `<button type="button" class="file-chip" data-remove="${i}" aria-label="Remove ${esc(f.name)}">${icon('file-lines')}<span>${esc(f.name)}</span>${icon('x')}</button>`);
  if (draftPreset) chips.unshift(`<button type="button" class="file-chip" data-remove-preset aria-label="Remove sample">${esc(config.sample_presets[draftPreset].label)} ${icon('x')}</button>`);
  $('attachments').innerHTML = chips.join('');
  $('composer').querySelector('.send').disabled = Boolean(pending) || !config || (!$('message').value.trim() && !attachments.length && !draftPreset);
  $('progress').textContent = pending ? 'Working…' : '';
  resizeMessage();
}
function artifactCard(q) {
  const viewing = q.revision === selected;
  return `<button class="artifact-card ${viewing?'selected':''}" data-open="${q.revision}" aria-pressed="${viewing}">
    <span class="artifact-icon">${icon('chart')}</span><span class="artifact-body"><b>${esc(q.quote_no)} · ${money(q.grand_total)}</b>
    <small>R${q.revision} · ${q.quoted_lines.length} quoted · ${q.hold_lines.length} held · ${esc(statusText(q.approval_status))}</small></span>
    <span class="artifact-action">${viewing?'Viewing':'Open ↗'}</span></button>`;
}
function reviewControls(flag, rfq) {
  const submit = (op, label) => `<button type="submit" class="btn" value="${op}">${esc(label)}</button>`;
  const field = (label, attrs) => `<label>${esc(label)} <input type="number" name="value" required ${attrs}></label>`;
  switch (flag.input_kind) {
    case 'quantity':
      return field('Buyer-confirmed quantity', 'min="1" step="1"') + submit('confirm_qty', 'Record quantity');
    case 'quantity_choice':
      return `<label>Buyer-confirmed quantity <select name="value" required><option value="">Choose quantity</option>${
        flag.quantity_choices.map(q => `<option value="${q}">${q.toLocaleString()} pcs</option>`).join('')
      }</select></label>` + submit('confirm_qty', 'Resolve conflict');
    case 'unit_price':
      return field('Engineering-confirmed list price (MYR/unit)', 'min="0" step="0.01"') + submit('record_price', 'Record price');
    case 'discount':
      return field('Flat discount (%)', 'min="0" max="100" step="any"') + submit('preview_discount', 'Preview impact')
        + submit('approve_discount', 'Record manager approval')
        + `<button class="btn" type="submit" value="decline_discount" formnovalidate>Record rejection of ${esc(rfq.requested_discount_pct)}%</button>`;
    default:
      return '';
  }
}
function approvals(version) {
  const q = version.quotation_result;
  if (!q.review_flags.length) return '';
  const items = q.review_flags.map(flag => {
    const controls = reviewControls(flag, version.canonical_rfq);
    return `<details class="review-item"><summary><b>${esc(flag.summary)}</b><small>${esc(flag.owner)}</small></summary>
      <p>${esc(flag.details)}</p><p>${esc(flag.recommended_action)}</p>
      ${controls ? `<form class="review-form" data-item="${esc(flag.review_id)}"><fieldset ${pending?'disabled':''}>${controls}</fieldset>
      <output aria-live="polite"></output></form>` : ''}</details>`;
  }).join('');
  return `<section class="approval-card"><strong>Open review items · ${q.review_flags.length}</strong>${items}</section>`;
}
function pills(events) {
  const names = {ingest_and_normalize:'normalizer', recall_memory:'memory', price_via_gateway:'gateway',
    draft_and_persist:'draft & persist', followup_price_via_gateway:'gateway', followup_persist:'memory'};
  return '<div class="pills">' + events.map(e => `<span class="tool" title="${esc(e.node)}">${icon('check')}${esc(names[e.node] || e.node)}</span>`).join('') + '</div>';
}
function userBubble(turn, version) {
  let {user, files} = turn;
  if (!files) {
    // Older history serialized the uploaded names at the end of the message.
    const sources = new Set(version?.canonical_rfq.sources_used || []);
    const lines = user.split('\n');
    files = [];
    while (lines.length && sources.has(lines.at(-1))) files.unshift(lines.pop());
    user = lines.join('\n');
  }
  const chips = files.map(name => `<span class="file-chip">${icon('file-lines')}<span>${esc(name)}</span></span>`).join('');
  return `<div class="msg user">${user ? '<span>' + esc(user) + '</span>' : ''}${chips ? '<div class="bubble-files">' + chips + '</div>' : ''}</div>`;
}
function renderThread() {
  const session = active(), empty = !session && !pending;
  $('thread').classList.toggle('is-empty', empty);
  $('home').hidden = !empty;
  $('turns').hidden = empty;
  $('title').textContent = latest() ? latest().quotation_result.rfq_id + ' · ' + latest().quotation_result.customer_name : 'Quotation Workbench';
  let html = '';
  for (const [index, turn] of (session?.turns || []).entries()) {
    const version = session.versions.find(v => v.quotation_result.revision === turn.revision);
    html += userBubble(turn, version);
    if (turn.error) {
      html += `<div class="failed-turn"><span role="alert">${esc(turn.error)}</span><button class="btn" data-restore="${index}">${turn.review ? 'Retry decision' : 'Restore draft'}</button></div>`;
      continue;
    }
    html += '<div class="msg ai"><div class="agent-heading"><span class="agent-icon">' + icon('layers') + '</span>Quotation Agent</div>';
    if (version) {
      const q = version.quotation_result;
      const events = q.execution_metadata.trace_events;
      html += pills(q.revision === 1 ? events : events.slice(-2));
    }
    html += '<p>' + esc(turn.reply) + '</p>';
    if (version) html += artifactCard(version.quotation_result) + (version === latest() ? approvals(version) : '');
    html += '</div>';
  }
  if (pending) html += userBubble(pending.turn) + '<div role="status">Preparing quotation response…</div>';
  $('turns').innerHTML = html;
  renderComposer();
  renderHistory();
}
function addFiles(files) {
  const names = new Set(attachments.map(f => f.name.toLowerCase()));
  for (const file of files) {
    if (!/\.(txt|xlsx|xlsm|pptx|pdf)$/i.test(file.name)) return notice('error', 'Unsupported RFQ file: ' + file.name);
    if (names.has(file.name.toLowerCase())) return notice('error', 'Duplicate filename: ' + file.name);
    names.add(file.name.toLowerCase());
  }
  attachments.push(...files);
  notice('error','');
  renderComposer();
}
function endPanel() {
  selected = null;
  panelEpoch++;
  preview = null;
  $('app').removeAttribute('data-artifact-open');
  $('app').removeAttribute('data-artifact-fullscreen');
  $('fullscreen').setAttribute('aria-pressed','false');
  panelNote('');
}
function switchSession(id) {
  pending?.controller.abort();
  pending = null;
  draftPreset = '';
  endPanel();
  state.current = id;
  attachments = [];
  parityResult = null;
  $('message').value = '';
  notice('error','');
  if (narrow.matches) $('app').setAttribute('data-sidebar-hidden','');
  syncSidebar();
  save();
  renderThread();
  $('thread').scrollTop = $('thread').scrollHeight;
  if (!id) $('message').focus();
}
function recordSession() {
  if (active()) return active();
  const session = {id:crypto.randomUUID?.() || String(Date.now()), versions:[], turns:[]};
  state.sessions.unshift(session);
  state.current = session.id;
  return session;
}
async function send(preset = draftPreset, decisionMessage = '', review = null) {
  if (pending || !config) return;
  const current = latest();
  const text = decisionMessage || $('message').value;
  const files = decisionMessage ? [] : attachments;
  if (!text.trim() && !preset && !files.length) return;
  const turn = {
    user:[text, preset && config.sample_presets[preset].label].filter(Boolean).join('\n'),
    files:[...(preset ? config.sample_presets[preset].files : []), ...files.map(f => f.name)]
  };
  const controller = new AbortController();
  pending = {turn, controller};
  if (!decisionMessage) {
    $('message').value = '';
    attachments = [];
    draftPreset = '';
  }
  notice('error','');
  renderThread();
  $('thread').scrollTop = $('thread').scrollHeight;
  try {
    const form = new FormData();
    for (const file of files) form.append('files', file);
    let path = 'quote', body = form;
    if (review) {
      path = 'review';
      body = {...current, execution_mode:mode, ...review};
    } else if (current) {
      const context = {...current, message:text, execution_mode:mode, policy:current.quotation_result.pricing_policy};
      if (files.length) {
        path = 'followup/files';
        form.set('context', JSON.stringify(context));
      } else {
        path = 'followup';
        body = context;
      }
    } else {
      form.set('sample_preset', preset);
      form.set('raw_email_text', text);
      form.set('execution_mode', mode);
      if (state.intakePolicy) form.set('policy_json', JSON.stringify(state.intakePolicy));
    }
    const data = await api(path, body, false, controller.signal);
    if (controller.signal.aborted) return;
    const session = recordSession(), q = data.quotation_result;
    const revised = !current || q.revision !== current.quotation_result.revision;
    if (revised) session.versions.push({canonical_rfq:data.canonical_rfq, quotation_result:q});
    else current.quotation_result = q;
    const reply = data.assistant_reply || `Generated ${q.quote_no} for ${money(q.grand_total)}. Quoted ${q.quoted_lines.length} of ${data.canonical_rfq.parts.length} parts, with ${q.hold_lines.length} on hold and ${q.review_flags.length} flags for review.`;
    session.turns.push({...turn, reply, revision:revised ? q.revision : null});
    save();
    if (selected !== null && revised) openPanel(q.revision, 'quotation');
  } catch (error) {
    if (controller.signal.aborted) return;
    const failed = {...turn, review, error:error.message, intake:!current, draft:text, preset, uploadNames:files.map(f => f.name)};
    recordSession().turns.push(failed);
    if (files.length) recoveryFiles.set(failed, files);
    save();
  } finally {
    if (!controller.signal.aborted) {
      pending = null;
      renderThread();
      $('thread').scrollTop = $('thread').scrollHeight;
    }
  }
}
function restoreDraft(turn) {
  if (turn.review) {
    if (turn.review.base_revision !== latest()?.quotation_result.revision) {
      return notice('error', 'This revision has changed. Open the current review item.');
    }
    return send('', turn.user, turn.review);
  }
  if (pending || $('message').value || attachments.length || draftPreset) {
    return notice('error', 'Finish or clear the current draft before restoring this turn.');
  }
  // A failed intake may now belong to a session that already has a successful quote.
  if (turn.intake && latest()) switchSession(null);
  $('message').value = turn.draft;
  draftPreset = turn.preset;
  attachments = [...(recoveryFiles.get(turn) || [])];
  notice('error', turn.uploadNames.length && !attachments.length ? 'Reattach these files: ' + turn.uploadNames.join(', ') : '');
  renderComposer();
  $('message').focus();
}
const list = items => '<ol>' + items.map(s => '<li>' + esc(s) + '</li>').join('') + '</ol>';
const kpi = (label, value, detail) => `<div class="card kpi"><span>${esc(label)}</span><b>${esc(value)}</b><small>${esc(detail)}</small></div>`;
const amount = n => n == null ? '—' : number.format(n);
function quotationView({quotation_result:q, canonical_rfq:rfq}) {
  const lines = [...q.quoted_lines, ...q.hold_lines].sort((a,b) => a.line_no-b.line_no);
  const tagTone = s => s === 'QUOTED' ? 'ok' : (s === 'CONFLICT_FLAGGED' ? 'warn' : 'bad');
  const rows = lines.map((l,i) => `<tr class="price-line" data-line="${i}">
    <td><div class="part-cell"><span class="line-no">${l.line_no}</span><button class="line-toggle" aria-expanded="false" aria-controls="trace-${i}"><span class="chev">›</span> ${esc(l.part_no)}</button><span class="mat-pill">${esc(l.material)}</span><span class="tag ${tagTone(l.status)}">${esc(statusText(l.status))}</span></div><div class="part-sub">${esc(l.description)}${l.machine_type ? ' · ' + esc(l.machine_type) : ''}</div></td>
    <td class="n">${esc(l.qty_display)}</td><td class="n">${amount(l.unit_cost)}</td>
    <td class="n">${l.line_total == null ? '—' : l.discount_pct+'%'}</td><td class="n">${amount(l.final_unit_price)}</td><td class="n"><b>${amount(l.line_total)}</b></td>
    </tr><tr class="trace-row" id="trace-${i}" hidden><td colspan="6"><strong>${esc(l.description)}</strong>${list(l.rule_trace)}</td></tr>`).join('');
  const first = q.quoted_lines[0];
  const approval = {PENDING_SALES_MANAGER:'Sales manager', PENDING_ENGINEERING:'Engineering', AUTO_APPROVED:'Approved'}[q.approval_status];
  const conflictLabel = rfq.conflicts.length + (rfq.conflicts.length === 1 ? ' conflict' : ' conflicts');
  return `<div class="kpis">${kpi('Quoted total · MYR',number.format(q.grand_total),q.hold_lines.length+' held lines excluded')}
    ${kpi('First line cost · MYR',amount(first?.unit_cost),q.pricing_policy.target_gross_margin*100+'% target GM')}
    ${kpi('Coverage',q.quoted_lines.length+' / '+rfq.parts.length,conflictLabel)}
    ${kpi('Approval',approval,q.review_flags.length+' review flags')}</div>
    <section class="card"><h3>Deterministic quotation breakdown</h3><p class="note">Select a part to inspect its pricing rules.</p>
    <div class="table-wrap"><table><thead><tr><th>Part, material &amp; status</th><th class="n">Qty</th><th class="n">Cost</th>
    <th class="n">Disc.</th><th class="n">Unit</th><th class="n">Total (MYR)</th></tr></thead><tbody>${rows}</tbody></table></div>
    <details><summary>Quote rules &amp; assumptions</summary>${list([...q.rule_trace,...q.assumptions])}</details></section>
    <section class="card"><h3>Hold lines · ${q.hold_lines.length}</h3>${q.hold_lines.map(l => `<div class="hold"><b>${esc(l.part_no)}</b> · ${esc(l.description)}<p>${esc(l.hold_reason)}</p></div>`).join('') || 'All lines quoted.'}</section>
    <section class="card" id="flags"><h3>Review flags · ${q.review_flags.length}</h3>${q.review_flags.map(f => `<details class="flag"><summary><small>${esc(f.severity)} · ${esc(f.category)} · ${esc(f.owner)}</small><br><b>${esc(f.summary)}</b></summary><p>${esc(f.details)}</p><p>${esc(f.recommended_action)}</p></details>`).join('') || 'No review flags.'}</section>
    <section class="card"><div class="card-head"><h3>Buyer reply email draft</h3><button class="btn" id="copy-email">${icon('copy')}Copy</button></div>${q.approval_status === 'PENDING_SALES_MANAGER' ? '<p class="note">Awaiting sales manager sign-off before dispatch.</p>' : ''}<pre class="email">${esc(q.reply_email_draft)}</pre>
    <button class="btn" id="email-file">Download draft</button></section>`;
}
const policyFields = [
  ['cnc_3axis_rate_myr_per_min','CNC 3-axis (MYR/min)'], ['cnc_5axis_rate_myr_per_min','CNC 5-axis (MYR/min)'],
  ['target_gross_margin','Target gross margin (%)'], ['high_value_approval_threshold_myr','Approval threshold (MYR)']
];
function materialRow(code, rate) {
  return `<div class="material-row"><input aria-label="Material code" value="${esc(code)}" required>
    <input aria-label="${esc(code || 'Material')} rate (MYR/kg)" type="number" min="0" step="any" value="${esc(rate)}" required>
    <button type="button" class="iconbtn" data-remove-material aria-label="Remove material">${icon('x')}</button></div>`;
}
function policyView(q, rates = q.pricing_policy) {
  const field = (label, attrs, n) => `<label>${esc(label)}<input type="number" min="0" step="any" ${attrs} value="${n}" required></label>`;
  return `<form class="card" id="policy-form"><h3>Pricing policy</h3><p class="note">Preview shop rates against ${esc(q.quote_no)}.</p>
    <div class="rate-labels"><span>Material</span><span>Rate (MYR/kg)</span></div>
    <div id="materials">${Object.entries(rates.material_prices_myr_per_kg).map(([code,rate]) => materialRow(code,rate)).join('')}</div>
    <button type="button" class="btn ghost" id="add-material">${icon('plus')}Add material</button>
    <div class="policy-fields">${policyFields.map(([key,label]) => field(label, 'name="'+key+'"'+(key==='target_gross_margin'?' max="99.999999"':''), key==='target_gross_margin'?rates[key]*100:rates[key])).join('')}</div>
    <div class="form-actions"><button class="btn primary" type="submit">Recalculate What-If</button>
    <button class="btn" type="submit" value="next">Use for next RFQ</button><button class="btn ghost" type="button" id="reset-rates">Reset rates</button></div></form>
    <div id="preview"></div>`;
}
function showPreview(q) {
  if (!$('preview') || !preview) return;
  const whatIf = preview.quotation_result, delta = whatIf.grand_total - q.grand_total;
  $('preview').innerHTML = `<section class="card"><h3>What-If comparison</h3><dl class="comparison">
    <dt>Baseline</dt><dd>${money(q.grand_total)}</dd><dt>What-If</dt><dd>${money(whatIf.grand_total)}</dd>
    <dt>Delta</dt><dd>${delta>0?'+':''}${money(delta)}</dd><dt>Approval</dt><dd>${esc(statusText(whatIf.approval_status))}</dd></dl></section>`;
}
function traceView(q) {
  const m = q.execution_metadata;
  const test = parityResult;
  return `<section class="card"><h3>Multi-format parity</h3><p class="note">Compare the email and Excel + PowerPoint samples under the same policy, dated 2 Nov 2026.</p>
    <button class="btn primary" id="parity">Run parity test</button>${test ? `<p><b>${test.passed?'Passed':'Mismatch'} · ${esc(test.mode)}</b></p>
    <dl><dt>Email only</dt><dd>${money(test.email_result.grand_total)}</dd><dt>Excel + PowerPoint</dt><dd>${money(test.docs_result.grand_total)}</dd></dl>` : ''}</section>
    <section class="card"><h3>Token &amp; cost telemetry</h3><dl>
    <dt>Execution mode</dt><dd>${esc(m.execution_mode)}</dd><dt>Model</dt><dd>${esc(m.model_id)}</dd>
    <dt>Input / output tokens</dt><dd>${m.usage_complete ? m.total_input_tokens + ' / ' + m.total_output_tokens : 'Not fully reported'}</dd>
    <dt>Estimated cost</dt><dd>${m.usage_complete ? 'USD ' + m.estimated_cost_usd.toFixed(6) : 'Unavailable — incomplete token usage'}</dd>
    <dt>Usage coverage</dt><dd>${m.usage_complete?'Complete':'Partial'}</dd></dl>
    <details><summary>Usage records</summary><pre>${esc(JSON.stringify(m.llm_usage,null,2))}</pre></details></section>
    <section class="card"><h3>Execution trace</h3>${m.trace_events.map(e => `<details class="trace-node"><summary><b>${esc(e.node)}</b> <small>${e.duration_ms==null?'':esc(e.duration_ms)+' ms'}</small></summary>
    <pre>${esc(JSON.stringify(e,null,2))}</pre></details>`).join('')}</section>`;
}
function openPanel(revision, page = 'quotation') {
  selected = revision;
  view = page;
  panelEpoch++;
  preview = null;
  panelNote('');
  $('app').setAttribute('data-artifact-open','');
  $('version').innerHTML = active().versions.map(({quotation_result:q}) => `<option value="${q.revision}">R${q.revision} · ${esc(q.quote_no)}</option>`).join('');
  $('version').value = revision;
  $('pdf').disabled = false;
  const version = artifact();
  document.querySelectorAll('[data-view]').forEach(b => b.setAttribute('aria-pressed', b.dataset.view===view));
  const content = $('panel-content'), q = version.quotation_result;
  content.innerHTML = view==='quotation' ? quotationView(version) : view==='policy' ? policyView(q) : traceView(q);
  content.scrollTop = 0;
  renderThread();
}
function closePanel() {
  const revision = selected;
  endPanel();
  renderThread();
  $('turns').querySelector('[data-open="'+revision+'"]')?.focus();
}
function download(blob, name) {
  const url = URL.createObjectURL(blob), a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function panelTask(button, fn) {
  const epoch = panelEpoch;
  button.disabled = true;
  panelNote('');
  try { await fn(() => epoch === panelEpoch); }
  catch (error) { if (epoch === panelEpoch) panelNote(error.message); }
  finally { if (epoch === panelEpoch) button.disabled = false; }
}
$('panel-content').addEventListener('submit', async e => {
  e.preventDefault();
  const form = e.target, version = artifact();
  const policy = structuredClone(version.quotation_result.pricing_policy);
  const rates = new Map();
  for (const row of form.querySelectorAll('.material-row')) {
    const [codeInput,rateInput] = row.querySelectorAll('input');
    const code = codeInput.value.toUpperCase().replace(/\s/g,'');
    if (!code || rates.has(code)) return panelNote('Enter a unique material code on every row.');
    rates.set(code,rateInput.valueAsNumber);
  }
  policy.material_prices_myr_per_kg = Object.fromEntries(rates);
  for (const [key] of policyFields) policy[key] = form.elements[key].valueAsNumber;
  policy.target_gross_margin /= 100;
  if (e.submitter?.value === 'next') {
    state.intakePolicy = {...policy, revision:1, approved_discount_pct:null, rejected_discount_pct:null, manual_unit_prices_myr:{}};
    save();
    panelNote('Shop rates saved for new quotations.');
    return;
  }
  await panelTask(e.submitter || form.querySelector('[type=submit]'), async current => {
    const result = await api('policy-reprice', {canonical_rfq:version.canonical_rfq, policy, execution_mode:mode});
    if (current()) { preview = result; showPreview(version.quotation_result); }
  });
});
$('panel-content').addEventListener('click', async e => {
  const row = e.target.closest('[data-line]'), button = e.target.closest('button'), q = artifact().quotation_result;
  if (row) {
    const trace = $('trace-'+row.dataset.line);
    trace.hidden = !trace.hidden;
    row.querySelector('button').setAttribute('aria-expanded', !trace.hidden);
  } else if (button?.id === 'parity') {
    const runMode = mode;
    await panelTask(button, async current => {
      const data = await api('parity',{execution_mode:runMode});
      if (current()) {
        parityResult = {...data,mode:runMode};
        $('panel-content').innerHTML = traceView(q);
      }
    });
  } else if (button?.id === 'add-material') {
    $('materials').insertAdjacentHTML('beforeend',materialRow('',''));
    $('materials').lastElementChild.querySelector('input').focus();
  } else if (button?.hasAttribute('data-remove-material')) {
    button.closest('.material-row').remove();
  } else if (button?.id === 'reset-rates') {
    panelEpoch++;
    preview = null;
    $('panel-content').innerHTML = policyView(q,config.default_policy);
    panelNote('');
  } else if (button?.id === 'copy-email') {
    await panelTask(button, async current => {
      try {
        await navigator.clipboard.writeText(q.reply_email_draft);
      } catch {
        if (!current()) return;
        const selection = window.getSelection(), range = document.createRange();
        range.selectNodeContents(document.querySelector('.email'));
        selection.removeAllRanges();
        selection.addRange(range);
        let copied = false;
        try { copied = document.execCommand?.('copy'); } catch { /* Browser denied legacy clipboard access. */ }
        if (!copied) return panelNote('Draft selected. Press Ctrl+C or ⌘C to copy.');
      }
      if (current()) panelNote('Buyer email draft copied.');
    });
  } else if (button?.id === 'email-file') download(new Blob([q.reply_email_draft],{type:'text/plain'}),q.quote_no+'-email.txt');
});
$('json').onclick = () => {
  const q = artifact().quotation_result;
  download(new Blob([JSON.stringify(q,null,2)],{type:'application/json'}), q.quote_no+'-review.json');
};
$('pdf').onclick = () => {
  const q = artifact().quotation_result;
  panelTask($('pdf'), async current => {
    const blob = await api('quote/pdf',{quotation_result:q},true);
    if (current()) download(blob,q.quote_no+'.pdf');
  });
};
$('version').onchange = e => openPanel(Number(e.target.value),view);
document.querySelector('.panel-tabs').onclick = e => {
  const button = e.target.closest('[data-view]');
  if (button && button.dataset.view !== view) openPanel(selected, button.dataset.view);
};
$('fullscreen').onclick = () => {
  const full = $('app').toggleAttribute('data-artifact-fullscreen');
  $('fullscreen').setAttribute('aria-pressed',full);
};
$('close').onclick = closePanel;
$('turns').oninput = e => {
  const form = e.target.closest('.review-form');
  if (form) form.querySelector('output').textContent = '';
};
$('turns').onsubmit = async e => {
  const form = e.target.closest('.review-form');
  if (!form) return;
  e.preventDefault();
  const current = latest(), q = current.quotation_result;
  const flag = q.review_flags.find(f => f.review_id === form.dataset.item);
  const operation = e.submitter.value;
  const value = operation === 'decline_discount' ? current.canonical_rfq.requested_discount_pct : Number(form.elements.value.value);
  const review = {base_revision:q.revision, review_id:flag.review_id, operation, value};
  if (operation === 'preview_discount') {
    const fieldset = form.querySelector('fieldset'), output = form.querySelector('output');
    fieldset.disabled = true;
    output.textContent = 'Calculating…';
    try {
      const {discount_preview:p} = await api('review', {...current, execution_mode:mode, ...review});
      const margin = n => n == null ? 'unavailable' : n.toFixed(1) + '%';
      output.textContent = `At ${value}%: ${money(p.standard_revenue_myr)} → ${money(p.requested_revenue_myr)}. Gross margin: ${margin(p.standard_gross_margin_pct)} → ${margin(p.requested_gross_margin_pct)}. R${q.revision} remains current.`;
    } catch (error) { output.textContent = error.message; }
    finally { fieldset.disabled = false; }
    return;
  }
  const labels = {
    confirm_qty:`Buyer confirmed ${flag.part_no} = ${value} pcs.`,
    record_price:`Engineering confirmed ${flag.part_no} at ${money(value)} per unit.`,
    approve_discount:`Sales Manager approved ${value}% discount.`,
    decline_discount:`Sales Manager declined the requested ${value}% discount.`
  };
  send('', labels[operation], review);
};
$('turns').onclick = e => {
  const button = e.target.closest('button');
  if (!button) return;
  if (button.hasAttribute('data-restore')) restoreDraft(active().turns[Number(button.dataset.restore)]);
  if (button.dataset.open || button.dataset.review) {
    openPanel(Number(button.dataset.open || button.dataset.review));
    if (button.dataset.review) $('flags').scrollIntoView({block:'start'});
    $('version').focus({preventScroll:true});
  }
};
$('new').onclick = () => switchSession(null);
function removeSessions(ids) {
  for (const session of state.sessions.filter(s => ids.has(s.id))) {
    session.turns.forEach(turn => recoveryFiles.delete(turn));
  }
  state.sessions = state.sessions.filter(s => !ids.has(s.id));
  if (ids.has(state.current)) switchSession(null);
  else { save(); renderHistory(); }
}
$('history').onclick = e => {
  const remove = e.target.closest('[data-delete]');
  if (remove) {
    removeSessions(new Set([remove.dataset.delete]));
    $('history').querySelector('.session')?.focus();
    return;
  }
  const button = e.target.closest('[data-session]');
  if (button && button.dataset.session !== state.current) switchSession(button.dataset.session);
};
$('clear-history').onclick = () => {
  if (confirm('Remove all sessions from this browser’s history?')) removeSessions(new Set(state.sessions.map(s => s.id)));
};
document.querySelectorAll('[data-dismiss]').forEach(button => {
  button.onclick = () => {
    notice(button.dataset.dismiss, '');
    $(button.dataset.dismiss === 'error' ? 'message' : 'version').focus();
  };
});
function syncSidebar() { $('sidebar-toggle').setAttribute('aria-expanded',!$('app').hasAttribute('data-sidebar-hidden')); }
$('sidebar-toggle').onclick = () => { $('app').toggleAttribute('data-sidebar-hidden'); syncSidebar(); };
narrow.onchange = () => { $('app').toggleAttribute('data-sidebar-hidden', narrow.matches); syncSidebar(); };
function popover(open) {
  $('popover').hidden = !open;
  $('runtime').setAttribute('aria-expanded',open);
}
$('runtime').onclick = () => popover($('popover').hidden);
document.addEventListener('click',e => { if (!e.target.closest('#popover,#runtime')) popover(false); });
$('mode').onchange = () => {
  mode = state.mode = $('mode').value;
  save();
  renderRuntime();
};
$('theme').onchange = () => {
  document.documentElement.dataset.theme = state.theme = $('theme').value;
  save();
  renderRuntime();
};
document.addEventListener('keydown',e => {
  if (e.key !== 'Escape') return;
  if (!$('popover').hidden) { popover(false); $('runtime').focus(); }
  else if ($('app').hasAttribute('data-artifact-fullscreen')) $('fullscreen').click();
  else if (selected !== null) closePanel();
  else if (narrow.matches) { $('app').setAttribute('data-sidebar-hidden',''); syncSidebar(); }
});
$('composer').onsubmit = e => { e.preventDefault(); send(); };
$('message').oninput = renderComposer;
$('message').onkeydown = e => {
  if (e.isComposing || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
  if (e.key === 'Enter') { e.preventDefault(); send(); }
  if ((e.key === 'Tab' || e.key === 'ArrowRight') && showHint()) {
    e.preventDefault(); e.target.value = suggestion(); renderComposer();
  }
};
$('dropzone').onclick = $('attach').onclick = () => $('files').click();
$('files').onchange = e => { addFiles([...e.target.files]); e.target.value = ''; };
$('attachments').onclick = e => {
  if (e.target.closest('[data-remove-preset]')) { draftPreset = ''; renderComposer(); }
  const chip = e.target.closest('[data-remove]');
  if (chip) { attachments.splice(Number(chip.dataset.remove),1); renderComposer(); }
};
for (const type of ['dragover','dragleave','drop']) {
  for (const zone of [$('dropzone'), $('composer')]) zone.addEventListener(type,e => {
    if (!Array.from(e.dataTransfer.types).includes('Files')) return;
    e.preventDefault();
    zone.classList.toggle('drag',type==='dragover');
    if (type==='drop') addFiles([...e.dataTransfer.files]);
  });
}
$('presets').onclick = e => {
  const button = e.target.closest('[data-preset]');
  if (button) send(button.dataset.preset);
};
async function init() {
  try {
    config = await api('config');
    mode = state.mode || config.execution_mode;
    renderRuntime();
    $('regions').innerHTML = [['Inference region',config.aws_region],['Data residency',config.data_residency_region],['Pi model',config.pi_model || 'Runtime default']]
      .map(([k,v]) => '<dt>'+esc(k)+'</dt><dd>'+esc(v)+'</dd>').join('');
    const symbols = {full:'layers',email:'mail',docs:'sheets'};
    $('presets').innerHTML = Object.entries(config.sample_presets).map(([key,p]) => `<button class="btn" data-preset="${esc(key)}" title="${esc(p.files.join(', '))}">${icon(symbols[key])}${esc(p.label)}</button>`).join('');
    renderThread();
    syncSidebar();
    $('thread').scrollTop = $('thread').scrollHeight;
  } catch (error) { notice('error',error.message); }
}
init();
