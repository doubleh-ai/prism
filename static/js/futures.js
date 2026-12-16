'use strict';

const $ = id => document.getElementById(id);
const root = $('futures-content');
const status = $('futures-status');
const retry = $('futures-retry');
const _searchParams = new URLSearchParams(location.search);
const symbol = _searchParams.get('symbol')?.trim().toUpperCase();
const globalSymbol = !symbol ? _searchParams.get('global')?.trim().toUpperCase() : null;
const stateLabels = {
  collected: '有数据', partial: '部分可用', unknown: '待核验', unavailable: '不可用',
  recent: '近期', stale: '较早',
};
const fieldLabels = {
  open: '开盘', high: '最高', low: '最低', close: '收盘', settlement: '结算价',
  volume: '成交量（手）', open_interest: '持仓量（手）',
  listed_expiry_date: '最后交易日', delivery_start: '交割开始', delivery_end: '交割结束',
  upper_limit_pct: '涨停（%）', lower_limit_pct: '跌停（%）',
  spec_long_margin_pct: '投机多头保证金（%）', spec_short_margin_pct: '投机空头保证金（%）',
};

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value != null) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function productLink(code) {
  return '/futures?symbol=' + encodeURIComponent(code);
}

function globalProductLink(code) {
  return '/futures?global=' + encodeURIComponent(code);
}

function formatSignedPct(val) {
  if (typeof val !== 'number' || !Number.isFinite(val)) return null;
  return (val > 0 ? '+' : '') + val.toFixed(2) + '%';
}

function pctZone(pct) {
  if (typeof pct !== 'number' || !Number.isFinite(pct)) return 'mid';
  if (pct >= 75) return 'high';
  if (pct <= 25) return 'low';
  return 'mid';
}

function computeEma(values, span) {
  if (!values.length) return [];
  const alpha = 2 / (span + 1);
  const out = [values[0]];
  for (let i = 1; i < values.length; i += 1) {
    out.push(values[i] * alpha + out[i - 1] * (1 - alpha));
  }
  return out;
}

function renderMarketRadar(radar, quantProvider) {
  if (!radar) return null;
  const highs = radar.high_extremes || [];
  const lows = radar.low_extremes || [];
  const margins = radar.margin_extremes || [];
  const rolls = radar.roll_alerts || [];
  const rec = radar.reconciled_summary || {};
  const hasSignals = highs.length || lows.length || margins.length || rolls.length || rec.total_auto_reconciled > 0;
  const wrap = node('section', null, 'futures-radar');
  wrap.setAttribute('aria-label', '全市场极值与自动对账雷达');
  const head = node('div', null, 'futures-radar-head');
  const titleWrap = node('div', null, 'futures-radar-title');
  titleWrap.append(
    node('h2', '全市场异动与对账雷达'),
    node('span', radar.observed_products
      ? '已核验 ' + radar.observed_products + (radar.total_products ? ' / ' + radar.total_products : '') + ' 个活跃品种连续序列'
      : '正在按序建立历史分位与跨品种利润缓存', 'futures-meta')
  );
  head.append(titleWrap);
  const badges = node('div', null, 'futures-radar-badges');
  if (rec.total_auto_reconciled > 0) {
    const recBadge = node('span', '自动对账 ' + rec.total_auto_reconciled + ' 条（支持 ' + (rec.supported_count || 0) + '）', 'futures-pill');
    recBadge.setAttribute('data-tone', 'accent');
    badges.append(recBadge);
  }
  if (quantProvider?.configured) {
    const qBadge = node('span', 'Tushare Pro 量化增强已就绪', 'futures-pill');
    qBadge.setAttribute('data-tone', 'accent');
    badges.append(qBadge);
  }
  head.append(badges);
  wrap.append(head);

  if (!hasSignals) {
    return wrap;
  }

  const grid = node('div', null, 'futures-radar-grid');
  const addBucket = (title, tone, items, renderItem) => {
    if (!items.length) return;
    const card = node('div', null, 'futures-radar-bucket');
    card.setAttribute('data-tone', tone);
    card.append(node('h3', title));
    const list = node('div', null, 'futures-radar-pills');
    for (const item of items) list.append(renderItem(item));
    card.append(list);
    grid.append(card);
  };

  addBucket('历史高位拥挤区（≥82%分位）', 'high', highs, item => {
    const a = node('a', item.name + ' ' + item.symbol + ' · ' + Math.round(item.pct_5y) + '%', 'futures-radar-chip');
    a.href = productLink(item.symbol);
    a.title = item.span_label + ' ' + item.pct_5y + '% 分位 · 收盘 ' + item.close + '（' + item.data_as_of + '）';
    return a;
  });

  addBucket('历史低位安全垫（≤18%分位）', 'low', lows, item => {
    const a = node('a', item.name + ' ' + item.symbol + ' · ' + Math.round(item.pct_5y) + '%', 'futures-radar-chip');
    a.href = productLink(item.symbol);
    a.title = item.span_label + ' ' + item.pct_5y + '% 分位 · 收盘 ' + item.close + '（' + item.data_as_of + '）';
    return a;
  });

  addBucket('产业链利润/比价极值', 'margin', margins, item => {
    const a = node('a', item.name + ' · ' + Math.round(item.pct) + '%分位', 'futures-radar-chip');
    a.href = productLink(item.primary_symbol);
    a.title = item.current + ' ' + item.unit + ' · ' + item.hint + '（' + item.data_as_of + '）';
    return a;
  });

  addBucket('连续序列换月跳空提醒', 'warn', rolls, item => {
    const a = node('a', item.name + ' ' + item.symbol + ' · 疑似换月', 'futures-radar-chip');
    a.href = productLink(item.symbol);
    a.title = item.notice;
    return a;
  });

  wrap.append(grid);
  return wrap;
}

// Compare only observations from one trading day. Stale, unpriced and rollover rows
// never enter the count as flat observations.
function futuresBreadth(products) {
  const samples = (Array.isArray(products) ? products : []).map(item => item.quote_preview).filter(q =>
    q && !q.stale && /^\d{4}-\d{2}-\d{2}$/.test(q.data_as_of || '') && Number.isFinite(q.change_pct));
  const day = samples.reduce((d, q) => q.data_as_of > d ? q.data_as_of : d, '');
  const rows = samples.filter(q => q.data_as_of === day && !(q.roll_on_observation_day ?? q.roll_event_detected));
  return {
    day,
    total: rows.length,
    up: rows.filter(q => q.change_pct > 0).length,
    down: rows.filter(q => q.change_pct < 0).length,
  };
}

function renderMarketBalance(products) {
  const {day, total, up, down} = futuresBreadth(products);
  const flat = Math.max(0, total - up - down);
  const tape = node('section', null, 'futures-breadth-tape');
  tape.setAttribute('aria-label', '境内涨跌分布');
  const titleWrap = node('div', null, 'futures-breadth-tape__title');
  titleWrap.append(
    node('span', '境内同日涨跌分布', 'futures-breadth-tape__kicker'),
    node('strong', day || '暂无可比日线')
  );
  tape.append(titleWrap);
  if (!total) {
    tape.classList.add('is-empty');
    return tape;
  }
  const trackWrap = node('div', null, 'futures-breadth-tape__track-wrap');
  const counts = node('div', null, 'futures-breadth-tape__counts');
  const bar = node('div', null, 'futures-breadth-tape__bar');
  bar.setAttribute('aria-hidden', 'true');
  for (const [seg, label, n] of [['up', '上涨', up], ['flat', '平盘', flat], ['down', '下跌', down]]) {
    const item = node('span', label);
    item.setAttribute('data-tone', seg);
    item.append(node('strong', String(n)));
    counts.append(item);
    const fill = node('i');
    fill.setAttribute('data-seg', seg);
    fill.style.flexGrow = String(n);
    bar.append(fill);
  }
  trackWrap.append(counts, bar);
  const scope = node('div', null, 'futures-breadth-tape__scope');
  scope.title = '仅统计最新观察日有涨跌幅、未过期且当日无换月事件的境内活跃品种';
  scope.append(node('span', '可比品种'), node('strong', total + ' / ' + products.length));
  tape.append(trackWrap, scope);
  return tape;
}

let selectedVenue = 'all';
let selectedIndustry = 'all';

