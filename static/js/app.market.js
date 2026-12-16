/* ═══════════════════════════════════════
   Prism — Application Logic (v0.8 split)
   ═══════════════════════════════════════ */

Object.assign(App, {
  _currentKlineLimit: 120,
  _klinePeriodLimits: {'60m':80, '1d':120, '1w':104, '1m':60},
  _klineMaVisible: {MA5:true, MA10:true, MA20:true, MA60:false},
  _currentAdjustment: 'qfq',
  _klineSubPane: 'macd',
  _klineBollVisible: false,
  _klineVpocVisible: true,
  _klineCompare: null,
  _privateStockAnnotations: null,
  _lastQuantCheckup: null,
  _activeDockBacktest: null,
  _cockpitChains: null,
  _currentLatestPrice: null,

  /* ═══ 股票与量化主工作台 ═══ */
  _mode: 'market',
  _watchlist: [],
  _currentTicker: null,
  _currentName: '',
  _currentPeriod: '1d',
  _klineChart: null,
  _watchlistTimer: null,
  _marketSidebarDebounce: null,
  _klineResizeBound: false,
  _tickerNames: {},   // ticker → name cache, populated from search results

  _hasContextSidebar: function() {
    return this._mode === 'radar' ||
      (this._mode === 'reports' && this._researchLibraryTab === 'reports') ||
      (this._mode === 'market' && (!this._marketWorkspaceTab || this._marketWorkspaceTab === 'quote'));
  },

  _syncContextSidebar: function() {
    var sideMarket = document.getElementById('sidebarMarket');
    var toggle = document.getElementById('sidebarToggleBtn');
    var available = this._hasContextSidebar();
    if (sideMarket) sideMarket.style.display = this._mode === 'market' && available ? '' : 'none';
    if (toggle) toggle.hidden = !available;
  },

  switchMode: function(mode) {
    if (!['market', 'reports', 'radar', 'intel', 'lhb'].includes(mode)) mode = 'market';
    if (mode === this._mode) return;
    this._mode = mode;
    try { if (this.user) localStorage.setItem('prism-last-pillar:' + this.user, mode); } catch(e) {}
    var telemetryFeature = mode === 'reports' ? 'report' : mode;
    if (this._trackUiEvent) {
      this._trackUiEvent(telemetryFeature, 'open');
    }
    var shell = document.getElementById('appShell');
    if (shell) shell.setAttribute('data-mode', mode);
    var sideReports = document.getElementById('sidebarReports');
    var sideRadar = document.getElementById('sidebarRadar');
    var panelMarket = document.getElementById('marketPanel');
    var panelReports = document.getElementById('reportsPanel');
    var panelRadar = document.getElementById('radarPanel');
    var panelIntel = document.getElementById('intelPanel');
    var panelLhb = document.getElementById('lhbPanel');
    this._syncContextSidebar();
    if (sideReports) sideReports.style.display = mode === 'reports' ? '' : 'none';
    if (sideRadar) sideRadar.style.display = mode === 'radar' ? '' : 'none';
    if (panelMarket) panelMarket.style.display = mode === 'market' ? 'flex' : 'none';
    if (panelReports) panelReports.style.display = mode === 'reports' ? 'flex' : 'none';
    if (panelRadar) panelRadar.style.display = mode === 'radar' ? 'flex' : 'none';
    if (panelIntel) panelIntel.style.display = mode === 'intel' ? 'flex' : 'none';
    if (panelLhb) panelLhb.style.display = mode === 'lhb' ? 'flex' : 'none';
    try {
      if (typeof window !== 'undefined' && window.history && typeof window.history.replaceState === 'function' && window.location && window.location.pathname === '/prism') {
        var u = new URL(window.location.href);
        if (mode === 'market') u.searchParams.delete('mode');
        else u.searchParams.set('mode', mode);
        if (mode !== 'radar') u.searchParams.delete('radar');
        window.history.replaceState(null, '', u.pathname + (u.search ? u.search : ''));
      }
    } catch (e) {}

    var btns = document.querySelectorAll('.icon-rail-btn[data-mode]');
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle('active', btns[i].getAttribute('data-mode') === mode);
    }
    if (mode === 'market') {
      if (this._initMarketWorkbench) this._initMarketWorkbench();
      if (!this._currentTicker) this._showMarketEmpty();
      this._renderWatchlist();
      this._loadWatchlist();
      this._startWatchlistRefresh(true);
      var selfMkt = this;
      setTimeout(function() {
        if (selfMkt._mode === 'market' && !selfMkt._indicatorsLoadedOnce) {
          selfMkt._indicatorsLoadedOnce = true;
          selfMkt._loadIndicators();
        }
      }, 600);
      this._warmupSearch();
    } else if (mode === 'radar') {
      this._stopWatchlistRefresh();
      if (window.PrismRadar && typeof window.PrismRadar.renderWorkspace === 'function') {
        window.PrismRadar.renderWorkspace();
      }
    } else if (mode === 'intel') {
      this._stopWatchlistRefresh();
      if (window.PrismIntel && typeof window.PrismIntel.renderWorkspace === 'function') {
        window.PrismIntel.renderWorkspace();
      }
    } else if (mode === 'lhb') {
      this._stopWatchlistRefresh();
      if (window.PrismLhb && typeof window.PrismLhb.open === 'function') {
        window.PrismLhb.open();
      }
    } else if (mode === 'reports') {
      this._stopWatchlistRefresh();
      this._initReports();
    }
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
  },

  _backToMarketCockpit: function() {
    this._marketSelectionSeq = (this._marketSelectionSeq || 0) + 1;
    this._currentTicker = null;
    this._currentName = '';
    this._currentLatestPrice = null;
    this._invalidateKline();
    this._observeKlineWidth(null);
    this._renderWatchlist();
    this._showMarketEmpty();
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
  },

  _showMarketEmpty: function() {
    var inner = document.getElementById('marketPanelInner');
    if (!inner || this._currentTicker) return;
    var thermometerHtml = '<section id="marketThermometer" class="market-thermometer" aria-labelledby="marketThermometerTitle">' +
      '<div class="market-card-hd"><h3 id="marketThermometerTitle">市场广度与<span tabindex="0" data-prism-tip-term="情绪温度">情绪温度计</span></h3><span class="market-card-meta">全市场日内同步</span></div>' +
      '<div class="market-thermometer__body" aria-live="polite"><p class="market-sensor-note">市场广度同步中…</p></div></section>';
    var flowsHtml = '<section id="marketEtfFlowsBox" class="market-etf-flows" aria-labelledby="marketEtfFlowsTitle">' +
      '<div class="market-card-hd"><h3 id="marketEtfFlowsTitle">核心 ETF <span tabindex="0" data-prism-tip-term="份额净申赎">份额申赎流向</span> · <span tabindex="0" data-prism-tip-term="聪明钱底背离">聪明钱底背离</span>矩阵</h3><span class="market-card-meta">按申赎净额与信号排序</span></div>' +
      '<div class="market-etf-flows__body" aria-live="polite"><p class="market-sensor-note">份额披露同步中…</p></div></section>';
    var watch = this._watchlist || [];
    var starters = [
      ['600519', '贵州茅台'],
      ['300750', '宁德时代'],
      ['601899', '紫金矿业'],
      ['002594', '比亚迪'],
      ['688012', '中微公司'],
      ['601088', '中国神华']
    ];
    if (!watch.length) {
      inner.innerHTML =
        '<div class="market-cockpit market-cockpit--empty">' +
          '<div class="market-calm-empty market-terminal-strip">' +
            '<div class="market-terminal-strip__copy">' +
              '<span class="market-terminal-strip__eyebrow"><i class="terminal-live-dot" aria-hidden="true"></i>PRISM TERMINAL · A 股与跨资产终端</span>' +
              '<h3>选择或搜索标的开始看盘</h3>' +
              '<p>左侧自选池实时联动，点选直接进入 K 线、财务估值与产业传导；<kbd>/</kbd> 秒跳、<kbd>⌘K</kbd> 唤起 Agent。</p>' +
            '</div>' +
            '<div class="market-calm-chips">' +
              starters.map(function(s) {
                return '<button type="button" class="qa-chip" onclick="App._selectStock(\'' + s[0] + '\',\'' + s[1] + '\')"><b>' + s[1] + '</b><small>' + s[0] + '</small></button>';
              }).join('') +
            '</div>' +
          '</div>' +
          '<div class="market-terminal-bento">' + thermometerHtml + flowsHtml + '</div>' +
        '</div>';
      this._loadMarketThermometer(inner.querySelector('#marketThermometer'));
      this._loadMarketEtfFlows(inner.querySelector('#marketEtfFlowsBox'));
      this._scanMarketGlossary(inner);
      return;
    }

    var watchHtml = '<div class="market-watch-grid">' + watch.map(function(w) {
      var pctVal = w.pct == null ? null : Number(w.pct);
      var pctTxt = pctVal == null ? '—' : ((pctVal >= 0 ? '+' : '') + pctVal.toFixed(2) + '%');
      var cls = pctVal == null ? '' : (pctVal >= 0 ? 'watchlist-item__pct--up' : 'watchlist-item__pct--down');
      var pr = w.price == null ? '—' : Number(w.price).toFixed(Number(w.price) >= 100 ? 2 : 3);
      return '<button type="button" class="market-watch-card" onclick="App._selectStock(\'' + escAttr(w.ticker) + '\',\'' + escAttr(w.name || '') + '\')">' +
        '<div class="market-watch-card__top"><strong>' + esc(w.name || w.ticker) + '</strong><small style="color:var(--text3);font-family:var(--mono);">' + esc(w.ticker) + '</small></div>' +
        '<div class="market-watch-card__num"><b style="font-size:17px;font-family:var(--mono);">' + pr + '</b><span class="' + cls + '" style="font-weight:600;font-size:12px;font-family:var(--mono);">' + pctTxt + '</span></div>' +
      '</button>';
    }).join('') + '</div>';

    inner.innerHTML =
      '<div class="market-cockpit">' +
        '<div class="market-watch-head">' +
          '<div><h3 style="margin:0;font-size:16px;font-weight:600;">我的自选股 (' + watch.length + ')</h3><span style="font-size:12px;color:var(--text3);">点击任意标的进入 K 线、财务估值与上下游商品联动复盘</span></div>' +
          '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">' +
            '<button type="button" class="copilot-trigger-chip" onclick="App.intervene(\'请读取我的自选股池最新行情，先给 3 行核心异动结论，再简明列出今日值得重点关注的标的与潜在风险点。\',\'prism-research\',\'compact\')">Agent 扫描自选异动</button>' +
            '<a href="/futures" class="market-futures-jump">期货全品种极值 ↗</a>' +
          '</div>' +
        '</div>' +
        watchHtml + '<div class="market-terminal-bento">' + thermometerHtml + flowsHtml + '</div>' +
      '</div>';
    this._loadMarketThermometer(inner.querySelector('#marketThermometer'));
    this._loadMarketEtfFlows(inner.querySelector('#marketEtfFlowsBox'));
    this._scanMarketGlossary(inner);
  },

  _readMarketSensor: async function(url) {
    try {
      var response = await this.api(url);
      return response.ok ? await response.json() : null;
    } catch (error) {
      return null;
    }
  },

  _scanMarketGlossary: function(root) {
    if (window.PrismGlossary && typeof window.PrismGlossary.scan === 'function') {
      window.PrismGlossary.scan(root);
    }
  },

  _marketSensorSource: function(row) {
    var url = publicSourceUrl(row.source_url);
    var label = esc(row.source || '公开来源');
    return url ? '<a href="' + escAttr(url) + '" target="_blank" rel="noopener noreferrer">' + label + '</a>' : esc(row.source);
  },

  _loadMarketThermometer: async function(box) {
    var body = box && box.querySelector('.market-thermometer__body');
    if (!body) return;
    var owner = this.user;
    var read = this._marketThermometerRead;
    if (!read || read.owner !== owner || Date.now() >= read.expires) {
      read = {
        owner: owner,
        expires: Date.now() + 120000,
        result: this._readMarketSensor('/api/market/thermometer?bg=1')
      };
      this._marketThermometerRead = read;
    }
    var data = await read.result;
    if (box.isConnected === false || this._currentTicker || this.user !== owner) return;
    var breadth = data && data.breadth_summary;
    if (!breadth || ![breadth.advancers, breadth.decliners, breadth.limit_up_count, breadth.limit_down_count,
      breadth.broken_limit_rate_pct, breadth.sentiment_score].some(Number.isFinite)) {
      body.innerHTML = '<p class="market-sensor-note">市场广度暂不可用</p>';
      return;
    }
    var count = function(value) { return Number.isInteger(value) && value >= 0 ? value.toLocaleString('zh-CN') : '—'; };
    var scoreNum = Number.isFinite(breadth.sentiment_score) ? Math.min(100, Math.max(0, breadth.sentiment_score)) : 50;
    var scoreText = Number.isFinite(breadth.sentiment_score) ? breadth.sentiment_score : '—';
    var regimeText = breadth.sentiment_regime ? esc(breadth.sentiment_regime) : '市场常态';
    var adv = Number.isFinite(breadth.advancers) && breadth.advancers > 0 ? breadth.advancers : 0;
    var dec = Number.isFinite(breadth.decliners) && breadth.decliners > 0 ? breadth.decliners : 0;
    var totalAD = adv + dec;
    var upPct = totalAD > 0 ? ((adv / totalAD) * 100).toFixed(1) : '50.0';
    var downPct = totalAD > 0 ? (100 - parseFloat(upPct)).toFixed(1) : '50.0';
    var pills = [
      ['涨跌家数', '涨跌家数比', '涨 ' + count(breadth.advancers) + ' / 跌 ' + count(breadth.decliners)],
      ['涨跌停', '涨跌停', '涨 ' + count(breadth.limit_up_count) + ' / 跌 ' + count(breadth.limit_down_count)],
      ['炸板率', '炸板率', Number.isFinite(breadth.broken_limit_rate_pct) ? breadth.broken_limit_rate_pct.toFixed(1) + '%' : '—'],
      ['情绪温度', '情绪温度', totalAD > 0 ? upPct + '% 多头占比' : '—']
    ];
    var observed = typeof breadth.data_as_of === 'string' ? breadth.data_as_of.slice(0, 16).replace('T', ' ') : '';
    var note = breadth.status === 'stale' ? '行情已延迟' : breadth.status === 'partial' ? '部分指标暂缺' : '';
    var heroBand = '<div class="thermo-hero-band">' +
      '<div class="thermo-hero-score"><strong>' + scoreText + ' 分</strong></div>' +
      '<div class="thermo-hero-meta"><em class="thermo-regime-pill" data-tone="' + (scoreNum >= 60 ? 'hot' : scoreNum <= 35 ? 'cold' : 'neutral') + '">' + regimeText + '</em><small>短线情绪水位 · 满分 100</small></div>' +
    '</div>';
    var barHtml = totalAD > 0
      ? '<div class="terminal-breadth-bar" aria-label="上涨与下跌家数对比"><i class="terminal-breadth-bar__up" style="width:' + upPct + '%"></i><i class="terminal-breadth-bar__down" style="width:' + downPct + '%"></i></div>'
      : '';
    body.innerHTML = heroBand + barHtml + '<dl class="market-thermometer__pills">' + pills.map(function(pill) {
      return '<div><dt tabindex="0" data-prism-tip-term="' + escAttr(pill[1]) + '">' + esc(pill[0]) +
        '</dt><dd>' + pill[2] + '</dd></div>';
    }).join('') + '</dl>' +
      (observed || note ? '<div class="terminal-breadth-caption"><span>对比仅计入涨跌明确家数</span><span>' + esc(
        [observed && observed + '（上海时间）', note].filter(Boolean).join(' · ')
      ) + '</span></div>' : '');
    this._scanMarketGlossary(box);
  },

  _loadMarketEtfFlows: async function(box) {
    var body = box && box.querySelector('.market-etf-flows__body');
    if (!body) return;
    this._scanMarketGlossary(box);
    var owner = this.user;
    var read = this._marketEtfFlowsRead;
    if (!read || read.owner !== owner || Date.now() >= read.expires) {
      read = {owner: owner, expires: Date.now() + 60000, result: this._readMarketSensor('/api/market/etf-flows?limit=8&bg=1')};
      this._marketEtfFlowsRead = read;
    }
    var data = await read.result;
    if (box.isConnected === false || this._currentTicker || this.user !== owner) return;
    var latest = new Map();
    var observations = data && Array.isArray(data.items) ? data.items : [];
    var signals = data && Array.isArray(data.summary_signals) ? data.summary_signals : [];
    var gaps = new Set(data && Array.isArray(data.unavailable_symbols) ? data.unavailable_symbols : []);
    observations.concat(signals).forEach(function(row) {
      if (!row || typeof row.symbol !== 'string' || !/^\d{6}$/.test(row.symbol) || row.flow_status === 'unavailable') return;
      if (!latest.has(row.symbol) || row.date >= latest.get(row.symbol).date) latest.set(row.symbol, row);
    });
    if (!latest.size) {
      body.innerHTML = '<p class="market-sensor-note">ETF 份额或净值披露暂不可用</p>';
      return;
    }
    var rows = Array.from(latest.values());
    rows.sort(function(left, right) {
      return Number(right.divergence_code === 'bullish_share_divergence') - Number(left.divergence_code === 'bullish_share_divergence');
    });
    body.innerHTML = '<ul class="market-etf-flows__grid">' + rows.map(function(row) {
      var amount = row.net_creation_cny;
      var amountClass = Number.isFinite(amount) && amount !== 0 ? (amount > 0 ? 'is-inflow' : 'is-outflow') : '';
      var amountText = Number.isFinite(amount) ? (amount > 0 ? '+' : '') + (amount / 1e8).toFixed(2) + '亿' : '净申赎待补';
      var incomplete = gaps.has(row.symbol);
      var lag = row.flow_status === 'update_lag';
      var oneDayLag = Date.parse(row.latest_quote_date) - Date.parse(row.date) === 86400000;
      var lagBadge = incomplete ? '披露暂缺' : (lag ? (oneDayLag ? '披露T-1滞后' : '披露滞后') : (row.flow_status === 'zero_change' ? '份额持平' : ''));
      var navText = Number.isFinite(row.nav_per_share) ? '单位净值 ' + row.nav_per_share.toFixed(4) : '净值暂缺';
      var primaryMetric = Number.isFinite(amount) ? amountText : navText;
      var primaryCls = Number.isFinite(amount) ? amountClass : '';
      var flowPct = Number.isFinite(amount) ? Math.min(100, Math.max(8, Math.round(Math.abs(amount / 1e8) * 14))) : 0;
      var secondaryMeta = Number.isFinite(amount) ? navText : (lagBadge || '份额待核');
      var timing = esc(row.date) + (lag && row.latest_quote_date ? ' · 行情 ' + esc(row.latest_quote_date) : '');
      var divergence = !incomplete && row.divergence_code === 'bullish_share_divergence' ? row.divergence_tag : '';
      var flowBar = flowPct > 0
        ? '<span class="etf-flow-meter"><i class="' + primaryCls + '" style="width:' + flowPct + '%"></i></span>'
        : '';
      return '<li><button type="button" class="market-etf-flows__quote" data-flow-symbol="' + row.symbol + '">' +
        '<span class="etf-row-top"><strong>' + esc(row.name || row.symbol) + '</strong><span class="etf-code-pill">' + row.symbol + '</span></span>' +
        '<span class="etf-row-metrics"><b class="etf-primary-metric ' + primaryCls + '">' + esc(primaryMetric) + '</b><span class="etf-nav-meta">' + esc(secondaryMeta) + '</span></span>' +
        flowBar +
        '<span class="etf-row-foot"><span>' + timing + '</span>' + (lagBadge ? '<span class="etf-lag-badge">' + esc(lagBadge) + '</span>' : '') + '</span>' +
        (divergence ? '<span class="etf-signal-pill">' + esc(divergence) + '</span>' : '') + '</button></li>';
    }).join('') + '</ul>' + (gaps.size ? '<p class="market-sensor-note" style="margin-top:10px;">注：' + gaps.size + ' 只跟踪 ETF 暂缺份额或净值披露</p>' : '');
    var self = this;
    body.querySelectorAll('[data-flow-symbol]').forEach(function(button) {
      button.addEventListener('click', function() {
        var symbol = button.getAttribute('data-flow-symbol');
        self._selectStock(symbol, latest.get(symbol).name);
      });
    });
    this._scanMarketGlossary(box);
  },

  _ensureIndustryOverview: async function() {
    if (this._cockpitChains) return this._cockpitChains;
    try {
      var r = await this.api('/api/industry/overview');
      if (r.ok) {
        var d = await r.json();
        this._cockpitChains = d.categories || [];
      }
    } catch (e) {}
    return this._cockpitChains || [];
  },

  _openMarketSearch: function() {
    var shell = document.getElementById('appShell');
    if (this._isCompactViewport()) this.toggleSidebar(true);
    else if (shell) shell.classList.remove('collapsed');
    var input = document.getElementById('marketSidebarQ');
    if (input) input.focus();
  },

  // ── 自选列表（localStorage） ──
  _normalizeTicker: function(ticker) {
    var t = String(ticker || '').trim().toUpperCase().replace(/\s+/g, '');
    var prefixed = t.match(/^(SH|SZ|BJ)(\d{6})$/);
    if (prefixed) return prefixed[2];
    var suffixed = t.match(/^(\d{6})\.(SH|SZ|BJ)$/);
    if (suffixed) return suffixed[1];
    return t;
  },
  _normalizeWatchEntry: function(item) {
    if (!item) return null;
    var ticker = this._normalizeTicker(item.ticker || item.code || item.symbol || item);
    if (!ticker) return null;
    return {
      ticker: ticker,
      name: String(item.name || item.title || ticker).trim() || ticker,
      price: item.price == null ? null : item.price,
      pct: item.pct == null ? (item.change_pct == null ? null : item.change_pct) : item.pct
    };
  },
  _loadWatchlist: async function() {
    var owner = this.user || '';
    if (this._watchlistOwner !== owner) {
      this._watchlist = [];
      this._watchlistOwner = owner;
      this._renderWatchlist();
    }
    var sequence = this._watchlistReadSeq = (this._watchlistReadSeq || 0) + 1;
    try {
      var response = await this.api('/api/watchlist');
      if (!response.ok) throw new Error('unavailable');
      var data = await response.json();
      if (owner !== this.user || sequence !== this._watchlistReadSeq) return false;
      this._watchlist = (data.items || []).map(this._normalizeWatchEntry.bind(this)).filter(Boolean);
      this._renderWatchlist(); this._refreshWatchlist(); return true;
    } catch (error) {
      if (owner === this.user && sequence === this._watchlistReadSeq) this._toast('账号自选暂时无法同步，请稍后重试');
      return false;
    }
  },
  _mutateWatchlist: function(mutate, activityAction) {
    var self = this, owner = this.user;
    var task = (this._watchlistMutationQueue || Promise.resolve()).catch(function() {}).then(async function() {
      if (owner !== self.user) return null;
      // Read the account version immediately before editing; never import another user's browser list.
      var response = await self.api('/api/watchlist');
      if (!response.ok) throw new Error('unavailable');
      var current = (await response.json()).items || [];
      if (owner !== self.user) return null;
      var changed = mutate(current);
      if (changed === false) {
        self._watchlist = current;
        self._watchlistOwner = owner;
        self._renderWatchlist();
        return false;
      }
      var saved = await self.api('/api/watchlist', {method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({items:current.map(function(item){return {ticker:item.ticker,name:item.name};})})});
      if (!saved.ok) throw new Error('save failed');
      var data = await saved.json();
      if (owner !== self.user) return null;
      self._watchlistReadSeq = (self._watchlistReadSeq || 0) + 1;
      self._watchlist = data.items || []; self._watchlistOwner = owner;
      self._renderWatchlist(); self._refreshWatchlist();
      // Count confirmed actions only; stock codes, names and the account list stay private.
      if (self._trackUiEvent && activityAction) {
        try { self._trackUiEvent('market', activityAction); } catch (error) {}
      }
      return true;
    }).catch(function() { if (owner === self.user) self._toast('自选未保存成功；服务端原记录保留，请重试'); return null; });
    this._watchlistMutationQueue = task; return task;
  },
  _findWatchIndex: function(ticker) {
    ticker = this._normalizeTicker(ticker);
    for (var i = 0; i < this._watchlist.length; i++) {
      if (this._watchlist[i].ticker === ticker) return i;
    }
    return -1;
  },
  _addToWatchlist: function(ticker, name) {
    var row = this._normalizeWatchEntry({ticker:ticker,name:name});
    if (!row) return Promise.resolve(false);
    return this._mutateWatchlist(function(items) {
      if (items.some(function(item){return item.ticker === row.ticker;})) return false;
      items.push({ticker:row.ticker,name:row.name}); return true;
    }, 'watchlist_add');
  },
  _removeFromWatchlist: function(ticker, ev) {
    if (ev) ev.stopPropagation();
    ticker = this._normalizeTicker(ticker);
    return this._mutateWatchlist(function(items) {
      var index = items.findIndex(function(item){return item.ticker === ticker;});
      if (index < 0) return false;
      items.splice(index,1); return true;
    }, 'watchlist_remove');
  },
  _renderWatchlist: function() {
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
    var card = this._currentTicker && document.querySelector('#marketPanelInner .market-quote-card');
    if (card) this._renderQuoteWatchlist(card, this._currentTicker);
    var el = document.getElementById('watchlist');
    if (!el) return;
    var count = document.getElementById('watchlistCount');
    if (count) count.textContent = this._watchlist.length ? '(' + this._watchlist.length + ')' : '';
    if (!this._currentTicker && this._mode === 'market' && (this._marketWorkspaceTab || 'quote') === 'quote') {
      var cp = document.querySelector('#marketPanelInner .market-cockpit');
      if (cp) this._showMarketEmpty();
    }
    if (!this._watchlist.length) {
      el.innerHTML = '<div class="watchlist-empty">搜索股票代码，<br>点击 ⊕ 加入自选</div>';
      return;
    }
    var self = this;
    el.innerHTML = '';
    for (var i = 0; i < this._watchlist.length; i++) {
      (function(w) {
        var active = (self._currentTicker === w.ticker) ? ' active' : '';
        var pctTxt = (w.pct == null) ? '—' : (w.pct >= 0 ? '+' : '') + Number(w.pct).toFixed(2) + '%';
        var pctCls = (w.pct == null) ? '' : (Number(w.pct) >= 0 ? 'watchlist-item__pct--up' : 'watchlist-item__pct--down');
        var price = (w.price == null) ? '—' : Number(w.price).toFixed(Number(w.price) >= 100 ? 2 : 3);
        var div = document.createElement('div');
        div.className = 'watchlist-item' + active;
        div.innerHTML =
          '<span class="watchlist-item__code">' + esc(w.ticker) + '</span>' +
          '<span class="watchlist-item__name">' + esc(w.name || '') + '</span>' +
          '<span class="watchlist-item__price">' + price + '</span>' +
          '<span class="watchlist-item__pct ' + pctCls + '">' + pctTxt + '</span>' +
          '<button class="watchlist-item__del" title="移除自选" aria-label="移除 ' + escAttr(w.ticker) + '">×</button>';
        div.addEventListener('click', function() { self._selectStock(w.ticker, w.name); });
        var del = div.querySelector('.watchlist-item__del');
        if (del) del.addEventListener('click', function(e) { self._removeFromWatchlist(w.ticker, e); });
        el.appendChild(div);
      })(this._watchlist[i]);
    }
  },
  _startWatchlistRefresh: function(skipImmediate) {
    this._stopWatchlistRefresh();
    if (!skipImmediate && !document.hidden) this._refreshWatchlist({ bg: false });
    var self = this;
    // Pause completely when tab is hidden; poll every 30s only while visible
    var _schedule = function() {
      if (document.hidden) {
        self._stopWatchlistRefresh();
        return;
      }
      self._watchlistTimer = setTimeout(function() {
        if (!document.hidden) self._refreshWatchlist({ bg: true });
        _schedule();
      }, 30000);
    };
    _schedule();
    // Resume immediately when tab returns to foreground
    if (!this._visibilityBound && typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      this._visibilityBound = true;
      document.addEventListener('visibilitychange', function() {
        if (document.hidden) {
          self._stopWatchlistRefresh();
        } else if (self._mode === 'market') {
          self._refreshWatchlist({ bg: true });
          _schedule();
        }
      });
    }
  },
  _stopWatchlistRefresh: function() {
    if (this._watchlistTimer) { clearTimeout(this._watchlistTimer); this._watchlistTimer = null; }
  },
  _refreshWatchlist: function(opts) {
    if (!this._watchlist.length) return;
    var self = this;
    var isBg = !!(opts && opts.bg);
    var tickers = this._watchlist.slice(0, 20).map(function(w) { return w.ticker; });
    var url = '/api/quotes?tickers=' + encodeURIComponent(tickers.join(',')) + (isBg ? '&bg=1' : '');
    this.api(url).then(function(r) {
      if (!r.ok) return;
      return r.json().then(function(data) {
        var quotes = data.quotes || {};
        var changed = false;
        for (var t in quotes) {
          var q = quotes[t];
          if (q.error) continue;
          var quoteTicker = self._normalizeTicker(q.ticker || q.code || q.symbol || t);
          for (var wi = 0; wi < self._watchlist.length; wi++) {
            if (self._watchlist[wi].ticker === quoteTicker) {
              self._watchlist[wi].price = q.price;
              self._watchlist[wi].pct = q.change_pct;
              if (q.name && q.name !== quoteTicker) self._watchlist[wi].name = q.name;
              changed = true;
              break;
            }
          }
        }
        if (changed) {
          self._renderWatchlist();
        }
      });
    }).catch(function() {});
  },

  // ── 侧边栏搜索 ──
  _marketSidebarSearchInput: function(e) {
    var self = this;
    clearTimeout(this._marketSidebarDebounce);
    var q = (e.target.value || '').trim();
    var box = document.getElementById('marketSidebarResults');
    this._marketSearchSeq = (this._marketSearchSeq || 0) + 1;
    var seq = this._marketSearchSeq;
    if (!q) { if (box) box.innerHTML = ''; return; }
    this._marketSidebarDebounce = setTimeout(function() { self._marketSidebarRunSearch(q, seq); }, 250);
  },
  _marketSidebarRunSearch: async function(q, seq) {
    var box = document.getElementById('marketSidebarResults');
    if (!box) return;
    var r = await this.api('/api/search?q=' + encodeURIComponent(q) + '&limit=10');
    if (seq && seq !== this._marketSearchSeq) return;
    var input = document.getElementById('marketSidebarQ');
    if (seq && input && (input.value || '').trim() !== q) return;
    if (!r.ok) { box.innerHTML = '<div class="market-search-empty">搜索失败</div>'; return; }
    var data = await r.json();
    if (seq && seq !== this._marketSearchSeq) return;
    var hits = data.hits || [];
    if (!hits.length) { box.innerHTML = '<div class="market-search-empty">未找到匹配股票</div>'; return; }
    var self = this;
    box.innerHTML = '';
    // Cache ticker→name for quote-chip click handler
    for (var i = 0; i < hits.length; i++) { self._tickerNames[hits[i].ticker] = hits[i].name; }
    for (var i = 0; i < hits.length; i++) {
      (function(h) {
        var added = self._findWatchIndex(h.ticker) >= 0;
        var li = document.createElement('div');
        li.className = 'market-hit';
        li.innerHTML =
          '<span class="market-hit__code">' + esc(h.ticker) + '</span>' +
          '<span class="market-hit__name">' + esc(h.name) + '</span>' +
          '<button class="market-hit__add' + (added ? ' added' : '') + '">' + (added ? '✓ 已加' : '⊕ 自选') + '</button>';
        li.addEventListener('click', async function(ev) {
          var addBtn = ev.target.closest ? ev.target.closest('.market-hit__add') : null;
          if (addBtn) {
            ev.stopPropagation();
            if (addBtn.classList.contains('added')) return;
            addBtn.disabled = true;
            var didAdd = await self._addToWatchlist(h.ticker, h.name);
            if (didAdd === null) { addBtn.disabled = false; return; }
            addBtn.classList.add('added');
            addBtn.textContent = '✓ 已加';
            addBtn.disabled = true;
            if (self._toast) self._toast((didAdd ? '已加入自选：' : '已在自选：') + self._normalizeTicker(h.ticker));
          } else {
            self._selectStock(h.ticker, h.name);
          }
        });
        box.appendChild(li);
      })(hits[i]);
    }
  },

  // ── 主面板：选股 + 渲染 ──
  _selectStock: function(ticker, name) {
    if (this._showMarketWorkspace) this._showMarketWorkspace('quote');
    this._marketSelectionSeq = (this._marketSelectionSeq || 0) + 1;
    this._invalidateKline();
    this._currentTicker = ticker;
    this._currentName = name || '';
    this._currentLatestPrice = null;
    this._currentQuote = null;
    this._privateStockAnnotations = null;
    this._activeDockBacktest = null;
    if (this._klineCompare && this._klineCompare.kind === 'stock' && this._normalizeTicker(this._klineCompare.code) === this._normalizeTicker(ticker)) {
      this._klineCompare = null;
    }
    this._renderWatchlist();
    this._renderQuoteCard(ticker, name);
    var klineLoad = this._renderKline(ticker, this._currentPeriod);
    this._renderFundamentals(ticker);
    if (this._renderStockIndustryAnchor) this._renderStockIndustryAnchor(ticker);
    if (this._klineCompare && this._refreshKlineCompareSeries) this._refreshKlineCompareSeries();
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
    this._closeMobileSidebar();
    return klineLoad;
  },
  _invalidateKline: function() {
    this._lastKline = null;
    this._klineIdentity = null;
    this._klineLoadedKey = null;
    this._lastQuantCheckup = null;
    this._indicatorOverlays = []; this._indicatorMarkers = []; this._indicatorTracks = []; this._indicatorZones = [];
    this._indicatorEvalSeq = (this._indicatorEvalSeq || 0) + 1;
  },
  _stockAsideTab: 'chain',
  _stockAsidePanels: {chain: 'marketChainAnchor', quant: 'marketIndicatorDock', valuation: 'marketValuationPanel'},
  _setStockAsideTab: function(tab) {
    if (!Object.hasOwn(this._stockAsidePanels, tab)) return;
    this._stockAsideTab = tab;
    if (typeof document === 'undefined') return;
    Object.entries(this._stockAsidePanels).forEach(function(entry) {
      var panel = document.getElementById(entry[1]);
      if (panel) panel.classList.toggle('aside-tab-hidden', entry[0] !== tab);
    });
    var btns = document.querySelectorAll('[data-stock-aside-tab]');
    for (var i = 0; i < btns.length; i++) {
      var active = btns[i].getAttribute('data-stock-aside-tab') === tab;
      btns[i].classList.toggle('active', active);
      btns[i].setAttribute('aria-selected', String(active));
      btns[i].tabIndex = active ? 0 : -1;
    }
  },
  _onStockAsideKeydown: function(event) {
    var tabs = Object.keys(this._stockAsidePanels);
    var index = tabs.indexOf(this._stockAsideTab);
    switch (event.key) {
      case 'ArrowLeft': index = (index + tabs.length - 1) % tabs.length; break;
      case 'ArrowRight': index = (index + 1) % tabs.length; break;
      case 'Home': index = 0; break;
      case 'End': index = tabs.length - 1; break;
      default: return;
    }
    event.preventDefault();
    this._setStockAsideTab(tabs[index]);
    document.getElementById('market-aside-tab-' + tabs[index]).focus();
  },
  _renderQuoteWatchlist: function(card, ticker) {
    var switcher = card.querySelector('.market-qc-switcher');
    var watchButton = card.querySelector('.market-qc-watch');
    var code = this._normalizeTicker(ticker);
    var watched = this._findWatchIndex(code) >= 0;
    if (switcher) {
      switcher.hidden = !this._watchlist.length;
      var options = '<option value="" disabled="">切换自选股</option>' + this._watchlist.map(function(row) {
        var label = row.name && row.name !== row.ticker ? row.name + ' ' + row.ticker : row.ticker;
        return '<option value="' + escAttr(row.ticker) + '">' + esc(label) + '</option>';
      }).join('');
      if (switcher.innerHTML !== options) switcher.innerHTML = options;
      var selected = watched ? code : '';
      if (switcher.value !== selected) switcher.value = selected;
    }
    if (watchButton) {
      watchButton.textContent = watched ? '✓ 已自选' : '⊕ 加自选';
      watchButton.setAttribute('aria-pressed', String(watched));
      watchButton.title = watched ? '从自选中移除' : '添加到自选';
    }
  },
  _fmtVolume: function(v) {
    var n = Number(v);
    if (isNaN(n)) return '—';
    if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
    if (n >= 1e4) return (n / 1e4).toFixed(2) + '万';
    return n.toFixed(0);
  },
  _renderQuoteCard: async function(ticker, name) {
    var sequence = this._marketSelectionSeq;
    var inner = document.getElementById('marketPanelInner');
    if (!inner) return;
    var curAside = this._stockAsideTab || 'chain';
    var panels = this._stockAsidePanels;
    var labels = {chain: '产业链与商品锚', quant: '量价体检与回测', valuation: '防雷与估值分位'};
    var tabs = Object.keys(panels).map(function(tab) {
      var active = tab === curAside;
      return '<button type="button" role="tab" id="market-aside-tab-' + tab + '" class="market-aside-tab' + (active ? ' active' : '') + '"' +
        ' data-stock-aside-tab="' + tab + '" aria-controls="' + panels[tab] + '" aria-selected="' + active + '" tabindex="' + (active ? '0' : '-1') + '"' +
        ' onclick="App._setStockAsideTab(\'' + tab + '\')">' + labels[tab] + (tab === 'quant' ? '<span id="marketAsideQuantBadge"></span>' : '') + '</button>';
    }).join('');
    function panelAttrs(tab, className) {
      return ' id="' + panels[tab] + '" class="' + className + (curAside === tab ? '' : ' aside-tab-hidden') + '" role="tabpanel" aria-labelledby="market-aside-tab-' + tab + '"';
    }
    inner.innerHTML =
      '<div class="market-detail-layout"><div class="market-detail-primary">' +
        '<div class="market-quote-card"><div class="market-qc-head">' +
          '<div class="market-qc-identity">' +
            '<button type="button" class="market-qc-btn-secondary" onclick="App._backToMarketCockpit()" title="返回市场全景驾驶舱">← 全景</button>' +
            '<select class="market-qc-switcher" aria-label="切换自选股" hidden></select>' +
            '<span class="market-qc-symbol"><span class="market-qc-code">' + esc(ticker) + '</span><span class="market-qc-name">' + esc(name || '') + '</span></span>' +
            '<span class="market-qc-price">—</span><span class="market-qc-chg" hidden></span><span class="market-qc-stale" hidden>过期数据</span>' +
          '</div>' +
          '<div class="market-qc-actions">' +
            '<button type="button" class="market-qc-btn-secondary market-qc-watch">⊕ 加自选</button>' +
            '<button type="button" class="market-qc-btn-secondary" onclick="App.openEquityJudgmentModal()">＋ 记多空判断</button>' +
            '<button type="button" class="market-qc-ask" onclick="App._askAboutStock()">Agent 诊股</button>' +
          '</div></div>' +
          '<div class="market-qc-data"><p class="market-sensor-note">行情同步中…</p></div>' +
        '</div>' +
        '<div class="market-kline-wrap"></div>' +
      '</div><aside class="market-detail-aside">' +
        '<div class="market-aside-tabs" role="tablist" aria-label="个股研究" onkeydown="App._onStockAsideKeydown(event)">' + tabs + '</div>' +
        '<div' + panelAttrs('chain', 'market-chain-anchor') + '><h4>产业链与商品锚</h4><div class="market-fund-unavailable">同步中…</div></div>' +
        '<div' + panelAttrs('quant', 'market-indicator-dock') + '></div>' +
        '<div' + panelAttrs('valuation', 'market-valuation-panel') + '>' +
          '<div class="market-fundamentals market-fund-strip"></div>' +
          '<section id="marketRiskCalendar" class="market-risk-calendar" aria-labelledby="marketRiskCalendarTitle">' +
            '<div class="market-risk-calendar__head"><h4 id="marketRiskCalendarTitle">防雷日历</h4>' +
            '<span>财报预约 · <span tabindex="0">限售解禁</span> · 分红除权</span></div>' +
            '<div class="market-risk-calendar__body" aria-live="polite"><p class="market-sensor-note">披露同步中…</p></div>' +
          '</section>' +
        '</div>' +
      '</aside></div>';
    var card = inner.querySelector('.market-quote-card');
    this._renderQuoteWatchlist(card, ticker);
    var self = this;
    card.querySelector('.market-qc-switcher').addEventListener('change', function(event) {
      var index = self._findWatchIndex(event.target.value);
      if (index < 0) return;
      var stock = self._watchlist[index];
      if (stock.ticker !== self._normalizeTicker(ticker)) self._selectStock(stock.ticker, stock.name);
    });
    card.querySelector('.market-qc-watch').addEventListener('click', function() {
      if (self._findWatchIndex(ticker) >= 0) self._removeFromWatchlist(ticker);
      else self._addToWatchlist(ticker, self._currentName);
    });
    this._loadMarketRiskCalendar(ticker, inner.querySelector('#marketRiskCalendar'), sequence);
    if (this._renderIndicatorDock) this._renderIndicatorDock();
    if (this._loadPrivateStockAnnotations) this._loadPrivateStockAnnotations(ticker);
    var q;
    try {
      var r = await this.api('/api/quote/' + encodeURIComponent(ticker));
      if (r.ok) q = await r.json();
    } catch (error) {}
    if (sequence !== this._marketSelectionSeq || (this._currentTicker && ticker !== this._currentTicker)) return;
    var dataEl = card.querySelector('.market-qc-data');
    if (!q) {
      dataEl.innerHTML = '<div class="market-error-state">暂无行情数据<button type="button" onclick="App._selectStock(App._currentTicker, App._currentName)">重试</button></div>';
      return;
    }
    var officialName = String(q.name || '').trim();
    if (officialName && officialName !== ticker) {
      this._currentName = officialName;
      var watchIndex = this._findWatchIndex(ticker);
      if (watchIndex >= 0 && this._watchlist[watchIndex].name !== officialName) {
        this._watchlist[watchIndex].name = officialName;
        this._renderWatchlist();
      }
    }
    this._currentQuote = q;
    this._currentLatestPrice = q.price != null ? Number(q.price) : null;
    if (this._renderQuantCheckupDom) this._renderQuantCheckupDom();
    if (this._refreshKlineHudLatest) this._refreshKlineHudLatest();
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
    var big = (q.price != null && Number(q.price) >= 100);
    var price = (q.price == null) ? '—' : Number(q.price).toFixed(big ? 2 : 3);
    var chgNum = q.change;
    var chg = (chgNum == null) ? '—' : (Number(chgNum) >= 0 ? '+' : '') + Number(chgNum).toFixed(big || Math.abs(Number(chgNum)) >= 100 ? 2 : 3);
    var pct = (q.change_pct == null) ? '—' : (Number(q.change_pct) >= 0 ? '+' : '') + Number(q.change_pct).toFixed(2) + '%';
    card.querySelector('.market-qc-name').textContent = redactSourceText(this._currentName || name || '');
    card.querySelector('.market-qc-price').textContent = price;
    card.querySelector('.market-qc-stale').hidden = !q.stale;
    var changeEl = card.querySelector('.market-qc-chg');
    changeEl.textContent = chg + ' (' + pct + ')';
    changeEl.hidden = chgNum == null && q.change_pct == null;
    if (q.change_pct != null) changeEl.classList.add(Number(q.change_pct) >= 0 ? 'market-qc-chg--up' : 'market-qc-chg--down');
    function cell(label, val) {
      var v = (val == null || val === '') ? '—' : esc(String(val));
      return '<div class="market-qc-cell"><span class="market-qc-cell__label">' + label + '</span><span class="market-qc-cell__val">' + v + '</span></div>';
    }
    var f2 = function(v) { return (v == null) ? null : Number(v).toFixed(2); };
    var provenance = '数据来源：' + (q.source || '—') + ' · ' + this._quoteTimeLabel(q);
    dataEl.innerHTML =
      '<div class="market-qc-grid">' +
        cell('今开', f2(q.open)) + cell('最高', f2(q.high)) + cell('最低', f2(q.low)) +
        cell('昨收', f2(q.prev_close)) + cell('成交量', q.volume != null ? self._fmtVolume(q.volume) : null) +
        cell('成交额', q.turnover != null ? self._fmtVolume(q.turnover) : null) +
        cell('换手率', q.turnover_rate != null ? (Number(q.turnover_rate).toFixed(2) + '%') : null) +
        cell('量比', q.volume_ratio != null ? Number(q.volume_ratio).toFixed(2) : null) +
      '</div>' +
      '<div class="market-qc-src" title="' + escAttr(provenance) + '">' + esc(provenance) + '</div>';
  },
  _quoteTimeLabel: function(q) {
    var timestamp = q.data_timestamp;
    var label = '行情时间';
    if (timestamp && q.data_kind === 'daily_close') {
      return '行情日期（日线收盘数据）：' + new Date(timestamp * 1000).toLocaleDateString('zh-CN', {timeZone:'Asia/Shanghai'}) + ' 北京时间';
    }
    if (!timestamp) {
      timestamp = q.retrieved_at || q.timestamp;
      label = '采集时间（行情时刻未知）';
    }
    if (!timestamp) return '行情时间未知';
    return label + '：' + new Date(timestamp * 1000).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai'}) + ' 北京时间';
  },
  _klineProvenanceHtml: function(data) {
    data = data || {};
    function validTime(value) { return typeof value === 'number' && Number.isFinite(value) && value > 0 && !isNaN(new Date(value * 1000).getTime()); }
    function dateLabel(value, dateOnly) {
      if (!validTime(value)) return '未记录';
      var date = new Date(value * 1000);
      return (dateOnly ? date.toLocaleDateString('zh-CN', {timeZone:'Asia/Shanghai'}) : date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai'})) + ' 北京时间';
    }
    var source = data.source === 'sina' ? '新浪财经' : '原始数据源未确认';
    var sourceHtml = esc(source);
    if (data.source === 'sina' && data.source_url) {
      try {
        var url = new URL(data.source_url);
        if (url.protocol === 'https:' && url.hostname === 'money.finance.sina.com.cn' && !url.username && !url.password && !url.port && url.pathname === '/quotes_service/api/json_v2.php/CN_MarketData.getKLineData') {
          sourceHtml = '<a href="' + escAttr(url.href) + '" target="_blank" rel="noopener noreferrer">' + esc(source) + ' ↗</a>';
        }
      } catch (error) {}
    }
    var lastDate = data.data_timestamp;
    // Older saved results can establish a bar date, never acquisition time/source.
    if (!validTime(lastDate)) {
      var bars = data.bars || data.kline || [];
      lastDate = bars.reduce(function(latest, bar) { return validTime(bar.timestamp) ? Math.max(latest || 0, bar.timestamp) : latest; }, null);
    }
    var channels = {tencent:'平台直连', akshare:'AkShare', baostock:'BaoStock'};
    var channel = Object.prototype.hasOwnProperty.call(channels, data.adapter) ? channels[data.adapter] : '';
    var adjustments = {none:"不复权", qfq:"前复权", hfq:"后复权"};
    var adjustment = Object.prototype.hasOwnProperty.call(adjustments, data.adjustment) ? adjustments[data.adjustment] : "未记录";
    var cache = data.stale === true ? '已过期，使用备用记录' : data.stale === false ? '有效期内' : '未记录';
    var lastShort = dateLabel(lastDate, true);
    return '<details class="market-kline-provenance">' +
      '<summary class="market-kline-prov-summary">' +
        '<span class="market-kline-prov-pill">' + esc(adjustment) + ' · ' + esc(source) + ' · 截至 ' + esc(lastShort) + '</span>' +
        '<span class="market-kline-prov-toggle">溯源与口径详情 ▾</span>' +
      '</summary>' +
      '<div class="market-kline-facts">' +
      '<p><span>数据来源</span>' + sourceHtml + '</p>' +
      (channel ? '<p><span>获取渠道</span>' + esc(channel) + '</p>' : '') +
      '<p><span>价格口径</span>' + esc(adjustment) + '</p>' +
      '<p><span>最后数据日期</span>' + esc(lastShort) + '</p>' +
      '<p><span>采集时间</span>' + esc(dateLabel(data.retrieved_at, false)) + '</p>' +
      '<p><span>缓存状态</span>' + esc(cache) + '</p></div>' +
      '<p class="market-kline-note">数据日期为最后一根记录所含的日期，不代表采集时间；尚未确认当日收盘或周、月数据的完整性。缓存状态不代表行情新鲜度。</p></details>';
  },
  _setKlineAdjustment: function(adj) {
    if (['qfq', 'none', 'hfq'].indexOf(adj) < 0) return;
    if (this._currentAdjustment === adj && this._currentPeriod !== '60m') return;
    this._currentAdjustment = adj;
    if (this._currentPeriod === '60m') this._currentPeriod = '1d';
    if (this._currentTicker) this._renderKline(this._currentTicker, this._currentPeriod, this._currentKlineLimit);
  },
  _setKlineSubPane: function(pane) {
    if (['macd', 'kdj', 'rsi', 'vol'].indexOf(pane) < 0) return;
    this._klineSubPane = pane;
    var btns = document.querySelectorAll('[data-kline-subpane]');
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle('active', btns[i].getAttribute('data-kline-subpane') === pane);
    }
    if (this._reRenderKline) this._reRenderKline();
  },
  _toggleKlineExtraOverlay: function(kind, btnEl) {
    if (kind === 'boll') this._klineBollVisible = !this._klineBollVisible;
    else if (kind === 'vpoc') this._klineVpocVisible = !this._klineVpocVisible;
    if (btnEl) {
      var on = kind === 'boll' ? this._klineBollVisible : this._klineVpocVisible;
      btnEl.classList.toggle('active', !!on);
    }
    if (this._reRenderKline) this._reRenderKline();
  },
  toggleKlineCompare: async function(code, label, kind) {
    if (!code) {
      this._klineCompare = null;
      this._syncKlineCompareButtons();
      if (this._reRenderKline) this._reRenderKline();
      return;
    }
    var normCode = String(code).trim();
    if (this._klineCompare && this._klineCompare.code === normCode) {
      this._klineCompare = null;
      this._syncKlineCompareButtons();
      if (this._reRenderKline) this._reRenderKline();
      return;
    }
    this._klineCompare = {code: normCode, label: label || normCode, kind: kind || 'index', map: null, loading: true};
    this._syncKlineCompareButtons();
    await this._refreshKlineCompareSeries();
  },
  _refreshKlineCompareSeries: async function() {
    var cmp = this._klineCompare;
    if (!cmp || !cmp.code) return;
    var reqCode = cmp.code;
    var period = (this._currentPeriod === '60m') ? '1d' : (this._currentPeriod || '1d');
    var limit = Math.max(120, Number(this._currentKlineLimit || 120));
    var adj = (cmp.kind === 'stock' && period !== '60m') ? (this._currentAdjustment || 'qfq') : 'none';
    try {
      var r = await this.api('/api/quote/' + encodeURIComponent(reqCode) + '/kline?period=' + encodeURIComponent(period) + '&limit=' + limit + '&adjustment=' + encodeURIComponent(adj));
      if (!this._klineCompare || this._klineCompare.code !== reqCode) return;
      if (!r.ok && adj !== 'none') {
        r = await this.api('/api/quote/' + encodeURIComponent(reqCode) + '/kline?period=' + encodeURIComponent(period) + '&limit=' + limit + '&adjustment=none');
      }
      if (!r.ok) {
        if (this._toast) this._toast('对比标的 K 线暂不可用：' + (cmp.label || reqCode));
        this._klineCompare = null;
        this._syncKlineCompareButtons();
        return;
      }
      var d = await r.json();
      var bars = d.kline || [];
      var map = {};
      var fmt = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
      for (var i = 0; i < bars.length; i++) {
        var ts = bars[i].ts || bars[i].timestamp || 0;
        if (!ts) continue;
        map[fmt.format(new Date(ts * 1000))] = Number(bars[i].close);
      }
      this._klineCompare = {code: reqCode, label: cmp.label, kind: cmp.kind, map: map, loading: false};
      this._syncKlineCompareButtons();
      if (this._reRenderKline) this._reRenderKline();
    } catch (e) {
      if (this._klineCompare && this._klineCompare.code === reqCode) {
        this._klineCompare = null;
        this._syncKlineCompareButtons();
      }
    }
  },
  _syncKlineCompareButtons: function() {
    var activeCode = this._klineCompare ? this._klineCompare.code : '';
    var btns = document.querySelectorAll('[data-kline-cmp]');
    for (var i = 0; i < btns.length; i++) {
      var c = btns[i].getAttribute('data-kline-cmp') || '';
      var isOn = c === activeCode;
      btns[i].classList.toggle('active', isOn);
      var onLbl = btns[i].getAttribute('data-cmp-on');
      var offLbl = btns[i].getAttribute('data-cmp-off');
      if (onLbl && offLbl) btns[i].textContent = isOn ? onLbl : offLbl;
    }
    var customSlot = document.getElementById('marketKlineCustomCmp');
    if (customSlot) {
      if (activeCode && activeCode !== 'sh000300' && activeCode !== 'sz399006') {
        customSlot.innerHTML = '<button type="button" class="market-kline-subbtn active" onclick="App.toggleKlineCompare(null)" title="点击移除叠加对比">对比: ' + esc(this._klineCompare.label) + ' ×</button>';
      } else {
        customSlot.innerHTML = '';
      }
    }
  },
  _loadPrivateStockAnnotations: async function(ticker) {
    var sequence = this._marketSelectionSeq;
    var clean = this._normalizeTicker(ticker);
    if (!clean) return;
    var costPrice = null, weightPct = null, targetPrice = null, invalidationPrice = null, stance = '';
    try {
      var now = Date.now();
      if (!this._privHubCache || (now - (this._privHubCacheTs || 0)) > 20000 || this._privHubCacheUser !== this.user) {
        var hr = await this.api('/api/private-agent/hub');
        if (hr.ok) {
          this._privHubCache = await hr.json();
          this._privHubCacheTs = now;
          this._privHubCacheUser = this.user;
        }
      }
      var hub = this._privHubCache;
      var posState = (hub && (hub.position_state || hub.state)) || {};
      var holdings = Array.isArray(posState.holdings) ? posState.holdings : (Array.isArray(posState.positions) ? posState.positions : []);
      for (var i = 0; i < holdings.length; i++) {
        if (this._normalizeTicker(holdings[i].code || holdings[i].ticker) === clean) {
          if (holdings[i].cost_price > 0) costPrice = Number(holdings[i].cost_price);
          weightPct = holdings[i].weight_note || holdings[i].weight_pct || null;
          break;
        }
      }
    } catch (e) {}
    try {
      var jr = await this.api('/api/journal/overview?limit=30');
      if (jr.ok) {
        var jd = await jr.json();
        var entries = jd.entries || [];
        for (var j = 0; j < entries.length; j++) {
          var ent = entries[j];
          if (this._normalizeTicker(ent.symbol) === clean && (ent.status === 'pending_review' || ent.status === 'watching')) {
            if (ent.target_price > 0) targetPrice = Number(ent.target_price);
            if (ent.invalidation_price > 0) invalidationPrice = Number(ent.invalidation_price);
            stance = ent.stance || '';
            break;
          }
        }
      }
    } catch (e2) {}
    if (sequence !== this._marketSelectionSeq || this._normalizeTicker(this._currentTicker) !== clean) return;
    if (costPrice || targetPrice || invalidationPrice) {
      this._privateStockAnnotations = {
        ticker: clean,
        costPrice: costPrice,
        weightPct: weightPct,
        targetPrice: targetPrice,
        invalidationPrice: invalidationPrice,
        stance: stance
      };
      if (this._reRenderKline) this._reRenderKline();
    }
  },
  _setKlineViewportBars: function(viewBars) {
    if (!this._currentTicker || !this._lastKline || !this._klineChart) return false;
    var period = this._currentPeriod || '1d';
    viewBars = Math.max(12, Math.min(500, Number(viewBars || 120)));
    this._currentKlineLimit = viewBars;
    this._klineViewBars = viewBars;
    this._klinePeriodLimits[period] = viewBars;
    var rBtns = typeof document !== 'undefined' && document.querySelectorAll ? document.querySelectorAll('[data-kline-range]') : [];
    for (var i = 0; i < rBtns.length; i++) {
      rBtns[i].classList.toggle('active', Number(rBtns[i].getAttribute('data-kline-range')) === viewBars);
    }
    var total = this._lastKline.length;
    var startV = Math.max(0, total - viewBars);
    var endV = Math.max(0, total - 1);
    this._klineZoomBounds = {startValue: startV, endValue: endV, total: total};
    try {
      this._klineChart.dispatchAction({type: 'dataZoom', startValue: startV, endValue: endV});
      return true;
    } catch (e) {
      return false;
    }
  },
  _stepKlineZoom: function(factor) {
    if (!this._klineChart || !this._lastKline || !this._lastKline.length) return;
    var total = this._lastKline.length;
    var zb = this._klineZoomBounds || {startValue: Math.max(0, total - (this._klineViewBars || 120)), endValue: total - 1};
    var curSpan = Math.max(12, (zb.endValue - zb.startValue + 1));
    var nextSpan = Math.max(16, Math.min(total, Math.round(curSpan * factor)));
    var endV = Math.min(total - 1, zb.endValue != null ? zb.endValue : (total - 1));
    var startV = Math.max(0, endV - nextSpan + 1);
    this._klineZoomBounds = {startValue: startV, endValue: endV, total: total};
    try {
      this._klineChart.dispatchAction({type: 'dataZoom', startValue: startV, endValue: endV});
    } catch (e) {}
  },
  _observeKlineWidth: function(container) {
    if (this._klineResizeObserver) this._klineResizeObserver.disconnect();
    this._klineResizeObserver = null;
    if (!container || typeof ResizeObserver === 'undefined') return;
    var width = container.clientWidth, height = container.clientHeight;
    var pending = false;
    var self = this;
    var observer = new ResizeObserver(function(entries) {
      var rect = entries[0].contentRect;
      if (rect.width === width && rect.height === height) return;
      width = rect.width;
      height = rect.height;
      if (!width || !height || pending) return;
      pending = true;
      requestAnimationFrame(function() {
        pending = false;
        if (width && height && self._klineResizeObserver === observer && self._klineChart) self._klineChart.resize();
      });
    });
    this._klineResizeObserver = observer;
    observer.observe(container);
  },
  _renderKline: async function(ticker, period, limit) {
    if (ticker !== this._currentTicker) return;
    var effectiveAdj = period === '60m' ? 'none' : (this._currentAdjustment || 'qfq');
    var loadKey = ticker + ':' + period + ':' + effectiveAdj;
    var defaults = {'60m':80, '1d':120, '1w':104, '1m':60};
    limit = Math.max(12, Math.min(500, Number(limit || this._klinePeriodLimits[period] || defaults[period] || 120)));
    if (this._klineLoadedKey === loadKey && this._lastKline && this._lastKline.length >= limit && this._klineChart) {
      if (this._setKlineViewportBars(limit)) return;
    }
    var sequence = this._klineRequestSeq = (this._klineRequestSeq || 0) + 1;
    this._invalidateKline();
    this._currentPeriod = period;
    this._currentKlineLimit = limit;
    this._klineViewBars = limit;
    this._klinePeriodLimits[period] = limit;
    var fetchMaxMap = {'60m':240, '1d':500, '1w':260, '1m':120};
    var fetchLimit = Math.max(limit, fetchMaxMap[period] || 250);
    var inner = document.getElementById('marketPanelInner');
    var wrap = inner ? inner.querySelector('.market-kline-wrap') : null;
    if (!wrap) return;
    this._observeKlineWidth(null);
    var periods = [['60m', '60分'], ['1d', '日线'], ['1w', '周线'], ['1m', '月线']];
    var tabs = periods.map(function(p) {
      return '<button class="market-kline-period' + (p[0] === period ? ' active' : '') + '" onclick="App._renderKline(' + JSON.stringify(ticker).replace(/"/g,'&quot;') + ',' + JSON.stringify(p[0]).replace(/"/g,'&quot;') + ')">' + p[1] + '</button>';
    }).join('');
    var rangeSets = {
      '60m': [[40,'2周'],[80,'1月'],[160,'2月'],[240,'季度']],
      '1d': [[60,'3月'],[120,'半年'],[250,'1年'],[500,'全部']],
      '1w': [[26,'半年'],[52,'1年'],[104,'2年'],[260,'5年']],
      '1m': [[12,'1年'],[24,'2年'],[60,'5年'],[120,'10年']]
    };
    var ranges = (rangeSets[period] || rangeSets['1d']).map(function(item) {
      return '<button class="market-kline-range' + (item[0] === limit ? ' active' : '') + '" data-kline-range="' + item[0] + '" onclick="App._renderKline(' + JSON.stringify(ticker).replace(/"/g,'&quot;') + ',' + JSON.stringify(period).replace(/"/g,'&quot;') + ',' + item[0] + ')">' + item[1] + '</button>';
    }).join('');
    var adjTabs = [['qfq','前复权'],['none','不复权'],['hfq','后复权']].map(function(a) {
      var active = effectiveAdj === a[0];
      var dis = (period === '60m' && a[0] !== 'none') ? ' title="60分线默认采用实时不复权口径"' : '';
      return '<button type="button" class="market-kline-adj' + (active ? ' active' : '') + '"' + dis + ' onclick="App._setKlineAdjustment(\'' + a[0] + '\')">' + a[1] + '</button>';
    }).join('');
    var maNames = ['MA5','MA10','MA20','MA60'];
    var self = this;
    var maToggles = maNames.map(function(ma) {
      var checked = self._klineMaVisible[ma] !== false;
      return '<label class="market-kline-ma' + (checked ? ' active' : '') + '"><input type="checkbox" ' + (checked ? 'checked ' : '') + 'onchange="App._toggleKlineSeries(\'' + ma + '\',this.checked);this.parentNode.classList.toggle(\'active\',this.checked)"><span>' + ma + '</span></label>';
    }).join('');
    var bollCls = this._klineBollVisible ? ' active' : '';
    var vpocCls = this._klineVpocVisible !== false ? ' active' : '';
    var subPane = this._klineSubPane || 'macd';
    var subTabs = [['macd','MACD'],['kdj','KDJ'],['rsi','RSI'],['vol','仅量能']].map(function(sp) {
      return '<button type="button" class="market-kline-subbtn' + (subPane === sp[0] ? ' active' : '') + '" data-kline-subpane="' + sp[0] + '" onclick="App._setKlineSubPane(\'' + sp[0] + '\')">' + sp[1] + '</button>';
    }).join('');
    var activeCmp = this._klineCompare ? this._klineCompare.code : '';
    var customCmpHtml = (activeCmp && activeCmp !== 'sh000300' && activeCmp !== 'sz399006')
      ? '<button type="button" class="market-kline-subbtn active" onclick="App.toggleKlineCompare(null)" title="点击移除叠加对比">对比: ' + esc(this._klineCompare.label) + ' ×</button>'
      : '';
    wrap.innerHTML =
      '<div class="market-kline-hd">' +
        '<div class="market-kline-segment">' + tabs + '</div>' +
        '<div class="market-kline-segment range">' + ranges + '</div>' +
        '<div class="market-kline-segment adj">' + adjTabs + '</div>' +
        '<div class="market-kline-tools">' +
          '<div class="market-kline-ma-list">' + maToggles +
            '<button type="button" class="market-kline-ma-btn' + bollCls + '" onclick="App._toggleKlineExtraOverlay(\'boll\',this)" title="叠加 20 日布林带通道 (BOLL)">BOLL</button>' +
            '<button type="button" class="market-kline-ma-btn' + vpocCls + '" onclick="App._toggleKlineExtraOverlay(\'vpoc\',this)" title="标出区间成交最密集筹码峰 (VPOC) 与 70% 价值区">筹码峰</button>' +
          '</div>' +
          '<div class="market-kline-zoom-grp" title="滚轮缩放 · 按住画布左右拖拽平移历史">' +
            '<button type="button" class="market-kline-icon" title="放大 K 线柱体" aria-label="放大" onclick="App._stepKlineZoom(0.7)">＋</button>' +
            '<button type="button" class="market-kline-icon" title="缩小看更多历史" aria-label="缩小" onclick="App._stepKlineZoom(1.4)">－</button>' +
            '<button type="button" class="market-kline-icon" title="复位默认区间" aria-label="复位缩放" onclick="App._resetKlineZoom()">↺</button>' +
            '<button type="button" class="market-kline-icon" title="全屏查看" aria-label="全屏查看" onclick="App._toggleKlineFullscreen()">⛶</button>' +
          '</div>' +
        '</div>' +
      '</div>' +
      '<div class="market-kline-subbar">' +
        '<div class="market-kline-subgroup"><span class="mks-lbl">副图</span>' + subTabs + '</div>' +
        '<div class="market-kline-subgroup"><span class="mks-lbl">叠加对比</span>' +
          '<button type="button" class="market-kline-subbtn' + (!activeCmp ? ' active' : '') + '" data-kline-cmp="" onclick="App.toggleKlineCompare(null)">无</button>' +
          '<button type="button" class="market-kline-subbtn' + (activeCmp === 'sh000300' ? ' active' : '') + '" data-kline-cmp="sh000300" onclick="App.toggleKlineCompare(\'sh000300\',\'沪深300\',\'index\')">沪深300</button>' +
          '<button type="button" class="market-kline-subbtn' + (activeCmp === 'sz399006' ? ' active' : '') + '" data-kline-cmp="sz399006" onclick="App.toggleKlineCompare(\'sz399006\',\'创业板指\',\'index\')">创业板指</button>' +
          '<span id="marketKlineCustomCmp">' + customCmpHtml + '</span>' +
        '</div>' +
        '<span class="market-kline-gesture-hint">滚轮缩放 · 按住左右拖看历史</span>' +
      '</div>' +
      '<div id="marketKlineHud" class="market-kline-hud"></div>' +
      '<div class="market-kline-empty">加载 K 线中…</div>';
    var klineUrl = '/api/quote/' + encodeURIComponent(ticker) + '/kline?period=' + encodeURIComponent(period) + '&limit=' + fetchLimit + (effectiveAdj !== 'none' ? '&adjustment=' + encodeURIComponent(effectiveAdj) : '');
    var r;
    try { r = await this.api(klineUrl); }
    catch (error) { r = {ok:false}; }
    if (!r.ok && effectiveAdj !== 'none') {
      try { r = await this.api('/api/quote/' + encodeURIComponent(ticker) + '/kline?period=' + encodeURIComponent(period) + '&limit=' + fetchLimit); }
      catch (error2) { r = {ok:false}; }
    }
    if (sequence !== this._klineRequestSeq || ticker !== this._currentTicker || period !== this._currentPeriod) return;
    var emptyEl = wrap.querySelector('.market-kline-empty');
    if (!r.ok) { if (emptyEl) emptyEl.textContent = 'K 线数据加载失败'; return; }
    var data = await r.json();
    if (sequence !== this._klineRequestSeq || ticker !== this._currentTicker || period !== this._currentPeriod) return;
    var kline = data.kline || [];
    if (!kline.length) { if (emptyEl) emptyEl.textContent = '暂无 K 线数据'; return; }
    if (emptyEl) emptyEl.remove();
    var provenanceDiv = document.createElement('div');
    provenanceDiv.innerHTML = this._klineProvenanceHtml(data);
    wrap.appendChild(provenanceDiv);
    var chartDiv = document.createElement('div');
    chartDiv.id = 'marketKlineChart';
    wrap.appendChild(chartDiv);
    this._klineLoadedKey = ticker + ':' + period + ':' + (data.adjustment || effectiveAdj);
    this._klineIdentity = {ticker:ticker,period:period,limit:limit,adjustment:data.adjustment || effectiveAdj,request_id:sequence,data_as_of:data.data_timestamp || null};
    this.renderKlineChart(chartDiv, kline);
    this._observeKlineWidth(chartDiv);
    if (this._klineCompare && !this._klineCompare.map) this._refreshKlineCompareSeries();
  },
  _toggleKlineSeries: function(name, visible) {
    this._klineMaVisible[name] = !!visible;
    if (!this._klineChart) return;
    try {
      this._klineChart.dispatchAction({type: visible ? 'legendSelect' : 'legendUnSelect', name: name});
    } catch (e) {}
  },
  _resetKlineZoom: function() {
    if (!this._klineChart) return;
    var total = this._lastKline ? this._lastKline.length : 0;
    var span = Math.max(16, Number(this._klineViewBars || this._currentKlineLimit || 120));
    if (total > 0) {
      var st = Math.max(0, total - span), ed = Math.max(0, total - 1);
      this._klineZoomBounds = {startValue: st, endValue: ed, total: total};
      try { this._klineChart.dispatchAction({type:'dataZoom', startValue:st, endValue:ed}); return; } catch (e0) {}
    }
    try { this._klineChart.dispatchAction({type:'dataZoom', start:0, end:100}); } catch (e) {}
  },
  _toggleKlineFullscreen: function() {
    var inner = document.getElementById('marketPanelInner');
    var wrap = inner ? inner.querySelector('.market-kline-wrap') : null;
    if (!wrap) return;
    try {
      if (document.fullscreenElement === wrap) document.exitFullscreen();
      else if (wrap.requestFullscreen) wrap.requestFullscreen();
    } catch (e) {}
  },
  _chartPalette: function() {
    var dark = document.documentElement.classList.contains('dark');
    return dark
      ? {rise:'#ef5350', fall:'#26a69a', up:'#ef5350', dn:'#26a69a', ma1:'#fbbf24', ma2:'#a78bfa', grid:'#202228', axl:'#282a32', txt:'#706c64', cross:'#706c64', tipBg:'#18191e', tipBd:'#282a32', tipTxt:'#d8d5cd', zoomBd:'#282a32', zoomFill:'#202228'}
      : {rise:'#d6332f', fall:'#1f9d83', up:'#d6332f', dn:'#1f9d83', ma1:'#cf8a3a', ma2:'#7c5fd0', grid:'#d2cec3', axl:'#c8c2b4', txt:'#8a8478', cross:'#9d9890', tipBg:'#ffffff', tipBd:'#e2e0da', tipTxt:'#1c1a16', zoomBd:'#d5d2cb', zoomFill:'#ebe9e4'};
  },
  _waitForKlineLibrary: function(container, kline) {
    if (typeof echarts !== 'undefined') {
      this._pendingKlineRender = null;
      return false;
    }
    if (document.readyState === 'complete') {
      container.textContent = '图表库未加载';
      return true;
    }
    if (!this._pendingKlineRender) {
      window.addEventListener('load', () => {
        var pending = this._pendingKlineRender;
        this._pendingKlineRender = null;
        if (pending && pending.container.isConnected) {
          pending.container.textContent = '';
          this.renderKlineChart(pending.container, pending.kline);
        }
      }, {once:true});
    }
    this._pendingKlineRender = {container:container, kline:kline};
    container.textContent = '加载图表中…';
    return true;
  },
  renderKlineChart: function(container, kline) {
    if (this._waitForKlineLibrary(container, kline)) return;
    if (this._klineChart) { try { this._klineChart.dispose(); } catch (e) {} this._klineChart = null; }
    var chart = echarts.init(container, null, {renderer: 'canvas'});
    this._klineChart = chart;
    this._lastKline = kline;
    var dates = [], ohlc = [], vols = [], closes = [];
    for (var i = 0; i < kline.length; i++) {
      var k = kline[i];
      var ts = k.ts || k.timestamp || 0;
      var d = new Date(ts * 1000);
      var dateParts = new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(d);
      var fields = {}; dateParts.forEach(function(part) { fields[part.type] = part.value; });
      var ds = fields.year + '-' + fields.month + '-' + fields.day;
      dates.push(ds);
      ohlc.push([+k.open, +k.close, +k.low, +k.high]);
      vols.push(+k.volume || 0);
      closes.push(+k.close);
    }
    function ma(arr, n) {
      var r = [];
      for (var i = 0; i < arr.length; i++) {
        if (i < n - 1) { r.push(null); continue; }
        var s = 0; for (var j = 0; j < n; j++) s += +arr[i - j];
        r.push(+(s / n).toFixed(2));
      }
      return r;
    }
    var ma5 = ma(closes, 5), ma20 = ma(closes, 20);
    var P = this._chartPalette();
    // Map timestamp → index so user indicator overlays/markers align to the axis.
    var tsIdx = {};
    for (var ti = 0; ti < kline.length; ti++) {
      tsIdx[(kline[ti].ts || kline[ti].timestamp || 0)] = ti;
    }
    var overlays = this._indicatorOverlays || [];
    var markers = this._indicatorMarkers || [];
    var legendData = ['日K', 'MA5', 'MA20'];
    var ocolors = ['#22c55e', '#fbbf24', '#60a5fa', '#f472b6', '#34d399'];
    var overlaySeries = [];
    for (var oi = 0; oi < overlays.length; oi++) {
      var ov = overlays[oi], arr = new Array(dates.length).fill(null);
      var pts = ov.points || [];
      for (var pi = 0; pi < pts.length; pi++) {
        var ix = tsIdx[pts[pi].t];
        if (ix != null) arr[ix] = pts[pi].v;
      }
      var col = ov.color || ocolors[oi % ocolors.length];
      legendData.push(ov.name);
      overlaySeries.push({name: ov.name, type: 'line', data: arr, smooth: true,
        showSymbol: false, lineStyle: {width: 1.5, color: col}, z: 6});
    }
    var markData = [];
    for (var mi = 0; mi < markers.length; mi++) {
      var midx = tsIdx[markers[mi].t];
      if (midx == null) continue;
      markData.push({coord: [dates[midx], (+kline[midx].low) * 0.99],
        value: markers[mi].label || '▲', itemStyle: {color: markers[mi].color || P.up}});
    }
    var candleSeries = {name: '日K', type: 'candlestick', data: ohlc,
      itemStyle: {color: P.up, color0: P.dn, borderColor: P.up, borderColor0: P.dn}};
    if (markData.length) candleSeries.markPoint = {data: markData, symbolSize: 30, label: {fontSize: 11, color: '#fff'}};
    chart.setOption({
      animation: false,
      backgroundColor: 'transparent',
      tooltip: {trigger: 'axis', axisPointer: {type: 'cross', lineStyle: {color: P.cross, type: 'dashed'}},
        backgroundColor: P.tipBg, borderColor: P.tipBd, textStyle: {color: P.tipTxt, fontSize: 11}},
      axisPointer: {link: [{xAxisIndex: 'all'}]},
      legend: {data: legendData, top: 4, textStyle: {color: P.txt, fontSize: 10}, itemWidth: 12, itemHeight: 8},
      grid: [{left: 54, right: 18, top: 28, height: '56%'}, {left: 54, right: 18, top: '74%', height: '15%'}],
      xAxis: [
        {type: 'category', data: dates, boundaryGap: false, axisLine: {lineStyle: {color: P.axl}}, splitLine: {show: false}, axisLabel: {color: P.txt, fontSize: 9}},
        {type: 'category', gridIndex: 1, data: dates, boundaryGap: false, axisLine: {show: false}, axisLabel: {show: false}, splitLine: {show: false}}
      ],
      yAxis: [
        {scale: true, splitLine: {lineStyle: {color: P.grid}}, axisLabel: {color: P.txt, fontSize: 9}},
        {gridIndex: 1, splitNumber: 2, axisLabel: {show: false}, splitLine: {show: false}}
      ],
      dataZoom: [
        {type: 'inside', xAxisIndex: [0, 1], start: 35, end: 100},
        {show: true, type: 'slider', xAxisIndex: [0, 1], bottom: 2, height: 14, start: 35, end: 100, borderColor: P.zoomBd, fillerColor: P.zoomFill}
      ],
      series: [
        candleSeries,
        {name: 'MA5', type: 'line', data: ma5, smooth: true, showSymbol: false, lineStyle: {width: 1.3, color: P.ma1}, z: 5},
        {name: 'MA20', type: 'line', data: ma20, smooth: true, showSymbol: false, lineStyle: {width: 1.3, color: P.ma2}, z: 5},
        {name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1,
          data: vols.map(function(v, i) { return {value: v, itemStyle: {color: closes[i] >= +kline[i].open ? P.up : P.dn}}; })}
      ].concat(overlaySeries)
    });
    var self = this;
    if (!this._klineResizeBound) {
      this._klineResizeBound = true;
      window.addEventListener('resize', function() { if (self._klineChart) { try { self._klineChart.resize(); } catch (e) {} } });
    }
  },
  _loadMarketRiskCalendar: async function(ticker, box, sequence) {
    var body = box && box.querySelector('.market-risk-calendar__body');
    if (!body) return;
    this._scanMarketGlossary(box);
    var code = this._normalizeTicker(ticker);
    var data = /^\d{6}$/.test(code) ? await this._readMarketSensor('/api/market/calendar?symbols=' + code) : null;
    if (sequence !== this._marketSelectionSeq || ticker !== this._currentTicker || box.isConnected === false) return;
    var rows = data && Array.isArray(data.items) ? data.items : [];
    if (!rows.length) {
      var unavailable = !data || data.status === 'unavailable' || (Array.isArray(data.unavailable_symbols) && data.unavailable_symbols.includes(code));
      body.innerHTML = '<p class="market-sensor-note">' + (unavailable ? '日历源暂不可用' : '近期窗口未见预约财报/解禁/除权披露') + '</p>';
      return;
    }
    var self = this;
    function renderEvents(events) {
      return '<ul class="market-risk-calendar__list">' + events.map(function(row) {
        var typeLabel = {earnings_disclosure: '财报预约', lockup_expiration: '限售解禁', dividend_ex_date: '除权除息'}[row.event_type] || '公开披露';
        if (row.event_type === 'earnings_disclosure' && (row.status === 'revised' || row.revision_count > 0)) typeLabel = '预约改期';
        var previous = row.previous_scheduled_date ? ' · 原定 ' + esc(row.previous_scheduled_date) : '';
        var actual = row.actual_date ? ' · 实际披露 ' + esc(row.actual_date) : '';
        var source = self._marketSensorSource(row);
        return '<li><span class="market-risk-calendar__badge"' + (typeLabel === '限售解禁' ? ' tabindex="0"' : '') + '>' + typeLabel + '</span>' +
          '<time>' + esc(row.scheduled_date) + '</time><span>' + esc(row.detail) + previous + actual + '</span>' +
          (source ? '<span class="market-sensor-source">' + source + '</span>' : '') + '</li>';
      }).join('') + '</ul>';
    }
    body.innerHTML = renderEvents(rows.slice(0, 3)) +
      (rows.length > 3 ? '<details><summary>其余 ' + (rows.length - 3) + ' 项披露</summary>' + renderEvents(rows.slice(3)) + '</details>' : '') +
      (data.status === 'partial' ? '<p class="market-sensor-note">部分日历源暂不可用</p>' : '');
    this._scanMarketGlossary(box);
  },

  _renderFundamentals: async function(ticker) {
    var sequence = this._marketSelectionSeq;
    var inner = document.getElementById('marketPanelInner');
    var wrap = inner ? inner.querySelector('.market-fundamentals') : null;
    if (!wrap) return;
    wrap.innerHTML = '<div class="market-fund-core"><span class="mfs-kicker">核心估值</span><span class="market-fund-unavailable">同步中…</span></div>' +
      '<div id="marketValuationPercentiles" class="market-valuation-percentiles" aria-live="polite"><span class="market-sensor-note">五年估值同步中…</span></div>';
    var core = wrap.querySelector('.market-fund-core');
    this._loadMarketValuationPercentiles(ticker, wrap.querySelector('#marketValuationPercentiles'), sequence);
    var f = await this._readMarketSensor('/api/fundamentals/' + encodeURIComponent(ticker));
    if (sequence !== this._marketSelectionSeq || ticker !== this._currentTicker || !core || wrap.isConnected === false) return;
    if (!f) {
      core.innerHTML = '<span class="mfs-kicker">核心估值</span><span class="market-fund-unavailable">估值数据暂不可用</span>';
      return;
    }
    function chip(label, val, suffix) {
      var v = (val == null || val === '') ? '—' : esc(Number(val).toFixed(2) + (suffix || ''));
      return '<span class="mfs-item"><i>' + label + '</i><b>' + v + '</b></span>';
    }
    var mcapYi = (f.market_cap != null && f.market_cap > 0) ? (Number(f.market_cap) / 1e8) : null;
    var hasAny = (f.pe_ttm != null || f.pb != null || f.pe_static != null || f.ps_ttm != null || mcapYi != null);
    var fourthChip = f.ps_ttm != null ? chip('PS(TTM)', f.ps_ttm) : chip('总市值', mcapYi, '亿');
    var srcTip = '来源: ' + (f.source || '—') + ' · 期间: ' + (f.reporting_period || '未知') + ' · 币种: ' + (f.currency || 'CNY') + ' · 口径: ' + (f.accounting_scope || '未知');
    core.innerHTML = hasAny
      ? '<span class="mfs-kicker">核心估值</span><div class="mfs-items">' + chip('PE(TTM)', f.pe_ttm) + chip('PE(静)', f.pe_static) + chip('PB', f.pb) + fourthChip + '</div><span class="mfs-meta" title="' + escAttr(srcTip) + '">口径 · ' + esc(f.source || '—') + '</span>'
      : '<span class="mfs-kicker">核心估值</span><span class="market-fund-unavailable">估值数据暂不可用</span>';
    this._scanMarketGlossary(wrap);
  },

  _loadMarketValuationPercentiles: async function(ticker, box, sequence) {
    if (!box) return;
    var code = this._normalizeTicker(ticker);
    if (!/^\d{6}$/.test(code)) {
      box.innerHTML = '<span class="market-sensor-note">五年估值分位覆盖 A 股与境内 ETF</span>';
      return;
    }
    var data = await this._readMarketSensor('/api/valuation-percentiles/' + code);
    if (sequence !== this._marketSelectionSeq || ticker !== this._currentTicker || box.isConnected === false) return;
    var row = data && Array.isArray(data.items) && data.items.find(function(item) { return item && item.symbol === code; });
    if (!row) {
      box.innerHTML = '<span class="market-sensor-note">五年估值数据暂不可用</span>';
      return;
    }
    function chip(label, text, term) {
      return '<span class="market-valuation-percentiles__chip"><span tabindex="0" data-prism-tip-term="' + term + '">' + label + '</span> <b>' + text + '</b></span>';
    }
    var chips = [];
    if (Number.isFinite(row.pe_pct_5y)) chips.push(chip('PE五年分位', row.pe_pct_5y.toFixed(1) + '%', '五年估值分位'));
    if (Number.isFinite(row.pb_pct_5y)) chips.push(chip('PB五年分位', row.pb_pct_5y.toFixed(1) + '%', '五年估值分位'));
    if (Number.isFinite(row.dividend_yield)) {
      var yld = row.dividend_yield.toFixed(2) + '%';
      if (Number.isFinite(row.dividend_yield_pct_5y)) yld += '（分位 ' + row.dividend_yield_pct_5y.toFixed(1) + '%）';
      chips.push(chip('股息率', yld, '股息率TTM'));
    }
    var reasonLabels = {
      negative_or_zero_pe_loss_making: '亏损股PE分位不适用',
      insufficient_positive_pe_samples: '有效PE样本不足',
      insufficient_history_samples: '历史样本不足5年口径',
      etf_non_equity_underlying: '非权益ETF，股票估值口径不适用',
      etf_constituent_valuation_unavailable: 'ETF成分估值未穿透'
    };
    var reasons = new Set([row.invalid_reason].concat(Object.values(row.metric_reasons || {})).map(function(reason) {
      return Object.hasOwn(reasonLabels, reason) ? reasonLabels[reason] : '';
    }).filter(Boolean));
    if (!chips.length && !reasons.size) reasons.add('五年估值数据暂不可用');
    if (row.stale) reasons.add('估值观测待更新');
    var source = this._marketSensorSource(row);
    box.innerHTML = chips.join('') +
      (reasons.size ? '<span class="market-sensor-note">' + Array.from(reasons).join(' · ') + '</span>' : '') +
      (source ? '<span class="market-sensor-source">' + esc(row.date) + ' ' + source + '</span>' : '');
    this._scanMarketGlossary(box);
  },
  _renderDeepChainDom: function(cleanCode, stockTitle, deepData, loading) {
    var slot = typeof document !== 'undefined' && document.getElementById ? document.getElementById('marketDeepChainBox') : null;
    if (!slot) return;
    var activeCmpCode = this._klineCompare ? this._klineCompare.code : '';
    function fmtPct(v) {
      if (v == null || isNaN(Number(v))) return {txt: '', cls: 'flat'};
      var n = Number(v);
      return {txt: (n >= 0 ? '+' : '') + n.toFixed(2) + '%', cls: n > 0.05 ? 'up' : (n < -0.05 ? 'down' : 'flat')};
    }
    var askBtnHtml = '<button type="button" class="chain-agent-ask-btn" onclick="App.intervene(\'请穿透最新定期报告与公开披露，梳理 ' + escAttr(stockTitle) + ' 的核心客户/供应商集中度、上游大宗成本弹性及与同业龙头的利润率剪刀差。\',\'bottleneck-hunter\',\'compact\')">Agent 对话深研 ↗</button>';
    if (loading) {
      slot.innerHTML =
        '<div class="chain-deep-loading">' +
          '<span class="rp-orbit" aria-hidden="true"></span>' +
          '<span>正在结合财报F10主营评述与全网检索穿透二阶隐性关系…</span>' +
        '</div>';
      return;
    }
    if (!deepData || !deepData.bottleneck_verdict) {
      slot.innerHTML =
        '<div class="chain-deep-cta">' +
          '<button type="button" class="chain-deep-mine-btn" onclick="App._triggerDeepMineChain(\'' + escAttr(cleanCode) + '\',false)">穿透深挖二阶隐性上下游与瓶颈</button>' +
          askBtnHtml +
        '</div>';
      return;
    }
    var links = deepData.hidden_links || [];
    var cps = deepData.key_counterparties || [];
    var leads = deepData.leading_indicators || [];
    var linksHtml = links.map(function(lk) {
      var tk = lk.ticker || '';
      var tkName = lk.ticker_name || '';
      var fs = lk.futures_symbol || '';
      var fsName = lk.futures_name || fs;
      var fp = fmtPct(lk.change_pct);
      var cmpKey = tk || (fs ? (fs + '0') : '');
      var cmpOn = cmpKey && activeCmpCode === cmpKey;
      var targetBar = '';
      if (tk) {
        var dispName = tkName || tk;
        var cmpTitle = tkName ? (tkName + ' (' + tk + ')') : (lk.node_name || tk);
        targetBar = '<div class="cdl-target-bar">' +
          '<span class="cdl-target-lbl">代表股 · <b>' + esc(dispName) + '</b> <small>' + esc(tk) + '</small>' +
            (fp.txt ? ' <em class="cnp-pct ' + fp.cls + '">' + fp.txt + '</em>' : '') +
          '</span>' +
          '<div class="cdl-acts">' +
            '<button type="button" class="cnp-jump" title="切换到 ' + escAttr(dispName) + ' 查看个股详情" onclick="App._selectStock(\'' + escAttr(tk) + '\',\'' + escAttr(tkName) + '\')">查看该股 ↗</button>' +
            '<button type="button" class="cnp-cmp' + (cmpOn ? ' active' : '') + '" data-kline-cmp="' + escAttr(tk) + '" data-cmp-on="已叠K线×" data-cmp-off="+叠K线" title="将 ' + escAttr(cmpTitle) + ' 走势叠加到左侧主图 K 线做对比" onclick="App.toggleKlineCompare(\'' + escAttr(tk) + '\',\'' + escAttr(dispName) + '\',\'stock\')">' + (cmpOn ? '已叠K线×' : '+叠K线') + '</button>' +
          '</div>' +
        '</div>';
      } else if (fs) {
        targetBar = '<div class="cdl-target-bar">' +
          '<span class="cdl-target-lbl">关联期货 · <b>' + esc(fsName) + '</b> <small>' + esc(fs) + '</small>' +
            (fp.txt ? ' <em class="cnp-pct ' + fp.cls + '">' + fp.txt + '</em>' : '') +
          '</span>' +
          '<div class="cdl-acts">' +
            '<a class="cnp-jump" href="/futures?symbol=' + escAttr(fs) + '" title="打开 ' + escAttr(fsName) + ' 期货因果工作台">看期货 ↗</a>' +
            '<button type="button" class="cnp-cmp' + (cmpOn ? ' active' : '') + '" data-kline-cmp="' + escAttr(fs + '0') + '" data-cmp-on="已叠K线×" data-cmp-off="+叠K线" title="将 ' + escAttr(fsName) + ' 主力走势叠加到左侧主图 K 线做对比" onclick="App.toggleKlineCompare(\'' + escAttr(fs + '0') + '\',\'' + escAttr(fsName + '主力') + '\',\'futures\')">' + (cmpOn ? '已叠K线×' : '+叠K线') + '</button>' +
          '</div>' +
        '</div>';
      }
      return '<div class="chain-deep-link">' +
        '<div class="cdl-top"><span class="cdl-dir">' + esc(lk.direction || '二阶传导') + '</span><b>' + esc(lk.node_name || '') + '</b></div>' +
        '<p class="cdl-logic">' + esc(lk.logic || '') + '</p>' +
        targetBar +
      '</div>';
    }).join('');

    var cpHtml = cps.length ? (
      '<div class="chain-deep-sub"><div class="cds-t">关键客户与供应线索</div>' +
      cps.map(function(cp) {
        return '<div class="cds-row"><span class="cds-role">' + esc(cp.role || '') + '</span><b>' + esc(cp.entity || '') + '</b><i class="cds-src">' + esc(cp.source_tag || '') + '</i><p>' + esc(cp.note || '') + '</p></div>';
      }).join('') + '</div>'
    ) : '';

    var leadHtml = leads.length ? (
      '<div class="chain-deep-sub"><div class="cds-t">高频先行跟踪路标</div><ul class="cds-leads">' +
      leads.map(function(li) { return '<li>' + esc(li) + '</li>'; }).join('') +
      '</ul></div>'
    ) : '';

    var srcBadge = deepData.grounded ? '全网检索+财报' : '财报+模型穿透';
    var srcs = (deepData.sources || []).filter(function(s) { return s && safeUrl(s.url); });
    var srcHtml = srcs.length ? (
      '<div class="chain-deep-sub"><div class="cds-t">检索溯源</div><div class="cf10-themes">' +
      srcs.map(function(s) {
        return '<a href="' + escAttr(safeUrl(s.url)) + '" target="_blank" rel="noopener noreferrer" style="color:var(--accent);text-decoration:none;font-size:9.5px;padding:1px 5px;border:1px solid var(--border);border-radius:4px;">' + esc(s.title || '公开来源') + ' ↗</a>';
      }).join('') + '</div></div>'
    ) : '';
    slot.innerHTML =
      '<div class="chain-deep-panel">' +
        '<div class="cdp-hd">' +
          '<span class="cdp-title">二阶隐性环节与卡脖子 <i>' + esc(srcBadge) + '</i></span>' +
          '<button type="button" class="cdp-refresh" onclick="App._triggerDeepMineChain(\'' + escAttr(cleanCode) + '\',true)" title="强制重新检索深挖">↻ 刷新</button>' +
        '</div>' +
        '<div class="cdp-verdict">' + esc(deepData.bottleneck_verdict) + '</div>' +
        (linksHtml ? '<div class="cdp-links">' + linksHtml + '</div>' : '') +
        cpHtml +
        leadHtml +
        srcHtml +
        '<div class="cdp-foot">' + askBtnHtml + '</div>' +
      '</div>';
  },
  _triggerDeepMineChain: async function(cleanCode, force) {
    var stockTitle = (this._currentName || '') + '（' + cleanCode + '）';
    this._renderDeepChainDom(cleanCode, stockTitle, null, true);
    try {
      var url = '/api/industry/stock-radar/' + encodeURIComponent(cleanCode) + '/deep-mine' + (force ? '?force=true' : '');
      var r = await this.api(url, {method: 'POST'});
      if (this._normalizeTicker(this._currentTicker) !== cleanCode) return;
      if (!r.ok) {
        var err = await r.json().catch(function() { return {}; });
        this._toast(err.detail || '深层产业链挖掘暂不可用');
        this._renderDeepChainDom(cleanCode, stockTitle, null, false);
        return;
      }
      var res = await r.json();
      if (this._normalizeTicker(this._currentTicker) !== cleanCode) return;
      this._renderDeepChainDom(cleanCode, stockTitle, res.deep_chain, false);
      this._toast('已完成二阶隐性上下游与瓶颈穿透');
    } catch (e) {
      if (this._normalizeTicker(this._currentTicker) === cleanCode) {
        this._renderDeepChainDom(cleanCode, stockTitle, null, false);
        this._toast('深挖请求超时，请稍后重试');
      }
    }
  },
  _renderStockIndustryAnchor: async function(ticker) {
    var sequence = this._marketSelectionSeq;
    var cleanCode = this._normalizeTicker(ticker);
    var box = document.getElementById('marketChainAnchor');
    if (!box) return;
    try {
      var r = await this.api('/api/industry/stock-radar/' + encodeURIComponent(cleanCode));
      if (sequence !== this._marketSelectionSeq || ticker !== this._currentTicker) return;
      if (!r.ok) {
        box.innerHTML = '<h4>产业链与商品锚</h4><div class="market-fund-unavailable">暂无预置链路，可点右侧随行 Agent 深挖公告上下游</div>';
        return;
      }
      var d = await r.json();
      if (sequence !== this._marketSelectionSeq || ticker !== this._currentTicker) return;
      var res = d.resonance || {};
      var stages = d.stages || {};
      var commodities = d.commodities || [];
      var discovered = d.discovered_relations || [];
      var f10 = d.f10_profile || {};
      var activeCmpCode = this._klineCompare ? this._klineCompare.code : '';

      function fmtPct(v) {
        if (v == null || isNaN(Number(v))) return {txt: '—', cls: 'flat'};
        var n = Number(v);
        return {txt: (n >= 0 ? '+' : '') + n.toFixed(2) + '%', cls: n > 0.05 ? 'up' : (n < -0.05 ? 'down' : 'flat')};
      }

      function renderStageBlock(label, stageKey, items) {
        if (!items || !items.length) return '';
        var cards = items.map(function(it) {
          var p = fmtPct(it.change_pct);
          var hasTk = !!it.ticker;
          var cmpActive = hasTk && activeCmpCode === it.ticker;
          var roleShort = String(it.role || '').replace(/（.*?）/g, '').trim() || (stageKey === 'up' ? '上游环节' : (stageKey === 'peer' ? '同赛道对标' : '下游应用'));
          var roleTip = it.role ? (' title="' + escAttr((it.direct ? '直接传导 · ' : '') + it.role) + '"') : '';
          if (!hasTk) {
            return '<div class="chain-node-card static"' + roleTip + '><span class="cnc-static-name">' + esc(it.name) + '</span>' + (it.role ? '<small>' + esc(it.role) + '</small>' : '') + '</div>';
          }
          var corrTag = '';
          if (it.leads_self) {
            corrTag = '<span class="cnc-corr lead" title="近60个交易日呈 T-1 领先本股特征">T-1领先</span>';
          } else if (it.corr_60d != null && Math.abs(Number(it.corr_60d)) >= 0.35) {
            corrTag = '<span class="cnc-corr" title="近60日收益率相关系数 r=' + Number(it.corr_60d).toFixed(2) + '">r=' + Number(it.corr_60d).toFixed(2) + '</span>';
          }
          return '<div class="chain-node-card' + (it.direct ? ' is-direct' : '') + '"' + roleTip + '>' +
            '<button type="button" class="cnc-top" onclick="App._selectStock(\'' + escAttr(it.ticker) + '\',\'' + escAttr(it.name) + '\')">' +
              '<span class="cnc-name">' + esc(it.name) + '</span>' +
              '<em class="cnp-pct ' + p.cls + '">' + p.txt + '</em>' +
            '</button>' +
            '<div class="cnc-bot">' +
              '<span class="cnc-role">' + esc(roleShort) + '</span>' +
              '<div class="cnc-actions">' + corrTag +
                '<button type="button" class="cnp-cmp' + (cmpActive ? ' active' : '') + '" data-kline-cmp="' + escAttr(it.ticker) + '" data-cmp-on="已叠×" data-cmp-off="+叠K线" title="将 ' + escAttr(it.name) + ' 叠加到当前 K 线对比相对强弱" onclick="App.toggleKlineCompare(\'' + escAttr(it.ticker) + '\',\'' + escAttr(it.name) + '\',\'stock\')">' + (cmpActive ? '已叠×' : '+叠K线') + '</button>' +
              '</div>' +
            '</div>' +
          '</div>';
        }).join('');
        return '<div class="chain-stage-block">' +
          '<div class="chain-stage-hd stage-' + stageKey + '"><span>' + label + '</span></div>' +
          '<div class="chain-stage-grid">' + cards + '</div>' +
        '</div>';
      }

      var f10Html = '';
      var prods = f10.products || [];
      if (prods.length || f10.smile_verdict) {
        var prodRows = prods.slice(0, 2).map(function(pr) {
          var gmStr = pr.gross_margin_pct != null ? ('毛利 ' + pr.gross_margin_pct.toFixed(1) + '%') : '';
          var dlt = pr.margin_delta_pct;
          var dltStr = (dlt != null && Math.abs(dlt) >= 0.2)
            ? (' <i class="' + (dlt >= 0 ? 'up' : 'down') + '">' + (dlt >= 0 ? '+' : '') + dlt.toFixed(1) + 'pct</i>')
            : '';
          return '<div class="cf10-row">' +
            '<div class="cf10-top"><span class="cf10-name">' + esc(pr.name) + '</span><span class="cf10-meta">营收 <b>' + pr.revenue_pct.toFixed(1) + '%</b>' + (gmStr ? (' · ' + gmStr + dltStr) : '') + '</span></div>' +
            '<div class="cf10-bar"><b style="width:' + Math.max(4, Math.min(100, pr.revenue_pct)) + '%"></b></div>' +
          '</div>';
        }).join('');
        var ovTag = f10.overseas_pct ? ('<span class="cf10-ov">海外敞口 ' + Number(f10.overseas_pct).toFixed(1) + '%</span>') : '';
        var themePills = (f10.chain_themes || []).slice(0, 4).map(function(t) { return '<span>' + esc(t) + '</span>'; }).join('');
        f10Html = '<div class="chain-f10-box">' +
          '<div class="cf10-hd"><span>财报主营与议价水位' + (f10.report_date ? (' · ' + esc(f10.report_date.slice(0, 7))) : '') + '</span>' + ovTag + '</div>' +
          (f10.smile_verdict ? '<div class="cf10-verdict tone-' + escAttr(f10.smile_tone || 'neutral') + '">' + esc(f10.smile_verdict) + '</div>' : '') +
          prodRows +
          (themePills ? '<div class="cf10-themes">' + themePills + '</div>' : '') +
        '</div>';
      }

      var avgBits = [];
      if (res.upstream_avg_pct != null) avgBits.push('上游 ' + fmtPct(res.upstream_avg_pct).txt);
      if (res.peer_avg_pct != null) avgBits.push('同业 ' + fmtPct(res.peer_avg_pct).txt);
      if (res.downstream_avg_pct != null) avgBits.push('下游 ' + fmtPct(res.downstream_avg_pct).txt);
      if (d.self_change_pct != null) avgBits.push('本股 ' + fmtPct(d.self_change_pct).txt);

      var commHtml = '';
      if (commodities.length) {
        commHtml = '<div class="chain-comm-sec">' +
          '<div class="chain-sec-kicker">大宗成本 / 顺价传导锚 <small>点「+叠K线」同屏对比剪刀差</small></div>' +
          '<div class="chain-comm-grid">' + commodities.map(function(c) {
            var fp = fmtPct(c.change_pct);
            var futCode = c.symbol + '0';
            var cmpOn = activeCmpCode === futCode;
            var pxTxt = c.price != null ? Number(c.price).toFixed(Number(c.price) >= 100 ? 0 : 2) : '—';
            var polShort = String(c.polarity_label || '大宗锚').replace(/^原料/, '').replace(/^产品/, '');
            return '<div class="chain-comm-card tone-' + escAttr(c.impact_tone || 'neutral') + '" title="' + escAttr(c.role || '') + '">' +
              '<div class="ccc-top">' +
                '<a class="ccc-name" href="/futures?symbol=' + escAttr(encodeURIComponent(c.symbol)) + '">' + esc(c.name) + ' <small>' + esc(c.symbol) + '↗</small></a>' +
                '<div class="ccc-top-right">' +
                  '<span class="ccc-pol">' + esc(polShort) + '</span>' +
                  '<button type="button" class="cnp-cmp' + (cmpOn ? ' active' : '') + '" data-kline-cmp="' + escAttr(futCode) + '" data-cmp-on="已叠×" data-cmp-off="+叠K线" title="将 ' + escAttr(c.name) + ' 连续合约叠加至 K 线对比" onclick="App.toggleKlineCompare(\'' + escAttr(futCode) + '\',\'' + escAttr(c.name + '主力') + '\',\'futures\')">' + (cmpOn ? '已叠×' : '+叠K线') + '</button>' +
                '</div>' +
              '</div>' +
              '<div class="ccc-mid">' +
                '<b class="ccc-px">' + esc(pxTxt) + '</b>' +
                '<span class="cnp-pct ' + fp.cls + '">' + fp.txt + '</span>' +
              '</div>' +
              '<div class="ccc-bot">' +
                '<span class="ccc-note">' + esc(c.impact_note || '价格平稳') + '</span>' +
              '</div>' +
            '</div>';
          }).join('') + '</div>' +
        '</div>';
      }

      var discHtml = discovered.length
        ? '<div class="chain-disc-sec"><span>已沉淀证据链：</span>' + discovered.map(function(rel) { return '<i>' + esc(rel) + '</i>'; }).join('') + '</div>'
        : '';

      var stockTitle = (this._currentName || d.name || '') + '（' + cleanCode + '）';
      var roleDisplay = f10.em_industry || d.role || '';
      box.innerHTML =
        '<div class="chain-anchor-hd">' +
          '<h4>产业链传导 · ' + esc(d.category || '核心赛道') + '</h4>' +
          '<span class="chain-tier-badge">' + esc(d.tier_label || '链内环节') + '</span>' +
        '</div>' +
        (roleDisplay ? '<div class="chain-role-sub">' + esc(roleDisplay) + (d.match_kind === 'inferred' ? ' · <i>财报赛道映射</i>' : '') + '</div>' : '') +
        f10Html +
        '<div class="chain-resonance-bar tone-' + escAttr(res.tone || 'sync') + '">' +
          '<div class="crb-head"><span class="crb-tag">' + esc(res.tag || '链内联动') + '</span>' +
            (avgBits.length ? '<span class="crb-avgs">' + esc(avgBits.join(' · ')) + '</span>' : '') +
          '</div>' +
          '<p class="crb-desc">' + esc(res.summary || '') + '</p>' +
        '</div>' +
        '<div class="chain-stages-wrap">' +
          renderStageBlock('↑ 上游供给', 'up', stages.upstream) +
          renderStageBlock('⇄ 中游同业', 'peer', stages.peers) +
          renderStageBlock('↓ 下游终端', 'down', stages.downstream) +
        '</div>' +
        commHtml +
        discHtml +
        '<div id="marketDeepChainBox"></div>';
      this._renderDeepChainDom(cleanCode, stockTitle, d.deep_chain || null, false);
      if (window.PrismGlossary && typeof window.PrismGlossary.scan === 'function') {
        window.PrismGlossary.scan(box);
      }
    } catch (e) {}
  },

  _askAboutStock: function() {
    var label = (this._currentName ? this._currentName + '（' + (this._currentTicker || '') + '）' : (this._currentTicker || ''));
    if (this.intervene) {
      this.intervene(
        '请结合我的投研画像与风控上限，全面分析 ' + label + '：核对最新估值与财报现金流成色、日周线趋势位置、产业链利润传导以及明确的风险失效条件。',
        'serenity'
      );
      return;
    }
  },

  _bindMarketPanel: function() {
    var self = this;
    var sq = document.getElementById('marketSidebarQ');
    if (sq && !sq._wired) {
      sq._wired = true;
      sq.addEventListener('input', function(e) { self._marketSidebarSearchInput(e); });
    }
    document.addEventListener('click', function(e) {
      var chip = e.target.closest('.quote-chip');
      if (chip) {
        var ticker = chip.getAttribute('data-ticker');
        if (ticker) {
          var name = self._tickerNames[ticker] || '';
          self.switchMode('market');
          self._selectStock(ticker, name);
        }
      }
    });
  },

  _marketSearchSeq: 0,

  _warmupSearch: function() {
    var self = this;
    if (this._warmed) return;
    this._warmed = true;
    setTimeout(function() {
      self.api('/api/search?q=600519&limit=1').catch(function(){});
    }, 1500);
  }
});
