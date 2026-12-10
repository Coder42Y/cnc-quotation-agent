// Run with node --test tests/web_workbench_dom.cjs in an environment with jsdom available.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');

const assets = path.join(__dirname, '../src/quotation_agent/static');
const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
const script = fs.readFileSync(path.join(assets, 'app.js'), 'utf8');
const key = 'quotation-workbench.v1';
const tick = () => new Promise(resolve => setImmediate(resolve));
const config = {execution_mode:'local', sample_presets:{email:{label:'Email only', files:['sample.txt']}}};
function quote(id, revision = 1) {
  return {
    canonical_rfq:{parts:[], conflicts:[], sources_used:[]},
    quotation_result:{
      rfq_id:id, quote_no:id, customer_name:'Buyer', revision, grand_total:10, approval_status:'AUTO_APPROVED',
      quoted_lines:[], hold_lines:[], review_flags:[], rule_trace:[], assumptions:[], reply_email_draft:'Buyer draft',
      execution_metadata:{trace_events:[]}, pricing_policy:{target_gross_margin:0.25}
    }
  };
}
async function workbench(t, saved) {
  const dom = new JSDOM(html, {url:'https://workbench.test', runScripts:'outside-only'});
  t.after(() => dom.window.close());
  const w = dom.window, d = w.document, requests = [];
  if (saved) w.localStorage.setItem(key, saved);
  w.matchMedia = query => ({matches:query.includes('prefers-color-scheme')});
  w.fetch = (url, options) => {
    if (url === '/api/config') return Promise.resolve(Response.json(config));
    // Intentionally deliver responses even after abort to exercise the commit guard.
    return new Promise((resolve, reject) => requests.push({
      url, options, reject,
      respond: async (body, status = 200) => { resolve(Response.json(body, {status})); await tick(); }
    }));
  };
  w.eval(script);
  await tick();
  const el = selector => { const node = d.querySelector(selector); assert.ok(node, selector); return node; };
  const input = value => { el('#message').value = value; el('#message').dispatchEvent(new w.Event('input')); };
  const click = selector => el(selector).click();
  const attach = name => {
    const file = new w.File(['file bytes'], name);
    Object.defineProperty(el('#files'), 'files', {configurable:true, value:[file]});
    el('#files').dispatchEvent(new w.Event('change'));
    return file;
  };
  return {w, d, el, input, click, attach, requests, saved:() => w.localStorage.getItem(key)};
}

test('submit clears synchronously, keeps filenames through persistence and protects the next draft', async t => {
  const ui = await workbench(t);
  const {w, el, input, click, attach, requests} = ui;
  assert.equal(w.document.documentElement.dataset.theme, 'dark');
  Object.defineProperty(el('#message'), 'scrollHeight', {value:320});
  input('\n');
  assert.ok(el('.ghost-overlay').hidden);
  input('first\nsecond');
  assert.equal(el('#message').style.height, '160px');
  const file = attach('spec <rev>.pdf');
  click('.send');
  assert.equal(requests.length, 1);
  assert.equal(el('#message').value, '');
  assert.equal(el('#message').style.height, '');
  assert.equal(el('#attachments').children.length, 0);
  assert.ok(el('.ghost-overlay').hidden);
  assert.ok(el('#tab-hint').hidden);
  assert.equal(el('.msg.user .file-chip').textContent, file.name);
  assert.equal(requests[0].options.body.get('files'), file);
  assert.equal(requests[0].options.body.get('raw_email_text'), 'first\nsecond');
  input('next draft');
  await requests[0].respond(quote('ONE'));
  assert.equal(el('#message').value, 'next draft');
  assert.equal(el('.msg.user .file-chip').textContent, file.name);
  const reopened = await workbench(t, ui.saved());
  assert.equal(reopened.el('.msg.user .file-chip').textContent, file.name);
  el('#theme').value = 'light';
  el('#theme').dispatchEvent(new w.Event('change'));
  assert.equal((await workbench(t, ui.saved())).d.documentElement.dataset.theme,'light');
});

test('failed upload stays in thread and restores original bytes, including file-only follow-ups', async t => {
  const ui = await workbench(t);
  const {el, input, click, attach, requests} = ui;
  click('[data-preset=email]');
  await requests[0].respond(quote('ONE'));
  const file = attach('scan.pdf');
  assert.ok(el('.ghost-overlay').hidden);
  click('.send');
  assert.equal(requests[1].url, '/api/followup/files');
  assert.equal(JSON.parse(requests[1].options.body.get('context')).quotation_result.rfq_id, 'ONE');
  await requests[1].respond({detail:'scan.pdf: no readable part table.'}, 422);
  assert.match(el('.failed-turn').textContent, /no readable part table/);
  input('keep this new draft');
  click('[data-restore]');
  assert.equal(el('#message').value, 'keep this new draft');
  assert.equal(el('#error').hidden, false);
  click('[data-dismiss=error]');
  assert.ok(el('#error').hidden);
  input('');
  click('[data-restore]');
  assert.match(el('#attachments').textContent, /scan.pdf/);
  click('.send');
  assert.equal(requests[2].options.body.get('files'), file);
  await requests[2].respond(quote('ONE', 2));
  assert.deepEqual([...ui.d.querySelectorAll('.msg.user .file-chip')].map(b=>b.textContent), ['sample.txt','scan.pdf','scan.pdf']);
  const reopened = await workbench(t,ui.saved());
  reopened.click('[data-restore]');
  assert.match(reopened.el('#error').textContent, /Reattach.*scan.pdf/);
});