function renderUniverse(data) {
  const overview = node('div', null, 'futures-overview');
  const globals = Array.isArray(data.global_benchmarks) ? data.global_benchmarks : [];
  overview.append(renderMarketBalance(data.products));

  const filterDeck = node('div', null, 'futures-filter-deck');
  const venueBar = node('div', null, 'futures-venue-tabs');
  venueBar.setAttribute('role', 'group');
  venueBar.setAttribute('aria-label', '市场范围');
  const venueBtns = [];
  for (const [key, label, count] of [
    ['all', '全部市场', data.products.length + globals.length],
    ['domestic', '境内', data.products.length],
    ['global', '外盘', globals.length],
  ]) {
    const btn = node('button', label);
    btn.type = 'button';
    btn.append(node('span', String(count)));
    btn.setAttribute('aria-pressed', key === selectedVenue ? 'true' : 'false');
    btn.addEventListener('click', () => {
      selectedVenue = key;
      for (const b of venueBtns) b.setAttribute('aria-pressed', b === btn ? 'true' : 'false');
      draw();
    });
    venueBtns.push(btn);
    venueBar.append(btn);
  }
  filterDeck.append(venueBar);

  if (Array.isArray(data.archetypes) && data.archetypes.length) {
    const filterBar = node('div', null, 'futures-archetype-bar');
    filterBar.setAttribute('role', 'toolbar');
    filterBar.setAttribute('aria-label', '按定价原型筛选品种');
    const allItems = [{key: 'all', label: '全部分类 (' + (data.products.length + globals.length) + ')'}, ...data.archetypes];
    const buttons = [];
    for (const item of allItems) {
      const btn = node('button', item.label, 'futures-archetype-chip');
      btn.type = 'button';
      btn.setAttribute('aria-pressed', item.key === selectedIndustry ? 'true' : 'false');
      btn.addEventListener('click', () => {
        selectedIndustry = item.key;
        for (const b of buttons) b.setAttribute('aria-pressed', b === btn ? 'true' : 'false');
        draw();
      });
      buttons.push(btn);
      filterBar.append(btn);
    }
    filterDeck.append(filterBar);
  }
  overview.append(filterDeck);

  const radarEl = renderMarketRadar(data.radar, data.quant_provider);
  if (radarEl) overview.append(radarEl);

  const stateKey = node('div', null, 'futures-state-key');
  stateKey.append(
    node('span', '分位条：近5年收盘分位', 'futures-key-item'),
    node('span', '同期：历年同月日季节性分位（新品种显示年内）', 'futures-key-item'),
    node('span', '持仓：近5年总持仓拥挤分位', 'futures-key-item'),
    node('span', '右侧短签：基差升贴水 / 仓单去累库 / 历史极值触发时亮起', 'futures-key-item')
  );
  const groups = node('div', null, 'futures-groups');
  overview.append(stateKey, groups);

  function draw() {
    const term = $('futures-search').value.trim().toUpperCase();
    const products = data.products.filter(product => {
      if (selectedVenue === 'global') return false;
      if (selectedIndustry !== 'all' && product.archetype !== selectedIndustry) return false;
      return [product.name, product.symbol, product.exchange, product.exchange_name, product.archetype_label || '']
        .join(' ').toUpperCase().includes(term);
    });
    const exchanges = new Map();
    for (const product of products) {
      const key = product.exchange_name || product.exchange;
      if (!exchanges.has(key)) exchanges.set(key, []);
      exchanges.get(key).push(product);
    }
    const sections = [];
    let globalSection = null;
    const rawGlobals = Array.isArray(data.global_benchmarks) ? data.global_benchmarks : [];
    const filteredGlobals = rawGlobals.filter(gb => {
      if (selectedVenue === 'domestic') return false;
      if (selectedIndustry !== 'all' && gb.archetype !== selectedIndustry) return false;
      return [gb.name, gb.code, gb.symbol, gb.exchange, gb.exchange_name, gb.archetype_label || '', (gb.domestic_symbols || []).join(' ')]
        .join(' ').toUpperCase().includes(term);
    });
    if (filteredGlobals.length) {
      const gSection = node('section', null, 'futures-group futures-global-group');
      const gHeading = node('div', null, 'futures-group-heading');
      gHeading.append(
        node('h2', '全球外盘基准合约（NYMEX · ICE · COMEX · LME · CBOT）'),
        node('span', String(filteredGlobals.length), 'futures-group-count')
      );
      const gGrid = node('div', null, 'futures-grid');
      for (const gb of filteredGlobals) {
        const link = node('a', null, 'futures-tile futures-global-tile');
        link.href = globalProductLink(gb.code);
        const identity = node('div', null, 'futures-tile-heading');
        const nameBox = node('div', null, 'futures-tile-identity');
        nameBox.append(
          node('h3', gb.name),
          node('p', gb.exchange + ':' + gb.code + ' · ' + gb.quote_unit, 'futures-meta')
        );
        const arrow = node('span', '↗', 'futures-tile-arrow');
        arrow.setAttribute('aria-hidden', 'true');
        identity.append(nameBox, arrow);
        link.append(identity);

        const qp = gb.quote_preview;
        if (qp && qp.close != null) {
          const quoteRow = node('div', null, 'futures-tile-quote');
          quoteRow.append(node('strong', String(qp.close)));
          const chgTxt = formatSignedPct(qp.change_pct);
          if (chgTxt) {
            const chg = node('span', chgTxt, 'futures-tile-chg');
            chg.setAttribute('data-dir', qp.change_pct > 0 ? 'up' : qp.change_pct < 0 ? 'down' : 'flat');
            quoteRow.append(chg);
          }
          link.append(quoteRow);
          if (typeof qp.pct_5y === 'number' && Number.isFinite(qp.pct_5y)) {
            const mini = node('div', null, 'futures-tile-pct');
            const barTrack = node('span', null, 'futures-tile-pct-track');
            const barFill = node('i');
            barFill.setAttribute('data-zone', pctZone(qp.pct_5y));
            barFill.setAttribute('style', 'width:' + (qp.pct_5y === 0 ? 0 : Math.max(4, Math.min(100, qp.pct_5y))) + '%');
            barTrack.append(barFill);
            const spanTxt = qp.span_label || '历史';
            if (isIsoDay(qp.percentiles_as_of)) {
              mini.append(barTrack, node('em', spanTxt + ' ' + formatPctReading(qp.pct_5y) + '%分位'));
              link.append(mini);
            } else {
              const warnP = node('span', '分位日期待核', 'futures-tile-tag');
              warnP.setAttribute('data-tone', 'warn');
              link.append(warnP);
            }
          }
          const foot = node('div', null, 'futures-tile-foot');
          const qDateTxt = formatQuoteTimestamp(qp.data_as_of, qp.quote_time);
          const pctCutNote = (isIsoDay(qp.percentiles_as_of) && qp.percentiles_as_of !== qp.data_as_of)
            ? ('分位截止 ' + qp.percentiles_as_of)
            : '';
          let parityStr = [qDateTxt, pctCutNote].filter(Boolean).join(' · ');
          if (qp.rmb_equiv != null) {
            parityStr = ['折约 ' + qp.rmb_equiv + ' ' + qp.rmb_unit, qDateTxt, pctCutNote].filter(Boolean).join(' · ');
          } else if (qp.comparison_status === 'reference_only') {
            parityStr = [qDateTxt, '关联参照', pctCutNote].filter(Boolean).join(' · ');
          } else if (qp.reason) {
            parityStr = [qDateTxt, qp.reason, pctCutNote].filter(Boolean).join(' · ');
          }
          foot.append(node('span', parityStr, 'futures-tile-metrics'));
          if (Array.isArray(gb.domestic_symbols) && gb.domestic_symbols.length) {
            const domBadge = node('span', '联动 ' + gb.domestic_symbols.slice(0, 2).join('/'), 'futures-tile-tag');
            domBadge.setAttribute('data-tone', 'neutral');
            foot.append(domBadge);
          }
          link.append(foot);
        } else {
          const foot = node('div', null, 'futures-tile-foot');
          foot.append(node('span', '外盘报价待核', 'futures-tile-metrics'));
          if (Array.isArray(gb.domestic_symbols) && gb.domestic_symbols.length) {
            const domBadge = node('span', '联动 ' + gb.domestic_symbols.slice(0, 2).join('/'), 'futures-tile-tag');
            domBadge.setAttribute('data-tone', 'neutral');
            foot.append(domBadge);
          }
          link.append(foot);
        }
        gGrid.append(link);
      }
      gSection.append(gHeading, gGrid);
      globalSection = gSection;
    }
    for (const [exchange, items] of exchanges) {
      const section = node('section', null, 'futures-group');
      const heading = node('div', null, 'futures-group-heading');
      heading.append(node('h2', exchange), node('span', String(items.length), 'futures-group-count'));
      const grid = node('div', null, 'futures-grid');
      for (const product of items) {
        const link = node('a', null, 'futures-tile');
        link.href = productLink(product.symbol);
        const identity = node('div', null, 'futures-tile-heading');
        const name = node('div', null, 'futures-tile-identity');
        const metaText = product.archetype_label ? product.symbol + ' · ' + product.archetype_label : product.symbol;
        name.append(node('h3', product.name), node('p', metaText, 'futures-meta'));
        const arrow = node('span', '↗', 'futures-tile-arrow');
        arrow.setAttribute('aria-hidden', 'true');
        identity.append(name, arrow);
        link.append(identity);

        const ariaParts = [product.name, product.symbol];
        if (product.quote_preview && product.quote_preview.close != null) {
          const qp = product.quote_preview;
          const quoteRow = node('div', null, 'futures-tile-quote');
          quoteRow.append(node('strong', String(qp.close)));
          const chgTxt = formatSignedPct(qp.change_pct);
          if (chgTxt) {
            const chg = node('span', chgTxt, 'futures-tile-chg');
            chg.setAttribute('data-dir', qp.change_pct > 0 ? 'up' : qp.change_pct < 0 ? 'down' : 'flat');
            quoteRow.append(chg);
            ariaParts.push('最新 ' + qp.close + ' (' + chgTxt + ')');
          }
          link.append(quoteRow);
          if (typeof qp.pct_5y === 'number' && Number.isFinite(qp.pct_5y)) {
            const mini = node('div', null, 'futures-tile-pct');
            const barTrack = node('span', null, 'futures-tile-pct-track');
            const barFill = node('i');
            barFill.setAttribute('data-zone', pctZone(qp.pct_5y));
            barFill.setAttribute('style', 'width:' + Math.max(4, Math.min(100, qp.pct_5y)) + '%');
            barTrack.append(barFill);
            mini.append(barTrack, node('em', Math.round(qp.pct_5y) + '%分位'));
            link.append(mini);
          }

          const foot = node('div', null, 'futures-tile-foot');
          const metricParts = [];
          if (typeof qp.seasonal_pct === 'number' && Number.isFinite(qp.seasonal_pct)) {
            metricParts.push('同期 ' + Math.round(qp.seasonal_pct) + '%');
          } else if (typeof qp.pct_1y === 'number' && Number.isFinite(qp.pct_1y)) {
            metricParts.push('年内 ' + Math.round(qp.pct_1y) + '%');
          }
          if (typeof qp.oi_pct === 'number' && Number.isFinite(qp.oi_pct)) {
            metricParts.push('持仓 ' + Math.round(qp.oi_pct) + '%');
          }
          const metricTxt = metricParts.length ? metricParts.join(' · ') : (qp.data_as_of || '已同步');
          foot.append(node('span', metricTxt, 'futures-tile-metrics'));
          ariaParts.push(metricTxt);

          if (qp.signal_tag) {
            const badge = node('span', qp.signal_tag, 'futures-tile-tag');
            badge.setAttribute('data-tone', qp.signal_tone || 'neutral');
            foot.append(badge);
            ariaParts.push(qp.signal_tag);
          }
          link.append(foot);
        } else {
          const foot = node('div', null, 'futures-tile-foot');
          foot.append(node('span', '连续日线同步中…', 'futures-tile-metrics'));
          link.append(foot);
        }

        link.setAttribute('aria-label', ariaParts.join('，'));
        grid.append(link);
      }
      section.append(heading, grid);
      sections.push(section);
    }
    if (globalSection) sections.push(globalSection);
    groups.replaceChildren(...sections);
    stateKey.hidden = products.length === 0 && filteredGlobals.length === 0;
    status.textContent = (products.length || filteredGlobals.length) ? (data.refreshing ? '正在分批核验数据…' : '') : '没有符合条件的品种。';
  }
  $('futures-search-label').hidden = false;
  $('futures-search').oninput = draw;
  root.replaceChildren(overview);
  draw();
  if (
    Array.isArray(data.global_benchmarks)
    && data.global_benchmarks.some(g => !g.quote_preview || g.quote_preview.stale || !isIsoDay(g.quote_preview.data_as_of) || (g.quote_preview.fx && g.quote_preview.fx.status !== 'collected'))
    && typeof fetch === 'function'
  ) {
    fetch('/api/futures/global/quotes?bg=1', {cache: 'no-store'}).then(r => r.ok ? r.json() : null).then(payload => {
      if (payload && Array.isArray(payload.benchmarks)) {
        data.global_benchmarks = payload.benchmarks;
        draw();
      }
    }).catch(() => {});
  }
}

function sourceLink(source) {
  if (!source?.url) return node('span', source?.name ?? '来源未提供');
  try {
    const url = new URL(source.url);
    if (url.protocol === 'https:' || url.protocol === 'http:') {
      const link = node('a', source.name);
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      return link;
    }
  } catch (_) {
    return node('span', source.name);
  }
  return node('span', source.name);
}

function value(number, unit) {
  return number == null ? '未提供' : String(number) + (unit ? ' ' + unit : '');
}

function facts(section, fields) {
  const list = node('dl', null, 'futures-facts');
  for (const [label, reading, unit] of fields) {
    const pair = node('div');
    pair.append(node('dt', label), node('dd', value(reading, unit)));
    list.append(pair);
  }
  section.append(list);
}

