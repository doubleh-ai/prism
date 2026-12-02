/* ═══════════════════════════════════════════════════════════════════════
   Prism — Post-Close Dragon-Tiger List (盘后龙虎榜：A股异动席位 + 期货主力持仓榜)
   ═══════════════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  var state = {
    tab: 'ashare', // 'ashare' | 'futures'
    selectedDate: '',
    filter: 'all', // 'all' | 'inst_buy' | 'net_buy' | 'net_sell' | 'gem_star'
    query: '',
    ashareData: null,
    futuresData: null,
    ashareLoading: false,
    ashareError: '',
    loading: false,
    refreshing: false,
    error: '',
    activeTicker: '',
    seatMap: {} // key: ticker + '@' + date -> payload
  };

  var _futuresReq = null;

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtAmt(v) {
    if (typeof v !== 'number' || !isFinite(v)) return '—';
    var sign = v > 0 ? '+' : '';
    var a = Math.abs(v);
    if (a >= 1e8) return sign + (v / 1e8).toFixed(2) + ' 亿';
    if (a >= 1e4) return sign + (v / 1e4).toFixed(0) + ' 万';
    return sign + v.toFixed(0);
  }

  function fmtAmtPlain(v) {
    if (typeof v !== 'number' || !isFinite(v)) return '—';
    var a = Math.abs(v);
    if (a >= 1e8) return (v / 1e8).toFixed(2) + '亿';
    if (a >= 1e4) return (v / 1e4).toFixed(0) + '万';
    return v.toFixed(0);
  }

  async function loadAshare(forceDate) {
    state.ashareLoading = true;
    state.ashareError = '';
    render();
    try {
      var q = forceDate ? ('?date=' + encodeURIComponent(forceDate)) : '';
      var resp = await App.api('/api/lhb/ashare' + q);
      if (!resp.ok) throw new Error('读取盘后龙虎榜失败');
      var data = await resp.json();
      state.ashareData = data;
      state.selectedDate = data.trade_date || forceDate || '';
      state.ashareLoading = false;
      if (data.items && data.items.length && !state.activeTicker) {
        state.activeTicker = data.items[0].ticker;
        loadStockSeats(state.activeTicker, state.selectedDate);
      } else if (state.activeTicker && state.selectedDate) {
        loadStockSeats(state.activeTicker, state.selectedDate);
      }
      render();
      if (!state.futuresData && !_futuresReq) loadFutures({ bg: true });
    } catch (e) {
      state.ashareLoading = false;
      state.ashareError = (e && e.message) ? e.message : '网络异常，请稍后重试';
      render();
    }
  }

  async function loadStockSeats(ticker, tradeDate) {
    if (!ticker || !tradeDate) return;
    var key = ticker + '@' + tradeDate;
    if (state.seatMap[key]) {
      renderSeatInspector();
      return;
    }
    state.seatMap[key] = { loading: true };
    renderSeatInspector();
    try {
      var resp = await App.api('/api/lhb/ashare/' + encodeURIComponent(ticker) + '/seats?date=' + encodeURIComponent(tradeDate));
      if (!resp.ok) throw new Error('席位明细暂未披露');
      state.seatMap[key] = await resp.json();
    } catch (e) {
      state.seatMap[key] = { error: (e && e.message) ? e.message : '席位读取失败' };
    }
    renderSeatInspector();
  }

  async function loadFutures(opts) {
    opts = opts || {};
    var isBg = !!opts.bg;
    var isForce = !!opts.force;
    if (_futuresReq && !isForce) {
      if (!isBg) {
        state.loading = !state.futuresData;
        state.error = '';
        render();
      }
      return _futuresReq;
    }

    var url = '/api/lhb/futures' + (isForce ? '?force=1' : (isBg ? '?bg=1' : ''));
    if (!isBg) {
      state.loading = !state.futuresData;
      state.refreshing = true;
      state.error = '';
      render();
    }

    // Defer the request until its promise has been assigned, including synchronous failures.
    var request = Promise.resolve().then(async function () {
      try {
        var resp = await App.api(url);
        if (!resp.ok) throw new Error('读取期货持仓龙虎榜失败');
        var data = await resp.json();
        if (_futuresReq === request) state.futuresData = data;
      } catch (e) {
        if (_futuresReq === request && (!isBg || state.tab === 'futures')) {
          state.error = (e && e.message) ? e.message : '网络异常，请稍后重试';
        }
      } finally {
        // A forced refresh can supersede the silent prefetch.
        if (_futuresReq === request) {
          _futuresReq = null;
          state.loading = false;
          state.refreshing = false;
          if (state.tab === 'futures') render();
        }
      }
    });
    _futuresReq = request;
    return request;
  }

  function filteredAshareItems() {
    var d = state.ashareData;
    if (!d || !Array.isArray(d.items)) return [];
    var kw = state.query.trim().toLowerCase();
    var list = d.items.filter(function (it) {
      if (state.filter === 'inst_buy' && !(it.inst_net_amt > 0)) return false;
      if (state.filter === 'net_buy' && !(it.net_amt > 0)) return false;
      if (state.filter === 'net_sell' && !(it.net_amt < 0)) return false;
      if (state.filter === 'gem_star' && ['gem', 'star'].indexOf(it.board) < 0) return false;
      if (kw) {
        var hay = (it.ticker + ' ' + it.name + ' ' + (it.explain_tag || '') + ' ' + (it.reasons || []).join(' ')).toLowerCase();
        if (hay.indexOf(kw) < 0) return false;
      }
      return true;
    });
    if (state.filter === 'inst_buy') {
      list.sort(function (a, b) { return (b.inst_net_amt || 0) - (a.inst_net_amt || 0); });
    } else if (state.filter === 'net_sell') {
      list.sort(function (a, b) { return (a.net_amt || 0) - (b.net_amt || 0); });
    }
    return list;
  }

  function renderSeatInspector() {
    var box = document.getElementById('lhbSeatInspector');
    if (!box || !state.ashareData) return;
    var items = state.ashareData.items || [];
    var cur = null;
    for (var i = 0; i < items.length; i++) {
      if (items[i].ticker === state.activeTicker) { cur = items[i]; break; }
    }
    if (!cur) {
      box.innerHTML = '<div class="lhb-empty">点击左侧任意上榜个股，查看买五 / 卖五机构与游资营业部席位穿透拆解。</div>';
      return;
    }
    var key = cur.ticker + '@' + state.selectedDate;
    var detail = state.seatMap[key];
    var chgCls = cur.change_pct > 0 ? 'up' : (cur.change_pct < 0 ? 'down' : '');
    var chgStr = (cur.change_pct > 0 ? '+' : '') + cur.change_pct.toFixed(2) + '%';

    var html =
      '<div class="lhb-detail-hd">' +
        '<div>' +
          '<div class="lhb-detail-title">' +
            '<strong>' + esc(cur.name) + '</strong>' +
            '<code>' + esc(cur.ticker) + '</code>' +
            '<span class="lhb-board-pill">' + esc(cur.board_label) + '</span>' +
            '<span class="lhb-chg ' + chgCls + '">' + esc(chgStr) + '</span>' +
          '</div>' +
          '<p class="lhb-detail-reasons">' + esc((cur.reasons && cur.reasons.length) ? cur.reasons.join('；') : (cur.explain_tag || '盘后异动公开披露')) + '</p>' +
        '</div>' +
        '<div class="lhb-detail-acts">' +
          '<button type="button" class="lhb-act-btn" data-lhb-kline="' + esc(cur.ticker) + '">看K线</button>' +
          '<button type="button" class="lhb-act-btn" data-lhb-ticket="' + esc(cur.ticker) + '">算条件单</button>' +
          '<button type="button" class="lhb-act-btn primary" data-lhb-ask="' + esc(cur.ticker) + '" data-lhb-name="' + esc(cur.name) + '">Agent拆解席位</button>' +
        '</div>' +
      '</div>' +
      '<div class="lhb-detail-kpis">' +
        '<div><span>收盘价</span><b>' + (cur.close != null ? cur.close.toFixed(2) : '—') + '</b></div>' +
        '<div><span>换手率</span><b>' + cur.turnover_pct.toFixed(2) + '%</b></div>' +
        '<div><span>龙虎榜净额</span><b class="' + (cur.net_amt >= 0 ? 'up' : 'down') + '">' + esc(fmtAmt(cur.net_amt)) + '</b></div>' +
        '<div><span>机构席位净额</span><b class="' + (cur.inst_net_amt > 0 ? 'up' : (cur.inst_net_amt < 0 ? 'down' : '')) + '">' + (cur.inst_net_amt ? esc(fmtAmt(cur.inst_net_amt)) : '未现身') + '</b></div>' +
      '</div>';

    if (!detail || detail.loading) {
      html += '<div class="lhb-empty">正在拉取交易所前五买卖营业部明细…</div>';
    } else if (detail.error) {
      html += '<div class="lhb-empty">' + esc(detail.error) + '</div>';
    } else {
      html +=
        '<div class="lhb-verdict" data-tone="' + esc(detail.verdict_tone || 'neutral') + '">' +
          '<strong>席位博弈定性：</strong>' + esc(detail.verdict || '') +
        '</div>' +
        '<div class="lhb-seats-split">' +
          renderSeatSideTable('买方前五席位（主买力量）', detail.buy_seats || [], 'buy') +
          renderSeatSideTable('卖方前五席位（兑现抛压）', detail.sell_seats || [], 'sell') +
        '</div>';
      if (detail.source && detail.source.url) {
        html += '<p class="lhb-src-foot">数据来源：<a href="' + esc(detail.source.url) + '" target="_blank" rel="noopener noreferrer">' + esc(detail.source.name) + ' ↗</a></p>';
      }
    }
    box.innerHTML = html;
  }

  function renderSeatSideTable(title, seats, mode) {
    if (!seats.length) {
      return '<div class="lhb-seat-box"><h4>' + esc(title) + '</h4><p class="lhb-empty-mini">暂无披露席位</p></div>';
    }
    var maxV = 1;
    for (var i = 0; i < seats.length; i++) {
      var val = mode === 'buy' ? (seats[i].buy || 0) : (seats[i].sell || 0);
      if (val > maxV) maxV = val;
    }
    var rows = seats.map(function (s, idx) {
      var mainAmt = mode === 'buy' ? s.buy : s.sell;
      var pct = Math.max(4, Math.min(100, Math.round((mainAmt / maxV) * 100)));
      return (
        '<div class="lhb-seat-item">' +
          '<div class="lhb-seat-top">' +
            '<span class="lhb-seat-rk">' + (idx + 1) + '</span>' +
            '<span class="lhb-seat-nm" title="' + esc(s.seat_name) + '">' + esc(s.seat_name) + '</span>' +
            '<span class="lhb-seat-tag" data-tone="' + esc(s.tone) + '">' + esc(s.tag) + '</span>' +
          '</div>' +
          '<div class="lhb-seat-bar-wrap"><i class="lhb-seat-bar ' + mode + '" style="width:' + pct + '%"></i></div>' +
          '<div class="lhb-seat-nums">' +
            '<span>买 ' + esc(fmtAmtPlain(s.buy)) + '</span>' +
            '<span>卖 ' + esc(fmtAmtPlain(s.sell)) + '</span>' +
            '<strong class="' + (s.net >= 0 ? 'up' : 'down') + '">净 ' + esc(fmtAmt(s.net)) + '</strong>' +
          '</div>' +
        '</div>'
      );
    }).join('');
    return '<div class="lhb-seat-box" data-mode="' + mode + '"><h4>' + esc(title) + '</h4>' + rows + '</div>';
  }

  function renderAshareView() {
    var d = state.ashareData;
    if (state.ashareLoading && !d) {
      return '<div class="lhb-empty">正在汇总沪深京盘后龙虎榜与机构席位数据…</div>';
    }
    if (state.ashareError && !d) {
      return '<div class="lhb-empty">' + esc(state.ashareError) + ' <button type="button" class="lhb-act-btn" id="lhbRetryBtn">重试</button></div>';
    }
    if (!d) return '';
    var sum = d.summary || {};
    var dates = d.available_dates || [];
    var filtered = filteredAshareItems();

    var dateOpts = dates.map(function (dt) {
      return '<option value="' + esc(dt) + '"' + (dt === state.selectedDate ? ' selected' : '') + '>' + esc(dt) + ' 盘后</option>';
    }).join('');

    var bulletsHtml = (sum.bullets || []).map(function (b) {
      return '<li>' + esc(b) + '</li>';
    }).join('');

    var listRows = filtered.length ? filtered.map(function (it) {
      var active = it.ticker === state.activeTicker ? ' is-active' : '';
      var chgCls = it.change_pct > 0 ? 'up' : (it.change_pct < 0 ? 'down' : '');
      var instBadge = '';
      if (it.inst_net_amt > 1e5) {
        instBadge = '<span class="lhb-seat-tag" data-tone="inst">机构净买 ' + esc(fmtAmtPlain(it.inst_net_amt)) + '</span>';
      } else if (it.inst_net_amt < -1e5) {
        instBadge = '<span class="lhb-seat-tag" data-tone="retail">机构净卖 ' + esc(fmtAmtPlain(Math.abs(it.inst_net_amt))) + '</span>';
      }
      return (
        '<tr class="lhb-row' + active + '" data-lhb-pick="' + esc(it.ticker) + '">' +
          '<td>' +
            '<div class="lhb-stk-cell"><strong>' + esc(it.name) + '</strong><code>' + esc(it.ticker) + '</code></div>' +
            '<div class="lhb-stk-sub">' + esc(it.explain_tag || (it.reasons[0] || '')) + '</div>' +
          '</td>' +
          '<td class="num ' + chgCls + '">' + (it.change_pct > 0 ? '+' : '') + it.change_pct.toFixed(2) + '%</td>' +
          '<td class="num">' + it.turnover_pct.toFixed(1) + '%</td>' +
          '<td class="num ' + (it.net_amt >= 0 ? 'up' : 'down') + '"><strong>' + esc(fmtAmt(it.net_amt)) + '</strong></td>' +
          '<td>' + (instBadge || '<span class="lhb-muted">营业部博弈</span>') + '</td>' +
        '</tr>'
      );
    }).join('') : '<tr><td colspan="5" class="lhb-empty">当前筛选条件下暂无上榜个股</td></tr>';

    return (
      '<section class="lhb-hero" data-tone="' + esc(sum.tone || 'neutral') + '">' +
        '<div class="lhb-hero-top">' +
          '<div>' +
            '<span class="lhb-kicker">EXCHANGE DAILY BILLBOARD · 每日收盘公开异动总结</span>' +
            '<h3>' + esc(sum.headline || '') + '</h3>' +
          '</div>' +
          '<div class="lhb-hero-controls">' +
            '<select id="lhbDateSelect" class="lhb-select" aria-label="选择披露交易日">' + dateOpts + '</select>' +
            '<button type="button" class="lhb-act-btn primary" id="lhbAskSummaryBtn">交给 Agent 结合底牌复盘</button>' +
          '</div>' +
        '</div>' +
        '<ul class="lhb-summary-bullets">' + bulletsHtml + '</ul>' +
        '<div class="lhb-kpi-ribbon">' +
          '<div class="lhb-kpi"><span>上榜异动家数</span><strong>' + (sum.total_stocks || 0) + ' 家</strong><small>涨停/大涨 ' + (sum.limit_up_count || 0) + ' · 大跌 ' + (sum.limit_down_count || 0) + '</small></div>' +
          '<div class="lhb-kpi"><span>全榜资金净额</span><strong class="' + ((sum.total_net_cny || 0) >= 0 ? 'up' : 'down') + '">' + esc(fmtAmt(sum.total_net_cny)) + '</strong><small>榜单总成交 ' + esc(fmtAmtPlain(sum.total_deal_cny || 0)) + '</small></div>' +
          '<div class="lhb-kpi"><span class="prism-tip-host" tabindex="0" data-prism-tip-static="1" data-prism-tip-t="机构专用席位净额" data-prism-tip-d="汇总当日所有上榜个股中『机构专用』席位（公募、险资、专户等机构交易单元）的买入总额减卖出总额。">机构专用净额 ?</span><strong class="' + ((sum.inst_net_cny || 0) >= 0 ? 'up' : 'down') + '">' + esc(fmtAmt(sum.inst_net_cny)) + '</strong><small>净买 ' + (sum.inst_buy_stocks || 0) + ' 家 · 净卖 ' + (sum.inst_sell_stocks || 0) + ' 家</small></div>' +
          '<div class="lhb-kpi"><span>机构抢筹榜首</span><strong>' + esc((sum.top_inst_buy && sum.top_inst_buy[0]) ? (sum.top_inst_buy[0].name + ' ' + fmtAmt(sum.top_inst_buy[0].inst_net_amt)) : '暂无') + '</strong><small>点击下方行穿透买卖前五席位</small></div>' +
        '</div>' +
      '</section>' +
      '<div class="lhb-filter-bar">' +
        '<div class="lhb-seg" role="tablist">' +
          '<button type="button" data-lhb-flt="all" class="' + (state.filter === 'all' ? 'active' : '') + '">全部上榜 (' + (d.items ? d.items.length : 0) + ')</button>' +
          '<button type="button" data-lhb-flt="inst_buy" class="' + (state.filter === 'inst_buy' ? 'active' : '') + '">机构净买</button>' +
          '<button type="button" data-lhb-flt="net_buy" class="' + (state.filter === 'net_buy' ? 'active' : '') + '">资金净流入</button>' +
          '<button type="button" data-lhb-flt="net_sell" class="' + (state.filter === 'net_sell' ? 'active' : '') + '">净流出排雷</button>' +
          '<button type="button" data-lhb-flt="gem_star" class="' + (state.filter === 'gem_star' ? 'active' : '') + '">双创弹性</button>' +
        '</div>' +
        '<input type="search" id="lhbSearchInput" class="lhb-search" placeholder="搜索股票代码 / 名称 / 上榜原因…" value="' + esc(state.query) + '">' +
      '</div>' +
      '<div class="lhb-main-split">' +
        '<div class="lhb-table-card">' +
          '<div class="lhb-table-scroll">' +
            '<table class="lhb-table">' +
              '<thead><tr><th>标的 / 异动摘要</th><th class="num">涨跌幅</th><th class="num">换手</th><th class="num">龙虎榜净额</th><th>机构动向</th></tr></thead>' +
              '<tbody>' + listRows + '</tbody>' +
            '</table>' +
          '</div>' +
        '</div>' +
        '<aside class="lhb-inspector-card" id="lhbSeatInspector"></aside>' +
      '</div>'
    );
  }

  function shortFuturesBroker(raw) {
    var s = String(raw == null ? '' : raw)
      .replace(/[（(]代客[）)]/g, '')
      .trim();
    if (s.length > 2) {
      s = s.replace(/期货(?:有限公司|经纪)?$/, '');
    }
    return s || String(raw == null ? '' : raw).trim();
  }

  function renderFuturesSeatLine(sideLabel, sideCls, members) {
    var list = (members || []).slice(0, 3);
    if (!list.length) {
      return (
        '<div class="lhb-fseat-row">' +
          '<span class="lhb-fseat-badge ' + sideCls + '">' + sideLabel + '</span>' +
          '<span class="lhb-muted">暂无披露</span>' +
        '</div>'
      );
    }
    var chips = list.map(function (m, idx) {
      var full = String(m.member || '').trim();
      var shortName = shortFuturesBroker(full);
      var chg = Number(m.change || 0);
      var sign = chg > 0 ? '+' : '';
      var chgStr = sign + chg.toLocaleString('zh-CN');
      var deltaCls = chg > 0 ? 'up' : (chg < 0 ? 'down' : 'flat');
      var qtyPart = typeof m.quantity === 'number' ? ('持仓 ' + m.quantity.toLocaleString('zh-CN') + ' 手 · ') : '';
      var tip = sideLabel + '头第 ' + (m.rank || (idx + 1)) + ' 名 ' + full + '：' + qtyPart + '日增减 ' + chgStr + ' 手';
      return (
        '<span class="lhb-fseat-chip" title="' + esc(tip) + '">' +
          '<em class="lhb-fseat-name">' + esc(shortName) + '</em>' +
          '<b class="lhb-fseat-chg ' + deltaCls + '">' + esc(chgStr) + '</b>' +
        '</span>'
      );
    }).join('');
    return (
      '<div class="lhb-fseat-row">' +
        '<span class="lhb-fseat-badge ' + sideCls + '">' + sideLabel + '</span>' +
        '<div class="lhb-fseat-chips">' + chips + '</div>' +
      '</div>'
    );
  }

  function renderFuturesTable(rows) {
    return '<div class="lhb-table-card"><div class="lhb-table-scroll">' +
      '<table class="lhb-table lhb-futures-table">' +
        '<thead><tr><th>期货品种 / 合约</th><th class="num">前20持买合计 (日增减)</th><th class="num">前20持卖合计 (日增减)</th><th class="num">当日净多空变动</th><th>前三多头 / 空头主力席位（悬停看总持仓 · 点击进详情页）</th></tr></thead>' +
        '<tbody>' + rows + '</tbody></table></div></div>';
  }

  function renderFuturesView() {
    var d = state.futuresData;
    if (state.loading && !d) {
      var row = '<tr class="lhb-skel-row" aria-hidden="true">' +
        '<td><span class="lhb-skel-bar"></span></td>'.repeat(4) +
        '<td class="lhb-fseat-cell"><span class="lhb-skel-bar"></span></td></tr>';
      return '<section class="lhb-hero" role="status">' +
        '<h3>正在读取期货主力持仓榜…</h3><span class="lhb-skel-bar"></span></section>' +
        renderFuturesTable(row.repeat(6));
    }
    var error = state.error
      ? '<div class="lhb-empty" role="status">' + esc(state.error) +
        ' <button type="button" class="lhb-act-btn" id="lhbRetryBtn">重试</button></div>'
      : '';
    if (!d) return error;
    var sum = d.summary || {};
    var bulletsHtml = (sum.bullets || []).map(function (b) { return '<li>' + esc(b) + '</li>'; }).join('');
    var cards = (d.items || []).map(function (it) {
      var topL = renderFuturesSeatLine('多', 'is-long', it.top_long);
      var topS = renderFuturesSeatLine('空', 'is-short', it.top_short);
      return (
        '<tr class="lhb-row" data-lhb-fut="' + esc(it.symbol) + '">' +
          '<td><div class="lhb-stk-cell"><strong>' + esc(it.name) + '</strong><code>' + esc(it.contract) + '</code><span class="lhb-board-pill">' + esc(it.exchange) + '</span></div></td>' +
          '<td class="num">' + it.long_sum.toLocaleString('zh-CN') + ' <small class="' + (it.long_chg >= 0 ? 'up' : 'down') + '">(' + (it.long_chg >= 0 ? '+' : '') + it.long_chg.toLocaleString('zh-CN') + ')</small></td>' +
          '<td class="num">' + it.short_sum.toLocaleString('zh-CN') + ' <small class="' + (it.short_chg >= 0 ? 'up' : 'down') + '">(' + (it.short_chg >= 0 ? '+' : '') + it.short_chg.toLocaleString('zh-CN') + ')</small></td>' +
          '<td class="num ' + (it.net_chg >= 0 ? 'up' : 'down') + '"><strong>' + (it.net_chg >= 0 ? '+' : '') + it.net_chg.toLocaleString('zh-CN') + ' 手</strong><div class="lhb-fut-ls">多空比 ' + it.ls_ratio + '</div></td>' +
          '<td class="lhb-fseat-cell"><div class="lhb-fseat-stack">' + topL + topS + '</div></td>' +
        '</tr>'
      );
    }).join('');

    return (
      '<section class="lhb-hero">' +
        '<div class="lhb-hero-top">' +
          '<div><span class="lhb-kicker">FUTURES MEMBER POSITIONING · 期货盘后主力席位龙虎榜</span><h3>' + esc(sum.headline || '') + '</h3></div>' +
          '<div class="lhb-hero-controls"><button type="button" class="lhb-act-btn primary" id="lhbAskFuturesBtn">交给 Agent 结合基差研判席位</button></div>' +
        '</div>' +
        '<ul class="lhb-summary-bullets">' + bulletsHtml + '</ul>' +
        '<p class="lhb-muted" style="margin:6px 0 0;font-size:11.5px">' + esc(d.notice || '') + '</p>' +
      '</section>' +
      error + renderFuturesTable(cards)
    );
  }

  function render() {
    var root = document.getElementById('lhbPanelInner');
    if (!root) return;
    root.innerHTML =
      '<div class="lhb-page">' +
        '<header class="lhb-page-hd">' +
          '<div>' +
            '<h2>盘后龙虎榜与主力席位中心</h2>' +
            '<p>每日收盘后自动聚合交易所法定公开异动披露：拆解机构专用、北向资金、实力游资与期货头部席位多空底牌。</p>' +
          '</div>' +
          '<div class="lhb-top-tabs">' +
            '<button type="button" data-lhb-tab="ashare" class="' + (state.tab === 'ashare' ? 'active' : '') + '">A 股盘后龙虎榜</button>' +
            '<button type="button" data-lhb-tab="futures" class="' + (state.tab === 'futures' ? 'active' : '') + '">期货主力持仓榜</button>' +
            '<button type="button" class="lhb-refresh-btn" id="lhbRefreshBtn" title="刷新最新盘后榜单"' +
              (state.tab === 'futures' && state.refreshing ? ' disabled>↻ 刷新中…' : '>↻ 刷新') +
              '</button>' +
          '</div>' +
        '</header>' +
        (state.tab === 'ashare' ? renderAshareView() : renderFuturesView()) +
      '</div>';

    if (state.tab === 'ashare' && state.ashareData) {
      renderSeatInspector();
    }
    bindEvents(root);
    if (window.PrismGlossary && typeof window.PrismGlossary.scan === 'function') {
      window.PrismGlossary.scan(root);
    }
    if (window.App && typeof App._refreshCopilotContextBar === 'function') App._refreshCopilotContextBar();
  }

  function bindEvents(root) {
    root.querySelectorAll('[data-lhb-tab]').forEach(function (btn) {
      btn.onclick = function () {
        var next = btn.getAttribute('data-lhb-tab');
        if (next === state.tab) return;
        state.tab = next;
        if (next === 'futures' && !state.futuresData) loadFutures();
        else if (next === 'ashare' && !state.ashareData) loadAshare();
        else render();
      };
    });
    var refBtn = root.querySelector('#lhbRefreshBtn');
    if (refBtn) {
      refBtn.onclick = function () {
        if (state.tab === 'futures') loadFutures({ force: true });
        else loadAshare(state.selectedDate);
      };
    }
    var retryBtn = root.querySelector('#lhbRetryBtn');
    if (retryBtn) {
      retryBtn.onclick = function () {
        if (state.tab === 'futures') loadFutures();
        else loadAshare(state.selectedDate);
      };
    }
    var dateSel = root.querySelector('#lhbDateSelect');
    if (dateSel) {
      dateSel.onchange = function () {
        state.activeTicker = '';
        loadAshare(dateSel.value);
      };
    }
    root.querySelectorAll('[data-lhb-flt]').forEach(function (b) {
      b.onclick = function () {
        state.filter = b.getAttribute('data-lhb-flt');
        render();
      };
    });
    var sInput = root.querySelector('#lhbSearchInput');
    if (sInput) {
      sInput.oninput = function () {
        state.query = sInput.value;
        var pos = sInput.selectionStart || sInput.value.length;
        render();
        var nextInput = document.getElementById('lhbSearchInput');
        if (nextInput) { nextInput.focus(); try { nextInput.setSelectionRange(pos, pos); } catch (e) {} }
      };
    }
    root.querySelectorAll('[data-lhb-pick]').forEach(function (tr) {
      tr.onclick = function () {
        var tk = tr.getAttribute('data-lhb-pick');
        state.activeTicker = tk;
        root.querySelectorAll('[data-lhb-pick]').forEach(function (r) {
          r.classList.toggle('is-active', r.getAttribute('data-lhb-pick') === tk);
        });
        if (window.App && typeof App._refreshCopilotContextBar === 'function') App._refreshCopilotContextBar();
        loadStockSeats(tk, state.selectedDate);
      };
    });
    root.querySelectorAll('[data-lhb-fut]').forEach(function (tr) {
      tr.onclick = function () {
        var sym = tr.getAttribute('data-lhb-fut');
        if (sym) window.location.assign('/futures?symbol=' + encodeURIComponent(sym));
      };
    });
    var askSum = root.querySelector('#lhbAskSummaryBtn');
    if (askSum) {
      askSum.onclick = function () {
        App.intervene('请调取今日盘后龙虎榜汇总数据，结合我当前的仓位底牌与投研画像，总结今天机构专用席位与主力资金的主攻方向、散户接盘高危排雷标的，并给出明日观察重点。', 'prism-research');
      };
    }
    var askFut = root.querySelector('#lhbAskFuturesBtn');
    if (askFut) {
      askFut.onclick = function () {
        App.intervene('请调取最新期货盘后主力持仓龙虎榜汇总，筛选多空席位净变动最大的 3 个品种，并结合各自现货基差判断属于产业套保还是趋势资金加仓。', 'futures-research');
      };
    }
    var insp = document.getElementById('lhbSeatInspector');
    if (insp && !insp._delegated) {
      insp._delegated = true;
      insp.addEventListener('click', function (ev) {
        var kBtn = ev.target.closest('[data-lhb-kline]');
        if (kBtn) {
          var tk = kBtn.getAttribute('data-lhb-kline');
          App.switchMode('market');
          if (App._selectStock) App._selectStock(tk);
          return;
        }
        var tBtn = ev.target.closest('[data-lhb-ticket]');
        if (tBtn) {
          var tk2 = tBtn.getAttribute('data-lhb-ticket');
          App.switchMode('trade');
          if (window.PrismTrade && window.PrismTrade.openSizingForTicker) {
            window.PrismTrade.openSizingForTicker(tk2);
          }
          return;
        }
        var aBtn = ev.target.closest('[data-lhb-ask]');
        if (aBtn) {
          var tk3 = aBtn.getAttribute('data-lhb-ask');
          var nm3 = aBtn.getAttribute('data-lhb-name') || tk3;
          App.intervene('请调取 ' + nm3 + '（' + tk3 + '）最新盘后龙虎榜买五与卖五席位明细，分析机构、游资与拉萨散户席位占比，判断筹码锁仓质量与次日冲高回落风险。', 'serenity');
        }
      });
    }
  }

  window.PrismLhb = {
    open: function (subTab) {
      if (subTab === 'futures' || subTab === 'ashare') state.tab = subTab;
      if (state.tab === 'futures' && !state.futuresData) loadFutures();
      else if (state.tab === 'ashare' && !state.ashareData) loadAshare();
      else {
        render();
        if (state.tab === 'ashare' && !state.futuresData && !_futuresReq) {
          loadFutures({ bg: true });
        }
      }
    },
    getContextSummary: function () {
      if (state.tab === 'futures') {
        var futuresDate = state.futuresData && state.futuresData.data_as_of;
        return '盘后龙虎榜 · 期货主力席位榜' + (futuresDate ? '（' + futuresDate + '）' : '');
      }
      var ashareDate = state.ashareData && state.ashareData.trade_date;
      return '盘后龙虎榜 · A股异动席位汇总' + (ashareDate ? '（' + ashareDate + '）' : '') +
        (state.activeTicker ? ' · 焦点 ' + state.activeTicker : '');
    }
  };
})();
