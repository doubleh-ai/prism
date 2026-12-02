(function (window) {
  'use strict';

  const DOMESTIC = [
    ["AU", "沪金", "SHFE"],
    ["AG", "沪银", "SHFE"],
    ["CU", "沪铜", "SHFE"],
    ["AL", "沪铝", "SHFE"],
    ["ZN", "沪锌", "SHFE"],
    ["PB", "沪铅", "SHFE"],
    ["NI", "沪镍", "SHFE"],
    ["SN", "沪锡", "SHFE"],
    ["AO", "氧化铝", "SHFE"],
    ["AD", "铸造铝合金", "SHFE"],
    ["RB", "螺纹钢", "SHFE"],
    ["HC", "热卷", "SHFE"],
    ["WR", "线材", "SHFE"],
    ["SS", "不锈钢", "SHFE"],
    ["FU", "燃料油", "SHFE"],
    ["BU", "石油沥青", "SHFE"],
    ["RU", "天然橡胶", "SHFE"],
    ["BR", "合成胶", "SHFE"],
    ["SP", "纸浆", "SHFE"],
    ["SC", "原油", "INE"],
    ["LU", "低硫燃料油", "INE"],
    ["NR", "20号胶", "INE"],
    ["BC", "国际铜", "INE"],
    ["EC", "集运欧线", "INE"],
    ["JM", "焦煤", "DCE"],
    ["J", "焦炭", "DCE"],
    ["I", "铁矿石", "DCE"],
    ["C", "玉米", "DCE"],
    ["CS", "玉米淀粉", "DCE"],
    ["A", "豆一", "DCE"],
    ["B", "豆二", "DCE"],
    ["M", "豆粕", "DCE"],
    ["Y", "豆油", "DCE"],
    ["P", "棕榈油", "DCE"],
    ["LH", "生猪", "DCE"],
    ["JD", "鸡蛋", "DCE"],
    ["RR", "粳米", "DCE"],
    ["L", "塑料", "DCE"],
    ["V", "PVC", "DCE"],
    ["PP", "聚丙烯", "DCE"],
    ["EG", "乙二醇", "DCE"],
    ["EB", "苯乙烯", "DCE"],
    ["BZ", "纯苯", "DCE"],
    ["PG", "液化气", "DCE"],
    ["LG", "原木", "DCE"],
    ["FB", "纤维板", "DCE"],
    ["BB", "胶合板", "DCE"],
    ["CF", "棉花", "CZCE"],
    ["CY", "棉纱", "CZCE"],
    ["SR", "白糖", "CZCE"],
    ["TA", "PTA", "CZCE"],
    ["PX", "对二甲苯", "CZCE"],
    ["PF", "短纤", "CZCE"],
    ["PR", "瓶片", "CZCE"],
    ["MA", "甲醇", "CZCE"],
    ["FG", "玻璃", "CZCE"],
    ["SA", "纯碱", "CZCE"],
    ["SH", "烧碱", "CZCE"],
    ["UR", "尿素", "CZCE"],
    ["SF", "硅铁", "CZCE"],
    ["SM", "锰硅", "CZCE"],
    ["AP", "苹果", "CZCE"],
    ["CJ", "红枣", "CZCE"],
    ["PK", "花生", "CZCE"],
    ["OI", "菜籽油", "CZCE"],
    ["RM", "菜籽粕", "CZCE"],
    ["RS", "油菜籽", "CZCE"],
    ["SI", "工业硅", "GFEX"],
    ["LC", "碳酸锂", "GFEX"],
    ["PS", "多晶硅", "GFEX"],
    ["PT", "铂", "GFEX"],
    ["PD", "钯", "GFEX"],
    ["IF", "沪深300股指", "CFFEX"],
    ["IH", "上证50股指", "CFFEX"],
    ["IC", "中证500股指", "CFFEX"],
    ["IM", "中证1000股指", "CFFEX"],
    ["TS", "2年期国债", "CFFEX"],
    ["TF", "5年期国债", "CFFEX"],
    ["T", "10年期国债", "CFFEX"],
    ["TL", "30年期国债", "CFFEX"],
  ];

  const GLOBAL = [
    ["CL", "WTI 纽约原油", "NYMEX"],
    ["OIL", "布伦特原油", "ICE"],
    ["NG", "美国天然气", "NYMEX"],
    ["GC", "COMEX 纽约黄金", "COMEX"],
    ["SI", "COMEX 纽约白银", "COMEX"],
    ["CAD", "LME 伦敦期铜", "LME"],
    ["HG", "COMEX 美铜", "COMEX"],
    ["AHD", "LME 伦敦期铝", "LME"],
    ["NID", "LME 伦敦期镍", "LME"],
    ["SND", "LME 伦敦期锡", "LME"],
    ["ZSD", "LME 伦敦期锌", "LME"],
    ["S", "CBOT 美豆", "CBOT"],
    ["SM", "CBOT 美豆粕", "CBOT"],
    ["BO", "CBOT 美豆油", "CBOT"],
    ["C", "CBOT 美玉米", "CBOT"],
    ["CT", "ICE 美棉", "ICE"],
  ];

  const WORKSPACES = [
    { name: '行情工作区', mode: 'market', marketTab: 'quote' },
    { name: '期货研究总览', href: '/futures' },
    { name: '盘后龙虎榜', mode: 'lhb' },
    { name: '风向雷达', mode: 'radar' },
    { name: '圈内情报', mode: 'intel' },
    { name: '研究与复盘', mode: 'reports' },
    { name: '全市场选股', mode: 'market', marketTab: 'screener', gate: 'quant_screener' },
    { name: '指标实验室', mode: 'market', marketTab: 'library', gate: 'indicator_lab' },
    { name: '实盘与模拟', mode: 'trade', gate: 'exec_ticket,shadow_paper,holdings_ocr' }
  ];
  const FILTERS = {
    all: '全部',
    stock: 'A股',
    futures: '国内期货',
    global_futures: '全球外盘',
    workspace: '工作区'
  };
  const HOT = { futures: ['AU', 'CF', 'JM', 'RB', 'SC', 'IF'], global_futures: ['CL', 'GC'] };
  if (!window || !window.document) return;
  const document = window.document;
  const onPrism = function () { return window.location.pathname === '/prism'; };
  let dialog, input, list, status, filters, previousFocus;
  let category = 'all';
  let rows = [];
  let active = -1;
  let live = [];
  let searchSeq = 0;
  let timer;
  let searchStatus = '';

  function futureItems(tuples, kind) {
    return tuples.map(function ([code, name, exchange]) {
      return { code, name, exchange, kind };
    });
  }

  function domesticItems() {
    const items = new Map(futureItems(DOMESTIC, 'futures').map(function (item) {
      return [item.code, item];
    }));
    const universe = window.__FUTURES_UNIVERSE;
    if (universe && typeof universe === 'object') {
      Object.entries(universe).forEach(function ([key, entry]) {
        const data = Array.isArray(entry)
          ? { symbol: entry[0], name: entry[1], exchange: entry[2] }
          : typeof entry === 'string' ? { exchange: entry } : (entry || {});
        const code = String(data.symbol || data.code || key).toUpperCase();
        if (!/^[A-Z][A-Z0-9]*$/.test(code)) return;
        const existing = items.get(code);
        if (!existing && (!data.name || !data.exchange)) return;
        items.set(code, Object.assign({}, existing, data, {
          code, kind: 'futures',
          name: data.name || existing.name,
          exchange: data.exchange || existing.exchange
        }));
      });
    }
    return Array.from(items.values());
  }

  function stockItems(entries, kind) {
    if (!Array.isArray(entries)) return [];
    return entries.filter(function (item) { return item && item.ticker; }).map(function (item) {
      return { code: String(item.ticker), name: String(item.name || item.ticker), kind };
    });
  }

  function rank(item, query) {
    const code = String(item.code || '').toUpperCase();
    const name = item.name.toUpperCase();
    if (code === query) return 0;
    if (code.startsWith(query) || name.startsWith(query)) return 1;
    if (code.includes(query) || name.includes(query)) return 2;
    return 3;
  }

  function getResults() {
    const app = window.App;
    const query = input.value.trim().toUpperCase();
    const watch = stockItems(app && app._watchlist, 'watchlist');
    const watched = new Set(watch.map(function (item) { return item.code; }));
    const workspaces = WORKSPACES.filter(function (item) {
      return !item.gate || (onPrism() && (!app || !app._featuresLoaded || app.hasFeature(item.gate)));
    }).map(function (item) {
      return Object.assign({ kind: 'workspace' }, item);
    });
    const futures = domesticItems().concat(futureItems(GLOBAL, 'global_futures'));
    const items = query
      ? watch.concat(workspaces, futures, live.filter(function (item) { return !watched.has(item.code); }))
      : watch.slice(0, 6).concat(workspaces, futures.filter(function (item) {
        return HOT[item.kind].includes(item.code);
      }));
    const matches = items.filter(function (item) {
      const kind = item.kind === 'watchlist' ? 'stock' : item.kind;
      return (category === 'all' || category === kind)
        && (!query || item.kind === 'stock' || rank(item, query) < 3);
    });
    if (query) matches.sort(function (a, b) { return rank(a, query) - rank(b, query); });
    return matches.slice(0, 24);
  }

  function badge(item) {
    if (item.kind === 'watchlist') return '自选 · A股';
    return FILTERS[item.kind] + (item.exchange ? ' · ' + item.exchange : '');
  }

  function select(index, scroll) {
    active = index;
    Array.from(list.children).forEach(function (row, i) {
      row.classList.toggle('is-active', i === active);
      row.setAttribute('aria-selected', String(i === active));
    });
    if (active < 0) {
      input.removeAttribute('aria-activedescendant');
      return;
    }
    const row = list.children[active];
    input.setAttribute('aria-activedescendant', row.id);
    if (scroll && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
  }

  function render(preserveSelection) {
    const previous = preserveSelection ? rows[active] : null;
    rows = getResults();
    list.replaceChildren();
    rows.forEach(function (item, index) {
      const row = document.createElement('div');
      const label = document.createElement('span');
      const tag = document.createElement('span');
      row.id = 'omni-result-' + index;
      row.className = 'omni-result';
      row.setAttribute('role', 'option');
      label.className = 'omni-result-label';
      label.textContent = item.code ? item.code + '  ' + item.name : item.name;
      tag.className = 'omni-result-badge';
      tag.textContent = badge(item);
      row.append(label, tag);
      row.addEventListener('click', function () { navigate(item); });
      list.append(row);
    });
    const index = previous ? rows.findIndex(function (item) {
      return item.kind === previous.kind && item.code === previous.code && item.name === previous.name;
    }) : -1;
    select(rows.length ? Math.max(index, 0) : -1, Boolean(previous));
    if (!previous) list.scrollTop = 0;
    status.textContent = searchStatus || (rows.length ? '' : '暂无匹配结果');
    status.hidden = !status.textContent;
  }

  function search() {
    window.clearTimeout(timer);
    const seq = ++searchSeq;
    const query = input.value.trim();
    const fetchStocks = query && (category === 'all' || category === 'stock');
    live = [];
    searchStatus = fetchStocks ? '正在搜索 A股…' : '';
    render();
    if (!fetchStocks) return;
    timer = window.setTimeout(async function () {
      try {
        const response = await window.fetch('/api/search?q=' + encodeURIComponent(query) + '&limit=8&bg=1', {
          credentials: 'same-origin',
          cache: 'no-store'
        });
        if (!response.ok) throw new Error('Stock search failed');
        const data = await response.json();
        if (seq !== searchSeq) return;
        live = stockItems(data.hits, 'stock');
        searchStatus = '';
      } catch (_) {
        if (seq !== searchSeq) return;
        searchStatus = 'A股搜索暂不可用';
      }
      render(true);
    }, 140);
  }

  function navigate(item) {
    close();
    const app = window.App;
    if (item.kind === 'stock' || item.kind === 'watchlist') {
      if (onPrism() && app && typeof app._selectStock === 'function') {
        if (typeof app._openMarketNav === 'function') app._openMarketNav('quote');
        else if (typeof app.switchMode === 'function') app.switchMode('market');
        app._selectStock(item.code, item.name);
      } else {
        window.location.href = '/prism?mode=market&ticker=' + encodeURIComponent(item.code);
      }
    } else if (item.kind === 'futures' || item.kind === 'global_futures') {
      const param = item.kind === 'futures' ? 'symbol' : 'global';
      window.location.href = '/futures?' + param + '=' + encodeURIComponent(item.code);
    } else if (item.href) {
      window.location.href = item.href;
    } else if (onPrism() && app) {
      if (item.marketTab && typeof app._openMarketNav === 'function') app._openMarketNav(item.marketTab);
      else app.switchMode(item.mode);
    } else {
      const aliases = { screener: 'screener', library: 'indicators' };
      window.location.href = '/prism?mode=' + encodeURIComponent(aliases[item.marketTab] || item.mode);
    }
  }

  function setCategory(kind) {
    category = kind;
    Array.from(filters.children).forEach(function (button) {
      button.setAttribute('aria-pressed', String(button.dataset.kind === kind));
    });
    search();
  }

  function build() {
    dialog = document.createElement('dialog');
    dialog.className = 'omni-dialog';
    dialog.setAttribute('aria-label', '全域速查与秒跳');
    dialog.innerHTML =
      '<header class="omni-header">' +
        '<input class="omni-input" type="search" placeholder="搜索股票、期货或工作区" aria-label="搜索股票、期货或工作区" ' +
          'role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="omni-results" autocomplete="off">' +
        '<div class="omni-filters" role="group" aria-label="结果分类"></div>' +
      '</header>' +
      '<div id="omni-results" class="omni-results" role="listbox" aria-label="速查结果"></div>' +
      '<p class="omni-status" role="status" hidden></p>' +
      '<footer class="omni-footer">↑↓ 选择 · Enter 直达 · Esc 关闭</footer>';
    input = dialog.querySelector('input');
    filters = dialog.querySelector('.omni-filters');
    list = dialog.querySelector('.omni-results');
    status = dialog.querySelector('.omni-status');
    Object.keys(FILTERS).forEach(function (kind) {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.kind = kind;
      button.textContent = FILTERS[kind];
      button.addEventListener('click', function () { setCategory(kind); });
      filters.append(button);
    });
    input.addEventListener('input', search);
    dialog.addEventListener('click', function (ev) {
      if (ev.target === dialog) close();
    });
    dialog.addEventListener('cancel', function (ev) {
      ev.preventDefault();
      close();
    });
    dialog.addEventListener('keydown', function (ev) {
      if (ev.isComposing) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (!rows.length) return;
        const step = ev.key === 'ArrowDown' ? 1 : -1;
        input.focus();
        select((active + step + rows.length) % rows.length, true);
      } else if (ev.key === 'Enter' && ev.target === input) {
        ev.preventDefault();
        if (rows[active]) navigate(rows[active]);
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        close();
      }
    });
    document.body.append(dialog);
  }

  function open() {
    if (!document.body || (dialog && dialog.open)) return;
    if (!dialog) build();
    previousFocus = document.activeElement;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    input.value = '';
    setCategory('all');
    input.focus();
  }

  function close() {
    if (!dialog || !dialog.open) return;
    ++searchSeq;
    window.clearTimeout(timer);
    if (typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
    if (previousFocus && previousFocus.isConnected) previousFocus.focus();
  }

  function toggle() {
    if (dialog && dialog.open) close();
    else open();
  }

  document.addEventListener('keydown', function (ev) {
    if (ev.isComposing) return;
    if ((ev.metaKey || ev.ctrlKey) && !ev.shiftKey && !ev.altKey && String(ev.key || '').toLowerCase() === 'p') {
      ev.preventDefault();
      if (!ev.repeat) toggle();
    } else if (ev.key === '/' && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
      const focused = document.activeElement;
      if (focused && (/^(INPUT|TEXTAREA|SELECT)$/.test(focused.tagName) || focused.isContentEditable)) return;
      if (document.querySelector('dialog[open]')) return;
      ev.preventDefault();
      open();
    }
  });

  window.PrismOmniJump = { open, close, toggle };
})(typeof window === 'undefined' ? null : window);