function table(section, firstHeader, firstKey, fields, records, label) {
  const ariaLabel = label || firstHeader + '明细表';
  const scroll = node('div', null, 'futures-table-scroll');
  scroll.tabIndex = 0;
  scroll.setAttribute('role', 'region');
  scroll.setAttribute('aria-label', ariaLabel);
  const tbl = node('table');
  const head = tbl.createTHead().insertRow();
  for (const colLabel of [firstHeader, ...fields.map(key => fieldLabels[key] || '现货价')]) {
    const cell = node('th', colLabel);
    cell.scope = 'col';
    head.append(cell);
  }
  const body = tbl.createTBody();
  for (const record of records) {
    const row = body.insertRow();
    const first = node('th', record[firstKey]);
    first.scope = 'row';
    row.append(first);
    for (const key of fields) row.insertCell().textContent = value(record[key]);
  }
  scroll.append(tbl);
  section.append(scroll);
}

function observation(title, item, render, heading = 'h3') {
  const section = node('section', null, 'futures-card');
  section.append(node(heading, title));
  if (item.values) {
    const meta = node('p', null, 'futures-meta');
    meta.append(item.data_as_of ?? '日期未提供', ' · ', sourceLink(item.source));
    section.append(meta);
    render(section, item.values);
    if (item.reason) section.append(node('p', item.reason, 'futures-meta'));
    for (const gap of item.gaps ?? []) section.append(node('p', gap, 'futures-meta'));
  } else {
    section.classList.add('futures-card-empty');
    section.append(node('p', item.reason ?? '暂未取得数据。', 'futures-meta'));
  }
  return section;
}

function renderCausalHero(card) {
  const cv = card.causal_view;
  if (!cv) return null;
  const hero = node('section', null, 'futures-card futures-causal-hero');
  hero.setAttribute('aria-label', '期现核心结论与历史分位坐标');

  const tags = node('div', null, 'futures-causal-tags');
  if (cv.archetype_label) {
    const arch = node('span', cv.archetype_label, 'futures-pill');
    arch.setAttribute('data-tone', 'accent');
    tags.append(arch);
  }
  if (cv.role) tags.append(node('span', '产业链位置 · ' + cv.role, 'futures-pill'));
  if (card.roll_guard?.dominant_contract && card.roll_guard.dominant_oi_share_pct != null) {
    tags.append(node('span',
      '主力合约 ' + card.roll_guard.dominant_contract + '（持仓占比 ' + card.roll_guard.dominant_oi_share_pct + '%）',
      'futures-pill'));
  }
  hero.append(tags);

  if (card.roll_guard?.roll_suspect && card.roll_guard.roll_notice) {
    const alert = node('div', card.roll_guard.roll_notice, 'futures-roll-alert');
    alert.setAttribute('role', 'note');
    hero.append(alert);
  }

  hero.append(node('h2', cv.headline, 'futures-causal-headline'));
  if (cv.plain_explain) hero.append(node('p', cv.plain_explain, 'futures-causal-explain'));
  if (cv.seasonal_anchor) {
    hero.append(node('p', '季节性日历锚：' + cv.seasonal_anchor, 'futures-meta futures-seasonal-note'));
  }

  if (Array.isArray(cv.thermometers) && cv.thermometers.length) {
    const thermoGrid = node('div', null, 'futures-thermometers');
    for (const th of cv.thermometers) {
      const box = node('div', null, 'futures-thermo');
      const top = node('div', null, 'futures-thermo-head');
      top.append(node('span', th.label, 'futures-thermo-label'), node('strong', th.value_text));
      const track = node('div', null, 'futures-thermo-track');
      const fill = node('span', null, 'futures-thermo-fill');
      const pct = Math.max(0, Math.min(100, Number(th.pct) || 0));
      fill.setAttribute('data-zone', pctZone(pct));
      fill.setAttribute('style', 'width:' + pct + '%');
      const pin = node('i', null, 'futures-thermo-pin');
      pin.setAttribute('style', 'left:' + pct + '%');
      track.append(fill, pin);
      const scale = node('div', null, 'futures-thermo-scale');
      scale.append(node('span', '0% 低位'), node('em', pct + '% 分位'), node('span', '100% 高位'));
      box.append(top, track, scale);
      if (th.hint) box.append(node('p', th.hint, 'futures-meta'));
      thermoGrid.append(box);
    }
    hero.append(thermoGrid);
  }

  if (Array.isArray(cv.tug_of_war) && cv.tug_of_war.length) {
    const tugGrid = node('div', null, 'futures-tug-grid');
    for (const side of cv.tug_of_war) {
      const cardEl = node('div', null, 'futures-tug-card');
      const head = node('div', null, 'futures-tug-head');
      head.append(node('h3', side.horizon));
      if (side.bull_score != null) {
        const bearScore = 100 - side.bull_score;
        head.append(node('span', '多 ' + side.bull_score + '% : 空 ' + bearScore + '%', 'futures-meta'));
      }
      cardEl.append(head);
      if (side.bull_score != null) {
        const bar = node('div', null, 'futures-tug-bar');
        const bullFill = node('span', null, 'futures-tug-bull');
        bullFill.setAttribute('style', 'width:' + side.bull_score + '%');
        const bearFill = node('span', null, 'futures-tug-bear');
        bearFill.setAttribute('style', 'width:' + (100 - side.bull_score) + '%');
        bar.append(bullFill, bearFill);
        cardEl.append(bar);
      }
      const points = node('ul', null, 'futures-tug-points');
      for (const p of side.bull_points || []) {
        const li = node('li', '＋ ' + p);
        li.setAttribute('data-side', 'bull');
        points.append(li);
      }
      for (const p of side.bear_points || []) {
        const li = node('li', '－ ' + p);
        li.setAttribute('data-side', 'bear');
        points.append(li);
      }
      if ((side.bull_points?.length || 0) + (side.bear_points?.length || 0) > 0) {
        cardEl.append(points);
      } else if (side.empty_reason) {
        cardEl.append(node('p', side.empty_reason, 'futures-meta'));
      }
      tugGrid.append(cardEl);
    }
    hero.append(tugGrid);
  }

  return hero;
}

function renderChainCanvas(card) {
  const canvas = card.chain_canvas;
  if (!canvas || !Array.isArray(canvas.stages) || !canvas.stages.length) return null;
  const wrap = node('section', null, 'futures-card futures-chain-canvas');
  wrap.setAttribute('aria-label', '期现股全产业链传导流向画布');

  const head = node('div', null, 'futures-chain-head');
  const titleBox = node('div');
  titleBox.append(
    node('h2', '期 · 现 · 股全产业链传导画布 · ' + canvas.chain_name),
    node('p', canvas.transmission_note, 'futures-meta')
  );
  const actions = node('div', null, 'futures-chain-actions');
  if (canvas.lead_lag?.label) {
    const ll = node('span', canvas.lead_lag.label, 'futures-pill');
    ll.setAttribute('data-leadlag', canvas.lead_lag.status || 'aligned');
    ll.title = canvas.lead_lag.detail || '';
    actions.append(ll);
  }
  if (canvas.industry_category) {
    const indLink = node('a', '打开「' + canvas.industry_category + '」产业图谱 ↗', 'futures-chain-link');
    indLink.href = '/prism?mode=industry&category=' + encodeURIComponent(canvas.industry_category);
    actions.append(indLink);
  }
  const warmBtn = node('button', '同步全链行情', 'futures-chain-warm');
  warmBtn.type = 'button';
  const warmStatus = node('span', null, 'futures-meta');
  warmBtn.addEventListener('click', async () => {
    if (warmBtn.disabled) return;
    warmBtn.disabled = true;
    warmBtn.textContent = '正在同步同链品种…';
    try {
      const resp = await fetch('/api/futures/' + encodeURIComponent(card.symbol) + '/warm-chain', {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: {'X-Requested-With': 'XMLHttpRequest'},
      });
      if (!resp.ok) throw new Error('同步未完成，请稍后重试。');
      const updated = await resp.json();
      renderCard(updated);
    } catch (err) {
      warmStatus.textContent = err instanceof Error ? err.message : '同步未完成';
      warmBtn.disabled = false;
      warmBtn.textContent = '同步全链行情';
    }
  });
  actions.append(warmBtn, warmStatus);
  head.append(titleBox, actions);
  wrap.append(head);

  const stageGrid = node('div', null, 'futures-chain-stages');
  const inspector = node('div', null, 'futures-chain-inspector');
  const stageButtons = [];

  function showStage(st, activeBtn) {
    for (const btn of stageButtons) {
      btn.setAttribute('data-active', btn === activeBtn ? 'true' : 'false');
    }
    inspector.replaceChildren();
    const detailText = node('p', st.detail, 'futures-chain-detail');
    inspector.append(detailText);
    if (canvas.lead_lag?.detail && st.step === 4) {
      inspector.append(node('p', canvas.lead_lag.detail, 'futures-meta'));
    }
    const linksRow = node('div', null, 'futures-chain-pills');
    for (const fut of st.futures || []) {
      const chg = formatSignedPct(fut.change_1d_pct);
      const txt = fut.name + ' ' + fut.symbol +
        (fut.close != null ? ' · ' + fut.close : '') +
        (chg ? ' (' + chg + ')' : '');
      const pill = node('a', txt + (fut.is_current ? ' [当前]' : ' ↗'), 'futures-entity-pill');
      pill.href = productLink(fut.symbol);
      pill.setAttribute('data-kind', 'futures');
      if (fut.is_current) pill.setAttribute('data-current', 'true');
      linksRow.append(pill);
    }
    for (const eq of st.equities || []) {
      const chg = formatSignedPct(eq.change_pct);
      const txt = eq.name + ' ' + eq.ticker + '（' + eq.role + '）' + (chg ? ' ' + chg : '') + ' ↗';
      const pill = node('a', txt, 'futures-entity-pill');
      pill.href = '/prism?mode=market&ticker=' + encodeURIComponent(eq.ticker) + '&name=' + encodeURIComponent(eq.name);
      pill.setAttribute('data-kind', 'equity');
      linksRow.append(pill);
    }
    if (linksRow.children.length) inspector.append(linksRow);
  }

  for (const st of canvas.stages) {
    const btn = node('button', null, 'futures-stage-node');
    btn.type = 'button';
    btn.setAttribute('data-step', String(st.step));
    const stepTop = node('div', null, 'futures-stage-top');
    stepTop.append(node('span', '0' + st.step + ' · ' + st.stage, 'futures-stage-kicker'), node('em', st.badge, 'futures-stage-badge'));
    btn.append(stepTop, node('strong', st.title, 'futures-stage-title'), node('span', st.metric, 'futures-stage-metric'));
    btn.addEventListener('click', () => showStage(st, btn));
    stageButtons.push(btn);
    stageGrid.append(btn);
  }

  wrap.append(stageGrid, inspector);
  const defaultIdx = canvas.stages.findIndex(s => s.step === 2 && s.badge !== '待核验');
  const pickIdx = defaultIdx >= 0 ? defaultIdx : Math.min(2, canvas.stages.length - 1);
  showStage(canvas.stages[pickIdx], stageButtons[pickIdx]);
  return wrap;
}

function isIsoDay(value) {
  return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value);
}

function formatQuoteTimestamp(dataAsOf, quoteTime) {
  if (isIsoDay(dataAsOf)) return quoteTime ? (dataAsOf + ' ' + quoteTime) : dataAsOf;
  if (quoteTime) return '日期待核（仅报价时刻 ' + quoteTime + '）';
  return '日期待核';
}

function formatPctReading(pct) {
  return Number.isInteger(pct) ? String(pct) : String(Number(pct.toFixed(1)));
}

