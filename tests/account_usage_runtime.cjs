'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/app.radar.js'), 'utf8');
function region(from, to) {
  const begin = source.indexOf(from);
  const end = source.indexOf(to, begin);
  assert(begin >= 0 && end > begin);
  return source.slice(begin, end);
}
const script = region('function esc(str)', 'function navigateToPrism') +
  region('function accountName()', 'function ensureDialogs()') +
  region('var umState =', 'var PRISM_GLOSSARY =');

async function exercise(futures) {
  const body = {}, requests = [];
  const badge = {textContent: 'sample'};
  const nodes = {userModelDialogBody: body, userModelDialog: {open:true}, futuresUserBadge: futures && badge};
  const win = futures ? {PrismFuturesCopilot: {setModel(model) { this.model = model; }}} : {App:{user:'sample'}};
  const sandbox = {
    window: win, document: {getElementById: id => nodes[id]},
    toast() {}, setFuturesAccountMenuOpen() {},
    fetch(url, opts) {
      assert.equal(url, '/api/user/model-settings');
      assert.equal(opts.headers['X-Prism-Account'], 'sample');
      return new Promise((resolve, reject) => requests.push({resolve, reject, opts}));
    }
  };
  vm.runInNewContext(script, sandbox);
  const ui = win.PrismUserModel;
  function answer(req, model, status=200, username='sample') {
    const row = {calls:1, cost_usd:0, input_tokens:0, output_tokens:0, unknown_calls:0};
    req.resolve({status, ok: status===200, json: async () => ({
      username, effective_model:model, available_models:[{id:model}], preferred_model:model,
      quota:{daily_calls_used:1, daily_calls_limit:null, platform_daily_calls_limit:1,
        monthly_budget_usd:10, monthly_held_calls:3, monthly_in_flight_calls:1, monthly_pending_calls:2,
        monthly_held_usd:model === 'recent' ? 0.42 : null,
        monthly_hold_reason:model === 'recent' ? 'usage_pending' : 'rate_unavailable'},
      usage:{as_of:'2026-12-15T17:00:00+08:00',month:row,
             today:{...row, cost_usd:null, unknown_calls:1}},
      team_usage:model === 'recent' ? {status:'available', current:{}} : {status:'unavailable'}
    })});
  }
  const open = ui.open();
  answer(requests.shift(), '', 503);
  await open;
  assert.match(body.innerHTML, /重新读取/);
  assert.doesNotMatch(body.innerHTML, /正在读取/);
  const old = ui.refresh(), older = requests.shift();
  const recent = ui.refresh();
  answer(requests.shift(), 'recent');
  await recent;
  answer(older, 'outdated');
  await old;
  assert.match(body.innerHTML, /recent/);
  assert.match(body.innerHTML, /月预算 \$10 · 已预留 \$0\.42 · 进行中 1 笔 · 待核销 2 笔/);
  assert.match(body.innerHTML, /估算 \$0 · 0 token/);
  assert.match(body.innerHTML, /待计量 · 1 笔未核清/);
  assert.match(body.innerHTML, /团队顾问用量暂不可达/);
  assert.doesNotMatch(body.innerHTML + ui.settingsStatus(), /outdated|1 \/ 1|NaN|undefined/);
  const offline = ui.refresh();
  requests.shift().reject(new Error('offline'));
  await offline;
  assert.match(body.innerHTML, /上次数据/);
  assert.match(body.innerHTML, /recent/);
  const before = ui.refresh(), late = requests.shift();
  const saving = ui.selectModel('saved'), put = requests.shift();
  assert.equal(put.opts.method, 'PUT');
  await ui.refresh();
  assert.equal(requests.length, 0);
  answer(put, 'saved');
  await saving;
  answer(late, 'beforeSave');
  await before;
  assert.doesNotMatch(body.innerHTML, /beforeSave|上次数据/);
  assert.match(ui.settingsStatus(), /saved/);
  assert.match(body.innerHTML, /费率待核，暂停新增请求/);
  assert.doesNotMatch(body.innerHTML, /已预留/);
  assert.equal((win.App || win.PrismFuturesCopilot).model, 'saved');
  const changed = ui.refresh();
  answer(requests.shift(), 'private', 200, 'other');
  await changed;
  assert.doesNotMatch(body.innerHTML + ui.settingsStatus(), /private|saved/);
  assert.match(body.innerHTML, /登录状态已变化/);
}
Promise.all([exercise(false), exercise(true)]).then(() => console.log('Account usage runtime OK (both workspaces)'));
