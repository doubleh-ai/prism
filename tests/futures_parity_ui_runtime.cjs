/* Verify DOU-94 4-state parity rendering, stale refresh, zero preservation and reverse global cards. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = ''; this.attributes = {};
    this.classList = {add() {}, remove() {}}; this.listeners = {};
  }
  focus() {}
  getContext() { return null; }
  createTHead() { const el = new Element('thead'); this.append(el); return el; }
  createTBody() { const el = new Element('tbody'); this.append(el); return el; }
  insertRow() { const el = new Element('tr'); this.append(el); return el; }
  insertCell() { const el = new Element('td'); this.append(el); return el; }
  append(...children) {
    for (const child of children) {
      if (child instanceof Element) {
        if (child.parent) child.parent.children = child.parent.children.filter(e => e !== child);
        child.parent = this;
      }
      this.children.push(child);
    }
  }
  prepend(child) {
    this.append(child); this.children.pop(); this.children.unshift(child);
  }
  after(child) {
    this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, child);
    child.parent = this.parent;
  }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  get text() {
    return [this.textContent, ...this.children.map(c => typeof c === 'string' ? c : c.text)]
      .filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
  }
  *walk() {
    yield this;
    for (const c of this.children) if (c instanceof Element) yield* c.walk();
  }
}

function loadFutures(search, fetchImpl) {
  const root = new Element('div');
  const ids = {
    'futures-content': root,
    'futures-status': new Element('p'),
    'futures-retry': new Element('button'),
    'futures-title': new Element('h2'),
    'futures-meta': new Element('p'),
    'futures-search': Object.assign(new Element('input'), {value: ''}),
  };
  const document = {
    title: '',
    hidden: false,
    createElement: tag => new Element(tag),
    getElementById: id => [...root.walk()].find(e => e.id === id) || (ids[id] ??= new Element('div')),
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const scope = vm.createContext({
    URL, URLSearchParams, Date, Intl, setTimeout, clearTimeout, document,
    localStorage: {getItem: () => null, setItem() {}},
    location: {search},
    fetch: fetchImpl || (async () => ({ok: true, status: 200, json: async () => ({})})),
  });
  vm.runInContext(fs.readFileSync('static/js/futures.js', 'utf8'), scope);
  return {scope, root};
}

async function run() {
  // 1. Forward CU card: comparable CAD + reference_only ZSD (never emits 实时沪伦比 or 26.67).
  {
    const {scope} = loadFutures('?symbol=CU');
    const sec = scope.renderGlobalLinkageCard({
      status: 'collected',
      usdcnh: 7.1,
      fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15', quote_time: '15:00:00'},
      items: [
        {
          code: 'CAD', name: 'LME 伦铜', exchange: 'LME', price: 10000, quote_unit: '美元/吨',
          data_as_of: '2026-12-15', quote_time: '15:00:00', domestic_as_of: '2026-12-15',
          comparison_status: 'comparable',
          parity: {rmb_equiv: 80230, rmb_unit: '元/吨(含税)', shfe_lme_ratio: 8, note: '同日沪伦比 8（按13%税率简化折算的参考比值 8.02，未计运费、升贴水与港杂）'},
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/CAD.shtml'},
        },
        {
          code: 'ZSD', name: 'LME 伦锌', exchange: 'LME', price: 3000, quote_unit: '美元/吨',
          data_as_of: '2026-12-15', quote_time: '15:00:00', domestic_as_of: '2026-12-15',
          comparison_status: 'reference_only', reason: '关联参照，不计算内外盘比价', parity: null,
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/ZSD.shtml'},
        },
      ],
      cross_spreads: [],
    });
    const text = sec.text;
    assert.match(text, /同日可比/);
    assert.match(text, /产业链关联参照/);
    assert.match(text, /关联参照，不计算内外盘比价/);
    assert.match(text, /同日沪伦比 8/);
    assert.doesNotMatch(text, /实时沪伦比|进口窗口|26\.67/);
  }

  // 2. Partial/stale linkage stays visible, keeps +0.00 spread, surfaces unavailability reason + AG taxed anchor.
  {
    const {scope} = loadFutures('?symbol=SC');
    const sec = scope.renderGlobalLinkageCard({
      status: 'partial',
      usdcnh: 7.1,
      fx: {status: 'stale', reason: '离岸汇率缓存超过 60 秒'},
      items: [
        {
          code: 'CL', name: 'NYMEX WTI 原油', exchange: 'NYMEX', price: 70, quote_unit: '美元/桶',
          data_as_of: '2026-12-15', quote_time: '15:00:00', domestic_as_of: '2026-12-15',
          comparison_status: 'comparable',
          parity: {rmb_equiv: 497, rmb_unit: '元/桶', spread: 0, spread_anchor: 497, note: '按离岸汇率 7.1 折算裸桶价约 497.0 元/桶，国内 SC 较外盘持平 0.00 元/桶'},
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/CL.shtml'},
        },
        {
          code: 'OIL', name: 'ICE 布伦特原油', exchange: 'ICE', price: 70, quote_unit: '美元/桶',
          data_as_of: '2026-12-14', quote_time: '15:00:00', domestic_as_of: '2026-12-15',
          comparison_status: 'unavailable', reason: '国内日线缺失或与外盘日期不一致', parity: null,
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/OIL.shtml'},
        },
      ],
      cross_spreads: [
        {label: 'Brent − WTI 跨大西洋原油价差', value: '+0.00 美元/桶', legs: [{code: 'OIL', data_as_of: '2026-12-15'}, {code: 'CL', data_as_of: '2026-12-15'}]},
      ],
    });
    assert.ok(sec);
    const text = sec.text;
    assert.match(text, /部分可用/);
    assert.match(text, /离岸汇率：离岸汇率缓存超过 60 秒/);
    assert.match(text, /比价待核/);
    assert.match(text, /国内日线缺失或与外盘日期不一致/);
    assert.match(text, /\+0\.00 美元\/桶/);

    const agSec = scope.renderGlobalLinkageCard({
      status: 'collected',
      usdcnh: 7.1,
      fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15', quote_time: '15:00:00'},
      items: [
        {
          code: 'SI', name: 'COMEX 纽约银', exchange: 'COMEX', price: 32, quote_unit: '美元/盎司',
          data_as_of: '2026-12-15', quote_time: '15:00:00', domestic_as_of: '2026-12-15',
          comparison_status: 'comparable',
          parity: {rmb_equiv: 7300, rmb_unit: '元/千克', spread: 0, spread_anchor: 8249, note: '折合不含税 7300 元/kg，沪银较含税锚+0.0 元/kg'},
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/SI.shtml'},
        },
      ],
      cross_spreads: [],
    });
    assert.match(agSec.text, /对比基准锚 8249 元\/千克/);
  }

  // 3. Reverse /futures?global=ZSD and NG show peer reference_only + zero unrelated cross_spreads.
  {
    for (const [code, peers] of [
      ['ZSD', [{symbol: 'CU', name: '沪铜', close: 80000, quote_unit: '元/吨', domestic_as_of: '2026-12-15', comparison_status: 'reference_only', reason: '关联参照，不计算内外盘比价', parity_note: ''}]],
      ['NG', []],
    ]) {
      const {scope, root} = loadFutures('?global=' + code);
      scope.renderGlobalCard({
        is_global: true, code, symbol: 'HF_' + code, name: code, exchange: 'LME', exchange_name: 'LME',
        comparison_status: 'unavailable', reason: '关联参照',
        fx: {status: 'collected', price: 7.1, data_as_of: '2026-12-15'}, usdcnh: 7.1,
        market: {status: 'collected', data_as_of: '2026-12-15', source: {name: 'src'}, values: {series_symbol: 'LME:' + code, close: 3000, quote_unit: '美元/吨', bars: []}},
        technicals: {status: 'unavailable', reason: '无'},
        cross_spreads: [],
        domestic_peers: peers,
      });
      const text = root.text;
      assert.doesNotMatch(text, /Brent − WTI|金银比|美铜 − LME|实时盘口/);
      if (code === 'ZSD') {
        assert.match(text, /产业链关联参照/);
        assert.match(text, /关联参照，不计算内外盘比价/);
      }
    }
  }

  // 4. Stale quote_preview on universe overview triggers background /api/futures/global/quotes?bg=1 refresh.
  {
    const urls = [];
    const {scope, root} = loadFutures('', async url => {
      urls.push(url);
      return {
        ok: true, status: 200,
        json: async () => ({
          benchmarks: [{
            code: 'CAD', symbol: 'HF_CAD', name: 'LME 伦铜', exchange: 'LME', exchange_name: 'LME',
            quote_unit: '美元/吨', domestic_symbols: ['CU'],
            quote_preview: {status: 'collected', stale: false, comparison_status: 'conversion_only', close: 10050, data_as_of: '2026-12-15', rmb_equiv: 80631, rmb_unit: '元/吨(含税)'},
          }],
        }),
      };
    });
    scope.renderUniverse({
      products: [{symbol: 'CU', name: '沪铜', exchange: 'SHFE', exchange_name: '上期所', archetype: 'base_metals', archetype_label: '基本金属'}],
      global_benchmarks: [{
        code: 'CAD', symbol: 'HF_CAD', name: 'LME 伦铜', exchange: 'LME', exchange_name: 'LME',
        quote_unit: '美元/吨', domestic_symbols: ['CU'],
        quote_preview: {status: 'stale', stale: true, comparison_status: 'unavailable', reason: '仅有历史日线', close: 9900, data_as_of: '2026-12-14', rmb_equiv: null, rmb_unit: ''},
      }],
    });
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(urls.includes('/api/futures/global/quotes?bg=1'), urls);
    assert.match(root.text, /折约 80631 元\/吨\(含税\)/);
  }

  // 5. DOU-94 supplement: span_label, split percentiles_as_of vs data_as_of, genuine 0%, 19-bar empty threshold, missing/clock-only dates.
  {
    // 5a. Overview + Linkage: 20-bar span_label + prior percentiles_as_of + genuine 0% + clock-only AO->AHD + stale missing percentiles_as_of.
    const {scope, root} = loadFutures('?symbol=CU');
    scope.renderUniverse({
      products: [{symbol: 'CU', name: '沪铜', exchange: 'SHFE', exchange_name: '上期所', archetype: 'base_metals', archetype_label: '基本金属'}],
      global_benchmarks: [
        {
          code: 'CAD', symbol: 'HF_CAD', name: 'LME 伦铜', exchange: 'LME', exchange_name: 'LME',
          quote_unit: '美元/吨', domestic_symbols: ['CU'],
          quote_preview: {
            status: 'collected', stale: false, comparison_status: 'comparable', close: 10000,
            data_as_of: '2026-12-15', quote_time: '15:00:00',
            pct_5y: 0, percentiles_as_of: '2025-12-15', span_label: '近20交易日',
            rmb_equiv: 80230, rmb_unit: '元/吨(含税)',
            fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15', quote_time: '15:00:00'},
          },
        },
        {
          code: 'ZSD', symbol: 'HF_ZSD', name: 'LME 伦锌', exchange: 'LME', exchange_name: 'LME',
          quote_unit: '美元/吨', domestic_symbols: ['CU'],
          quote_preview: {
            status: 'collected', stale: false, comparison_status: 'reference_only', close: 3000,
            data_as_of: '2026-12-15', pct_5y: 87, percentiles_as_of: null, span_label: '近20交易日',
            fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15', quote_time: '15:00:00'},
          },
        },
      ],
    });
    const ovText = root.text;
    assert.match(ovText, /近20交易日 0%分位/);
    assert.match(ovText, /分位截止 2025-12-15/);
    assert.match(ovText, /分位日期待核/);
    assert.doesNotMatch(ovText, /87%分位/);
    assert.doesNotMatch(ovText, /LME:CAD[\s\S]*近5年 \d+%分位/);

    const linkSec = scope.renderGlobalLinkageCard({
      status: 'partial',
      usdcnh: 7.1,
      fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15', quote_time: '15:00:00'},
      items: [
        {
          code: 'CAD', name: 'LME 伦铜', exchange: 'LME', price: 10000, quote_unit: '美元/吨',
          data_as_of: '2026-12-15', quote_time: '15:00:00', domestic_as_of: '2026-12-15',
          pct_5y: 0, percentiles_as_of: '2025-12-15', span_label: '近20交易日',
          comparison_status: 'comparable',
          parity: {rmb_equiv: 80230, rmb_unit: '元/吨(含税)', shfe_lme_ratio: 8, note: '同日沪伦比 8'},
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/CAD.shtml'},
        },
        {
          code: 'AHD', name: 'LME 伦铝', exchange: 'LME', price: 2500, quote_unit: '美元/吨',
          data_as_of: null, quote_time: '15:02:00', domestic_as_of: '2026-12-15',
          pct_5y: 87, percentiles_as_of: null, span_label: null,
          comparison_status: 'unavailable', reason: '来源日期缺失、无效或在未来', parity: null,
          source: {name: '新浪财经全球期货', url: 'https://finance.sina.com.cn/futures/quotes/AHD.shtml'},
        },
      ],
      cross_spreads: [],
    });
    const linkText = linkSec.text;
    assert.match(linkText, /近20交易日 0%分位 · 截止 2025-12-15/);
    assert.match(linkText, /分位截止 2025-12-15/);
    assert.match(linkText, /分位日期待核/);
    assert.match(linkText, /外盘 日期待核（仅报价时刻 15:02:00）/);
    assert.doesNotMatch(linkText, /87%分位|近5年/);

    // 5b. Global card: genuine 0% on 20 bars with split quote/percentile dates, vs 19-bar insufficient sample.
    const {scope: gScope, root: gRoot} = loadFutures('?global=CAD');
    gScope.renderGlobalCard({
      is_global: true, code: 'CAD', symbol: 'HF_CAD', name: 'LME 伦铜', exchange: 'LME', exchange_name: 'LME',
      comparison_status: 'comparable', fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15', quote_time: '15:00:00'}, usdcnh: 7.1,
      live_quote: {data_as_of: '2026-12-15', quote_time: '15:00:00'},
      percentiles: {close_pct_5y: 0, data_as_of: '2025-12-15', span_label: '近20交易日'},
      market: {status: 'collected', data_as_of: '2026-12-15', source: {name: 'src'}, values: {series_symbol: 'LME:CAD', close: 10000, quote_unit: '美元/吨', quote_time: '15:00:00', bars: []}},
      technicals: {status: 'unavailable', reason: '无'},
      cross_spreads: [], domestic_peers: [],
    });
    assert.match(gRoot.text, /近20交易日外盘价格历史分位/);
    assert.match(gRoot.text, /0% 近20交易日低位/);
    assert.match(gRoot.text, /0% 分位/);
    assert.match(gRoot.text, /分位样本截止 2025-12-15/);
    assert.doesNotMatch(gRoot.text, /近 5 年|五年低位/);

    const {scope: s19Scope, root: s19Root} = loadFutures('?global=NG');
    const bars19 = Array.from({length: 19}, (_, i) => ({date: '2026-11-' + String(i + 1).padStart(2, '0'), close: 3 + i * 0.01}));
    s19Scope.renderGlobalCard({
      is_global: true, code: 'NG', symbol: 'HF_NG', name: 'NYMEX 天然气', exchange: 'NYMEX', exchange_name: 'NYMEX',
      comparison_status: 'reference_only', fx: {status: 'collected', rate: 7.1, data_as_of: '2026-12-15'}, usdcnh: 7.1,
      live_quote: {data_as_of: '', quote_time: '15:02:00'},
      percentiles: {},
      market: {status: 'stale', data_as_of: '', source: {name: 'src'}, values: {series_symbol: 'NYMEX:NG', close: 3.2, quote_unit: '美元/百万英热', quote_time: '15:02:00', bars: bars19}},
      technicals: {status: 'unavailable', reason: '无'},
      cross_spreads: [], domestic_peers: [],
    });
    assert.match(s19Root.text, /历史日线仅 19 交易日（不足 20 日门槛），暂不计算历史分位/);
    assert.match(s19Root.text, /日期待核（仅报价时刻 15:02:00）/);
  }

  console.log('futures_parity_ui_runtime: passed (5 scenarios)');
}

run().catch(err => { console.error(err); process.exit(1); });