function comparisonStatusMeta(status) {
  if (status === 'comparable') return ['同日可比', 'accent'];
  if (status === 'conversion_only') return ['仅单边折算', 'neutral'];
  if (status === 'reference_only') return ['产业链关联参照', 'neutral'];
  return ['比价待核', 'warn'];
}

function formatFxMeta(fx, usdcnh) {
  const rate = fx?.rate ?? fx?.price ?? usdcnh;
  if (fx && fx.status === 'collected' && typeof rate === 'number' && Number.isFinite(rate)) {
    const when = (fx.data_as_of || fx.quote_time) ? formatQuoteTimestamp(fx.data_as_of, fx.quote_time) : '';
    return '离岸汇率 USD/CNH ' + rate + (when ? '（' + when + '）' : '');
  }
  if (fx && fx.reason) return '离岸汇率：' + fx.reason;
  if (typeof usdcnh === 'number' && Number.isFinite(usdcnh)) return '离岸汇率 USD/CNH ' + usdcnh;
  return '离岸汇率待核';
}

function renderGlobalLinkageCard(linkage) {
  const items = Array.isArray(linkage?.items) ? linkage.items : [];
  const spreads = Array.isArray(linkage?.cross_spreads) ? linkage.cross_spreads : [];
  if (!linkage || linkage.status === 'not_applicable' || (!items.length && !spreads.length)) {
    return null;
  }
  const section = node('section', null, 'futures-card futures-global-linkage');
  const head = node('div', null, 'futures-global-linkage-head');
  const headTitle = node('div', null, 'futures-global-row-title');
  headTitle.append(node('h3', '全球外盘锚与同日比价参考'));
  if (linkage.status === 'partial' || linkage.status === 'stale') {
    const stPill = node('span', linkage.status === 'partial' ? '部分可用' : '较早/待刷新', 'futures-pill');
    stPill.setAttribute('data-tone', 'warn');
    headTitle.append(stPill);
  }
  head.append(headTitle, node('span', formatFxMeta(linkage.fx, linkage.usdcnh), 'futures-meta'));
  section.append(head);

  for (const item of items) {
    const row = node('div', null, 'futures-margin-row futures-global-row');
    const top = node('div', null, 'futures-margin-head');
    const leftTitle = node('div', null, 'futures-global-row-title');
    const jumpLink = node('a', item.exchange + ' · ' + item.name + ' ↗', 'futures-chain-link');
    jumpLink.href = globalProductLink(item.code);
    leftTitle.append(jumpLink);
    const [statusLabel, statusTone] = comparisonStatusMeta(item.comparison_status);
    const cmpPill = node('span', statusLabel, 'futures-pill');
    cmpPill.setAttribute('data-tone', statusTone);
    leftTitle.append(cmpPill);
    if (typeof item.pct_5y === 'number' && Number.isFinite(item.pct_5y)) {
      if (isIsoDay(item.percentiles_as_of)) {
        const pSpan = item.span_label || '历史';
        const pCut = item.percentiles_as_of !== item.data_as_of ? (' · 截止 ' + item.percentiles_as_of) : '';
        leftTitle.append(node('span', pSpan + ' ' + formatPctReading(item.pct_5y) + '%分位' + pCut, 'futures-pill'));
      } else {
        const pWarn = node('span', '分位日期待核', 'futures-pill');
        pWarn.setAttribute('data-tone', 'warn');
        leftTitle.append(pWarn);
      }
    }
    const rightVal = node('div', null, 'futures-global-row-quote');
    if (typeof item.price === 'number' && Number.isFinite(item.price)) {
      rightVal.append(node('strong', item.price + (item.quote_unit ? ' ' + item.quote_unit : '')));
      const chgTxt = formatSignedPct(item.change_pct);
      if (chgTxt) {
        const chg = node('span', chgTxt, 'futures-tile-chg');
        chg.setAttribute('data-dir', item.change_pct > 0 ? 'up' : item.change_pct < 0 ? 'down' : 'flat');
        rightVal.append(chg);
      }
    } else {
      rightVal.append(node('span', '报价待核', 'futures-meta'));
    }
    top.append(leftTitle, rightVal);
    row.append(top);
    if (item.parity) {
      let detail = item.parity.note || ('折算约 ' + item.parity.rmb_equiv + ' ' + item.parity.rmb_unit);
      if (item.parity.spread_anchor != null && !String(detail).includes(String(item.parity.spread_anchor))) {
        detail += '（对比基准锚 ' + item.parity.spread_anchor + ' ' + item.parity.rmb_unit + '）';
      }
      row.append(node('p', detail, 'futures-margin-hint'));
    } else {
      row.append(node('p', item.reason || '比价待核', 'futures-margin-hint'));
    }
    const pctMeta = isIsoDay(item.percentiles_as_of) && item.percentiles_as_of !== item.data_as_of
      ? ('分位截止 ' + item.percentiles_as_of)
      : '';
    const timeParts = [
      '外盘 ' + formatQuoteTimestamp(item.data_as_of, item.quote_time),
      pctMeta,
      item.domestic_as_of ? ('国内日线 ' + item.domestic_as_of) : '',
      item.stale && item.reason && item.parity ? item.reason : '',
    ].filter(Boolean);
    const srcRow = node('p', null, 'futures-meta');
    srcRow.append(timeParts.join(' · ') + ' · ', sourceLink(item.source));
    row.append(srcRow);
    section.append(row);
  }

  for (const sp of spreads) {
    const spRow = node('div', null, 'futures-margin-row futures-global-spread');
    const spTop = node('div', null, 'futures-margin-head');
    spTop.append(node('strong', sp.label), node('span', sp.value != null ? sp.value : (sp.reason || '待核'), 'futures-margin-val'));
    spRow.append(spTop);
    const legMeta = Array.isArray(sp.legs) && sp.legs.length
      ? sp.legs.map(l => l.code + ' ' + formatQuoteTimestamp(l.data_as_of, l.quote_time)).join(' / ')
      : '';
    const hintText = [legMeta, sp.value == null && sp.reason ? sp.reason : sp.hint].filter(Boolean).join(' · ');
    if (hintText) spRow.append(node('p', hintText, 'futures-meta'));
    section.append(spRow);
  }
  return section;
}

function renderMarginsCard(margins) {
  if (!Array.isArray(margins) || !margins.length) return null;
  const section = node('section', null, 'futures-card');
  section.append(node('h3', '跨品种盘面利润与比价'));
  section.append(node('p', '基于同日连续收盘价确定性复算；缺腿或日期不对齐时不估算。', 'futures-meta'));
  for (const [idx, m] of margins.entries()) {
    const row = node('div', null, 'futures-margin-row');
    row.id = 'brief-M' + (idx + 1);
    const top = node('div', null, 'futures-margin-head');
    top.append(node('strong', m.name));
    if (m.status === 'collected' && m.values) {
      const mv = m.values;
      const pct = mv.pct_5y != null ? mv.pct_5y : mv.pct_1y;
      const reading = mv.current + ' ' + m.unit + (pct != null ? ' · ' + mv.span_label + ' ' + pct + '%分位' : '');
      top.append(node('span', reading, 'futures-margin-val'));
      row.append(top);
      const detailParts = ['公式：' + m.formula, '对齐交易日：' + m.data_as_of];
      if (mv.change_5d != null) detailParts.push('5日变化：' + (mv.change_5d > 0 ? '+' : '') + mv.change_5d + ' ' + m.unit);
      row.append(node('p', detailParts.join(' · '), 'futures-meta'));
      if (mv.hint) row.append(node('p', mv.hint, 'futures-margin-hint'));
    } else {
      top.append(node('span', '待同步关联腿', 'futures-meta'));
      row.append(top, node('p', m.reason || '关联品种行情尚未对齐。', 'futures-meta'));
    }
    section.append(row);
  }
  return section;
}

function renderScenariosCard(causalView) {
  if (!causalView?.scenarios?.length) return null;
  const group = node('section', null, 'futures-panel-group futures-scenarios-group');
  group.append(node('h2', '可证伪情景路标与跟踪锚', 'futures-section-title'));
  const cardEl = node('div', null, 'futures-card');
  if (causalView.drivers?.length) {
    const driverWrap = node('div', null, 'futures-driver-row');
    driverWrap.append(node('span', '核心观测锚点：', 'futures-meta'));
    for (const d of causalView.drivers) {
      driverWrap.append(node('span', d, 'futures-pill'));
    }
    cardEl.append(driverWrap);
  }
  const grid = node('div', null, 'futures-scenario-grid');
  for (const sc of causalView.scenarios) {
    const box = node('article', null, 'futures-scenario-card');
    box.setAttribute('data-scenario', sc.id);
    box.append(
      node('h3', sc.title),
      node('p', '【如果】' + sc.if_condition, 'futures-scenario-if'),
      node('p', '【那么】' + sc.then_implication, 'futures-scenario-then')
    );
    if (typeof document.getElementById === 'function' && $('journal-study')) {
      const trackBtn = node('button', '加入判断账本 · 到期自动对账', 'futures-scenario-track');
      trackBtn.type = 'button';
      trackBtn.addEventListener('click', () => {
        if (typeof window !== 'undefined' && window.PrismJournalTrackScenario) {
          window.PrismJournalTrackScenario(sc.id, sc);
        }
      });
      box.append(trackBtn);
    }
    grid.append(box);
  }
  cardEl.append(grid);
  group.append(cardEl);
  return group;
}

