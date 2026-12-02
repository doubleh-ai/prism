/* Prism — A-Share Execution Ticket, T+1 Shadow Paper Portfolio & Ephemeral Holdings OCR Sync */
(function () {
  'use strict';

  var state = {
    activeTab: '',
    ledgerTab: 'positions',
    showResetBar: false,
    prefs: { account_capital: 300000, max_pos_pct: 30, max_risk_pct: 1.5, preferred_broker: 'ths' },
    prefsLoaded: false,
    lastTicket: null,
    ticketDraft: { ticker: '', name: '', entry_price: '', stop_price: '', target_price: '', entry_mode: 'breakout' },
    shadow: null,
    shadowDraft: { side: 'buy', ticker: '', name: '', quantity: 200, price: '', strategy_tag: '' },
    ocrDraft: null,
    ocrImagePreviewName: '',
    pasteBound: false
  };

  function hasFeat(k) {
    return !(window.App && window.App.hasFeature) || window.App.hasFeature(k);
  }

  var TAB_ICONS = {
    shadow: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 18.5h16M6.5 15l3.5-4 3 2.5 4.5-6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    ticket: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="7.5" stroke="currentColor" stroke-width="1.7"/><path d="M12 4.5v3M12 16.5v3M4.5 12h3M16.5 12h3" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/><circle cx="12" cy="12" r="2" fill="currentColor"/></svg>',
    ocr: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 8V6a2 2 0 012-2h2M20 8V6a2 2 0 00-2-2h-2M4 16v2a2 2 0 002 2h2M20 16v2a2 2 0 01-2 2h-2M7.5 12h9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>'
  };

  function availableTabs() {
    var tabs = [];
    if (hasFeat('shadow_paper')) tabs.push({ key: 'shadow', label: 'T+1 模拟盘' });
    if (hasFeat('exec_ticket')) tabs.push({ key: 'ticket', label: '算仓 · 条件单' });
    if (hasFeat('holdings_ocr')) tabs.push({ key: 'ocr', label: '持仓导入' });
    return tabs;
  }

  function tipIcon(title, desc) {
    return ' <i class="scan-tip-q prism-tip-host" tabindex="0" data-prism-tip-static="1" data-prism-tip-t="' + escAttr(title) + '" data-prism-tip-d="' + escAttr(desc) + '">?</i>';
  }

  function fmtMoney(v, digits) {
    var n = Number(v || 0);
    if (!isFinite(n)) return '—';
    return '¥' + n.toLocaleString('zh-CN', {
      minimumFractionDigits: digits == null ? 2 : digits,
      maximumFractionDigits: digits == null ? 2 : digits
    });
  }

  function fmtSignedMoney(v) {
    var n = Number(v || 0);
    if (!isFinite(n)) return '—';
    return (n > 0 ? '+' : (n < 0 ? '-' : '')) + '¥' + Math.abs(n).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtSignedPct(v) {
    if (v == null || isNaN(Number(v))) return '—';
    var n = Number(v);
    return (n >= 0 ? '+' : '') + n.toFixed(2) + '%';
  }

  function cleanMenuPath(raw) {
    return String(raw || '').replace(/[（(][^）)]+[）)]/g, '').trim();
  }

  function copyVal(val, label) {
    var txt = String(val == null ? '' : val);
    if (!txt) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(function () {
        if (window.App && App._toast) App._toast('已复制' + (label ? ' ' + label : '') + '：' + txt);
      }).catch(function () {});
    }
  }

  function bindGlobalPasteOnce() {
    if (state.pasteBound || typeof document === 'undefined') return;
    state.pasteBound = true;
    document.addEventListener('paste', function (ev) {
      if (!window.App || window.App._mode !== 'trade' || state.activeTab !== 'ocr' || !hasFeat('holdings_ocr')) return;
      if (ev.target && ev.target.closest && ev.target.closest('#copilotShell, #futuresCopilotShell, #feedbackReportDialog')) return;
      var items = ev.clipboardData && ev.clipboardData.items;
      if (!items) return;
      for (var i = 0; i < items.length; i++) {
        if (items[i].type && items[i].type.indexOf('image/') === 0) {
          var file = items[i].getAsFile();
          if (file) {
            ev.preventDefault();
            handleOcrImageFile(file);
            return;
          }
        }
      }
    });
  }

  async function ensureRiskPrefs() {
    if (state.prefsLoaded || !hasFeat('exec_ticket')) return;
    try {
      var r = await App.api('/api/trade/risk-prefs');
      if (r.ok) {
        state.prefs = await r.json();
        state.prefsLoaded = true;
      }
    } catch (e) {}
  }

  async function refreshShadowState() {
    if (!hasFeat('shadow_paper')) return;
    try {
      var r = await App.api('/api/trade/shadow/state');
      if (r.ok) {
        state.shadow = await r.json();
      }
    } catch (e) {}
  }

  function renderWorkspace(preferredTab) {
    bindGlobalPasteOnce();
    var root = document.getElementById('tradePanelInner');
    if (!root) return;
    var tabs = availableTabs();
    if (!tabs.length) {
      if (window.App && window.App.switchMode) window.App.switchMode('market');
      return;
    }
    var validKeys = tabs.map(function (t) { return t.key; });
    if (preferredTab && validKeys.indexOf(preferredTab) >= 0) {
      state.activeTab = preferredTab;
    } else if (validKeys.indexOf(state.activeTab) < 0) {
      state.activeTab = validKeys[0];
    }

    var tabButtons = tabs.map(function (t) {
      var active = t.key === state.activeTab;
      return '<button type="button" class="trade-nav-tab' + (active ? ' active' : '') + '" data-trade-tab="' + escAttr(t.key) + '" onclick="window.PrismTrade.setTab(\'' + escAttr(t.key) + '\')">' +
        (TAB_ICONS[t.key] || '') + '<span>' + esc(t.label) + '</span></button>';
    }).join('');

    var synergyTip = '不托管交易密码、不挂外挂脚本，通过三步安全闭环联动同花顺/东方财富：\n' +
      '① 正向算单：按风控比例算准整手股数与双创 ±2% 笼子保护价，生成官方条件单参数卡\n' +
      '② 手机设单：一键推送至手机或单项复制，在正版同花顺「交易 → 条件单」填入，由券商云端自动盯盘触发\n' +
      '③ 反向回传：实盘成交后粘贴持仓截图，自动同步私人底牌、K线成本线与 0-Token 破位止损盯盘';

    root.innerHTML =
      '<div class="trade-page">' +
        '<header class="trade-page-hd">' +
          '<div class="trade-hd-left">' +
            '<h2>实盘与模拟工作台</h2>' +
            '<span class="trade-tip-pill prism-tip-host" tabindex="0" data-prism-tip-static="1" data-prism-tip-t="Prism × 同花顺 / 东方财富 安全联动说明" data-prism-tip-d="' + escAttr(synergyTip) + '">同花顺联动说明 ?</span>' +
          '</div>' +
          '<div class="trade-nav-tabs" role="tablist">' + tabButtons + '</div>' +
        '</header>' +
        '<div id="tradeTabMount"></div>' +
      '</div>';

    renderActiveTabBody();
    if (window.App && typeof App._refreshCopilotContextBar === 'function') App._refreshCopilotContextBar();
  }

  async function renderActiveTabBody() {
    var mount = document.getElementById('tradeTabMount');
    if (!mount) return;
    if (state.activeTab === 'shadow' && hasFeat('shadow_paper')) {
      if (!state.shadow) {
        mount.innerHTML = '<div class="workbench-empty">正在读取 T+1 模拟盘账本…</div>';
        await refreshShadowState();
      }
      renderShadowTab(mount);
    } else if (state.activeTab === 'ticket' && hasFeat('exec_ticket')) {
      await ensureRiskPrefs();
      renderTicketTab(mount);
    } else if (state.activeTab === 'ocr' && hasFeat('holdings_ocr')) {
      renderOcrTab(mount);
    }
  }

  function findShadowPos(s, ticker) {
    if (!s || !Array.isArray(s.positions) || !ticker) return null;
    var clean = String(ticker).trim();
    for (var i = 0; i < s.positions.length; i++) {
      if (s.positions[i].ticker === clean) return s.positions[i];
    }
    return null;
  }

  /* ── Tab 1: Institutional A-Share T+1 Shadow Paper Portfolio ── */
  function renderShadowTab(mount) {
    var s = state.shadow || {
      trade_date: '—', initial_cash: 1000000, cash: 1000000, market_value: 0, total_equity: 1000000,
      nav: 1.0, total_pnl: 0, total_return_pct: 0, position_ratio_pct: 0, realized_pnl: 0,
      unrealized_pnl: 0, total_fees: 0, closed_trades: 0, win_rate_pct: null, positions: [], orders: [], equity_curve: []
    };
    var d = state.shadowDraft;
    if (!d.ticker && App._currentTicker) {
      d.ticker = App._currentTicker;
      d.name = App._currentName || '';
    }
    var isBuy = d.side !== 'sell';
    var pnlCls = s.total_pnl > 0.01 ? 'up' : (s.total_pnl < -0.01 ? 'down' : '');
    var winVal = s.win_rate_pct == null ? '—' : (s.win_rate_pct.toFixed(1) + '%');
    var posRatio = Math.max(0, Math.min(100, Number(s.position_ratio_pct || 0)));
    var posCount = (s.positions || []).length;
    var ordCount = (s.orders || []).length;

    var curPos = findShadowPos(s, d.ticker);
    var lotButtonsHtml = '';
    if (!isBuy && curPos && curPos.avail_qty > 0) {
      var av = curPos.avail_qty;
      var q1 = Math.max(100, Math.floor(av * 0.25 / 100) * 100) || av;
      var q2 = Math.max(100, Math.floor(av * 0.5 / 100) * 100) || av;
      lotButtonsHtml =
        '<button type="button" onclick="window.PrismTrade.setShadowQty(' + Math.min(av, q1) + ')">1/4仓</button>' +
        '<button type="button" onclick="window.PrismTrade.setShadowQty(' + Math.min(av, q2) + ')">半仓</button>' +
        '<button type="button" onclick="window.PrismTrade.setShadowQty(' + av + ')">全仓(' + av + ')</button>' +
        '<button type="button" onclick="window.PrismTrade.setShadowQty(100)">100股</button>';
    } else {
      lotButtonsHtml =
        '<button type="button" onclick="window.PrismTrade.setShadowQty(100)">100股</button>' +
        '<button type="button" class="prism-tip-host" data-prism-tip-static="1" data-prism-tip-t="科创板最小申报起点" data-prism-tip-d="688 科创板单笔最低申报 200 股，超出部分可按 1 股递增。" onclick="window.PrismTrade.setShadowQty(200)">200股</button>' +
        '<button type="button" onclick="window.PrismTrade.setShadowQty(500)">500股</button>' +
        '<button type="button" onclick="window.PrismTrade.setShadowQty(1000)">1000股</button>';
    }

    var ledgerBodyHtml = '';
    if (state.ledgerTab === 'orders') {
      if (!ordCount) {
        ledgerBodyHtml = '<div class="trade-empty-clean"><b>暂无交割流水</b><span>提交模拟买入或卖出后，此处记录每笔成交价、印花税与佣金明细</span></div>';
      } else {
        ledgerBodyHtml = '<div class="trade-table-wrap"><table class="trade-table">' +
          '<thead><tr><th>日期</th><th>方向</th><th>证券</th><th>成交价 × 数量</th><th>税费' + tipIcon('交割税费明细', '前一项为券商佣金（含沪市过户费），后一项为卖出印花税（0.05%）。') + '</th><th>实现盈亏</th></tr></thead><tbody>' +
          s.orders.slice(0, 20).map(function (o) {
            var ob = o.side === 'buy';
            var rCls = o.realized_pnl > 0 ? 'up' : (o.realized_pnl < 0 ? 'down' : '');
            return '<tr>' +
              '<td class="mono trade-sub">' + esc(o.trade_date) + '</td>' +
              '<td><span class="trade-tag ' + (ob ? 'up' : 'down') + '">' + (ob ? '买入' : '卖出') + '</span></td>' +
              '<td><b>' + esc(o.name) + '</b> <span class="mono trade-sub">' + esc(o.ticker) + '</span>' + (o.strategy_tag ? (' <span class="trade-tag">' + esc(o.strategy_tag) + '</span>') : '') + '</td>' +
              '<td class="mono">' + Number(o.price).toFixed(2) + ' × ' + o.quantity + '</td>' +
              '<td class="mono trade-sub">¥' + Number(o.commission + (o.transfer_fee || 0)).toFixed(2) + ' / ¥' + Number(o.stamp_duty).toFixed(2) + '</td>' +
              '<td class="mono ' + rCls + '"><b>' + (o.realized_pnl != null ? fmtSignedMoney(o.realized_pnl) : '—') + '</b></td>' +
            '</tr>';
          }).join('') +
          '</tbody></table></div>';
      }
    } else {
      if (!posCount) {
        ledgerBodyHtml = '<div class="trade-empty-clean"><b>当前空仓</b><span>在左侧输入代码委托买入，或从「全市场选股 / 个股行情」一键模拟建仓</span></div>';
      } else {
        ledgerBodyHtml = '<div class="trade-table-wrap"><table class="trade-table">' +
          '<thead><tr>' +
            '<th>证券</th>' +
            '<th>持仓 / 可卖' + tipIcon('A股 T+1 交收冻结规则', '当日新买入股数处于 T+1 锁定状态不可卖出，下一交易日自动解冻计入可卖股数。') + '</th>' +
            '<th>成本 / 现价</th>' +
            '<th>市值 / 仓位</th>' +
            '<th>浮动盈亏' + tipIcon('净浮动盈亏口径', '已按最新现价预估并扣除卖出单边印花税（0.05%）及佣金，反映真实可落袋盈亏。') + '</th>' +
            '<th>操作</th>' +
          '</tr></thead><tbody>' +
          s.positions.map(function (p) {
            var cls = p.unrealized_pnl > 0 ? 'up' : (p.unrealized_pnl < 0 ? 'down' : '');
            var lockTag = p.t1_frozen_qty > 0
              ? (' <span class="trade-tag warn prism-tip-host" tabindex="0" data-prism-tip-static="1" data-prism-tip-t="T+1 隔日交收锁定" data-prism-tip-d="今日新买入 ' + p.t1_frozen_qty + ' 股受 A 股 T+1 规则限制，下一交易日自动解冻可卖。">T+1冻 ' + p.t1_frozen_qty + '</span>')
              : '';
            var stratTag = p.strategy_tag ? (' <span class="trade-tag">' + esc(p.strategy_tag) + '</span>') : '';
            var sellBtn = p.avail_qty > 0
              ? ('<button type="button" class="trade-mini-btn sell" onclick="window.PrismTrade.prefillSell(\'' + escAttr(p.ticker) + '\',\'' + escAttr(p.name) + '\',' + p.avail_qty + ')">卖出</button>')
              : '<button type="button" class="trade-mini-btn prism-tip-host" disabled data-prism-tip-static="1" data-prism-tip-t="今日 T+1 锁仓" data-prism-tip-d="A股当日买入股票须等下一交易日方可卖出。">锁仓</button>';
            var ticketBtn = hasFeat('exec_ticket')
              ? ('<button type="button" class="trade-mini-btn" onclick="window.PrismTrade.openTicketFor(\'' + escAttr(p.ticker) + '\',\'' + escAttr(p.name) + '\',' + Number(p.last_price || p.avg_cost) + ')">条件单</button>')
              : '';
            return '<tr>' +
              '<td><b>' + esc(p.name) + '</b><div class="trade-sub mono">' + esc(p.ticker) + stratTag + '</div></td>' +
              '<td class="mono">' + p.total_qty + ' / <b>' + p.avail_qty + '</b>' + lockTag + '</td>' +
              '<td class="mono">' + Number(p.avg_cost).toFixed(2) + ' / <b>' + Number(p.last_price).toFixed(2) + '</b></td>' +
              '<td class="mono">' + fmtMoney(p.market_value, 0) + '<div class="trade-sub">' + p.weight_pct.toFixed(1) + '%</div></td>' +
              '<td class="mono ' + cls + '"><b>' + fmtSignedMoney(p.unrealized_pnl) + '</b><div class="trade-sub">' + fmtSignedPct(p.unrealized_pct) + '</div></td>' +
              '<td><div class="trade-row-acts">' + sellBtn + ticketBtn + '<button type="button" class="trade-mini-btn" onclick="App._selectStock(\'' + escAttr(p.ticker) + '\',\'' + escAttr(p.name) + '\')">K线</button></div></td>' +
            '</tr>';
          }).join('') +
          '</tbody></table></div>';
      }
    }

    var resetBarHtml = state.showResetBar
      ? ('<div class="trade-reset-inline">' +
          '<span>选择初始本金重置账户（清空当前持仓）：</span>' +
          '<button type="button" onclick="window.PrismTrade.resetShadow(100000)">10万</button>' +
          '<button type="button" onclick="window.PrismTrade.resetShadow(300000)">30万</button>' +
          '<button type="button" onclick="window.PrismTrade.resetShadow(1000000)">100万</button>' +
          '<button type="button" class="ghost" onclick="window.PrismTrade.toggleResetBar(false)">取消</button>' +
        '</div>')
      : '';

    mount.innerHTML =
      '<div class="trade-account-ribbon">' +
        '<div class="trade-metric-cell">' +
          '<div class="tmc-hd"><span>总资产</span><em class="tmc-pill mono">NAV ' + Number(s.nav || 1).toFixed(4) + '</em></div>' +
          '<b class="tmc-val mono">' + fmtMoney(s.total_equity) + '</b>' +
          '<small>初始本金 ' + fmtMoney(s.initial_cash, 0) + '</small>' +
        '</div>' +
        '<div class="trade-metric-cell">' +
          '<div class="tmc-hd"><span>累计净盈亏</span><em class="tmc-pill mono ' + pnlCls + '">' + fmtSignedPct(s.total_return_pct) + '</em></div>' +
          '<b class="tmc-val mono ' + pnlCls + '">' + fmtSignedMoney(s.total_pnl) + '</b>' +
          '<small>已实现 ' + fmtSignedMoney(s.realized_pnl) + '</small>' +
        '</div>' +
        '<div class="trade-metric-cell">' +
          '<div class="tmc-hd"><span>可用资金</span><em class="tmc-sub mono">仓位 ' + posRatio.toFixed(1) + '%</em></div>' +
          '<b class="tmc-val mono">' + fmtMoney(s.cash) + '</b>' +
          '<div class="tmc-bar"><i style="width:' + posRatio.toFixed(1) + '%"></i></div>' +
        '</div>' +
        '<div class="trade-metric-cell">' +
          '<div class="tmc-hd"><span>平仓胜率' + tipIcon('真实 A 股交易摩擦标准', '• 佣金：双边万 2.5，单笔最低 5 元\n• 印花税：仅卖出单边计提 0.05%\n• 过户费：沪市 6 开头双边 0.001%\n杜绝无摩擦回测虚高收益。') + '</span><em class="tmc-sub">已平 ' + s.closed_trades + ' 笔</em></div>' +
          '<b class="tmc-val mono">' + esc(winVal) + '</b>' +
          '<small>累计税费 ¥' + Number(s.total_fees || 0).toFixed(2) + '</small>' +
        '</div>' +
      '</div>' +

      '<div class="trade-main-split">' +
        '<section class="trade-card trade-order-box">' +
          '<div class="trade-card-hd">' +
            '<h3>模拟委托' + tipIcon('实时盘口模拟撮合规则', '• 实时读取沪深最新盘口价撮合记账\n• 买入当日计入 T+1 冻结，下一交易日解冻可卖\n• 卖出自动扣除 0.05% 印花税与佣金') + '</h3>' +
            '<span class="trade-date-badge mono">' + esc(s.trade_date) + '</span>' +
          '</div>' +
          '<div class="trade-dir-switch" role="tablist">' +
            '<button type="button" class="' + (isBuy ? 'active is-buy' : '') + '" onclick="window.PrismTrade.setShadowSide(\'buy\')">买入</button>' +
            '<button type="button" class="' + (!isBuy ? 'active is-sell' : '') + '" onclick="window.PrismTrade.setShadowSide(\'sell\')">卖出</button>' +
          '</div>' +
          '<form class="trade-form" onsubmit="event.preventDefault();window.PrismTrade.submitShadowOrder()">' +
            '<div class="trade-field-row">' +
              '<label class="trade-field"><span>证券代码</span><input type="text" id="shdTickerInp" class="mono" placeholder="如 000977" value="' + escAttr(d.ticker || '') + '" required></label>' +
              '<label class="trade-field"><span>委托数量' + tipIcon('A股申报手数规则', '• 主板 / 创业板 / 北交所：100 股整数倍\n• 科创板 (688)：200 股起，超出可 1 股递增') + '</span><input type="number" id="shdQtyInp" class="mono" min="1" step="1" value="' + escAttr(String(d.quantity || 200)) + '" required></label>' +
            '</div>' +
            '<div class="trade-lot-grid">' + lotButtonsHtml + '</div>' +
            '<div class="trade-field-row">' +
              '<label class="trade-field"><span>委托价格' + tipIcon('委托成交价说明', '留空默认按沪深实时最新现价立即撮合；也可手动输入指定价格模拟限价成交。') + '</span><input type="number" id="shdPriceInp" class="mono" step="0.001" min="0.01" placeholder="默认实时现价" value="' + escAttr(d.price || '') + '"></label>' +
              '<label class="trade-field"><span>策略标签' + tipIcon('策略来源复盘标签', '选填，如“严选启动”“量上5日线”，用于在持仓与交割流水中对比不同战法的真实胜率。') + '</span><input type="text" id="shdTagInp" maxlength="32" placeholder="选填，如 严选启动" value="' + escAttr(d.strategy_tag || '') + '"></label>' +
            '</div>' +
            '<button type="submit" class="trade-submit-btn ' + (isBuy ? 'is-buy' : 'is-sell') + '" id="shdSubmitBtn">' + (isBuy ? '买入委托' : '卖出委托') + '</button>' +
          '</form>' +
        '</section>' +

        '<section class="trade-card trade-ledger-box">' +
          '<div class="trade-ledger-hd">' +
            '<div class="trade-subtabs" role="tablist">' +
              '<button type="button" class="' + (state.ledgerTab !== 'orders' ? 'active' : '') + '" onclick="window.PrismTrade.setLedgerTab(\'positions\')">持仓明细 <em>' + posCount + '</em></button>' +
              '<button type="button" class="' + (state.ledgerTab === 'orders' ? 'active' : '') + '" onclick="window.PrismTrade.setLedgerTab(\'orders\')">交割流水 <em>' + ordCount + '</em></button>' +
            '</div>' +
            '<div class="trade-ledger-tools">' +
              '<button type="button" class="trade-tool-btn" onclick="window.PrismTrade.reloadShadow()">↻ 刷新现价</button>' +
              '<button type="button" class="trade-tool-btn" onclick="window.PrismTrade.toggleResetBar()">重置本金</button>' +
            '</div>' +
          '</div>' +
          resetBarHtml +
          ledgerBodyHtml +
        '</section>' +
      '</div>';
  }

  /* ── Tab 2: Deterministic Position Sizing & Native Broker Conditional Order Ticket ── */
  function renderTicketTab(mount) {
    var p = state.prefs;
    var td = state.ticketDraft;
    if (!td.ticker && App._currentTicker) {
      td.ticker = App._currentTicker;
      td.name = App._currentName || '';
      if (!td.entry_price && App._currentLatestPrice) td.entry_price = String(App._currentLatestPrice);
    }
    var tk = state.lastTicket;
    var ticketResultHtml = '';

    if (!tk) {
      ticketResultHtml =
        '<div class="trade-synergy-guide">' +
          '<div class="tsg-intro">输入证券代码并点击左侧「生成条件单工单」，即可输出一对一<b>同花顺 / 东方财富</b>参数卡：</div>' +
          '<div class="tsg-steps">' +
            '<div class="tsg-step"><span class="tsg-num">01</span><div><b>以损定量算准整手</b><p>按单笔最大允许亏损反推安全股数，自动校验科创板 200 股起点与双创 ±2% 价格笼子限价。</p></div></div>' +
            '<div class="tsg-step"><span class="tsg-num">02</span><div><b>推送手机填入同花顺条件单</b><p>点击参数旁「复制」或一键推送手机，在正版同花顺 <code>交易 → 条件单 → 股价条件</code> 照抄设单，由券商云端盯盘触发。</p></div></div>' +
            '<div class="tsg-step"><span class="tsg-num">03</span><div><b>当晚预设 T+1 止损与截图回传</b><p>买入成交当晚按配方设好次日 09:25 激活的止损条件单，并在「持仓导入」粘贴截图同步 K 线成本线。</p></div></div>' +
          '</div>' +
        '</div>';
    } else {
      var hardWarnings = (tk.warnings || []).filter(function (w) {
        return tk.recommended_shares === 0 || w.indexOf('超出') >= 0 || w.indexOf('ST') >= 0;
      });
      var warnHtml = hardWarnings.length
        ? ('<div class="trade-warn-box">' + hardWarnings.map(function (w) { return '<div>• ' + esc(w) + '</div>'; }).join('') + '</div>')
        : '';
      var boardRulesTip = '• 所属板块：' + tk.board.board_label + '\n• 今日预估涨跌停：' + tk.limit_down.toFixed(2) + ' ~ ' + tk.limit_up.toFixed(2) + ' 元' +
        (tk.board.has_price_cage ? ('\n• 价格笼子保护：连续竞价申报限价不得偏离基准价 ±' + tk.board.cage_pct + '%，已自动折算安全限价 ' + tk.cage_buy_cap.toFixed(2) + ' 元') : '');
      var shadowQuickBtn = (hasFeat('shadow_paper') && tk.recommended_shares > 0)
        ? ('<button type="button" class="trade-tool-btn" onclick="window.PrismTrade.sendTicketToShadow()">记入 T+1 模拟盘 (' + tk.recommended_shares + '股)</button>')
        : '';

      ticketResultHtml =
        '<div class="trade-ticket-result">' +
          '<div class="trade-ticket-hero">' +
            '<div>' +
              '<div class="tth-title"><h4>' + esc(tk.name) + ' <span class="mono">' + esc(tk.ticker) + '</span></h4>' +
                '<span class="trade-tag">' + esc(tk.board.board_label) + tipIcon('板块交易与笼子规则', boardRulesTip) + '</span>' +
              '</div>' +
              '<span class="trade-sub mono">现价 ' + Number(tk.live_price || tk.entry_price).toFixed(2) + ' · 涨跌停 ' + tk.limit_down.toFixed(2) + ' ~ ' + tk.limit_up.toFixed(2) + '</span>' +
            '</div>' +
            '<div class="tth-lot">' +
              '<span>建议委托数量</span>' +
              '<b class="mono">' + tk.recommended_shares + ' 股</b>' +
            '</div>' +
          '</div>' +
          warnHtml +

          '<div class="trade-account-ribbon compact">' +
            '<div class="trade-metric-cell"><div class="tmc-hd"><span>预计占用</span><em class="tmc-sub mono">' + tk.actual_pos_pct.toFixed(1) + '%</em></div><b class="tmc-val mono">' + fmtMoney(tk.notional, 0) + '</b><small>上限 ' + tk.max_pos_pct + '%</small></div>' +
            '<div class="trade-metric-cell"><div class="tmc-hd"><span>触损最大亏</span><em class="tmc-sub mono down">' + tk.actual_loss_pct.toFixed(2) + '%</em></div><b class="tmc-val mono down">-' + fmtMoney(tk.actual_max_loss, 0) + '</b><small>红线 ' + tk.max_risk_pct + '%</small></div>' +
            '<div class="trade-metric-cell"><div class="tmc-hd"><span>盈亏赔率</span></div><b class="tmc-val mono">' + tk.rr_ratio.toFixed(2) + ' R</b><small class="mono">损 ' + tk.stop_price.toFixed(2) + ' / 盈 ' + tk.target_price.toFixed(2) + '</small></div>' +
            '<div class="trade-metric-cell"><div class="tmc-hd"><span>保护买价' + tipIcon('双创 ±2% 价格笼子保护', '科创板与创业板连续竞价买入限价不得高于基准价 102%，否则直接废单。系统已按触发价自动折算安全保护限价。') + '</span></div><b class="tmc-val mono">' + tk.cage_buy_cap.toFixed(2) + '</b><small class="mono">触发价 ' + tk.entry_price.toFixed(2) + '</small></div>' +
          '</div>' +

          '<div class="trade-recipe-steps">' +
            '<div class="trade-recipe-step">' +
              '<div class="trs-hd"><b>① 买入条件单</b><span class="trs-path">' + esc(cleanMenuPath(tk.recipe.buy_menu_path)) + '</span></div>' +
              '<div class="trs-param-grid">' +
                '<div class="trs-param"><i>触发条件' + tipIcon('买入触发说明', tk.recipe.buy_trigger + '\n' + tk.recipe.validity) + '</i><div class="trs-val-row"><b class="mono">' + (tk.entry_mode === 'breakout' ? '≥ ' : '≤ ') + tk.entry_price.toFixed(2) + ' 元</b><button type="button" onclick="window.PrismTrade.copyVal(\'' + tk.entry_price.toFixed(2) + '\',\'触发价\')">复制</button></div></div>' +
                '<div class="trs-param"><i>委托限价' + tipIcon('委托保护价说明', tk.recipe.buy_order_price) + '</i><div class="trs-val-row"><b class="mono">' + tk.cage_buy_cap.toFixed(2) + ' 元</b><button type="button" onclick="window.PrismTrade.copyVal(\'' + tk.cage_buy_cap.toFixed(2) + '\',\'委托限价\')">复制</button></div></div>' +
                '<div class="trs-param"><i>委托数量</i><div class="trs-val-row"><b class="mono">' + tk.recommended_shares + ' 股</b><button type="button" onclick="window.PrismTrade.copyVal(\'' + tk.recommended_shares + '\',\'委托股数\')">复制</button></div></div>' +
              '</div>' +
            '</div>' +

            '<div class="trade-recipe-step">' +
              '<div class="trs-hd"><b>② 成交当晚预设 T+1 止损单' + tipIcon('为什么成交当晚预设止损单？', 'A股买入当日不可卖出，但成交当晚即可在同花顺/东财挂好「止盈止损条件单」，次日 09:25 集合竞价后自动激活盯盘防守。') + '</b><span class="trs-path">' + esc(cleanMenuPath(tk.recipe.t1_stop_menu_path)) + '</span></div>' +
              '<div class="trs-param-grid">' +
                '<div class="trs-param"><i>破位止损触发</i><div class="trs-val-row"><b class="mono down">≤ ' + tk.stop_price.toFixed(2) + ' 元</b><button type="button" onclick="window.PrismTrade.copyVal(\'' + tk.stop_price.toFixed(2) + '\',\'止损触发价\')">复制</button></div></div>' +
                '<div class="trs-param"><i>止损保护卖价' + tipIcon('防急跌挂空保护价', tk.recipe.t1_stop_order_price) + '</i><div class="trs-val-row"><b class="mono">' + tk.cage_sell_floor.toFixed(2) + ' 元</b><button type="button" onclick="window.PrismTrade.copyVal(\'' + tk.cage_sell_floor.toFixed(2) + '\',\'止损保护价\')">复制</button></div></div>' +
                '<div class="trs-param"><i>分批止盈参考' + tipIcon('止盈兑现建议', tk.recipe.t1_take_profit) + '</i><div class="trs-val-row"><b class="mono up">≥ ' + tk.target_price.toFixed(2) + ' 元</b><button type="button" onclick="window.PrismTrade.copyVal(\'' + tk.target_price.toFixed(2) + '\',\'目标止盈价\')">复制</button></div></div>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<div class="trade-ticket-actions">' +
            '<button type="button" class="market-primary-btn" onclick="window.PrismTrade.copyTicketText()">复制完整条件单配方</button>' +
            '<button type="button" class="trade-tool-btn primary-tint prism-tip-host" data-prism-tip-static="1" data-prism-tip-t="推送手机 + 自动设止损盯盘" data-prism-tip-d="将整张同花顺/东财填单卡发送至你在「私人助理」绑定的企微/飞书/钉钉手机通知，并自动开启 0-Token 破位止损监控。" onclick="window.PrismTrade.pushTicketToPhone()">推送手机 + 设盯盘</button>' +
            shadowQuickBtn +
          '</div>' +
        '</div>';
    }

    mount.innerHTML =
      '<div class="trade-main-split">' +
        '<section class="trade-card trade-order-box">' +
          '<div class="trade-card-hd">' +
            '<h3>以损定量算仓' + tipIcon('以损定量核心算法', '安全股数 = min(总资金 × 单笔止损% ÷ 每股止损差价, 总资金 × 单票上限% ÷ 买入价)，并按主板 100 股 / 科创板 200+1 股向下取整。') + '</h3>' +
          '</div>' +
          '<form class="trade-form" onsubmit="event.preventDefault();window.PrismTrade.computeTicket()">' +
            '<div class="trade-field-row">' +
              '<div class="trade-field"><span>目标软件</span><div class="trade-seg-mini">' +
                '<button type="button" class="' + (p.preferred_broker === 'ths' ? 'active' : '') + '" onclick="window.PrismTrade.setBroker(\'ths\')">同花顺</button>' +
                '<button type="button" class="' + (p.preferred_broker === 'em' ? 'active' : '') + '" onclick="window.PrismTrade.setBroker(\'em\')">东方财富</button>' +
              '</div></div>' +
              '<div class="trade-field"><span>买点模式</span><div class="trade-seg-mini">' +
                '<button type="button" class="' + (td.entry_mode === 'breakout' ? 'active' : '') + '" onclick="window.PrismTrade.setEntryMode(\'breakout\')">突破买入</button>' +
                '<button type="button" class="' + (td.entry_mode === 'pullback' ? 'active' : '') + '" onclick="window.PrismTrade.setEntryMode(\'pullback\')">回踩低吸</button>' +
              '</div></div>' +
            '</div>' +
            '<div class="trade-field-row">' +
              '<label class="trade-field"><span>证券代码</span><input type="text" id="tktTickerInp" class="mono" placeholder="如 000977 / 300308" value="' + escAttr(td.ticker || '') + '" required></label>' +
              '<label class="trade-field"><span>触发买价' + tipIcon('计划触发买入价', '留空则自动读取该股当前实时现价计算；也可填入前高突破位或均线回踩价。') + '</span><input type="number" id="tktEntryInp" class="mono" step="0.01" min="0.01" placeholder="默认实时现价" value="' + escAttr(td.entry_price || '') + '"></label>' +
            '</div>' +
            '<div class="trade-field-row">' +
              '<label class="trade-field"><span>破位止损' + tipIcon('破位止损防守位', '留空默认按主板 -5.5% / 双创 -7% 自动推算；建议填入 20 日均线或启动阳线底部价。') + '</span><input type="number" id="tktStopInp" class="mono" step="0.01" min="0.01" placeholder="默认自动推算" value="' + escAttr(td.stop_price || '') + '"></label>' +
              '<label class="trade-field"><span>目标止盈' + tipIcon('目标止盈参考价', '留空默认按 2.2 倍风险回报比 (2.2R) 自动推算。') + '</span><input type="number" id="tktTargetInp" class="mono" step="0.01" min="0.01" placeholder="默认 2.2R" value="' + escAttr(td.target_price || '') + '"></label>' +
            '</div>' +
            '<div class="trade-risk-box">' +
              '<div class="trb-hd"><span>账户风控纪律' + tipIcon('个人风控参数自动记忆', '修改后自动按账号保存：单笔最大止损控制单次看错对总本金的最大回撤（默认 1.5%），单票上限防止单一标的过度集中（默认 30%）。') + '</span></div>' +
              '<div class="trade-field-row three">' +
                '<label class="trade-field"><span>总资金(元)</span><input type="number" id="tktCapInp" class="mono" step="10000" min="10000" value="' + escAttr(String(p.account_capital)) + '" required></label>' +
                '<label class="trade-field"><span>单票上限%</span><input type="number" id="tktMaxPosInp" class="mono" step="5" min="5" max="100" value="' + escAttr(String(p.max_pos_pct)) + '" required></label>' +
                '<label class="trade-field"><span>单笔止损%</span><input type="number" id="tktMaxRiskInp" class="mono" step="0.1" min="0.2" max="10" value="' + escAttr(String(p.max_risk_pct)) + '" required></label>' +
              '</div>' +
            '</div>' +
            '<button type="submit" class="market-primary-btn trade-cta-full" id="tktComputeBtn">生成条件单工单</button>' +
          '</form>' +
        '</section>' +
        '<section class="trade-card">' +
          '<div class="trade-card-hd">' +
            '<h3>' + (tk ? esc(tk.broker_name) + ' · 条件单工单' : '条件单配方与联动指引') + '</h3>' +
          '</div>' +
          ticketResultHtml +
        '</section>' +
      '</div>';
  }

  /* ── Tab 3: Ephemeral Holdings Screenshot / Text OCR Sync ── */
  function renderOcrTab(mount) {
    var draft = state.ocrDraft;
    var draftHtml = '';
    var privTip = '截图仅在服务端内存中瞬时提取「证券代码 / 股数 / 成本价」，解析完成立即销毁原图字节流，绝不写入磁盘或数据库。截图时建议仅截取中间持仓列表区域。';

    if (draft && Array.isArray(draft.items)) {
      var rows = draft.items.map(function (it, idx) {
        return '<div class="trade-ocr-row" data-ocr-idx="' + idx + '">' +
          '<input type="text" class="mono" value="' + escAttr(it.code || '') + '" placeholder="代码" data-ok="code">' +
          '<input type="text" value="' + escAttr(it.name || '') + '" placeholder="简称" data-ok="name">' +
          '<input type="number" class="mono" step="100" value="' + (it.quantity != null ? escAttr(String(it.quantity)) : '') + '" placeholder="股数" data-ok="quantity">' +
          '<input type="number" class="mono" step="0.001" value="' + (it.cost_price != null ? escAttr(String(it.cost_price)) : '') + '" placeholder="成本价" data-ok="cost_price">' +
          '<input type="number" class="mono" step="0.01" value="' + (it.stop_price != null ? escAttr(String(it.stop_price)) : '') + '" placeholder="止损价" data-ok="stop_price">' +
          '<button type="button" class="trade-mini-btn danger" onclick="window.PrismTrade.removeOcrRow(' + idx + ')" title="移除此行">✕</button>' +
        '</div>';
      }).join('');
      draftHtml =
        '<div class="trade-ocr-confirm">' +
          '<div class="trade-ocr-bar">' +
            '<label class="trade-field inline"><span>总仓位成数(%)</span><input type="number" id="ocrPosPctInp" class="mono" min="0" max="100" value="' + escAttr(String(draft.estimated_position_pct || 50)) + '"></label>' +
            '<label class="market-switch"><input type="checkbox" id="ocrSyncWatchChk" checked><span>同步开启 0-Token 止损盯盘' + tipIcon('0-Token 破位止损监控', '后台按高频行情自动轮询止损价，不消耗任何大模型 Token，盘中一旦跌破止损位立即推送手机提醒。') + '</span></label>' +
          '</div>' +
          '<div class="trade-ocr-hd-row"><span>代码</span><span>简称</span><span>持仓股数</span><span>成本价</span><span>防守止损价</span><span></span></div>' +
          '<div id="ocrDraftRows">' + (rows || '<div class="trade-empty-clean"><b>未识别到有效持仓行</b><span>可点击下方手动添加标的</span></div>') + '</div>' +
          '<div class="trade-ticket-actions">' +
            '<button type="button" class="trade-tool-btn" onclick="window.PrismTrade.addOcrRow()">＋ 添加标的</button>' +
            '<button type="button" class="market-primary-btn" id="ocrApplyBtn" onclick="window.PrismTrade.applyOcrDraft()">确认同步至底牌与 K 线</button>' +
          '</div>' +
        '</div>';
    } else {
      draftHtml =
        '<div class="trade-empty-clean tall">' +
          '<b>等待导入持仓草稿</b>' +
          '<span>左侧粘贴截图或文本后，识别明细将在此处生成可编辑表格；经你人工确认后，一键同步至私人底牌、K线成本标尺与破位盯盘。</span>' +
        '</div>';
    }

    mount.innerHTML =
      '<div class="trade-main-split">' +
        '<section class="trade-card trade-order-box">' +
          '<div class="trade-card-hd">' +
            '<h3>券商持仓导入</h3>' +
            '<span class="trade-tip-pill prism-tip-host" tabindex="0" data-prism-tip-static="1" data-prism-tip-t="阅后即焚零留存承诺" data-prism-tip-d="' + escAttr(privTip) + '">零留存隐私 ?</span>' +
          '</div>' +
          '<label class="trade-dropzone" id="ocrDropzone">' +
            '<input type="file" id="ocrFileInp" accept="image/png,image/jpeg,image/webp" hidden onchange="window.PrismTrade.onOcrFileChange(this)">' +
            '<span class="tdz-icon"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 16V5m0 0L8.5 8.5M12 5l3.5 3.5M4.5 15.5v2A2.5 2.5 0 007 20h10a2.5 2.5 0 002.5-2.5v-2" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg></span>' +
            '<b>按 Ctrl+V / ⌘V 粘贴持仓截图</b>' +
            '<span>或点击选择同花顺 / 东方财富手机持仓截图</span>' +
            (state.ocrImagePreviewName ? ('<em>已载入：' + esc(state.ocrImagePreviewName) + '</em>') : '') +
          '</label>' +
          '<div class="trade-ocr-text-box">' +
            '<label class="trade-field">' +
              '<span>文本明细快粘' + tipIcon('0-Token 文本解析格式', '无需截图，直接每行粘贴一只：代码 简称 股数 成本价\n示例：000977 浪潮信息 2000 42.50') + '</span>' +
              '<textarea id="ocrRawTextInp" rows="3" placeholder="000977 浪潮信息 2000 42.50&#10;300308 中际旭创 500 128.60"></textarea>' +
            '</label>' +
            '<button type="button" class="trade-tool-btn full" id="ocrParseTextBtn" onclick="window.PrismTrade.parseOcrText()">解析文本明细</button>' +
          '</div>' +
        '</section>' +
        '<section class="trade-card">' +
          '<div class="trade-card-hd"><h3>持仓核对草稿' + tipIcon('人工确认保护机制', '识别结果绝不自动覆盖你的已有底牌；你可在此修正股数、成本或防守止损位后再点击确认同步。') + '</h3></div>' +
          draftHtml +
        '</section>' +
      '</div>';

    var wrap = document.getElementById('ocrDraftRows');
    if (wrap && state.ocrDraft) {
      wrap.querySelectorAll('[data-ok]').forEach(function (inp) {
        inp.oninput = function () {
          var idx = Number(inp.parentElement.getAttribute('data-ocr-idx'));
          var k = inp.getAttribute('data-ok');
          var item = state.ocrDraft.items[idx];
          if (!item) return;
          if (k === 'quantity') item[k] = inp.value ? parseInt(inp.value, 10) : null;
          else if (k === 'cost_price' || k === 'stop_price') item[k] = inp.value ? Number(inp.value) : null;
          else item[k] = inp.value.trim();
        };
      });
    }
  }

  function handleOcrImageFile(file) {
    if (!file) return;
    if (file.size > 6 * 1024 * 1024) {
      if (App._toast) App._toast('单张持仓截图请控制在 6MB 以内');
      return;
    }
    state.ocrImagePreviewName = file.name || '剪贴板截图';
    var dz = document.getElementById('ocrDropzone');
    if (dz) dz.classList.add('loading');
    var reader = new FileReader();
    reader.onload = async function () {
      try {
        var r = await App.api('/api/trade/holdings-ocr/parse', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ image_data_url: String(reader.result || '') })
        });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          if (App._toast) App._toast(data.detail || data.error || '截图解析失败');
          return;
        }
        state.ocrDraft = data;
        if (App._toast) App._toast('已提取 ' + (data.items ? data.items.length : 0) + ' 只持仓草稿，请核对确认');
      } catch (e) {
        if (App._toast) App._toast('截图解析请求失败，可改用文本粘贴');
      } finally {
        renderActiveTabBody();
      }
    };
    reader.readAsDataURL(file);
  }

  window.PrismTrade = {
    renderWorkspace: renderWorkspace,
    copyVal: copyVal,
    getContextSummary: function () {
      var labels = {
        shadow: 'A股T+1影子模拟盘',
        ticket: '以损定量条件单',
        ocr: '持仓截图识别同步'
      };
      return labels[state.activeTab] ? '实盘与模拟 · ' + labels[state.activeTab] : '实盘与模拟交易中心';
    },
    setTab: function (tab) {
      state.activeTab = tab;
      renderWorkspace(tab);
    },
    setLedgerTab: function (lt) {
      state.ledgerTab = lt === 'orders' ? 'orders' : 'positions';
      renderActiveTabBody();
    },
    toggleResetBar: function (force) {
      state.showResetBar = typeof force === 'boolean' ? force : !state.showResetBar;
      renderActiveTabBody();
    },
    setShadowSide: function (side) {
      state.shadowDraft.side = side === 'sell' ? 'sell' : 'buy';
      renderActiveTabBody();
    },
    setShadowQty: function (qty) {
      state.shadowDraft.quantity = qty;
      var inp = document.getElementById('shdQtyInp');
      if (inp) inp.value = String(qty);
    },
    prefillSell: function (ticker, name, availQty) {
      state.shadowDraft = { side: 'sell', ticker: ticker, name: name || '', quantity: availQty, price: '', strategy_tag: '' };
      renderActiveTabBody();
    },
    reloadShadow: async function () {
      await refreshShadowState();
      renderActiveTabBody();
      if (App._toast) App._toast('已按最新盘口刷新模拟盘净值');
    },
    resetShadow: async function (cap) {
      if (!window.confirm('确定将 A 股 T+1 模拟盘重置为 ¥' + Number(cap).toLocaleString('zh-CN') + ' 并清空历史持仓吗？')) return;
      var r = await App.api('/api/trade/shadow/reset', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ initial_cash: Number(cap) })
      });
      if (r.ok) {
        state.shadow = await r.json();
        state.showResetBar = false;
        renderActiveTabBody();
        if (App._toast) App._toast('模拟盘已重置');
      }
    },
    submitShadowOrder: async function () {
      var tk = (document.getElementById('shdTickerInp') || {}).value || '';
      var qty = parseInt((document.getElementById('shdQtyInp') || {}).value || '0', 10);
      var pxRaw = ((document.getElementById('shdPriceInp') || {}).value || '').trim();
      var tag = ((document.getElementById('shdTagInp') || {}).value || '').trim();
      var btn = document.getElementById('shdSubmitBtn');
      if (btn) btn.disabled = true;
      try {
        var r = await App.api('/api/trade/shadow/order', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ticker: tk.trim(),
            name: state.shadowDraft.ticker === tk.trim() ? (state.shadowDraft.name || '') : '',
            side: state.shadowDraft.side || 'buy',
            quantity: qty,
            price: pxRaw ? Number(pxRaw) : null,
            strategy_tag: tag
          })
        });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          if (App._toast) App._toast(data.detail || data.error || '模拟委托未通过风控校验');
          return;
        }
        state.shadow = data.state;
        state.shadowDraft.price = '';
        state.ledgerTab = 'positions';
        renderActiveTabBody();
        if (App._toast) {
          var rec = data.receipt || {};
          App._toast((rec.side === 'buy' ? '模拟买入成功：' : '模拟卖出成功：') + rec.ticker + ' ' + rec.quantity + '股 @ ' + rec.price);
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    },
    setBroker: function (b) {
      state.prefs.preferred_broker = b === 'em' ? 'em' : 'ths';
      if (state.lastTicket && state.ticketDraft.ticker) {
        this.computeTicket();
      } else {
        renderActiveTabBody();
      }
    },
    setEntryMode: function (m) {
      state.ticketDraft.entry_mode = m === 'pullback' ? 'pullback' : 'breakout';
      if (state.lastTicket && state.ticketDraft.ticker) {
        this.computeTicket();
      } else {
        renderActiveTabBody();
      }
    },
    computeTicket: async function () {
      var tk = ((document.getElementById('tktTickerInp') || {}).value || state.ticketDraft.ticker || '').trim();
      var entryEl = document.getElementById('tktEntryInp');
      var stopEl = document.getElementById('tktStopInp');
      var tgtEl = document.getElementById('tktTargetInp');
      var capEl = document.getElementById('tktCapInp');
      var maxPosEl = document.getElementById('tktMaxPosInp');
      var maxRiskEl = document.getElementById('tktMaxRiskInp');

      var entryRaw = entryEl ? entryEl.value.trim() : state.ticketDraft.entry_price;
      var stopRaw = stopEl ? stopEl.value.trim() : state.ticketDraft.stop_price;
      var tgtRaw = tgtEl ? tgtEl.value.trim() : state.ticketDraft.target_price;
      var cap = Number(capEl ? capEl.value : state.prefs.account_capital) || 300000;
      var maxPos = Number(maxPosEl ? maxPosEl.value : state.prefs.max_pos_pct) || 30;
      var maxRisk = Number(maxRiskEl ? maxRiskEl.value : state.prefs.max_risk_pct) || 1.5;

      state.ticketDraft.ticker = tk;
      state.ticketDraft.entry_price = entryRaw;
      state.ticketDraft.stop_price = stopRaw;
      state.ticketDraft.target_price = tgtRaw;
      state.prefs.account_capital = cap;
      state.prefs.max_pos_pct = maxPos;
      state.prefs.max_risk_pct = maxRisk;
      var btn = document.getElementById('tktComputeBtn');
      if (btn) btn.disabled = true;
      try {
        App.api('/api/trade/risk-prefs', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(state.prefs)
        }).catch(function () {});
        var r = await App.api('/api/trade/sizing-ticket', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ticker: tk,
            entry_price: entryRaw ? Number(entryRaw) : null,
            stop_price: stopRaw ? Number(stopRaw) : null,
            target_price: tgtRaw ? Number(tgtRaw) : null,
            account_capital: cap,
            max_pos_pct: maxPos,
            max_risk_pct: maxRisk,
            broker: state.prefs.preferred_broker,
            entry_mode: state.ticketDraft.entry_mode
          })
        });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          if (App._toast) App._toast(data.detail || data.error || '算仓失败，请检查输入价格');
          return;
        }
        state.lastTicket = data;
        renderActiveTabBody();
      } finally {
        if (btn) btn.disabled = false;
      }
    },
    copyTicketText: function () {
      if (!state.lastTicket || !state.lastTicket.copy_text) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(state.lastTicket.copy_text).then(function () {
          if (App._toast) App._toast('已复制完整条件单配方到剪贴板');
        }).catch(function () {});
      }
    },
    pushTicketToPhone: async function () {
      var tk = state.lastTicket;
      if (!tk) return;
      var r = await App.api('/api/trade/sizing-ticket/push', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ticker: tk.ticker,
          name: tk.name,
          entry_price: tk.entry_price,
          stop_price: tk.stop_price,
          target_price: tk.target_price,
          account_capital: tk.account_capital,
          max_pos_pct: tk.max_pos_pct,
          max_risk_pct: tk.max_risk_pct,
          broker: tk.broker,
          entry_mode: tk.entry_mode,
          register_watchman: true
        })
      });
      var data = await r.json().catch(function () { return {}; });
      if (r.ok && App._toast) {
        App._toast((data.push_message || '已处理') + (data.watchman_rules_added ? ' · 已设破位止损盯盘' : ''));
      }
    },
    sendTicketToShadow: async function () {
      var tk = state.lastTicket;
      if (!tk || !hasFeat('shadow_paper') || tk.recommended_shares <= 0) return;
      state.shadowDraft = {
        side: 'buy',
        ticker: tk.ticker,
        name: tk.name || '',
        quantity: tk.recommended_shares,
        price: String(tk.entry_price),
        strategy_tag: '以损定量'
      };
      state.activeTab = 'shadow';
      renderWorkspace('shadow');
    },
    openTicketFor: async function (ticker, name, price) {
      if (!hasFeat('exec_ticket')) return;
      state.ticketDraft = {
        ticker: ticker || '',
        name: name || '',
        entry_price: price ? String(Number(price).toFixed(2)) : '',
        stop_price: '',
        target_price: '',
        entry_mode: 'breakout'
      };
      state.activeTab = 'ticket';
      App.switchMode('trade');
      await ensureRiskPrefs();
      renderWorkspace('ticket');
      if (ticker) this.computeTicket();
    },
    openShadowBuyFor: async function (ticker, name, price, tag) {
      if (!hasFeat('shadow_paper')) return;
      var isStar = String(ticker || '').indexOf('688') === 0;
      state.shadowDraft = {
        side: 'buy',
        ticker: ticker || '',
        name: name || '',
        quantity: isStar ? 200 : 200,
        price: price ? String(Number(price).toFixed(2)) : '',
        strategy_tag: tag || ''
      };
      state.activeTab = 'shadow';
      App.switchMode('trade');
      await refreshShadowState();
      renderWorkspace('shadow');
    },
    openOcrSync: function () {
      if (!hasFeat('holdings_ocr')) return;
      state.activeTab = 'ocr';
      App.switchMode('trade');
      renderWorkspace('ocr');
    },
    onOcrFileChange: function (inp) {
      if (inp && inp.files && inp.files[0]) handleOcrImageFile(inp.files[0]);
    },
    parseOcrText: async function () {
      var raw = ((document.getElementById('ocrRawTextInp') || {}).value || '').trim();
      if (!raw) {
        if (App._toast) App._toast('请先粘贴持仓文本或直接按 Ctrl+V 粘贴持仓截图');
        return;
      }
      var btn = document.getElementById('ocrParseTextBtn');
      if (btn) btn.disabled = true;
      try {
        var r = await App.api('/api/trade/holdings-ocr/parse', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ raw_text: raw })
        });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          if (App._toast) App._toast(data.detail || data.error || '解析未成功');
          return;
        }
        state.ocrDraft = data;
        renderActiveTabBody();
        if (App._toast) App._toast('已解析 ' + (data.items ? data.items.length : 0) + ' 只持仓草稿');
      } finally {
        if (btn) btn.disabled = false;
      }
    },
    addOcrRow: function () {
      if (!state.ocrDraft) state.ocrDraft = { estimated_position_pct: 50, items: [] };
      state.ocrDraft.items.push({ code: '', name: '', quantity: 100, cost_price: null, stop_price: null });
      renderActiveTabBody();
    },
    removeOcrRow: function (idx) {
      if (!state.ocrDraft || !Array.isArray(state.ocrDraft.items)) return;
      state.ocrDraft.items.splice(idx, 1);
      renderActiveTabBody();
    },
    applyOcrDraft: async function () {
      if (!state.ocrDraft || !Array.isArray(state.ocrDraft.items)) return;
      var pct = parseInt((document.getElementById('ocrPosPctInp') || {}).value || '50', 10);
      var syncW = !!((document.getElementById('ocrSyncWatchChk') || {}).checked);
      var btn = document.getElementById('ocrApplyBtn');
      if (btn) btn.disabled = true;
      try {
        var r = await App.api('/api/trade/holdings-ocr/apply', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            position_pct: isNaN(pct) ? 50 : Math.max(0, Math.min(100, pct)),
            max_single_loss_pct: 8.0,
            cash_note: '持仓识别同步',
            items: state.ocrDraft.items.filter(function (x) { return x && x.code; }),
            sync_watchman_stops: syncW
          })
        });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          if (App._toast) App._toast(data.detail || data.error || '同步底牌失败');
          return;
        }
        if (App._currentTicker && App._loadPrivateStockAnnotations) {
          App._loadPrivateStockAnnotations(App._currentTicker);
        }
        if (App._toast) {
          App._toast('已同步至私人仓位底牌与 K 线成本/止损标尺' + (data.watchman_rules_added ? (' · 新增 ' + data.watchman_rules_added + ' 条止损盯盘') : ''));
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    }
  };
})();
