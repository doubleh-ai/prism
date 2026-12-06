const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const tick = () => new Promise(setImmediate);
const response = data => ({ok: true, json: async () => data});

function button(filter, active = false) {
  const classes = new Set(active ? ['active'] : []);
  return {
    getAttribute: key => key === 'data-lhb-flt' ? filter : null,
    classList: {
      contains: name => classes.has(name),
      toggle(name, enabled) {
        if (enabled) classes.add(name);
        else classes.delete(name);
      }
    }
  };
}

function environment() {
  const filters = [button('all', true), button('net_sell')];
  const search = {value: ''};
  const body = {innerHTML: '', querySelectorAll: () => []};
  const requests = [];
  const paints = [];
  const root = {
    set innerHTML(html) { paints.push(html); },
    querySelector(selector) {
      return {'.lhb-table tbody': body, '#lhbSearchInput': search}[selector] ?? null;
    },
    querySelectorAll: selector => selector === '[data-lhb-flt]' ? filters : []
  };
  let now = Date.parse('2026-12-07T16:00:00+08:00');
  const ctx = {
    App: {api: url => new Promise(resolve => requests.push({url, resolve}))},
    Date: {now: () => now},
    document: {getElementById: id => id === 'lhbPanelInner' ? root : null}
  };
  ctx.window = ctx;
  vm.runInNewContext(fs.readFileSync('static/js/app.lhb.js', 'utf8'), ctx);
  return {
    board: ctx.PrismLhb, requests, paints, filters, search, body,
    expire() { now += 5 * 60 * 1000; }
  };
}

async function main() {
  const {board, requests, paints, filters, search, body, expire} = environment();
  const ashare = {
    trade_date: '2026-12-07',
    items: [
      {ticker: '000001', name: '平安银行', reasons: [], change_pct: -1, turnover_pct: 1, net_amt: -20000},
      {ticker: '600519', name: '贵州茅台', reasons: [], change_pct: 1, turnover_pct: 1, net_amt: 20000}
    ],
    summary: {headline: 'A 股盘后数据', total_stocks: 2}
  };
  board.open('ashare');
  assert.match(paints.at(-1), /正在汇总/);
  assert.equal(requests[0].url, '/api/lhb/ashare');
  requests[0].resolve(response(ashare));
  await tick();
  assert.match(paints.at(-1), /A 股盘后数据/);
  assert.match(paints.at(-1), /lhb-kpi-ribbon/);

  const initialPaints = paints.length;
  filters[1].onclick();
  assert.equal(filters[0].classList.contains('active'), false);
  assert.equal(filters[1].classList.contains('active'), true);
  assert.match(body.innerHTML, /平安银行/);
  assert.doesNotMatch(body.innerHTML, /贵州茅台/);
  search.value = '贵州';
  search.oninput();
  assert.match(body.innerHTML, /暂无上榜个股/);
  filters[0].onclick();
  assert.match(body.innerHTML, /贵州茅台/);
  assert.doesNotMatch(body.innerHTML, /平安银行/);
  assert.equal(paints.length, initialPaints, 'filtering and typing must preserve the workspace header and KPIs');

  const prefetch = requests.find(request => request.url === '/api/lhb/futures?bg=1');
  assert(prefetch);
  const futures = {data_as_of: '2026-12-07', summary: {headline: '期货盘后数据'}};
  prefetch.resolve(response(futures));
  await tick();
  const freshRequests = requests.length;
  board.open('futures');
  assert.match(paints.at(-1), /期货盘后数据/);
  assert.doesNotMatch(paints.at(-1), /正在读取/);
  board.open('ashare');
  assert.match(paints.at(-1), /A 股盘后数据/);
  assert.doesNotMatch(paints.at(-1), /正在汇总/);
  assert.equal(requests.length, freshRequests, 'reopening a fresh board must reuse its snapshot');

  expire();
  board.open('ashare');
  assert.match(paints.at(-1), /A 股盘后数据/);
  assert.equal(requests.at(-1).url, '/api/lhb/ashare');
  const staleAsharePaints = paints.length;
  requests.at(-1).resolve(response(ashare));
  await tick();
  assert.equal(paints.length, staleAsharePaints, 'an unchanged background response must preserve the rendered board');

  board.open('futures');
  assert.match(paints.at(-1), /期货盘后数据/);
  await tick();
  assert.equal(requests.at(-1).url, '/api/lhb/futures?bg=1');
  const staleFuturesPaints = paints.length;
  requests.at(-1).resolve({ok: false});
  await tick();
  assert.equal(paints.length, staleFuturesPaints, 'a stale refresh failure must preserve the cached board');
  board.open('futures');
  await tick();
  requests.at(-1).resolve(response({...futures, summary: {headline: '已更新期货盘后数据'}}));
  await tick();
  assert.match(paints.at(-1), /已更新期货盘后数据/);
  console.log('lhb_frontend_runtime: passed');
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