function renderCard(card) {
  $('futures-title').textContent = card.name;
  $('futures-meta').textContent = card.symbol + ' · ' + (card.exchange_name || card.exchange) +
    (card.archetype_label ? ' · ' + card.archetype_label : '');
  $('futures-meta').hidden = false;
  document.title = card.name + ' · 期货研究 · Prism';
  const brief = card.research_brief;
  const causalHero = renderCausalHero(card);
  const chainCanvas = renderChainCanvas(card);

  const market = observation('连续日线', card.market, (section, values) => {
    section.append(node('p', values.series_symbol + ' 连续序列', 'futures-meta'));
    const freshness = card.dimensions.freshness;
    if (freshness?.reason) section.append(node('p', freshness.reason, 'futures-meta'));
    const hero = node('div', null, 'futures-price');
    const headline = node('div');
    headline.append(node('strong', value(values.close)));
    if (values.quote_unit) headline.append(node('span', values.quote_unit, 'futures-price-unit'));
    hero.append(node('span', '收盘'), headline);
    section.append(hero);
    const points = values.bars.filter(bar => Number.isFinite(bar.close));
    if (points.length > 1) {
      const legend = node('div', null, 'futures-chart-legend');
      const lClose = node('span', '— 收盘价', 'futures-legend-close');
      const lEma20 = node('span', '— EMA20 短均线', 'futures-legend-ema20');
      const lEma60 = node('span', '-- EMA60 中均线', 'futures-legend-ema60');
      legend.append(lClose, lEma20, lEma60);
      const chart = node('canvas', null, 'futures-chart');
      chart.width = 900;
      chart.height = 190;
      chart.setAttribute('role', 'img');
      chart.setAttribute('aria-label', '连续日线收盘价及 EMA20/EMA60 均线走势，' + points[0].date + ' 至 ' + points.at(-1).date + '。详细数据见下方日线历史。');
      const span = node('p', null, 'futures-chart-dates');
      span.append(node('span', points[0].date), node('span', points.at(-1).date));
      const chartContainer = node('div');
      chartContainer.id = 'futures-chart';
      chartContainer.append(legend, chart, span);
      section.append(chartContainer);
      const prices = points.map(point => point.close);
      const ema20 = computeEma(prices, 20);
      const ema60 = computeEma(prices, 60);
      const allVals = [...prices, ...ema20, ...ema60];
      const min = Math.min(...allVals);
      const max = Math.max(...allVals);
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          const ctx = chart.getContext('2d');
          if (!ctx) return;
          const accent = typeof getComputedStyle === 'function' ? getComputedStyle(chart).color : '#256451';
          const plotSeries = (arr, color, width, dash = []) => {
            ctx.save();
            ctx.strokeStyle = color;
            ctx.lineWidth = width;
            if (ctx.setLineDash) ctx.setLineDash(dash);
            ctx.beginPath();
            arr.forEach((price, index) => {
              const x = 6 + index * (chart.width - 12) / (arr.length - 1);
              const y = max === min ? chart.height / 2 : 14 + (max - price) * (chart.height - 28) / (max - min);
              if (index === 0) ctx.moveTo(x, y);
              else ctx.lineTo(x, y);
            });
            ctx.stroke();
            ctx.restore();
          };
          plotSeries(ema60, '#6366f1', 1.6, [6, 4]);
          plotSeries(ema20, '#d97706', 1.9);
          plotSeries(prices, accent, 2.8);
        });
      }
    }
    facts(section, ['open', 'high', 'low', 'volume', 'open_interest'].map(key =>
      [fieldLabels[key], values[key], ['volume', 'open_interest'].includes(key) ? null : values.quote_unit]));
    if (values.bars.length) {
      const history = node('details');
      history.append(node('summary', '近 ' + values.bars.length + ' 条日线'));
      table(history, '交易日', 'date', ['open', 'high', 'low', 'close'], [...values.bars].reverse(), '连续日线历史');
      section.append(history);
    }
  }, 'h2');
  market.classList.add('futures-card-market');

  const panels = node('div', null, 'futures-panels');
  const marketAnalysis = node('div', null, 'futures-panel-group');
  const physical = node('div', null, 'futures-panel-group');
  const contracts = node('div', null, 'futures-panel-group');
  const physicalTitle = node('h2', '基本面', 'futures-section-title');
  const contractTitle = node('h2', '合约数据', 'futures-section-title');
  physical.append(physicalTitle);
  contracts.append(contractTitle);
  const trend = brief?.technical;
  let trendObservation = card.technicals;
  if (trend && !trendObservation.values) {
    trendObservation = {...trendObservation,
      reason: [trend.label, trend.reason, trendObservation.reason].filter(Boolean).join(' '),
    };
  }
  const cardInsights = card.card_insights || {};
  function appendInsightTag(parent, badgeText, tone) {
    if (!badgeText) return;
    const pill = node('span', badgeText, 'futures-insight-pill');
    if (tone) pill.setAttribute('data-tone', tone);
    parent.append(pill);
  }
  function renderTechnicalMatrixInto(section, techList) {
    if (!Array.isArray(techList) || !techList.length) return;
    const wrap = node('div', null, 'futures-tech-matrix');
    for (const item of techList) {
      const row = node('div', null, 'futures-tech-item');
      const top = node('div', null, 'futures-tech-head');
      const left = node('div', null, 'futures-tech-title-wrap');
      left.append(node('strong', item.name));
      appendInsightTag(left, item.badge, item.tone);
      top.append(left, node('span', item.reading, 'futures-tech-reading'));
      row.append(top, node('p', item.explain, 'futures-tech-explain'));
      wrap.append(row);
    }
    section.append(wrap);
  }

  marketAnalysis.append(
    node('h2', '技术与持仓', 'futures-section-title'),
    observation('技术面', trendObservation, (section, v) => {
      if (trend) {
        section.id = 'brief-T1';
        section.append(node('strong', trend.label), node('p', trend.reason, 'futures-meta'));
      }
      renderTechnicalMatrixInto(section, cardInsights.technicals);
      const metrics = node('details', null, 'futures-tech-raw-details');
      metrics.append(node('summary', '查看技术指标'));
      facts(metrics, [
        ['MA5 / MA10 / MA20 / MA60', [v.ma5, v.ma10, v.ma20, v.ma60].map(n => value(n)).join(' / ')],
        ['20 / 60 日指数均线（EMA）', [value(v.ema20), value(v.ema60)].join(' / ')],
        ['14 日趋势强度（ADX）', v.adx14], ['14 日平均真实波幅（ATR）', v.atr14],
        ['20 / 60 日年化波动率', [value(v.volatility20_pct, '%'), value(v.volatility60_pct, '%')].join(' / ')],
        ['20 / 60 / 250 日区间位置', [v.range20_pct, v.range60_pct, v.range250_pct].map(n => value(n, '%')).join(' / ')],
      ]);
      section.append(metrics);
    }),
    observation('资金面 · 成交与持仓', card.positioning, (section, v) => {
      facts(section, [
        ['成交量', v.volume, '手'], ['持仓量', v.open_interest, '手'],
        ['持仓较上一条日线变化' + (v.previous_date ? '（' + v.previous_date + '）' : ''), v.change, '手'],
        ['成交量 / 持仓量', v.volume_to_interest],
      ]);
      const vti = typeof v.volume_to_interest === 'number' ? v.volume_to_interest : null;
      const oiChg = typeof v.change === 'number' ? v.change : null;
      if (vti !== null || oiChg !== null) {
        const posBox = node('div', null, 'futures-insight-box');
        const vtiDesc = vti !== null
          ? (vti >= 1.2 ? '投机换手极度活跃（成交/持仓比 ≥ 1.2，短线日内博弈浓厚）'
            : vti >= 0.5 ? '盘面交投适中（成交/持仓比 ' + vti + '）'
            : '隔夜持仓锁仓为主（成交/持仓比 < 0.5，产业套保与中线配置盘沉淀）')
          : '';
        const oiDesc = oiChg !== null
          ? (oiChg > 0 ? '总持仓较上日增仓 +' + oiChg.toLocaleString('zh-CN') + ' 手（场外增量资金入场博弈，分歧或趋势能量积聚）。'
            : oiChg < 0 ? '总持仓较上日减仓 ' + oiChg.toLocaleString('zh-CN') + ' 手（存量资金止盈止损离场或移仓换月）。'
            : '总持仓与上日持平。')
          : '';
        posBox.append(node('p', [vtiDesc, oiDesc].filter(Boolean).join('；'), 'futures-insight-line'));
        section.append(posBox);
      }
      section.append(node('p', '连续序列可能换月。手数反映市场参与度，资金净额须有独立的资金数据。', 'futures-meta'));
    }),
    observation('交易所会员排名', card.rankings, (section, v) => {
      const labels = {volume: '成交', long: '持买', short: '持卖'};
      const headRow = node('div', null, 'futures-insight-head');
      headRow.append(node('span', '统计合约/口径：' + v.contract.toUpperCase(), 'futures-meta'));
      const rkInsight = cardInsights.rankings;
      if (rkInsight) appendInsightTag(headRow, rkInsight.badge, rkInsight.tone);
      section.append(headRow);
      facts(section, Object.entries(v.sides).map(([key, side]) =>
        [labels[key] + '上榜 ' + side.ranked_members + ' 家合计', side.quantity_sum, '手']));
      if (rkInsight) {
        const rkBox = node('div', null, 'futures-insight-box');
        const totalLS = (rkInsight.long_sum || 0) + (rkInsight.short_sum || 0);
        if (totalLS > 0) {
          const longPct = Math.round((rkInsight.long_sum / totalLS) * 100);
          const bar = node('div', null, 'futures-tug-bar');
          const bFill = node('span', null, 'futures-tug-bull');
          bFill.setAttribute('style', 'width:' + longPct + '%');
          const sFill = node('span', null, 'futures-tug-bear');
          sFill.setAttribute('style', 'width:' + (100 - longPct) + '%');
          bar.append(bFill, sFill);
          rkBox.append(bar);
        }
        rkBox.append(node('p', rkInsight.summary, 'futures-insight-line'));
        if ((rkInsight.top_long?.length || 0) > 0 || (rkInsight.top_short?.length || 0) > 0) {
          const seatGrid = node('div', null, 'futures-seat-split');
          const mkCol = (colTitle, rows, sideDir) => {
            const col = node('div', null, 'futures-seat-col');
            col.append(node('h4', colTitle));
            for (const m of rows) {
              const r = node('div', null, 'futures-seat-row');
              const chgNum = Number(m.change || 0);
              const chgStr = chgNum > 0 ? '+' + chgNum.toLocaleString('zh-CN') : chgNum.toLocaleString('zh-CN');
              const chgEl = node('em', chgStr, 'futures-seat-chg');
              chgEl.setAttribute('data-chg', chgNum > 0 ? 'up' : chgNum < 0 ? 'down' : 'flat');
              const cleanMember = String(m.member || '').replace(/[（(]代客[）)]/g, '').trim();
              const nameEl = node('span', m.rank + '. ' + cleanMember, 'futures-seat-name');
              nameEl.title = String(m.member || '');
              r.append(
                nameEl,
                node('strong', Number(m.quantity || 0).toLocaleString('zh-CN'), 'futures-seat-qty'),
                chgEl
              );
              col.append(r);
            }
            col.setAttribute('data-side', sideDir);
            return col;
          };
          seatGrid.append(
            mkCol('前五多头主力席位（持买 / 日增减）', rkInsight.top_long || [], 'long'),
            mkCol('前五空头主力席位（持卖 / 日增减）', rkInsight.top_short || [], 'short')
          );
          rkBox.append(seatGrid);
        }
        section.append(rkBox);
      }
      if (v.notice) section.append(node('p', v.notice, 'futures-meta'));
    }),
  );

  if (causalHero) panels.append(causalHero);
  if (chainCanvas) panels.append(chainCanvas);
  panels.append(market);

  const globalLinkCard = renderGlobalLinkageCard(card.global_linkage);
  if (globalLinkCard) physical.append(globalLinkCard);

  const marginsCard = renderMarginsCard(card.margins);
  if (marginsCard) physical.append(marginsCard);

  physical.append(
    observation('现货基差', card.basis, (section, v) => {
      const bIns = cardInsights.basis;
      if (bIns) {
        const bHead = node('div', null, 'futures-insight-head');
        appendInsightTag(bHead, bIns.badge, bIns.tone);
        section.append(bHead);
      }
      facts(section, [
        ['现货价', v.spot_price, v.quote_unit], [(v.futures_contract?.toUpperCase() || '合约未提供') + ' 期货价', v.futures_price, v.quote_unit],
        ['现货减期货', v.basis, v.quote_unit],
        ['基差率（基差 / 现货价）', v.basis_rate_pct, '%'],
      ]);
      if (bIns) {
        const box = node('div', null, 'futures-insight-box');
        const addRow = (kicker, text) => {
          const p = node('p', null, 'futures-insight-line');
          p.append(node('strong', kicker + '：'), text);
          box.append(p);
        };
        addRow('当前什么水平', bIns.level_summary);
        addRow('为什么有此基差', bIns.why_exists);
        addRow('对行情影响', bIns.market_impact);
        section.append(box);
      }
    }),
    observation('仓单库存', card.inventory, (section, v) => {
      const iIns = cardInsights.inventory;
      if (iIns) {
        const iHead = node('div', null, 'futures-insight-head');
        appendInsightTag(iHead, iIns.badge, iIns.tone);
        section.append(iHead);
      }
      facts(section, [['仓单', v.quantity, v.unit], ['日变化', v.change, v.unit]]);
      const scope = [v.segment, v.basis].filter(Boolean).join(' · ');
      if (scope) section.append(node('p', scope, 'futures-meta'));
      if (iIns) {
        const box = node('div', null, 'futures-insight-box');
        const p1 = node('p', null, 'futures-insight-line');
        p1.append(node('strong', '仓单量级解读：'), iIns.status_summary);
        const p2 = node('p', null, 'futures-insight-line');
        p2.append(node('strong', '对行情影响：'), iIns.market_impact);
        box.append(p1, p2);
        section.append(box);
      }
    }),
    observation('现货历史', card.spot_history, (section, v) => {
      section.append(node('p', v.first_date + ' 至 ' + v.last_date + ' · ' + v.unit, 'futures-meta'));
      table(section, '日期', 'date', ['price'], v.observations, '现货历史');
    }),
  );
  if (card.benchmark) {
    physical.prepend(observation(card.benchmark.values?.label || '品种专项资料', card.benchmark, (section, v) => {
      facts(section, v.rows.map(row => [row.label, row.value, row.unit]));
      section.append(node('p', v.scope, 'futures-meta'));
    }));
    physical.prepend(physicalTitle);
  }
  contracts.append(
    observation('跨期价差', card.spread, (section, v) => facts(section, [
      [(v.near_contract?.toUpperCase() || '合约未提供') + ' 近月结算', v.near_settlement, v.quote_unit],
      [(v.far_contract?.toUpperCase() || '合约未提供') + ' 远月结算', v.far_settlement, v.quote_unit],
      ['远月减近月', v.far_minus_near, v.quote_unit],
    ])),
    observation('合约日报', card.settlements, (section, v) => {
      if (v.quote_unit) section.append(node('p', v.quote_unit, 'futures-meta'));
      table(section, '合约', 'contract', ['close', 'settlement', 'volume', 'open_interest'], v.contracts, '合约日报');
    }),
    observation('交易与交割日历', card.contract_dates, (section, v) =>
      table(section, '合约', 'contract', ['listed_expiry_date', 'delivery_start', 'delivery_end'], v.contracts, '交易与交割日历')),
    observation('交易参数', card.contract_parameters, (section, v) =>
      table(section, '合约', 'contract', ['upper_limit_pct', 'lower_limit_pct',
        'spec_long_margin_pct', 'spec_short_margin_pct'], v.contracts, '交易参数')),
  );
  if (brief?.fundamentals) physicalTitle.after(fundamentalChanges(brief.fundamentals));
  const fundRes = typeof fundamentalResearchCard === 'function' ? fundamentalResearchCard(card) : null;
  if (fundRes) physicalTitle.after(fundRes);
  panels.append(physical, marketAnalysis);
  const scenariosCard = renderScenariosCard(card.causal_view);
  if (scenariosCard) panels.append(scenariosCard);
  if (brief?.institutions) panels.append(institutionViews(brief.institutions));
  panels.append(contracts);
  if (brief?.interpret_available && root.dataset?.account) {
    root.replaceChildren(interpretation(card, root.dataset.account), panels);
  } else root.replaceChildren(panels);
}