test('failed first turn restores both buyer text and selected sample', async t => {
  const {el, input, click, requests} = await workbench(t);
  input('Please quote these');
  click('[data-preset=email]');
  requests[0].reject(new TypeError('Offline'));
  await tick();
  assert.match(el('.failed-turn').textContent, /Offline/);
  assert.equal(el('#message').value, '');
  click('[data-restore]');
  assert.equal(el('#message').value, 'Please quote these');
  assert.match(el('#attachments').textContent, /Email only/);
  click('.send');
  assert.equal(requests[1].options.body.get('sample_preset'), 'email');
  await requests[1].respond(quote('ONE'));
});

test('new quote, switch and removal invalidate late success, error and finally handlers', async t => {
  const {w,d,el,input,click,requests,saved} = await workbench(t);
  input('abandoned'); click('.send'); click('#new');
  assert.ok(requests[0].options.signal.aborted);
  input('current'); click('.send');
  await requests[0].respond(quote('STALE'));
  assert.match(el('#progress').textContent,/Working/);
  assert.equal(d.querySelectorAll('.session').length,0);
  await requests[1].respond(quote('ONE'));
  click('#new'); input('new pending'); click('.send'); click('.session');
  assert.ok(requests[2].options.signal.aborted);
  requests[2].reject(new Error('late failure'));
  await tick();
  assert.equal(d.querySelector('.failed-turn'),null);
  assert.match(el('#title').textContent,/ONE/);
  click('#new'); input('second'); click('.send');
  await requests[3].respond(quote('TWO'));
  input('amend'); click('.send');
  click('[data-delete]');
  assert.ok(requests[4].options.signal.aborted);
  await requests[4].respond(quote('TWO',2));
  assert.equal(JSON.parse(saved()).sessions.length,1);
  assert.doesNotMatch(el('#history').textContent,/TWO/);
  w.confirm = () => false; click('#clear-history');
  assert.equal(d.querySelectorAll('.session').length,1);
  w.confirm = () => true; click('#clear-history');
  assert.deepEqual(JSON.parse(saved()).sessions,[]);
});

test('clipboard rejection selects the draft, banner dismisses and stale PDF does not download', async t => {
  const {w,d,el,input,click,requests} = await workbench(t);
  input('RFQ'); click('.send'); await requests[0].respond(quote('ONE'));
  click('[data-open]');
  Object.defineProperty(w.navigator,'clipboard',{value:{writeText:async()=>{throw new Error('No permission');}}});
  click('#copy-email'); await tick();
  assert.match(el('#panel-status').textContent,/Press Ctrl\+C/);
  assert.equal(w.getSelection().toString(),'Buyer draft');
  click('[data-dismiss=panel-status]');
  assert.ok(el('#panel-status').hidden);
  let copied = false;
  d.execCommand = command => { copied = command === 'copy'; return copied; };
  click('#copy-email'); await tick();
  assert.ok(copied);
  assert.match(el('#panel-status').textContent,/draft copied/);
  let downloaded = false;
  w.URL.createObjectURL = () => { downloaded = true; return 'blob:test'; };
  click('#pdf'); click('#new');
  await requests[1].respond({});
  assert.equal(downloaded,false);
});

test('quantity decisions require operator input and carry the selected item and revision', async t => {
  const {el, click, requests, d} = await workbench(t);
  click('[data-preset=email]');
  const base = quote('SHOP');
  base.quotation_result.review_flags.push({
    review_id:'MISSING_QTY:AX7:', category:'MISSING_QTY', input_kind:'quantity', part_no:'AX7',
    summary:'AX7 quantity missing', owner:'Buyer', details:'Quantity pending', recommended_action:'Ask buyer.'
  });
  await requests[0].respond(base);
  const field = el('.review-form input');
  assert.equal(field.value, '');
  click('.review-form button');
  assert.equal(requests.length, 1);
  field.value = '237';
  click('.review-form button');
  assert.equal(requests[1].url, '/api/review');
  const body = JSON.parse(requests[1].options.body);
  assert.deepEqual([body.review_id,body.operation,body.value,body.base_revision], ['MISSING_QTY:AX7:','confirm_qty',237,1]);
  await requests[1].respond({...quote('SHOP', 2), assistant_reply:'AX7 qty — → 237'});
  assert.equal(d.querySelector('.review-form'),null);
  assert.match(el('#turns').textContent,/AX7 qty — → 237/);
});
