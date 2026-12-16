/* Execute real futures-journal.js against finite local CU & legacy doubles. No network or model. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class ClassList {
  constructor() { this.items = new Set(); }
  add(...names) { for (const n of names) this.items.add(n); }
  remove(...names) { for (const n of names) this.items.delete(n); }
}

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.textContent = '';
    this.className = '';
    this.classList = new ClassList();
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this.disabled = false;
    this.open = false;
    this.value = '';
    this.selectedIndex = 0;
  }
  setAttribute(k, v) {
    this.attributes[k] = String(v);
    if (k === 'id') this.id = String(v);
  }
  getAttribute(k) { return this.attributes[k]; }
  addEventListener(type, fn) {
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }
  append(...items) {
    for (const item of items) {
      if (item == null) continue;
      if (typeof item === 'string') {
        const span = new Element('#text');
        span.textContent = item;
        span.parent = this;
        this.children.push(span);
        continue;
      }
      if (item.parent) {
        item.parent.children = item.parent.children.filter(c => c !== item);
      }
      item.parent = this;
      this.children.push(item);
      if (this.tag === 'select' && item.tag === 'option') {
        if (this.children.filter(c => c.tag === 'option').length === 1) {
          this.value = item.value;
          this.selectedIndex = 0;
        }
      }
    }
  }
  after(...items) {
    if (!this.parent) return;
    const idx = this.parent.children.indexOf(this);
    for (let i = items.length - 1; i >= 0; i--) {
      const item = items[i];
      item.parent = this.parent;
      this.parent.children.splice(idx + 1, 0, item);
    }
  }
  replaceChildren(...items) {
    this.children = [];
    this.append(...items);
  }
  remove() {
    if (this.parent) {
      this.parent.children = this.parent.children.filter(c => c !== this);
      this.parent = null;
    }
  }
  get isConnected() {
    let cur = this;
    while (cur) {
      if (cur._root) return true;
      cur = cur.parent;
    }
    return false;
  }
  *walk() {
    yield this;
    for (const c of this.children) yield* c.walk();
  }
  _matches(sel) {
    if (sel.startsWith('#')) return this.id === sel.slice(1);
    if (sel.startsWith('.')) return this.className.split(/\s+/).includes(sel.slice(1));
    const attrIdx = sel.indexOf('[');
    if (attrIdx > 0) {
      const tag = sel.slice(0, attrIdx);
      const attrMatch = /^\[([^=\]]+)="([^"]*)"\]$/.exec(sel.slice(attrIdx));
      if (this.tag !== tag || !attrMatch) return false;
      return this.attributes[attrMatch[1]] === attrMatch[2];
    }
    return this.tag === sel;
  }
  querySelector(sel) {
    for (const node of this.walk()) {
      if (node !== this && node._matches(sel)) return node;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    for (const node of this.walk()) {
      if (node !== this && node._matches(sel)) out.push(node);
    }
    return out;
  }
  get text() {
    const parts = [];
    if (this.textContent) parts.push(this.textContent);
    for (const c of this.children) parts.push(c.text);
    return parts.join(' ');
  }
  focus() {}
  scrollIntoView() {}
}

function buildPanel(symbol, presets = []) {
  const panel = new Element('section');
  panel._root = true;
  panel.id = 'journal-study';
  panel.dataset = {symbol, presets: JSON.stringify(presets)};

  const head = new Element('div');
  head.className = 'journal-study-head';
  const headText = new Element('div');
  const h2 = new Element('h2'); h2.id = 'journal-heading'; h2.textContent = '判断跟踪账本';
  const meta = new Element('p'); meta.className = 'journal-study-meta';
  meta.textContent = '先核对资料，再选择一项可验证的判断。保存后，到期按原口径复盘。';
  headText.append(h2, meta);

  const session = new Element('select'); session.id = 'journal-session';
  const curOpt = new Element('option'); curOpt.value = 'current'; curOpt.textContent = '当前资料';
  session.append(curOpt);
  head.append(headText, session);

  const status = new Element('p'); status.id = 'journal-status';
  const analysis = new Element('div'); analysis.id = 'journal-analysis';
  const saved = new Element('details'); saved.id = 'journal-saved'; saved.open = false;
  const savedSummary = new Element('summary'); savedSummary.textContent = '我的判断与自动对账记录';
  const list = new Element('div'); list.id = 'journal-list';
  saved.append(savedSummary, list);

  const custom = new Element('details'); custom.id = 'journal-custom'; custom.className = 'journal-custom-lookup';
  const customSummary = new Element('summary'); customSummary.textContent = '自定义指标核对与回放查证';
  const form = new Element('form'); form.id = 'journal-form';
  const formLabel = new Element('label'); formLabel.setAttribute('for', 'journal-question');
  formLabel.textContent = '按预设规则核对单项指标';
  const input = new Element('input'); input.id = 'journal-question';
  const submit = new Element('button'); submit.id = 'journal-submit'; submit.textContent = '查证';
  form.append(formLabel, input, submit);
  const presetsWrap = new Element('div'); presetsWrap.id = 'journal-presets';
  custom.append(customSummary, form, presetsWrap);

  panel.append(head, status, analysis, saved, custom);
  return panel;
}

const tick = () => new Promise(r => setImmediate(r));

async function runCuJourney() {
  const panel = buildPanel('CU', [
    ['综合研究', '沪铜行情、技术、持仓、仓单、基差、月差和机构观点是否一致？'],
    ['基差与月差', '沪铜基差和月差能否相互印证？'],
    ['收盘与分位', 'CU 最新连续收盘价处于什么历史分位？'],
  ]);
  const calls = [];
  const queue = [];
  let redirects = 0;
  let currentUser = 'cu-tester';

  const context = vm.createContext({
    URL, URLSearchParams, Date, Intl, setTimeout, clearTimeout,
    performance: {now: () => 1000},
    document: {
      hidden: false,
      createElement: tag => new Element(tag),
      getElementById: id => id === 'journal-study' ? panel : null,
      addEventListener() {},
    },
    window: {
      addEventListener() {},
      confirm: () => true,
    },
    location: {replace: () => { redirects++; }},
    fetch: (url, options = {}) => new Promise(resolve => {
      calls.push({url, method: options.method || 'GET', headers: options.headers || {}, body: options.body ? JSON.parse(options.body) : null});
      queue.push(resolve);
    }),
  });

  vm.runInContext(fs.readFileSync('static/js/futures-journal.js', 'utf8'), context);
  const respond = (idx, status, payload) => queue[idx]({
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  });

  // 1. CU boot UI expectations: expanded custom box, CU copy, inline help rules, deduplicated presets
  assert.equal(calls.length, 0, 'collapsed saved details delays list load until opened');
  const custom = panel.querySelector('#journal-custom');
  assert.equal(custom.open, true);
  const order = panel.children.map(el => el.id);
  assert.deepEqual(order.filter(id => ['journal-custom','journal-analysis','journal-saved'].includes(id)),
    ['journal-custom','journal-analysis','journal-saved'], 'a new answer follows its question, above historical records');
  assert.equal(panel.querySelector('.journal-cu-help').open, false);
  assert.match(custom.querySelector('summary').textContent, /沪铜多维提问与联合判断查证/);
  assert.match(panel.querySelector('.journal-cu-help').text, /联合判断与核验规则.*不自动保存.*换月或口径变更不判输赢/);
  const presetBtns = panel.querySelector('#journal-presets').querySelectorAll('button');
  assert.deepEqual(presetBtns.map(b => b.textContent), ['综合研究', '基差与月差', '收盘与分位']);

  // 2. Click "综合研究" -> 7 sections (basis & spread distinct), conflicts, gaps, visible per-section evidence, zero basis + negative spread dual baseline
  presetBtns[0].listeners.click[0]();
  await tick();
  assert.equal(calls[0].url, '/api/me');
  respond(0, 200, {user: currentUser});
  await tick();
  assert.equal(calls[1].url, '/api/futures/CU/research');
  assert.equal(calls[1].method, 'POST');
  const cuDoc = {
    question: '沪铜行情、技术、持仓、仓单、基差、月差和机构观点是否一致？',
    as_of: '2026-12-09T18:00:00+08:00',
    headline: '沪铜 · 市场行情、技术面、持仓变化、仓单、期现基差、跨期月差、机构观点',
    explanation: '聚合摘要',
    analysis_id: 'a'.repeat(32),
    evidence: [
      {label: '期现基差', value: '现货 74000 减主力 CU2701 期价 74000，基差 +0 元/吨。', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '生意社', source_url: 'https://www.100ppi.com/sf/'}
    ],
    sections: [
      {key: 'price', label: '市场行情', status: 'available', text: '连续收盘 74000 元/吨。', data_date: '2026-12-09', unit: '元/吨', evidence: [{label: '市场行情', value: '连续收盘 74000 元/吨。', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '新浪财经', source_url: 'https://finance.sina.com.cn/futures/quotes/CU0.shtml'}]},
      {key: 'technical', label: '技术面', status: 'available', text: '多头趋势。EMA20 73800、EMA60 73600 元/吨。', data_date: '2026-12-09', unit: '元/吨', evidence: [{label: '技术面', value: 'EMA20 73800', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '新浪财经', source_url: 'https://finance.sina.com.cn/futures/quotes/CU0.shtml'}]},
      {key: 'positioning', label: '持仓变化', status: 'available', text: '连续持仓 68000 手。CU2701 持买前 10 名合计 903 手，持卖前 8 名合计 802 手。各列样本独立。', data_date: '2026-12-09', unit: '手', evidence: [{label: '会员排名', value: 'CU2701 持买 903 手', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '上海期货交易所', source_url: 'https://www.shfe.com.cn/rank'}]},
      {key: 'inventory', label: '仓单', status: 'available', text: '上期所铜仓单总计 1800 吨。', data_date: '2026-12-09', unit: '吨', evidence: [{label: '仓单', value: '1800 吨', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '上期所日报', source_url: 'https://www.shfe.com.cn/inv'}]},
      {key: 'basis', label: '期现基差', status: 'available', text: '现货 74000 减主力 CU2701 期价 74000，基差 +0 元/吨。', data_date: '2026-12-09', unit: '元/吨', evidence: [{label: '期现基差', value: '现货 74000 减主力 CU2701 期价 74000，基差 +0 元/吨。', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '生意社', source_url: 'https://www.100ppi.com/sf/'}]},
      {key: 'spread', label: '跨期月差', status: 'available', text: '有结算价的最远月 CU2705 73995 减最近月 CU2701 74000，结算月差 -5 元/吨。', data_date: '2026-12-09', unit: '元/吨', evidence: [{label: '跨期月差', value: '有结算价的最远月 CU2705 73995 减最近月 CU2701 74000，结算月差 -5 元/吨。', data_date: '2026-12-09', as_of: '2026-12-09T16:00:00+08:00', source_name: '上期所结算', source_url: 'https://www.shfe.com.cn/settle'}]},
      {key: 'institutions', label: '机构观点', status: 'unavailable', text: '缺少在有效期内可归属的机构观点。', data_date: null, unit: null, evidence: []},
    ],
    conflicts: ['基差和月差的近端强弱信号相反，现货对主力与远近月结算口径不同。'],
    gaps: ['持仓变化不能确认资金净流入或多空方向。', '机构观点 · 缺少在有效期内可归属的机构观点。'],
    choices: [
      {
        id: 'near_strength',
        label: '沪铜近端走强（基差与月差）',
        rule: '2026-12-14 上海时间 16:00 后核对当日数据。现货减 CU2701 基差须高于 0 元/吨，CU2705 减 CU2701 结算月差须低于 -5 元/吨。',
        baseline: {
          version: 'cu-basis-spread-v1',
          symbol: 'CU',
          metric: 'basis_spread',
          direction: 'near_strength',
          period: '2026-12-09',
          target: '2026-12-14',
          unit: '元/吨',
          value: 0,
          spread: -5,
          futures_contract: 'CU2701',
          near_contract: 'CU2701',
          far_contract: 'CU2705',
          proof: {
            basis: {source: {name: '生意社'}},
            spread: {source: {name: '上期所结算'}},
          },
        },
      },
    ],
  };
  respond(1, 200, cuDoc);
  await tick();

  const analysis = panel.querySelector('#journal-analysis');
  const sectionCards = analysis.querySelectorAll('.journal-section-card');
  assert.equal(sectionCards.length, 7);
  assert.match(analysis.querySelector('.journal-callout--conflict').text, /现货对主力与远近月结算口径不同/);
  assert.match(analysis.querySelector('.journal-callout--gap').text, /持仓变化不能确认资金净流入.*缺少在有效期内可归属的机构观点/);
  const basisCard = sectionCards.find(c => c.dataset.sectionKey === 'basis');
  const spreadCard = sectionCards.find(c => c.dataset.sectionKey === 'spread');
  const instCard = sectionCards.find(c => c.dataset.sectionKey === 'institutions');
  assert.match(basisCard.text, /CU2701.*生意社/s);
  assert.match(spreadCard.text, /CU2705 \/ CU2701.*上期所结算/s);
  assert.match(instCard.text, /上游缺项.*暂无可核验上游凭据/);

  // Zero basis and negative spread render cleanly without truthiness drop; no auto-save happened!
  const preview = analysis.querySelector('.journal-choice-preview');
  assert.match(preview.text, /基线一 · 期现基差.*0 元\/吨.*基线二 · 跨期月差.*-5 元\/吨/s);
  assert.match(preview.text, /失效与免判边界.*换月.*不判输赢/);
  assert.equal(calls.length, 2, 'research must never auto-POST /judgments');

  // 3. Explicit user save -> double-click guard + saved list opens + renders dual baseline
  const saveBtn = analysis.querySelector('.journal-study-primary');
  const savedItem = {
    id: 'b'.repeat(32),
    symbol: 'CU',
    session: 'current',
    as_of: cuDoc.as_of,
    saved_at: '2026-12-09T18:05:00+08:00',
    question: cuDoc.question,
    headline: cuDoc.headline,
    explanation: cuDoc.explanation,
    evidence: cuDoc.evidence,
    sections: cuDoc.sections,
    conflicts: cuDoc.conflicts,
    gaps: cuDoc.gaps,
    choice_id: 'near_strength',
    choice_label: '沪铜近端走强（基差与月差）',
    rule: cuDoc.choices[0].rule,
    baseline: cuDoc.choices[0].baseline,
  };
  saveBtn.listeners.click[0]();
  saveBtn.listeners.click[0](); // ignored while disabled
  assert.equal(calls.length, 3);
  assert.equal(calls[2].url, '/api/futures/CU/judgments');
  assert.deepEqual(calls[2].body, {analysis_id: 'a'.repeat(32), choice_id: 'near_strength'});
  respond(2, 200, savedItem);
  await tick();
  // Because saved was closed, open toggled to true -> triggered loadList -> /api/me + /api/futures/CU/judgments
  panel.querySelector('#journal-saved').listeners.toggle[0]();
  await tick();
  assert.equal(calls[3].url, '/api/me');
  respond(3, 200, {user: currentUser});
  await tick();
  assert.equal(calls[4].url, '/api/futures/CU/judgments?session=current&include_review=1');
  respond(4, 200, {items: [savedItem], next_cursor: null});
  await tick();

  const record = panel.querySelector('.journal-record');
  assert.match(record.text, /基线一 · 期现基差.*0 元\/吨.*基线二 · 跨期月差.*-5 元\/吨/s);
  assert.match(record.querySelector('details').text, /跨期月差.*持仓变化不能确认资金净流入/s);

  // 4. Review cycle: pending -> cu_contract_roll unverifiable (no auto-redirect)
  const reviewBtn = record.querySelector('.journal-study-actions').querySelectorAll('button')[0];
  reviewBtn.listeners.click[0]();
  await tick();
  assert.equal(calls[5].url, '/api/futures/CU/judgments/' + 'b'.repeat(32) + '/review');
  respond(5, 200, {status: 'pending', headline: '等待目标日双项凭据', explanation: '尚未核实 2026-12-14 同口径盘后基差和月差。', evidence: []});
  await tick();
  assert.match(record.querySelector('.journal-review').text, /等待目标日盘后披露/);
  assert.equal(reviewBtn.textContent, '检查下一期');

  reviewBtn.listeners.click[0]();
  await tick();
  respond(6, 200, {
    status: 'unverifiable',
    reason_code: 'cu_contract_roll',
    headline: '合约已变更',
    explanation: '2026-12-14 主力或远近月合约已变化，不跨合约判定。',
    evidence: [{label: '期现基差', value: 'CU2702 +40 元/吨', data_date: '2026-12-14', as_of: '2026-12-14T16:10:00+08:00', source_name: '生意社', source_url: 'https://www.100ppi.com/sf/'}],
  });
  await tick();
  const revBox = record.querySelector('.journal-review');
  assert.match(revBox.text, /合约换月免判.*原依据不可核验.*不跨合约判定.*CU2702/s);
  assert.equal(revBox.querySelector('details').open, true);
  assert.equal(reviewBtn.textContent, '查看待核说明');

  // 5. Missing-proof response with choices=[] renders explanation without save control or redirect
  panel.querySelector('#journal-question').value = '基差、月差缺数情况';
  panel.querySelector('#journal-form').onsubmit({preventDefault() {}});
  await tick();
  respond(7, 200, {user: currentUser});
  await tick();
  respond(8, 200, {
    question: '基差、月差缺数情况',
    as_of: '2026-12-09T13:00:00+08:00',
    headline: '沪铜 · 期现基差、跨期月差',
    explanation: '暂缺同日盘后凭据',
    analysis_id: null,
    sections: [
      {key: 'basis', label: '期现基差', status: 'unavailable', text: '合约或来源不一致。', data_date: '2026-12-09', unit: null, evidence: []},
    ],
    conflicts: ['基差 · 合约或来源不一致。'],
    gaps: ['联合判断需要同日盘后证据。'],
    choices: [],
    evidence: [],
  });
  await tick();
  assert.match(panel.querySelector('.journal-no-choice-note').text, /不自动保存、不跳转/);
  assert.equal(panel.querySelector('#journal-analysis').querySelector('.journal-study-primary'), null);

  // 6. Account change clears state cleanly
  currentUser = 'other-user';
  reviewBtn.disabled = false;
  panel.querySelector('#journal-question').value = '账户切换测试';
  panel.querySelector('#journal-form').onsubmit({preventDefault() {}});
  await tick();
  respond(9, 200, {user: 'other-user'});
  await tick();
  assert.match(panel.querySelector('#journal-status').textContent, /账号已切换/);
  assert.equal(panel.querySelector('#journal-analysis').children.length, 0);
  assert.equal(redirects, 0);
}

async function runLegacyCompat() {
  const panel = buildPanel('JM', [['近远月价差', '两份合约的价差怎么走？']]);
  panel.querySelector('#journal-saved').open = true;
  const calls = [];
  const queue = [];
  const context = vm.createContext({
    URL, URLSearchParams, Date, Intl, setTimeout, clearTimeout,
    performance: {now: () => 1000},
    document: {hidden: false, createElement: tag => new Element(tag), getElementById: id => id === 'journal-study' ? panel : null, addEventListener() {}},
    window: {addEventListener() {}, confirm: () => true},
    location: {replace() {}},
    fetch: (url, options = {}) => new Promise(resolve => { calls.push({url, options}); queue.push(resolve); }),
  });
  vm.runInContext(fs.readFileSync('static/js/futures-journal.js', 'utf8'), context);
  assert.equal(panel.querySelector('.journal-cu-help'), null, 'non-CU varieties do not mount CU help block');
  assert.equal(panel.querySelector('#journal-custom').open, false);
  await tick();
  queue[0]({ok: true, status: 200, json: async () => ({user: 'jm-user'})});
  await tick();
  queue[1]({ok: true, status: 200, json: async () => ({
    items: [{
      id: 'c'.repeat(32),
      symbol: 'JM',
      session: '2026-11-19',
      as_of: '2026-11-19T16:30:00+08:00',
      question: '两份焦煤合约的价差会扩大吗？',
      headline: '跟踪两份固定合约',
      explanation: '比较近月和远月收盘价之差。',
      evidence: [],
      choice_id: 'curve',
      choice_label: '近远月价差会扩大',
      rule: '按原合约口径验证',
      baseline: {period: '2026-11-19', target: '2026-11-20', value: 118.5, unit: '元/吨', legs: ['JM2701', 'JM2705']},
      auto_review: {status: 'unverifiable', headline: '原收盘基线待核', explanation: '缺少盘后采集时点', evidence: []},
    }],
    next_cursor: null,
  })});
  await tick();
  const record = panel.querySelector('.journal-record');
  assert.match(record.text, /118\.5 元\/吨.*JM2701 \/ JM2705.*历史基线待核/s);
}

(async () => {
  await runCuJourney();
  await runLegacyCompat();
  console.log('CU multi-question sections, dual baseline, invalidation review & legacy compat passed');
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