function renderGlobalCard(card) {
  $('futures-title').textContent = card.name;
  $('futures-meta').textContent = card.exchange + ':' + card.code + ' · ' + card.exchange_name +
    (card.archetype_label ? ' · ' + card.archetype_label : '');
  $('futures-meta').hidden = false;
  document.title = card.name + ' · 全球外盘期货 · Prism';

  const panels = node('div', null, 'futures-panels');

  const hero = node('section', null, 'futures-card futures-causal-hero');
  hero.setAttribute('aria-label', '外盘基准核心定位与历史分位');
  const tags = node('div', null, 'futures-causal-tags');
  const exchPill = node('span', card.exchange + ' 24h 全球基准', 'futures-pill');
  exchPill.setAttribute('data-tone', 'accent');
  tags.append(exchPill);
  const [cmpHeroLabel, cmpHeroTone] = comparisonStatusMeta(card.comparison_status);
  const cmpHeroPill = node('span', cmpHeroLabel, 'futures-pill');
  cmpHeroPill.setAttribute('data-tone', cmpHeroTone);
  tags.append(cmpHeroPill);
  if (card.archetype_label) tags.append(node('span', card.archetype_label, 'futures-pill'));
  tags.append(node('span', formatFxMeta(card.fx, card.usdcnh), 'futures-pill'));
  hero.append(tags);

  if (card.role_note) {
    hero.append(node('h2', card.role_note, 'futures-causal-headline'));
  }
  if (card.parity?.note) {
    hero.append(node('p', '单边折算参考：' + card.parity.note, 'futures-causal-explain'));
  } else if (card.reason) {
    hero.append(node('p', '折算状态：' + card.reason, 'futures-causal-explain'));
  }

  const pctObj = card.percentiles || {};
  const pct5 = pctObj.close_pct_5y;
  const pctDate = pctObj.data_as_of;
  const spanLabel = pctObj.span_label || '历史';
  const quoteDay = card.live_quote ? card.live_quote.data_as_of : card.market?.data_as_of;
  const quoteTime = card.live_quote ? card.live_quote.quote_time : card.market?.values?.quote_time;
  if (typeof pct5 === 'number' && Number.isFinite(pct5) && isIsoDay(pctDate)) {
    const thermoGrid = node('div', null, 'futures-thermometers');
    const box = node('div', null, 'futures-thermo');
    const top = node('div', null, 'futures-thermo-head');
    top.append(node('span', spanLabel + '外盘价格历史分位', 'futures-thermo-label'), node('strong', formatPctReading(pct5) + '% 分位'));
    const track = node('div', null, 'futures-thermo-track');
    const fill = node('span', null, 'futures-thermo-fill');
    const pct = Math.max(0, Math.min(100, Number(pct5) || 0));
    fill.setAttribute('data-zone', pctZone(pct));
    fill.setAttribute('style', 'width:' + pct + '%');
    const pin = node('i', null, 'futures-thermo-pin');
    pin.setAttribute('style', 'left:' + pct + '%');
    track.append(fill, pin);
    const scale = node('div', null, 'futures-thermo-scale');
    scale.append(node('span', '0% ' + spanLabel + '低位'), node('em', formatPctReading(pct5) + '% 分位'), node('span', '100% ' + spanLabel + '高位'));
    const cmpDateLine = (!isIsoDay(quoteDay) || quoteDay !== pctDate)
      ? ('报价时点 ' + formatQuoteTimestamp(quoteDay, quoteTime) + ' · 分位样本截止 ' + pctDate)
      : ('报价与分位截止 ' + pctDate);
    box.append(top, track, scale, node('p', cmpDateLine, 'futures-meta'));
    thermoGrid.append(box);
    hero.append(thermoGrid);
  } else if (pct5 != null && !isIsoDay(pctDate)) {
    hero.append(node('p', '历史分位缺少有效截止日期，分位待核。', 'futures-meta'));
  } else {
    const nBars = card.market?.values?.bars?.length || 0;
    hero.append(node(
      'p',
      nBars > 0 && nBars < 20
        ? ('历史日线仅 ' + nBars + ' 交易日（不足 20 日门槛），暂不计算历史分位。')
        : '历史日线样本不足 20 交易日，暂不计算历史分位。',
      'futures-meta'
    ));
  }
  panels.append(hero);

  const market = observation('外盘连续日线与公开盘口', card.market, (section, values) => {
    const mktDateTxt = isIsoDay(card.market?.data_as_of)
      ? ('数据日 ' + card.market.data_as_of)
      : formatQuoteTimestamp(card.market?.data_as_of, values.quote_time);
    const timeMeta = [
      values.series_symbol,
      mktDateTxt,
      isIsoDay(card.market?.data_as_of) && values.quote_time ? ('报价时刻 ' + values.quote_time) : '',
      isIsoDay(pctDate) && pctDate !== card.market?.data_as_of ? ('分位样本截止 ' + pctDate) : '',
    ].filter(Boolean).join(' · ');
    section.append(node('p', timeMeta, 'futures-meta'));
    const priceHero = node('div', null, 'futures-price');
    const headline = node('div');
    headline.append(node('strong', value(values.close)));
    if (values.quote_unit) headline.append(node('span', values.quote_unit, 'futures-price-unit'));
    const chgTxt = formatSignedPct(values.change_pct);
    if (chgTxt) {
      const chg = node('span', chgTxt, 'futures-tile-chg');
      chg.setAttribute('data-dir', values.change_pct > 0 ? 'up' : values.change_pct < 0 ? 'down' : 'flat');
      headline.append(chg);
    }
    priceHero.append(node('span', '最新价'), headline);
    section.append(priceHero);

    const points = (values.bars || []).filter(bar => Number.isFinite(bar.close));
    if (points.length > 1) {
      const legend = node('div', null, 'futures-chart-legend');
      legend.append(
        node('span', '— 收盘价', 'futures-legend-close'),
        node('span', '— EMA20 短均线', 'futures-legend-ema20'),
        node('span', '-- EMA60 中均线', 'futures-legend-ema60')
      );
      const chart = node('canvas', null, 'futures-chart');
      chart.width = 900;
      chart.height = 190;
      chart.setAttribute('role', 'img');
      chart.setAttribute('aria-label', card.name + '日线及均线走势');
      const span = node('p', null, 'futures-chart-dates');
      span.append(node('span', points[0].date), node('span', points.at(-1).date));
      const chartContainer = node('div');
      chartContainer.id = 'futures-chart';
      chartContainer.append(legend, chart, span);
      section.append(chartContainer);
      const prices = points.map(point => point.close);
      const ema20 = computeEma(prices, 20);
      const ema60 = computeEma(prices, 60);
      const allVals = [...prices, ...ema20, ...ema60];
      const min = Math.min(...allVals);
      const max = Math.max(...allVals);
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          const ctx = chart.getContext('2d');
          if (!ctx) return;
          const accent = typeof getComputedStyle === 'function' ? getComputedStyle(chart).color : '#256451';
          const plotSeries = (arr, color, width, dash = []) => {
            ctx.save();
            ctx.strokeStyle = color;
            ctx.lineWidth = width;
            if (ctx.setLineDash) ctx.setLineDash(dash);
            ctx.beginPath();
            arr.forEach((price, index) => {
              const x = 6 + index * (chart.width - 12) / (arr.length - 1);
              const y = max === min ? chart.height / 2 : 14 + (max - price) * (chart.height - 28) / (max - min);
              if (index === 0) ctx.moveTo(x, y);
              else ctx.lineTo(x, y);
            });
            ctx.stroke();
            ctx.restore();
          };
          plotSeries(ema60, '#6366f1', 1.6, [6, 4]);
          plotSeries(ema20, '#d97706', 1.9);
          plotSeries(prices, accent, 2.8);
        });
      }
    }
    facts(section, [
      ['开盘', values.open, values.quote_unit],
      ['最高', values.high, values.quote_unit],
      ['最低', values.low, values.quote_unit],
      ['昨结', values.prev_settle, values.quote_unit],
    ]);
    if (points.length) {
      const history = node('details');
      history.append(node('summary', '近 ' + points.length + ' 条外盘日线'));
      table(history, '交易日', 'date', ['open', 'high', 'low', 'close'], [...points].reverse(), '外盘连续日线历史');
      section.append(history);
    }
  }, 'h2');
  market.classList.add('futures-card-market');
  panels.append(market);

  const leftCol = node('div', null, 'futures-panel-group');
  leftCol.append(node('h2', '国内联动与跨市价差', 'futures-section-title'));
  const peersCard = node('section', null, 'futures-card');
  peersCard.append(node('h3', '国内关联品种与同日比价核对'));
  if (Array.isArray(card.domestic_peers) && card.domestic_peers.length) {
    for (const dp of card.domestic_peers) {
      const row = node('div', null, 'futures-margin-row');
      const top = node('div', null, 'futures-margin-head');
      const pWrap = node('div', null, 'futures-global-row-title');
      const pLink = node('a', dp.name + ' (' + dp.symbol + ') ↗', 'futures-chain-link');
      pLink.href = productLink(dp.symbol);
      const [dpLabel, dpTone] = comparisonStatusMeta(dp.comparison_status);
      const dpPill = node('span', dpLabel, 'futures-pill');
      dpPill.setAttribute('data-tone', dpTone);
      pWrap.append(pLink, dpPill);
      top.append(pWrap);
      if (dp.close != null) {
        const chgTxt = formatSignedPct(dp.change_pct);
        const unitStr = dp.quote_unit ? (' ' + dp.quote_unit) : '';
        const dateStr = dp.domestic_as_of ? (' · ' + dp.domestic_as_of) : '';
        top.append(node('span', '国内收盘 ' + dp.close + unitStr + (chgTxt ? ' (' + chgTxt + ')' : '') + dateStr, 'futures-margin-val'));
      } else {
        top.append(node('span', '国内日线待核', 'futures-meta'));
      }
      row.append(top);
      let peerHint = dp.parity_note || dp.reason || '比价待核';
      if (dp.parity?.spread_anchor != null && !String(peerHint).includes(String(dp.parity.spread_anchor))) {
        peerHint += '（对比基准锚 ' + dp.parity.spread_anchor + ' ' + dp.parity.rmb_unit + '）';
      }
      row.append(node('p', peerHint, 'futures-margin-hint'));
      peersCard.append(row);
    }
  } else {
    peersCard.append(node('p', '暂无直接映射品种。', 'futures-meta'));
  }
  for (const sp of card.cross_spreads || []) {
    const spRow = node('div', null, 'futures-margin-row');
    const spTop = node('div', null, 'futures-margin-head');
    spTop.append(node('strong', sp.label), node('span', sp.value != null ? sp.value : (sp.reason || '待核'), 'futures-margin-val'));
    spRow.append(spTop);
    const legMeta = Array.isArray(sp.legs) && sp.legs.length
      ? sp.legs.map(l => l.code + ' ' + formatQuoteTimestamp(l.data_as_of, l.quote_time)).join(' / ')
      : '';
    const hintText = [legMeta, sp.value == null && sp.reason ? sp.reason : sp.hint].filter(Boolean).join(' · ');
    if (hintText) spRow.append(node('p', hintText, 'futures-meta'));
    peersCard.append(spRow);
  }
  leftCol.append(peersCard);

  const rightCol = node('div', null, 'futures-panel-group');
  rightCol.append(
    node('h2', '外盘技术结构', 'futures-section-title'),
    observation('技术面指标与多维诊断', card.technicals, (section, v) => {
      const gTechList = card.card_insights?.technicals || [];
      if (gTechList.length) {
        const wrap = node('div', null, 'futures-tech-matrix');
        for (const item of gTechList) {
          const row = node('div', null, 'futures-tech-item');
          const top = node('div', null, 'futures-tech-head');
          const left = node('div', null, 'futures-tech-title-wrap');
          left.append(node('strong', item.name));
          if (item.badge) {
            const pill = node('span', item.badge, 'futures-insight-pill');
            if (item.tone) pill.setAttribute('data-tone', item.tone);
            left.append(pill);
          }
          top.append(left, node('span', item.reading, 'futures-tech-reading'));
          row.append(top, node('p', item.explain, 'futures-tech-explain'));
          wrap.append(row);
        }
        section.append(wrap);
      }
      const rawDet = node('details', null, 'futures-tech-raw-details');
      rawDet.append(node('summary', '查看技术指标'));
      facts(rawDet, [
        ['MA5 / MA10 / MA20 / MA60', [v.ma5, v.ma10, v.ma20, v.ma60].map(n => value(n)).join(' / ')],
        ['20 / 60 日指数均线', [value(v.ema20), value(v.ema60)].join(' / ')],
        ['14 日趋势强度（ADX）', v.adx14],
        ['14 日平均真实波幅（ATR）', v.atr14],
        ['20 / 60 日年化波动率', [value(v.volatility20_pct, '%'), value(v.volatility60_pct, '%')].join(' / ')],
        ['20 / 60 / 250 日区间位置', [v.range20_pct, v.range60_pct, v.range250_pct].map(n => value(n, '%')).join(' / ')],
      ]);
      section.append(rawDet);
    })
  );
  panels.append(leftCol, rightCol);
  root.replaceChildren(panels);
}

let overviewTimer;
let overviewDeferredOnHidden = false;
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && overviewDeferredOnHidden && !symbol && !globalSymbol) {
      overviewDeferredOnHidden = false;
      load(true);
    }
  });
}
async function load(background = false) {
  clearTimeout(overviewTimer);
  if (background && typeof document !== 'undefined' && document.hidden) {
    overviewDeferredOnHidden = true;
    return;
  }
  if (!background) {
    root.hidden = false;
    root.setAttribute('aria-busy', 'true');
    status.textContent = '正在读取…';
    retry.hidden = true;
  }
  try {
    let data = null;
    if (!background && !symbol && !globalSymbol) {
      const boot = $('futures-bootstrap');
      if (boot && typeof boot.textContent === 'string' && boot.textContent.trim()) {
        try {
          data = JSON.parse(boot.textContent);
        } catch (_) {
          data = null;
        }
        boot.textContent = '';
        if (typeof boot.remove === 'function') boot.remove();
      }
    }
    if (!data) {
      const basePath = symbol
        ? '/api/futures/' + encodeURIComponent(symbol) + '/card'
        : globalSymbol
          ? '/api/futures/global/' + encodeURIComponent(globalSymbol) + '/card'
          : '/api/futures/universe';
      const path = background ? basePath + '?bg=1' : basePath;
      const response = await fetch(path, {cache: 'no-store'});
      if (response.status === 401 || response.status === 403) {
        location.assign('/login');
        return;
      }
      if (response.status === 404) {
        root.hidden = true;
        status.textContent = '该品种不在期货分析目录中。';
        return;
      }
      if (!response.ok) throw new Error(response.status === 429 ? '查询较频繁，请稍后重试。' : '资料暂时无法读取。');
      data = await response.json();
    }
    root.hidden = false;
    status.textContent = '';
    if (symbol) {
      renderCard(data);
      if (typeof window !== 'undefined' && window.PrismFuturesCopilot) {
        const prod = data.product || {};
        const pctObj = data.percentiles || {};
        const pct5 = pctObj.close_pct_5y;
        const pctTxt = (typeof pct5 === 'number' && Number.isFinite(pct5))
          ? ((pctObj.span_label || '近5年') + ' ' + formatPctReading(pct5) + '% 分位' + (isIsoDay(pctObj.data_as_of) ? ('（截止 ' + pctObj.data_as_of + '）') : ''))
          : '';
        const headline = data.causal_view?.headline || '';
        window.PrismFuturesCopilot.setContext({
          surface: 'futures_detail',
          symbol: prod.symbol || symbol,
          name: prod.name || symbol,
          summary: [pctTxt, headline].filter(Boolean).join(' · ')
        });
      }
    } else if (globalSymbol) {
      renderGlobalCard(data);
      if (typeof window !== 'undefined' && window.PrismFuturesCopilot) {
        const pctObj = data.percentiles || {};
        const pct5 = pctObj.close_pct_5y;
        const pctTxt = (typeof pct5 === 'number' && Number.isFinite(pct5) && isIsoDay(pctObj.data_as_of))
          ? ((pctObj.span_label || '历史') + ' ' + formatPctReading(pct5) + '% 分位（截止 ' + pctObj.data_as_of + '）')
          : '';
        window.PrismFuturesCopilot.setContext({
          surface: 'futures_global_detail',
          symbol: data.symbol || ('HF_' + globalSymbol),
          name: data.name || globalSymbol,
          summary: [data.exchange_name || data.exchange, pctTxt, data.role_note || ''].filter(Boolean).join(' · ')
        });
      }
    } else {
      const focused = root.contains && root.contains(document.activeElement) && document.activeElement.getAttribute('href');
      renderUniverse(data);
      if (typeof window !== 'undefined' && window.PrismFuturesCopilot) {
        window.PrismFuturesCopilot.setContext({
          surface: 'futures_radar',
          summary: '期货研究 V2 全市场极值与自动对账雷达'
        });
      }
      if (focused) [...root.querySelectorAll('.futures-tile')].find(link => link.getAttribute('href') === focused)?.focus();
      if (data.refreshing) overviewTimer = setTimeout(() => load(true), 10000);
    }
    if (typeof window !== 'undefined' && window.PrismGlossary && typeof window.PrismGlossary.scan === 'function') {
      window.PrismGlossary.scan(root);
    }
  } catch (error) {
    if (background) return;
    status.textContent = error instanceof TypeError ? '资料暂时无法读取。' : error.message;
    retry.hidden = false;
    retry.focus();
  } finally {
    root.setAttribute('aria-busy', 'false');
  }
}

const GUIDE_STORAGE_KEY = 'prism-futures-guide-seen-v1';
const OVERVIEW_TOUR_STEPS = [
  {
    sel: '.futures-radar',
    title: '全市场异动与自动对账雷达',
    text: '一进页面先看这里：系统自动筛出近 5 年价格高低极值（≥82% / ≤18% 分位）、产业链利润极值与主力换月跳空提醒，不用逐个品种翻找。',
    note: '运转机制：后台每 30 分钟自动巡检国内 80 个活跃品种与 16 个全球外盘基准并重算雷达，无需手动刷新触发。',
  },
  {
    sel: '#omniJumpBtn',
    title: '全域速查与秒跳 (/ 或 ⌘P)',
    text: '点击顶栏『速查 /』或按 /、⌘P，可跨市场搜索沪深北 A 股、自选股、80 个国内期货主力与 16 个全球外盘基准，也可直达七大工作区。',
    note: null,
  },
  {
    sel: '.futures-filter-deck, .futures-archetype-bar',
    title: '全球外盘基准与产业定价筛选',
    text: '支持全部市场、境内、外盘与六大产业原型双轴筛选；顶部境内涨跌分布条仅统计最新交易日有涨跌幅、未过期且当日无换月的可比品种。',
    note: null,
  },
  {
    sel: '.futures-tile',
    title: '品种卡片：5 年分位、同期季节性与基差/仓单信号',
    text: '卡片直观展示最新收盘、涨跌幅与 5 年历史分位条；底部直接标出历年同期分位与持仓拥挤分位，并在触发基差升贴水、仓单去累库或历史极值时高亮短标签，悬停带虚线术语可查看通俗解释。',
    note: null,
  },
  {
    sel: '#futuresCopilotLauncher, #futuresCopilotShell .copilot-hd, #futuresRailAgentBtn, #futuresTopbarAgentBtn',
    title: '跨模块随行 Agent',
    text: '点击底部浮岛或按 ⌘K 唤起 Agent，期货与股票工作区共享当前会话，Agent 会关联当前品种。若账号已开通「多席位投研顾问团」，输入 @ 或点击「@ 席位」即可直接点名 @司南 或 @投委会，并可在下拉框切换「投研团队引擎」与「单模型直连」。在 Agent 设置中可切换入口、配置投研画像和仓位盯盘，分开查看单模型请求和团队轮次。',
    note: '随时点击右上角「?」可再次打开本指引。',
  },
];

const DETAIL_TOUR_STEPS = [
  {
    sel: '.futures-causal-hero',
    title: '今日主线因果卡与 5 年分位温度计',
    text: '打开即秒出：用直白语言提炼当前核心矛盾与季节性锚点，配合近 5 年历史分位温度计一眼看清价格、基差和利润处于历史高位还是低位安全垫。',
    note: '确定性量化与本体规则实时拼装（60 秒内存缓存），零大模型等待。',
  },
  {
    sel: '.futures-chain-canvas',
    title: '细分产业链画布与期股联动',
    text: '沿航运物流、芳烃聚酯、纯碱玻璃、林浆纸或生猪禽蛋等细分产业链，查看上游原料、中游利润、期现库存和下游 A 股。点击关联龙头或中盘弹性联动标的，回到个股研究。',
    note: null,
  },
  {
    sel: '.futures-fund-research, .futures-global-linkage',
    title: '买方 vs 卖方基本面研究 & 内外盘四态同日比价',
    text: '在基本面顶部提炼「卖方主流共识（供需平衡表与成本估值）」与「买方交易预期差（多空抓手与抢跑计价）」，支持一键触发 AI 深度研判（7日缓存），并按外盘报价日期、分位实际样本跨度/截止日与离岸汇率时效展示四态比价及近 30 日机构研报脉络。',
    note: null,
  },
  {
    sel: '.futures-insight-box, .futures-tech-matrix, .futures-seats-tug',
    title: '现货基差成因 · 仓单折算 · 五维技术指标与前20会员席位',
    text: '自动定性现货升贴水成因与收敛推演、将郑商所“张”折算为实物吨位，同时展开均线/MACD/KDJ/BOLL/RSI&ATR 五维技术指标解读及交易所前 20 主力多空席位对比。',
    note: '可让随行 Agent 比较近月、主力和远月的结算价及展期收益率。仓单与持仓同日且单位可换算时，才给出仓单覆盖比例。',
  },
  {
    sel: '.futures-interpretation, .futures-card-market',
    title: 'AI 证据解读（智能预热 + 按需生成）',
    text: '异动品种后台会自动预核验生成解读；若尚未预热，点击「解读当前资料」即可即时触发，每句结论均附带 [F1] / [T1] 可溯源锚点并按数据指纹缓存复用。',
    note: null,
  },
  {
    sel: '.futures-scenarios-group',
    title: '可证伪情景路标 · 一键入账自动对账',
    text: '情景 A / B 给出明确的「如果…那么…」观测条件。点击卡片上的「加入判断账本」，系统会在后台每 30 分钟自动跟踪行情与库存，到期自动结算支持或证伪。',
    note: null,
  },
  {
    sel: '#journal-study',
    title: '我的判断账本与单项查证',
    text: '页面底部集中沉淀你的历史判断与自动对账记录（通用收盘判断须分别核验基准日与目标日上海时间 16:00 起采集的日线，盘中报价仅供参考；缺基线采集凭据的历史记录会单列「原依据不可核验」且不计入胜率）；如需单独核验某项细分指标或查看历史回放时点，展开「自定义指标核对与回放查证」即可。',
    note: '随时点击顶栏右上角「?」可重看本页指引。',
  },
  OVERVIEW_TOUR_STEPS.at(-1),
];

let tourState = null;

function markGuideSeen() {
  try {
    localStorage.setItem(GUIDE_STORAGE_KEY, '1');
  } catch (_) { /* Storage may be restricted in private browsing. */ }
  const banner = $('futures-guide-banner');
  if (banner) banner.hidden = true;
}

function findVisibleTarget(selector) {
  if (!selector || typeof document.querySelectorAll !== 'function') return null;
  for (const el of document.querySelectorAll(selector)) {
    if (!el.hidden && (typeof el.getClientRects !== 'function' || el.getClientRects().length > 0)) {
      return el;
    }
  }
  return null;
}

function positionFuturesTour() {
  if (!tourState?.tip) return;
  const tip = tourState.tip;
  const target = tourState.target;
  const vp = typeof window !== 'undefined' ? window.visualViewport : null;
  const vx = vp ? vp.offsetLeft : 0;
  const vy = vp ? vp.offsetTop : 0;
  const vw = vp ? vp.width : (document.documentElement.clientWidth || 1024);
  const vh = vp ? vp.height : (typeof window !== 'undefined' ? window.innerHeight : 768);
  const margin = 12;
  const gap = 10;
  tip.style.width = Math.max(240, Math.min(360, vw - margin * 2)) + 'px';
  const size = typeof tip.getBoundingClientRect === 'function' ? tip.getBoundingClientRect() : {width: 340, height: 210};
  let left = vx + (vw - size.width) / 2;
  let top = vy + (vh - size.height) / 2;
  if (target && typeof target.getBoundingClientRect === 'function') {
    const rect = target.getBoundingClientRect();
    left = rect.left;
    top = rect.bottom + gap;
    if (top + size.height > vy + vh - margin) {
      top = rect.top - size.height - gap;
    }
  }
  tip.style.left = Math.max(vx + margin, Math.min(left, vx + vw - size.width - margin)) + 'px';
  tip.style.top = Math.max(vy + margin, Math.min(top, vy + vh - size.height - margin)) + 'px';
}

function closeFuturesTour(restoreFocus = false) {
  if (!tourState) return;
  if (typeof window !== 'undefined' && tourState.reposition) {
    window.removeEventListener('resize', tourState.reposition);
    window.removeEventListener('scroll', tourState.reposition, true);
    window.removeEventListener('keydown', tourState.onKey);
    if (window.visualViewport) {
      window.visualViewport.removeEventListener('resize', tourState.reposition);
      window.visualViewport.removeEventListener('scroll', tourState.reposition);
    }
  }
  if (tourState.target?.classList?.remove) tourState.target.classList.remove('futures-tour-spot');
  if (tourState.overlay?.remove) tourState.overlay.remove();
  if (tourState.tip?.remove) tourState.tip.remove();
  tourState = null;
  if (restoreFocus) $('futures-help-btn')?.focus?.();
}

function renderFuturesTourStep() {
  if (!tourState || !document.body) return;
  const step = tourState.steps[tourState.index];
  if (!step) {
    closeFuturesTour(true);
    return;
  }
  if (tourState.target?.classList?.remove) tourState.target.classList.remove('futures-tour-spot');
  if (tourState.overlay?.remove) tourState.overlay.remove();
  if (tourState.tip?.remove) tourState.tip.remove();

  const target = findVisibleTarget(step.sel);
  if (target && typeof target.scrollIntoView === 'function') {
    target.scrollIntoView({block: 'nearest', inline: 'nearest'});
  }
  tourState.target = target;
  if (target?.classList?.add) target.classList.add('futures-tour-spot');

  const overlay = node('div', null, 'futures-tour-overlay');
  overlay.id = 'futures-tour-overlay';
  overlay.addEventListener('click', () => {
    if (!tourState) return;
    if (tourState.index >= tourState.steps.length - 1) closeFuturesTour(true);
    else {
      tourState.index += 1;
      renderFuturesTourStep();
    }
  });

  const tip = node('div', null, 'futures-tour-tip');
  tip.id = 'futures-tour-tip';
  tip.setAttribute('role', 'dialog');
  tip.setAttribute('aria-modal', 'true');
  tip.setAttribute('aria-label', step.title);
  if (!tip.style) tip.style = {};

  const head = node('div', null, 'futures-tour-head');
  head.append(
    node('strong', step.title),
    node('span', (tourState.index + 1) + ' / ' + tourState.steps.length, 'futures-tour-idx')
  );
  const closeBtn = node('button', '×', 'futures-tour-close');
  closeBtn.type = 'button';
  closeBtn.setAttribute('aria-label', '关闭指引');
  closeBtn.addEventListener('click', () => closeFuturesTour(true));
  head.append(closeBtn);

  const body = node('p', step.text, 'futures-tour-body');
  tip.append(head, body);
  if (step.note) tip.append(node('p', step.note, 'futures-tour-note'));

  const acts = node('div', null, 'futures-tour-acts');
  if (tourState.index > 0) {
    const prevBtn = node('button', '← 上一步', 'futures-tour-btn');
    prevBtn.type = 'button';
    prevBtn.addEventListener('click', () => {
      tourState.index -= 1;
      renderFuturesTourStep();
    });
    acts.append(prevBtn);
  }
  const isLast = tourState.index >= tourState.steps.length - 1;
  const nextBtn = node('button', isLast ? '完成' : '下一步 →', 'futures-tour-btn futures-tour-btn-primary');
  nextBtn.type = 'button';
  nextBtn.addEventListener('click', () => {
    if (isLast) closeFuturesTour(true);
    else {
      tourState.index += 1;
      renderFuturesTourStep();
    }
  });
  acts.append(nextBtn);
  tip.append(acts);

  tourState.overlay = overlay;
  tourState.tip = tip;
  document.body.append(overlay, tip);
  positionFuturesTour();
  nextBtn.focus?.();
}

function startFuturesTour() {
  if (!document.body) return;
  markGuideSeen();
  closeFuturesTour(false);
  const rawSteps = (symbol || globalSymbol) ? DETAIL_TOUR_STEPS : OVERVIEW_TOUR_STEPS;
  const activeSteps = rawSteps.filter(s => !s.sel || findVisibleTarget(s.sel));
  const steps = activeSteps.length ? activeSteps : [OVERVIEW_TOUR_STEPS.at(-1)];
  const reposition = () => positionFuturesTour();
  const onKey = ev => {
    if (ev.key === 'Escape') {
      ev.preventDefault();
      closeFuturesTour(true);
    }
  };
  tourState = {steps, index: 0, target: null, overlay: null, tip: null, reposition, onKey};
  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('resize', reposition);
    window.addEventListener('scroll', reposition, true);
    window.addEventListener('keydown', onKey);
    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', reposition);
      window.visualViewport.addEventListener('scroll', reposition);
    }
  }
  renderFuturesTourStep();
}

try {
  const theme = localStorage.getItem('cl-theme');
  if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
} catch (_) { /* System theme remains available. */ }
try {
  const guideBanner = $('futures-guide-banner');
  if (guideBanner && !localStorage.getItem(GUIDE_STORAGE_KEY)) guideBanner.hidden = false;
} catch (_) { /* Keep guide accessible via header ? button. */ }
$('futures-help-btn')?.addEventListener?.('click', startFuturesTour);
$('futures-guide-start')?.addEventListener?.('click', startFuturesTour);
$('futures-guide-dismiss')?.addEventListener?.('click', markGuideSeen);
$('all-futures').hidden = !(symbol || globalSymbol);
retry.addEventListener('click', () => load());
load();
