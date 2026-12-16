/* Prism V4.2 — Global Event Radar War Room & Topbar Sentinel (Pure User Plane)
   System notifications are delivered by Web Push. */
(function () {
  'use strict';

  var state = {
    feed: null,
    tierFilter: 'all',
    selectedId: '',
    pollTimer: null,
    briefingOpen: false,
    initialized: false
  };

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function escAttr(str) {
    return esc(str).replace(/'/g, '&#39;');
  }

  function navigateToPrism(targetHref) {
    var app = window.App;
    if (app && typeof app.navigateInternalUrl === 'function' && app.navigateInternalUrl(targetHref)) return;
    window.location.href = targetHref;
  }

  function toast(msg) {
    if (window.App && typeof window.App._toast === 'function') {
      window.App._toast(msg);
      return;
    }
    var el = document.getElementById('radarMiniToast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'radarMiniToast';
      el.className = 'app-toast';
    }
    var openDialogs = document.querySelectorAll('dialog[open]');
    var focusedDialog = document.activeElement && document.activeElement.closest('dialog:modal');
    var targetParent = focusedDialog || openDialogs[openDialogs.length - 1] || document.body;
    if (el.parentNode !== targetParent) targetParent.appendChild(el);
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(el._t);
    el._t = setTimeout(function () { el.classList.remove('show'); }, 3400);
  }

  /* ── Live new-event toasts ── */
  function showLiveToast(ev) {
    if (typeof document === 'undefined' || !document.body) return;
    var wrap = document.getElementById('radarLiveToasts');
    if (!wrap) {
      wrap = document.createElement('div');
      wrap.id = 'radarLiveToasts';
      wrap.className = 'radar-live-toasts';
      wrap.setAttribute('aria-live', 'polite');
      document.body.appendChild(wrap);
    }
    while (wrap.children.length >= 3) wrap.removeChild(wrap.firstChild);
    var card = document.createElement('button');
    card.type = 'button';
    card.className = 'radar-live-toast tier-' + String(ev.tier || 'T2').toLowerCase();
    card.innerHTML = '<span class="radar-live-toast__tier">' + esc(ev.tier === 'T0' ? 'T0 突发' : '新风向') + '</span>' +
      '<span class="radar-live-toast__title">' + esc(ev.title || '') + '</span>' +
      '<span class="radar-live-toast__meta">' + esc((ev.source || '') + (ev.theme ? ' · ' + ev.theme : '')) + '</span>';
    card.addEventListener('click', function () {
      state.selectedId = ev.id || '';
      card.remove();
      window.PrismRadar.openWorkspace();
    });
    wrap.appendChild(card);
    requestAnimationFrame(function () { card.classList.add('show'); });
    setTimeout(function () {
      card.classList.remove('show');
      setTimeout(function () { if (card.parentNode) card.remove(); }, 400);
    }, ev.tier === 'T0' ? 9000 : 6000);
  }

  function announceNewEvents(feed) {
    var events = (feed && Array.isArray(feed.events)) ? feed.events : [];
    var ids = {};
    events.forEach(function (ev) { if (ev && ev.id) ids[ev.id] = true; });
    if (!state.seenIds) { state.seenIds = ids; return; }
    var fresh = events.filter(function (ev) {
      return ev && ev.id && !state.seenIds[ev.id] && (ev.tier === 'T0' || ev.tier === 'T1');
    });
    state.seenIds = ids;
    if (!document.hidden) fresh.slice(0, 3).reverse().forEach(showLiveToast);
  }

  function accountName() {
    var badge = document.getElementById('futuresUserBadge');
    return (window.App && window.App.user) || (badge && badge.textContent.trim()) || '';
  }

  function api(url, opts) {
    opts = Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts || {});
    var headers = Object.assign({ 'X-Requested-With': 'XMLHttpRequest' }, opts.headers || {});
    var method = String(opts.method || 'GET').toUpperCase();
    if (url === '/api/user/model-settings' || (method !== 'GET' && method !== 'HEAD')) {
      var u = accountName();
      if (u && !headers['X-Prism-Account']) headers['X-Prism-Account'] = u;
    }
    opts.headers = headers;
    return fetch(url, opts);
  }

  function formatShortTime(iso) {
    if (!iso) return '';
    var m = String(iso).match(/(\d{2}-\d{2})T(\d{2}:\d{2})/);
    if (m) return m[1] + ' ' + m[2];
    return String(iso).slice(0, 16);
  }

  function ensureDialogs() {
    if (!document.getElementById('radarDrawerDialog')) {
      var drawer = document.createElement('dialog');
      drawer.id = 'radarDrawerDialog';
      drawer.className = 'persona-dialog radar-dialog';
      drawer.setAttribute('aria-labelledby', 'radarDialogTitle');
      drawer.innerHTML =
        '<header class="persona-dialog__hd">' +
          '<div class="persona-dialog__hd-copy">' +
            '<span class="persona-dialog__kicker">PRISM GLOBAL RADAR · 全球与盘中风向哨兵</span>' +
            '<h2 id="radarDialogTitle">突发风向速览与作战剧本</h2>' +
            '<p id="radarWindowSub">同步监控财联社/新浪/东财 + 美联储/SEC 8-K/CNBC 全球一手源 · 跨市场实时价格印证</p>' +
          '</div>' +
          '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">' +
            '<button type="button" class="market-secondary-btn" style="height:32px;font-size:12px;" onclick="window.PrismRadar.openWorkspace()">进入战情室 ↗</button>' +
            '<button type="button" class="market-secondary-btn" id="radarRefreshBtn" style="height:32px;font-size:12px;" onclick="window.PrismRadar.refreshNow()">↻ 立即巡检</button>' +
            '<button type="button" class="copilot-icon-btn" onclick="window.PrismRadar.closeDrawer()" aria-label="关闭风向雷达">✕</button>' +
          '</div>' +
        '</header>' +
        '<div class="radar-filter-bar" id="radarFilterBar">' +
          '<div class="radar-filter-chips">' +
            '<button type="button" class="radar-chip active" data-tier="all" onclick="window.PrismRadar.setTier(\'all\')">全部快讯</button>' +
            '<button type="button" class="radar-chip" data-tier="T0" onclick="window.PrismRadar.setTier(\'T0\')"><i class="radar-dot t0"></i>T0 顶层重磅</button>' +
            '<button type="button" class="radar-chip" data-tier="T1" onclick="window.PrismRadar.setTier(\'T1\')"><i class="radar-dot t1"></i>T1 强催化</button>' +
            '<button type="button" class="radar-chip" data-tier="GLOBAL" onclick="window.PrismRadar.setTier(\'GLOBAL\')"><i class="radar-dot global"></i>全球一手</button>' +
          '</div>' +
          '<span class="radar-status-meta" id="radarCollectorMeta">准备同步…</span>' +
        '</div>' +
        '<div class="persona-dialog__body radar-dialog__body" id="radarFeedList"></div>';
      drawer.addEventListener('click', function (ev) {
        if (ev.target === drawer && drawer.open) drawer.close();
      });
      document.body.appendChild(drawer);
    }
  }

  function updateTopbarPill(feed) {
    var pill = document.getElementById('radarTopbarPill');
    var txt = document.getElementById('radarTopbarText');
    if (!pill || !txt || !feed) return;
    pill.classList.remove('is-t0', 'is-t1');
    var counts = feed.counts || {};
    var t0 = Number(counts.T0 || 0);
    var t1 = Number(counts.T1 || 0);
    var hl = feed.headline;
    if (t0 > 0) {
      pill.classList.add('is-t0');
      txt.textContent = 'T0 突发 · ' + t0 + '条';
      pill.title = (hl && hl.title ? hl.title + ' — ' : '') + '点击速览或进入风向战情室';
    } else if (t1 > 0) {
      pill.classList.add('is-t1');
      txt.textContent = '风向 · ' + t1 + '条催化';
      pill.title = (hl && hl.title ? hl.title + ' — ' : '') + '点击速览或进入风向战情室';
    } else {
      txt.textContent = '风向 · 正常';
      pill.title = '查看全球与国内实时风向雷达';
    }
  }

  function getFilteredEvents() {
    var feed = state.feed;
    if (!feed || !Array.isArray(feed.events)) return [];
    return feed.events.filter(function (ev) {
      if (state.tierFilter === 'watchlist') return Array.isArray(ev.watchlist_hits) && ev.watchlist_hits.length > 0;
      if (state.tierFilter === 'GLOBAL') return ev.region === 'GLOBAL';
      return state.tierFilter === 'all' || ev.tier === state.tierFilter;
    });
  }

  function fmtTapePrice(val) {
    var n = Number(val);
    if (!isFinite(n)) return String(val == null ? '-' : val);
    if (Math.abs(n) >= 1000) return String(Math.round(n));
    if (Math.abs(n) >= 100) return n.toFixed(1).replace(/\.0$/, '');
    return n.toFixed(2).replace(/\.00$/, '');
  }

  function renderTapePillHtml(it) {
    var chg = Number(it.change_pct || 0);
    var cls = chg > 0 ? 'up' : (chg < 0 ? 'down' : 'flat');
    var kindCls = it.source_kind === 'watch' ? ' is-watch' : '';
    var sign = chg > 0 ? '+' : '';
    var pctTxt = sign + chg.toFixed(Math.abs(chg) >= 10 ? 1 : 2) + '%';
    var priceTxt = fmtTapePrice(it.price);
    var shortName = String(it.name || '').replace(/主力$/, '').replace(/^离岸人民币$/, '离岸汇率').replace(/^纳斯达克$/, '纳指');
    var clickable = !!(it.jump_kind && it.jump_code);
    var tip = escAttr(it.reason || '');
    var watchDot = it.source_kind === 'watch' ? '<i class="radar-watch-dot" title="自选/底牌命中"></i>' : '';
    if (clickable) {
      return (
        '<button type="button" class="radar-tape-pill ' + cls + kindCls + ' is-clickable" title="' + tip + '" onclick="window.PrismRadar.openTapeTarget(\'' + escAttr(it.jump_kind) + '\',\'' + escAttr(it.jump_code) + '\')">' +
          watchDot +
          '<em>' + esc(shortName) + '</em>' +
          '<b>' + esc(priceTxt) + '</b>' +
          '<small>' + pctTxt + '</small>' +
        '</button>'
      );
    }
    return (
      '<span class="radar-tape-pill ' + cls + kindCls + '"' + (tip ? ' title="' + tip + '"' : '') + '>' +
        watchDot +
        '<em>' + esc(shortName) + '</em>' +
        '<b>' + esc(priceTxt) + '</b>' +
        '<small>' + pctTxt + '</small>' +
      '</span>'
    );
  }

  function renderTapeStripHtml(tape) {
    if (!Array.isArray(tape) || !tape.length) return '';
    var macros = tape.filter(function (x) { return !x.source_kind || x.source_kind === 'macro'; });
    var hot = tape.filter(function (x) { return x.source_kind && x.source_kind !== 'macro'; });
    return (
      '<div class="radar-tape-strip" aria-label="全球跨市场与风向联动价格锚">' +
        '<div class="radar-tape-row">' +
          '<span class="radar-tape-lbl" title="常驻全球跨资产风险温度计">市场基准</span>' +
          '<div class="radar-tape-pills">' + macros.map(renderTapePillHtml).join('') + '</div>' +
        '</div>' +
        (hot.length
          ? '<div class="radar-tape-row radar-tape-row--hot">' +
              '<span class="radar-tape-lbl radar-tape-lbl--hot" title="根据近端 T0/T1 快讯高频提及与你的自选/持仓自动抽取，点击直达行情">热点联动</span>' +
              '<div class="radar-tape-pills">' + hot.map(renderTapePillHtml).join('') + '</div>' +
            '</div>'
          : '') +
      '</div>'
    );
  }

  function renderBriefingBarHtml(briefing) {
    if (!briefing) {
      return (
        '<div class="radar-briefing-bar radar-briefing-bar--empty">' +
          '<div>' +
            '<strong>全球隔夜 & 午间作战早午报</strong>' +
            '<span>每个交易日 08:45（竞价前）与 12:45（午盘前）自动汇总全球宏观/算力链/大宗异动，也可随时手动刷新</span>' +
          '</div>' +
          '<button type="button" class="market-secondary-btn" id="radarGenBriefBtn" onclick="window.PrismRadar.generateBriefingNow()">立即合成全球简报</button>' +
        '</div>'
      );
    }
    var bullets = Array.isArray(briefing.bullets) ? briefing.bullets : [];
    var sources = Array.isArray(briefing.sources) ? briefing.sources : [];
    return (
      '<section class="radar-briefing-bar">' +
        '<div class="radar-briefing-bar__top">' +
          '<div class="radar-briefing-bar__title">' +
            '<span class="radar-global-pill">GLOBAL · ' + esc(briefing.title || '全球作战简报') + '</span>' +
            '<span class="radar-briefing-meta">' + esc(formatShortTime(briefing.generated_at)) + ' · ' + esc(briefing.engine || '') + '</span>' +
          '</div>' +
          '<div style="display:flex;gap:8px;align-items:center;">' +
            '<button type="button" class="radar-link-btn" onclick="window.PrismRadar.toggleBriefingBullets()">' + (state.briefingOpen ? '收起要点 ▴' : '展开要点 ▾') + '</button>' +
            '<button type="button" class="market-secondary-btn" id="radarGenBriefBtn" style="height:28px;font-size:11.5px;" onclick="window.PrismRadar.generateBriefingNow()">↻ 刷新简报</button>' +
          '</div>' +
        '</div>' +
        '<p class="radar-briefing-overview">' + esc(briefing.overview || '') + '</p>' +
        (briefing.action_plan ? '<div class="radar-briefing-plan"><b>当前窗口纪律：</b>' + esc(briefing.action_plan) + '</div>' : '') +
        (state.briefingOpen && bullets.length
          ? '<ul class="radar-briefing-bullets">' + bullets.map(function (b) { return '<li>' + esc(b) + '</li>'; }).join('') + '</ul>' +
            (sources.length
              ? '<div class="radar-grounding-links">实时溯源：' + sources.map(function (s) {
                  return '<a href="' + escAttr(s.url) + '" target="_blank" rel="noopener noreferrer">' + esc(s.title) + ' ↗</a>';
                }).join(' · ') + '</div>'
              : '')
          : '') +
      '</section>'
    );
  }

  function renderPlaybookCardHtml(ev, isWarroomDetail) {
    var tierCls = ev.tier === 'T0' ? 't0' : (ev.tier === 'T1' ? 't1' : 't2');
    var tierLbl = ev.tier === 'T0' ? 'T0 · 顶层重磅' : (ev.tier === 'T1' ? 'T1 · 强催化' : 'T2 · 快讯');
    var pb = ev.playbook || {};
    var ai = pb.ai_enrichment || null;
    var aiReady = !!(state.feed && state.feed.ai_ready);
    var targets = Array.isArray(pb.targets) ? pb.targets : [];
    var futures = Array.isArray(pb.futures) ? pb.futures : [];
    var deltas = Array.isArray(pb.delta_points) ? pb.delta_points : [];
    var watchHits = Array.isArray(ev.watchlist_hits) ? ev.watchlist_hits : [];
    var isGlobal = ev.region === 'GLOBAL';

    var targetChips = targets.map(function (t) {
      var meta = [];
      if (t.change_pct != null) meta.push((Number(t.change_pct) >= 0 ? '+' : '') + Number(t.change_pct).toFixed(2) + '%');
      if (t.pe_ttm != null) meta.push('PE ' + Number(t.pe_ttm).toFixed(1));
      var suffix = meta.length ? (' · ' + meta.join(' / ')) : '';
      return '<button type="button" class="chain-jump-chip" onclick="window.PrismRadar.jumpStock(\'' + escAttr(t.ticker) + '\',\'' + escAttr(t.name || t.ticker) + '\')">' +
        esc((t.name || t.ticker) + ' ' + t.ticker + suffix) + '</button>';
    }).join('');

    var futChips = futures.map(function (sym) {
      return '<a class="chain-jump-chip futures" href="/futures?symbol=' + escAttr(sym) + '">期货锚：' + esc(sym) + ' ↗</a>';
    }).join('');

    var aiSources = (ai && Array.isArray(ai.sources)) ? ai.sources : [];
    var showPlaybook = isWarroomDetail || ev.tier === 'T0' || ev.tier === 'T1' || !!ai;
    return (
      '<article class="radar-card radar-card--' + tierCls + (isWarroomDetail ? ' radar-card--detail' : '') + '" data-radar-id="' + escAttr(ev.id) + '">' +
        '<div class="radar-card__hd">' +
          '<div class="radar-card__badges">' +
            '<span class="radar-tier-badge ' + tierCls + '">' + tierLbl + '</span>' +
            (isGlobal ? '<span class="radar-global-pill">GLOBAL · 全球一手</span>' : '') +
            '<span class="radar-theme-tag">' + esc(ev.theme || '市场风向') + '</span>' +
            (watchHits.length ? '<span class="radar-watch-hit">命中自选 · ' + esc(watchHits.join('、')) + '</span>' : '') +
            (ai ? '<span class="radar-ai-pill">✓ 全球溯源已核验</span>' : '') +
            (ev.echo_count > 1 ? '<span class="radar-echo-tag">已合并跟进 +' + (ev.echo_count - 1) + '</span>' : '') +
          '</div>' +
          '<span class="radar-card__time">' + esc(formatShortTime(ev.published_at)) + ' · ' + esc(ev.source || '') + '</span>' +
        '</div>' +
        '<h4 class="radar-card__title">' +
          (ev.url ? '<a href="' + escAttr(ev.url) + '" target="_blank" rel="noopener noreferrer">' + esc(ai && ai.cn_title ? (ai.cn_title + '（' + ev.title.slice(0, 60) + '）') : ev.title) + ' ↗</a>' : esc((ai && ai.cn_title) || ev.title)) +
        '</h4>' +
        (ev.body && ev.body !== ev.title ? '<p class="radar-card__body">' + esc(isWarroomDetail ? ev.body.slice(0, 800) : ev.body.slice(0, 240)) + (ev.body.length > (isWarroomDetail ? 800 : 240) ? '…' : '') + '</p>' : '') +
        (showPlaybook
          ? '<div class="radar-playbook">' +
              '<div class="radar-playbook__win">窗口 · ' + esc(pb.window_tag || ev.window_tag || '实时窗口') + '</div>' +
              (ai && ai.verdict ? '<div class="radar-playbook__verdict"><b>全球核验定性：</b>' + esc(ai.verdict) + '</div>' : '') +
              (pb.tape_verdict ? '<div class="radar-playbook__tape">' + esc(pb.tape_verdict) + '</div>' : '') +
              (deltas.length ? '<div class="radar-playbook__row"><b>核心增量：</b>' + esc(deltas.join('；')) + '</div>' : '') +
              (pb.execution_rule ? '<div class="radar-playbook__row"><b>节奏纪律：</b>' + esc(pb.execution_rule) + '</div>' : '') +
              (pb.invalidation_rule ? '<div class="radar-playbook__row radar-playbook__inv"><b>失效红线：</b>' + esc(pb.invalidation_rule) + '</div>' : '') +
              (aiSources.length
                ? '<div class="radar-grounding-links">全球信源核验：' + aiSources.map(function (s) {
                    return '<a href="' + escAttr(s.url) + '" target="_blank" rel="noopener noreferrer">' + esc(s.title) + ' ↗</a>';
                  }).join(' · ') + '</div>'
                : '') +
              ((targetChips || futChips) ? '<div class="market-chain-mini__chips" style="margin-top:6px;">' + targetChips + futChips + '</div>' : '') +
            '</div>'
          : '') +
        '<div class="radar-card__ft" style="gap:8px;flex-wrap:wrap;">' +
          (aiReady && !ai
            ? '<button type="button" class="market-secondary-btn" id="radarEnrichBtn-' + escAttr(ev.id) + '" style="height:29px;font-size:11.5px;" onclick="window.PrismRadar.enrichEvent(\'' + escAttr(ev.id) + '\')">全球搜索溯源</button>'
            : '') +
          '<button type="button" class="copilot-trigger-chip" onclick="window.PrismRadar.askAgent(\'' + escAttr(ev.id) + '\')">交给随行 Agent 结合画像推演</button>' +
        '</div>' +
      '</article>'
    );
  }

  function webPushEnabled() {
    var push = window.PrismPWA && window.PrismPWA.state();
    return !!(push && push.permission === 'granted' && push.localDevice && push.localDevice.enabled);
  }

  function renderPushButton(buttonClass) {
    var enabled = webPushEnabled();
    return '<button type="button" class="' + buttonClass + ' radar-pwa-btn' + (enabled ? ' is-on' : '') +
      '" data-prism-tip-term="PWA全端推送" onclick="window.PrismPrivateAgent && window.PrismPrivateAgent.open(\'push\')">' +
      (enabled ? '✓ PWA 推送已开' : 'PWA 推送') + '</button>';
  }

  window.addEventListener('prism:pwa-change', function () {
    var enabled = webPushEnabled();
    document.querySelectorAll('.radar-pwa-btn').forEach(function (button) {
      button.classList.toggle('is-on', enabled);
      button.textContent = enabled ? '✓ PWA 推送已开' : 'PWA 推送';
    });
  });

  function renderWorkspaceView() {
    var sideEl = document.getElementById('radarSidebarInner');
    var roomEl = document.getElementById('radarWarroom');
    if (!roomEl) return;
    var feed = state.feed;
    if (!feed) {
      roomEl.innerHTML = '<div class="radar-empty" style="margin:32px auto;max-width:460px;">正在同步全球与国内风向电报…</div>';
      return;
    }
    var counts = feed.counts || {};
    var watchCount = (feed.events || []).filter(function (e) { return e.watchlist_hits && e.watchlist_hits.length; }).length;
    var winTag = (feed.window && feed.window.tag) || '实时巡检';
    var cadence = (feed.window && feed.window.cadence_seconds) || 25;

    var filters = [
      ['all', '全部', counts.total || 0],
      ['T0', '<i class="radar-dot t0"></i>T0', counts.T0 || 0],
      ['T1', '<i class="radar-dot t1"></i>T1', counts.T1 || 0],
      ['GLOBAL', '<i class="radar-dot global"></i>全球一手', counts.global || 0],
      ['watchlist', '命中自选', watchCount],
      ['T2', '<i class="radar-dot t2"></i>T2', counts.T2 || 0]
    ];
    if (sideEl) {
      var sideFilters = [
        ['all', '全部快讯', counts.total || 0],
        ['T0', '<i class="radar-dot t0"></i>T0 顶层重磅', counts.T0 || 0],
        ['T1', '<i class="radar-dot t1"></i>T1 产业催化', counts.T1 || 0],
        ['GLOBAL', '<i class="radar-dot global"></i>全球一手源', counts.global || 0],
        ['watchlist', '命中自选', watchCount],
        ['T2', '<i class="radar-dot t2"></i>T2 常规动态', counts.T2 || 0]
      ];
      sideEl.innerHTML =
        '<div class="radar-side-card">' +
          '<div class="radar-side-card__kicker">当前交易时段</div>' +
          '<div class="radar-side-card__win">' + esc(winTag) + '</div>' +
          '<div class="radar-side-card__meta">6 路中英一手源并行 · ' + esc(cadence) + 's 轮询</div>' +
          '<div class="radar-side-card__actions">' +
            '<button type="button" class="market-secondary-btn" id="radarSideRefreshBtn" onclick="window.PrismRadar.refreshNow()">↻ 立即巡检</button>' +
            renderPushButton('market-secondary-btn') +
          '</div>' +
        '</div>' +
        '<div class="radar-side-section-lbl">级别与地域筛选</div>' +
        '<div class="radar-side-filters">' +
          sideFilters.map(function (f) {
            return '<button type="button" class="radar-side-filter' + (state.tierFilter === f[0] ? ' active' : '') + '" onclick="window.PrismRadar.setTier(\'' + f[0] + '\')">' +
              '<span>' + f[1] + '</span><b>' + f[2] + '</b></button>';
          }).join('') +
        '</div>';
      if (window.PrismGlossary) window.PrismGlossary.scan(sideEl);
    }

    var mobileFilterHtml =
      '<div class="radar-mobile-filters" aria-label="风向筛选">' +
        filters.map(function (f) {
          return '<button type="button" class="radar-chip' + (state.tierFilter === f[0] ? ' active' : '') + '" onclick="window.PrismRadar.setTier(\'' + f[0] + '\')">' +
            f[1] + ' ' + f[2] + '</button>';
        }).join('') +
        '<button type="button" class="radar-chip" onclick="window.PrismRadar.refreshNow()">↻ 巡检</button>' +
        renderPushButton('radar-chip') +
      '</div>';

    var headerHtml =
      '<div class="radar-warroom__top">' +
        mobileFilterHtml +
        renderTapeStripHtml(feed.tape || []) +
        renderBriefingBarHtml(feed.briefing || null) +
      '</div>';

    var events = getFilteredEvents();
    if (!events.length) {
      roomEl.innerHTML =
        headerHtml +
        '<div class="radar-warroom__empty">' +
          '<h3>当前筛选下暂无风向快讯</h3>' +
          '<p>点击「巡检」拉取最新一手电报，或切换至「全部」查看。</p>' +
        '</div>';
      if (window.PrismGlossary) window.PrismGlossary.scan(roomEl);
      return;
    }

    var activeEv = events.find(function (e) { return e.id === state.selectedId; }) || events[0];
    state.selectedId = activeEv.id;

    var listHtml = events.map(function (ev) {
      var tierCls = ev.tier === 'T0' ? 't0' : (ev.tier === 'T1' ? 't1' : 't2');
      var isSel = ev.id === activeEv.id;
      var hasWatch = ev.watchlist_hits && ev.watchlist_hits.length;
      var ai = ev.playbook && ev.playbook.ai_enrichment;
      return (
        '<button type="button" class="radar-feed-row' + (isSel ? ' active' : '') + ' radar-feed-row--' + tierCls + '" onclick="window.PrismRadar.selectEvent(\'' + escAttr(ev.id) + '\', true)">' +
          '<div class="radar-feed-row__top">' +
            '<span class="radar-tier-badge ' + tierCls + '">' + esc(ev.tier) + '</span>' +
            (ev.region === 'GLOBAL' ? '<span class="radar-global-tag" title="全球一手源">GLOBAL</span>' : '') +
            '<span class="radar-feed-row__theme">' + esc(ev.source || ev.theme || '') + '</span>' +
            (hasWatch ? '<span class="radar-feed-row__star" title="命中自选">自选</span>' : '') +
            (ai ? '<span class="radar-feed-row__ai" title="已全球溯源">✓</span>' : '') +
            '<span class="radar-feed-row__time">' + esc(formatShortTime(ev.published_at).slice(6)) + '</span>' +
          '</div>' +
          '<div class="radar-feed-row__title">' + esc((ai && ai.cn_title) || ev.title) + '</div>' +
        '</button>'
      );
    }).join('');

    roomEl.innerHTML =
      headerHtml +
      '<div class="radar-warroom__detail" aria-label="作战剧本详情" tabindex="-1">' +
        renderPlaybookCardHtml(activeEv, true) +
      '</div>' +
      '<div class="radar-warroom__list" aria-label="实时风向快讯流">' + listHtml + '</div>';
    if (window.PrismGlossary) window.PrismGlossary.scan(roomEl);
  }

  function renderFeedList() {
    var listEl = document.getElementById('radarFeedList');
    var metaEl = document.getElementById('radarCollectorMeta');
    var subEl = document.getElementById('radarWindowSub');
    if (!listEl) return;

    var feed = state.feed;
    if (!feed) {
      listEl.innerHTML = '<div class="radar-empty">正在读取全球与国内最新风向电报…</div>';
      return;
    }

    if (subEl && feed.window && feed.window.tag) {
      subEl.textContent = '当前时段：' + feed.window.tag + ' · 6 路中英一手源（财联社/新浪/东财/Fed/SEC 8-K/CNBC）实时印证';
    }
    if (metaEl) {
      metaEl.textContent = '全球一手 ' + ((feed.counts && feed.counts.global) || 0) + ' 条 · T0 ' + ((feed.counts && feed.counts.T0) || 0) + ' · T1 ' + ((feed.counts && feed.counts.T1) || 0);
    }

    var events = getFilteredEvents();
    if (!events.length) {
      listEl.innerHTML = '<div class="radar-empty">当前筛选下暂无快讯 · 可点击右上角 <b>↻ 立即巡检</b> 拉取最新中英电报。</div>';
      return;
    }

    listEl.innerHTML = events.map(function (ev) { return renderPlaybookCardHtml(ev, false); }).join('');
  }

  function applyFuturesAccountName(name) {
    var clean = String(name || '').trim();
    if (!clean) return;
    var av = document.getElementById('futuresAvatarLetter');
    var nameEl = document.getElementById('futuresUserBadge');
    var menuName = document.getElementById('futuresMenuAccountName');
    if (nameEl) nameEl.textContent = clean;
    if (menuName) menuName.textContent = clean;
    if (av) av.textContent = clean.slice(0, 1).toUpperCase();
  }

  function setFuturesAccountMenuOpen(open) {
    var btn = document.getElementById('futuresAccountBtn');
    var menu = document.getElementById('futuresAccountMenu');
    if (menu) menu.hidden = !open;
    if (btn) btn.setAttribute('aria-expanded', String(open));
  }

  function wireFuturesAccountMenu() {
    if ((window.location.pathname || '').indexOf('/futures') !== 0) return;
    var btn = document.getElementById('futuresAccountBtn');
    var menu = document.getElementById('futuresAccountMenu');
    var nameEl = document.getElementById('futuresUserBadge');
    if (nameEl && nameEl.textContent.trim()) {
      applyFuturesAccountName(nameEl.textContent.trim());
    } else if (btn) {
      api('/api/me').then(function (r) { return r.ok ? r.json() : null; }).then(function (me) {
        var u = me && (me.user || me.username);
        if (u) applyFuturesAccountName(u);
      }).catch(function () {});
    }
    if (btn && menu && !btn._radarWired) {
      btn._radarWired = true;
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        setFuturesAccountMenuOpen(menu.hidden);
      });
      menu.addEventListener('click', function (ev) {
        if (ev.target.closest('[role="menuitem"]')) setFuturesAccountMenuOpen(false);
      }, true);
      document.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape' && !menu.hidden) {
          setFuturesAccountMenuOpen(false);
          btn.focus();
        }
      });
      document.addEventListener('click', function (ev) {
        if (!menu.hidden && !ev.target.closest('#accountMenuWrap')) {
          setFuturesAccountMenuOpen(false);
        }
      });
    }
    var logoutBtn = document.getElementById('futuresMenuLogoutBtn');
    if (logoutBtn && !logoutBtn._radarWired) {
      logoutBtn._radarWired = true;
      logoutBtn.addEventListener('click', async function () {
        await api('/api/logout', { method: 'POST' });
        window.location.href = '/login';
      });
    }
  }

  window.PrismRadar = {
    getContextSummary: function () {
      var events = state.feed && state.feed.events;
      if (!Array.isArray(events)) return '风向雷达 · 全球与国内实时催化';
      var counts = state.feed.counts || {};
      var total = counts.total ?? events.length;
      var t0 = counts.T0 ?? events.filter(function (event) { return event.tier === 'T0'; }).length;
      return '风向雷达 · 实时催化（共 ' + total + ' 条' + (t0 ? ' · T0 ' + t0 + ' 条' : '') + '）';
    },

    init: function () {
      if (state.initialized) return;
      state.initialized = true;
      ensureDialogs();
      wireFuturesAccountMenu();
      var params = new URLSearchParams(window.location.search);
      var linkedRadar = params.get('radar');
      if (linkedRadar) state.selectedId = linkedRadar;
      if (!document.hidden) {
        this.fetchFeed({ bg: true });
      }
      state.pollTimer = setInterval(function () {
        if (!document.hidden) window.PrismRadar.fetchFeed({ bg: true });
      }, 30000);
      if (!state.visibilityBound && typeof document.addEventListener === 'function') {
        state.visibilityBound = true;
        document.addEventListener('visibilitychange', function () {
          if (!document.hidden && Date.now() - (state.lastFetchAt || 0) >= 3000) {
            window.PrismRadar.fetchFeed({ bg: true });
          }
        });
      }
    },

    renderWorkspace: async function () {
      renderWorkspaceView();
      await this.fetchFeed({ bg: true });
    },

    openWorkspace: function () {
      this.closeDrawer();
      navigateToPrism('/prism?mode=radar');
    },

    selectEvent: function (eventId, reveal) {
      state.selectedId = eventId || '';
      renderWorkspaceView();
      if (!reveal) return;
      var room = document.getElementById('radarWarroom');
      var detail = room && room.querySelector('.radar-warroom__detail');
      var list = room && room.querySelector('.radar-warroom__list');
      if (detail && list && detail.getBoundingClientRect().bottom <= list.getBoundingClientRect().top) {
        detail.focus({preventScroll: true});
        detail.scrollIntoView({block: 'start'});
      }
    },

    openTapeTarget: function (kind, code) {
      if (!code) return;
      this.closeDrawer();
      if (kind === 'global_futures') {
        window.location.href = '/futures?global=' + encodeURIComponent(code);
        return;
      }
      if (kind === 'futures') {
        window.location.href = '/futures?symbol=' + encodeURIComponent(code);
        return;
      }
      if (kind === 'stock') {
        navigateToPrism('/prism?mode=market&ticker=' + encodeURIComponent(code));
      }
    },

    toggleBriefingBullets: function () {
      state.briefingOpen = !state.briefingOpen;
      renderWorkspaceView();
    },

    fetchFeed: async function (opts) {
      var isBg = !!(opts && opts.bg);
      try {
        var r = await api('/api/radar/feed?limit=50&tier=all' + (isBg ? '&bg=1' : ''));
        var srvAsset = r.headers && typeof r.headers.get === 'function' ? r.headers.get('x-prism-asset-version') : '';
        var curAsset = (window.App && window.App._clientAssetVersion) || '';
        if (srvAsset && curAsset && srvAsset !== curAsset && document.hidden && !(window.App && window.App._activeReader) && !state.reloadingForUpgrade) {
          state.reloadingForUpgrade = true;
          window.location.reload();
          return;
        }
        if (!r.ok) return;
        state.lastFetchAt = Date.now();
        state.feed = await r.json();
        announceNewEvents(state.feed);
        updateTopbarPill(state.feed);
        if (window.App && window.App._refreshCopilotContextBar) window.App._refreshCopilotContextBar();
        var dlg = document.getElementById('radarDrawerDialog');
        if (dlg && dlg.open) renderFeedList();
        var panel = document.getElementById('radarPanel');
        if (panel && panel.style.display !== 'none') renderWorkspaceView();
      } catch (e) {}
    },

    refreshNow: async function () {
      var btns = [document.getElementById('radarRefreshBtn'), document.getElementById('radarSideRefreshBtn')];
      btns.forEach(function (b) { if (b) { b.disabled = true; b.textContent = '巡检中…'; } });
      try {
        var r = await api('/api/radar/refresh', { method: 'POST' });
        if (r.ok) {
          state.feed = await r.json();
          updateTopbarPill(state.feed);
          if (window.App && window.App._refreshCopilotContextBar) window.App._refreshCopilotContextBar();
          renderFeedList();
          var panel = document.getElementById('radarPanel');
          if (panel && panel.style.display !== 'none') renderWorkspaceView();
          var okSrc = (state.feed.collector && state.feed.collector.sources_ok) || [];
          toast('已完成全球与国内多路一手电报巡检（' + (okSrc.length || 1) + ' 路信源在线）');
        }
      } catch (e) {
        toast('巡检请求失败，请稍后重试');
      } finally {
        btns.forEach(function (b) { if (b) { b.disabled = false; b.textContent = '↻ 立即巡检'; } });
      }
    },

    generateBriefingNow: async function () {
      var btn = document.getElementById('radarGenBriefBtn');
      if (btn) { btn.disabled = true; btn.textContent = '合成中…'; }
      try {
        var r = await api('/api/radar/briefing/generate', { method: 'POST' });
        var data = await r.json();
        if (r.ok && data.briefing) {
          if (!state.feed) state.feed = {};
          state.feed.briefing = data.briefing;
          state.briefingOpen = true;
          renderWorkspaceView();
          toast('已生成最新《全球跨市场作战简报》');
        } else {
          toast(data.detail || '简报生成未完成');
        }
      } catch (e) {
        toast('简报生成请求异常');
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = '↻ 刷新简报'; }
      }
    },

    enrichEvent: async function (eventId) {
      var btn = document.getElementById('radarEnrichBtn-' + eventId);
      if (btn) { btn.disabled = true; btn.textContent = '溯源推演中…'; }
      try {
        var r = await api('/api/radar/events/' + encodeURIComponent(eventId) + '/enrich', { method: 'POST' });
        var data = await r.json();
        if (!r.ok) {
          toast(data.detail || '全球溯源暂不可用');
          return;
        }
        await this.fetchFeed({ bg: true });
        toast('已完成全球检索求证与剧本更新');
      } catch (e) {
        toast('全球溯源请求异常');
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = '全球搜索溯源'; }
      }
    },

    openDrawer: async function () {
      ensureDialogs();
      var dlg = document.getElementById('radarDrawerDialog');
      if (dlg && !dlg.open) dlg.showModal();
      renderFeedList();
      await this.fetchFeed({ bg: false });
    },

    closeDrawer: function () {
      var dlg = document.getElementById('radarDrawerDialog');
      if (dlg && dlg.open) dlg.close();
    },

    setTier: function (tier) {
      state.tierFilter = tier;
      document.querySelectorAll('#radarFilterBar .radar-chip').forEach(function (c) {
        c.classList.toggle('active', c.getAttribute('data-tier') === tier);
      });
      renderFeedList();
      var panel = document.getElementById('radarPanel');
      if (panel && panel.style.display !== 'none') renderWorkspaceView();
    },

    jumpStock: function (ticker, name) {
      this.closeDrawer();
      var href = '/prism?mode=market&ticker=' + encodeURIComponent(ticker);
      if (name) href += '&name=' + encodeURIComponent(name);
      navigateToPrism(href);
    },

    askAgent: function (eventId) {
      var ev = (state.feed && state.feed.events || []).find(function (item) { return item.id === eventId; });
      if (!ev) return;
      var prompt =
        '刚刚突发【' + ev.tier + ' · ' + ev.theme + '】消息（' + formatShortTime(ev.published_at) + '，来源：' + ev.source + '）：\n' +
        '「' + ev.title + '」\n' +
        '请结合我的投研画像、自选股池及当前盘面时段（' + (ev.window_tag || '') + '），按【核心增量 → 三梯队受益/受损映射 → 开盘/盘中执行节奏与失效红线】给我一份简洁可执行的交易剧本。';
      this.closeDrawer();
      if (window.App && typeof window.App.intervene === 'function') {
        window.App.intervene(prompt, 'prism-research', 'compact');
      } else {
        navigateToPrism('/prism?mode=market&copilot=open');
      }
    }
  };

  /* ── Global Per-User Model Preference, Quota & Spend Dialog (shared by /prism & /futures) ── */
  var umState = { data: null, saving: false, serial: 0, stale: false, status: '状态待读取' };

  function ensureUserModelDialog() {
    var dlg = document.getElementById('userModelDialog');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'userModelDialog';
    dlg.className = 'persona-dialog um-dialog';
    dlg.setAttribute('aria-labelledby', 'userModelDialogTitle');
    dlg.innerHTML =
      '<header class="persona-dialog__hd">' +
        '<div class="persona-dialog__hd-copy">' +
          '<span class="persona-dialog__kicker">我的账号</span>' +
          '<h2 id="userModelDialogTitle">默认模型与用量</h2>' +
          '<p>行情和期货共用模型偏好。用量按北京时间统计。</p>' +
        '</div>' +
        '<button type="button" class="copilot-icon-btn" onclick="window.PrismUserModel.close()" aria-label="关闭模型与配额窗口">✕</button>' +
      '</header>' +
      '<div class="persona-dialog__body" id="userModelDialogBody"><div class="radar-empty">正在读取可用模型与个人配额…</div></div>';
    dlg.addEventListener('click', function (ev) {
      if (ev.target === dlg && dlg.open) dlg.close();
    });
    document.body.appendChild(dlg);
    return dlg;
  }

  function umMoney(n, unit) {
    if (n == null || !Number.isFinite(n)) return '待计量';
    if (n > 0 && n < 0.000001) return '&lt;' + unit + '0.000001';
    return unit + n.toLocaleString('en-US', { maximumFractionDigits: 6 });
  }

  function umEstimate(row) {
    var known = row.cost_usd == null ? '待计量' :
      '估算 ' + umMoney(row.cost_usd, '$') + ' · ' + (row.input_tokens + row.output_tokens) + ' token';
    return known + (row.unknown_calls ? ' · ' + row.unknown_calls + ' 笔未核清' : '');
  }

  function umMonthBudget(q) {
    if (q.monthly_budget_usd == null) return '未设个人月预算';
    var note = '月预算 ' + umMoney(q.monthly_budget_usd, '$');
    if (q.monthly_hold_reason === 'rate_unavailable') {
      note += ' · 费率待核，暂停新增请求';
    } else if (q.monthly_held_calls > 0) {
      note += ' · 已预留 ' + umMoney(q.monthly_held_usd, '$');
    }
    if (q.monthly_in_flight_calls > 0) note += ' · 进行中 ' + esc(q.monthly_in_flight_calls) + ' 笔';
    if (q.monthly_pending_calls > 0) note += ' · 待核销 ' + esc(q.monthly_pending_calls) + ' 笔';
    if (q.monthly_legacy_unknown_calls > 0) note += ' · 旧记录待核 ' + esc(q.monthly_legacy_unknown_calls) + ' 笔';
    return note;
  }

  function umCard(title, value, note) {
    return '<div class="um-kpi-card"><span>' + title + '</span><strong>' + value +
      '</strong><small>' + note + '</small></div>';
  }

  function umTeam(team) {
    if (team && team.status === 'disabled') return '';
    function validPeriod(row) {
      return row && row.month && [row.today_turns, row.turns, row.calls, row.pending_calls,
        row.estimated_calls, row.legacy_turns, row.confirmed_cny, row.held_cny].every(Number.isFinite);
    }
    if (!team || team.status !== 'available' || !team.as_of || !validPeriod(team.current) ||
        !Array.isArray(team.prior_holds) || !team.prior_holds.every(validPeriod)) {
      return '<p class="um-notice" role="status">团队顾问用量暂不可达（不推算余量）</p>';
    }
    var m = team.current;
    function pending(row) {
      return row.pending_calls + ' 笔待核 · 占额 ' + umMoney(row.held_cny, '¥') +
        (row.estimated_calls ? '（含估算 ' + row.estimated_calls + ' 笔）' : '');
    }
    return '<div class="um-section-hd"><b>团队顾问</b><small>按开轮月 · ' +
      esc(formatShortTime(team.as_of)) + '</small></div><div class="um-kpi-grid">' +
      umCard('今日提问', m.today_turns + ' 轮', team.daily_turns_limit == null ?
        '未设个人轮次上限' : '每日上限 ' + team.daily_turns_limit + ' 轮') +
      umCard(esc(m.month) + ' 提问', m.turns + ' 轮', '底层请求 ' + m.calls + ' 次' +
        (m.legacy_turns ? ' · 另有 ' + m.legacy_turns + ' 轮无请求明细' : '')) +
      umCard('本月已确认费用', umMoney(m.confirmed_cny, '¥'), pending(m) +
        (team.monthly_budget_cny == null ? '' : ' · 团队月预算 ' + umMoney(team.monthly_budget_cny, '¥'))) +
      '</div>' + team.prior_holds.map(function (row) {
        return '<p class="um-notice">' + esc(row.month) + ' · ' + pending(row) +
          ' · 当月已确认 ' + umMoney(row.confirmed_cny, '¥') + '</p>';
      }).join('');
  }

  function renderUserModelBody() {
    var body = document.getElementById('userModelDialogBody');
    if (!body) return;
    var d = umState.data;
    var retry = '<button type="button" class="um-retry" onclick="window.PrismUserModel.refresh()">重新读取</button>';
    if (!d) {
      body.innerHTML = '<div class="radar-empty" role="alert">' + esc(umState.status) + ' ' + retry + '</div>';
      return;
    }
    var q = d.quota;
    var u = d.usage;
    var td = u.today;
    var mo = u.month;
    var models = Array.isArray(d.available_models) ? d.available_models : [];
    var pref = d.preferred_model || '';
    var limits = q.unlimited ? '个人不限额' :
      (q.daily_calls_limit == null ? '未设个人日限' : '个人日限 ' + q.daily_calls_limit + ' 次');
    var platform = q.unlimited ? '该账号豁免共享日限' : '研究路由共享日限 ' + q.platform_daily_calls_limit + ' 次';
    var usageHtml = (umState.stale ? '<p role="alert" class="um-notice">刷新失败，显示上次数据。' + retry + '</p>' : '') +
      '<div class="um-section-hd"><b>我的单模型请求</b><small>' + esc(formatShortTime(u.as_of)) + '</small></div>' +
      '<div class="um-kpi-grid">' +
      umCard('今日', td.calls + ' 次', umEstimate(td)) +
      umCard('本月', mo.calls + ' 次', umEstimate(mo)) +
      umCard('个人限制', limits, umMonthBudget(q)) +
      '</div><p class="um-platform">平台 · ' + platform + '</p>' + (u.prior_unknown || []).map(function (row) {
        return '<p class="um-notice">' + esc(row.month) + ' · ' + row.unknown_calls + ' 笔未核清</p>';
      }).join('') + umTeam(d.team_usage);

    var cardsHtml =
      '<button type="button" class="um-model-card' + (!pref ? ' active' : '') + '" onclick="window.PrismUserModel.selectModel(\'\')">' +
        '<div class="um-model-card__top"><strong>跟随平台默认推荐</strong><span class="um-vendor-pill">' + (!pref ? '当前生效' : '默认') + '</span></div>' +
        '<div class="um-model-card__meta">当前推荐：<code>' + esc(d.platform_default_model || '自动') + '</code></div>' +
        '<div class="um-model-card__note">自动跟随管理员在模型路由中指定的当前主力模型</div>' +
      '</button>' +
      models.map(function (m) {
        var on = pref === m.id;
        var priceTxt = (m.input_usd_per_1m != null) ? ('$' + m.input_usd_per_1m + ' / $' + m.output_usd_per_1m + ' per 1M') : '按官方计费';
        return (
          '<button type="button" class="um-model-card' + (on ? ' active' : '') + '" onclick="window.PrismUserModel.selectModel(\'' + escAttr(m.id) + '\')">' +
            '<div class="um-model-card__top"><strong>' + esc(m.name || m.id) + '</strong><span class="um-vendor-pill">' + esc(m.vendor || '') + '</span></div>' +
            '<div class="um-model-card__meta"><code>' + esc(m.id) + '</code> · ' + esc(m.context_window || '—') + ' · ' + esc(priceTxt) + '</div>' +
            (m.note ? '<div class="um-model-card__note">' + esc(m.note) + '</div>' : '') +
          '</button>'
        );
      }).join('');

    var byModel = Array.isArray(u.by_model_month) ? u.by_model_month : [];
    var breakdownHtml = byModel.length
      ? '<div class="um-breakdown">' +
          '<div class="um-section-lbl">本月单模型明细</div>' +
          '<div class="um-breakdown-list">' +
            byModel.map(function (b) {
              return '<div class="um-breakdown-row"><code>' + esc(b.model_id) + '</code><span>' + b.calls + ' 次 · ' + umEstimate(b) + '</span></div>';
            }).join('') +
          '</div>' +
        '</div>'
      : '';

    body.innerHTML = usageHtml +
      '<div class="um-section-hd">' +
        '<div class="um-section-lbl">选择我的全局默认模型（共 ' + models.length + ' 个已激活可用模型）</div>' +
        '<span class="um-effective-tag">当前生效：<code>' + esc(d.effective_model || '未配置') + '</code></span>' +
      '</div>' +
      (models.length
        ? '<div class="um-model-grid">' + cardsHtml + '</div>'
        : '<div class="radar-empty">管理员尚未配置可用模型密钥，请先在运维台配置服务商凭证。</div>') +
      breakdownHtml;
  }

  function umClearChangedAccount() {
    var user = accountName();
    if (umState.data && user && umState.data.username !== user) {
      umState.data = null;
      umState.status = '账号已切换，请重新读取';
      renderUserModelBody();
    }
  }

  function umFailure(status) {
    umClearChangedAccount();
    var changed = [401, 403, 409].includes(status);
    if (changed) umState.data = null;
    umState.stale = !!umState.data;
    umState.status = changed ? '登录状态已变化，请刷新页面' : '用量暂时无法读取';
    renderUserModelBody();
  }

  function umAccept(data) {
    if (!data || !data.username || !data.usage || !data.usage.as_of || !data.usage.today ||
        !data.usage.month || !data.quota || !Array.isArray(data.available_models)) {
      umFailure();
      return false;
    }
    if (accountName() && accountName() !== data.username) {
      umFailure(409);
      return false;
    }
    umState.data = data;
    umState.stale = false;
    renderUserModelBody();
    return true;
  }

  window.PrismUserModel = {
    settingsStatus: function () {
      umClearChangedAccount();
      if (!umState.data) return umState.status;
      var data = umState.data;
      var model = (data.available_models || []).find(function (item) { return item.id === data.effective_model; });
      var name = model ? (model.name || model.id) : '模型待配置';
      var quota = data.quota;
      if (!quota) return name;
      return name + ' · 单模型今日 ' + quota.daily_calls_used + ' 次' +
        (quota.daily_calls_limit == null ? '' : ' · 个人日限 ' + quota.daily_calls_limit + ' 次') +
        (umState.stale ? ' · 上次数据' : '');
    },
    open: async function () {
      setFuturesAccountMenuOpen(false);
      var dlg = ensureUserModelDialog();
      if (!dlg.open) dlg.showModal();
      var body = document.getElementById('userModelDialogBody');
      if (body && !umState.data) body.innerHTML = '<div class="radar-empty">正在读取可用模型与个人配额…</div>';
      await this.refresh();
    },
    close: function () {
      var dlg = document.getElementById('userModelDialog');
      if (dlg && dlg.open) dlg.close();
    },
    refresh: async function () {
      if (umState.saving) return;
      umClearChangedAccount();
      var serial = ++umState.serial;
      umState.status = '正在读取…';
      try {
        var r = await api('/api/user/model-settings');
        var data = r.ok ? await r.json() : null;
        if (serial !== umState.serial) return;
        if (!r.ok) umFailure(r.status);
        else umAccept(data);
      } catch (e) {
        if (serial === umState.serial) umFailure();
      }
    },
    selectModel: async function (modelId) {
      umClearChangedAccount();
      if (umState.saving || !umState.data) return;
      ++umState.serial;
      umState.saving = true;
      try {
        var r = await api('/api/user/model-settings', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ preferred_model: modelId || '' })
        });
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          umFailure(r.status);
          toast(data.detail || '模型保存失败');
          return;
        }
        if (!umAccept(data)) return;
        var eff = data.effective_model || '';
        if (window.App && eff) {
          window.App.model = eff;
          var sel = document.getElementById('modelSelect');
          if (sel) sel.value = eff;
        }
        if (window.PrismFuturesCopilot && typeof window.PrismFuturesCopilot.setModel === 'function' && eff) {
          window.PrismFuturesCopilot.setModel(eff);
        }
        toast(modelId ? ('全局默认模型已切换为 ' + eff) : ('已恢复跟随平台默认模型（' + eff + '）'));
      } catch (e) {
        umFailure();
        toast('未确认保存结果，请重新读取');
      } finally {
        umState.saving = false;
      }
    }
  };

  /* ═══════════════════════════════════════════════════════════
     Prism Plain-Language Hover Glossary (/prism + /futures)
     Zero-mutation attribute annotator + instant floating popover
     ═══════════════════════════════════════════════════════════ */
  var PRISM_GLOSSARY = {
    '已预留': { t: '请求预留', d: '给本月尚未结清的请求保留的预算。回执核对后，按实际用量重新计算。' },
    '近端走强': { t: '近端走强', d: '对比同一组沪铜合约，现货减期货的基差上升，同时远月减近月的价差下降。' },
    '近端走弱': { t: '近端走弱', d: '对比同一组沪铜合约，现货减期货的基差下降，同时远月减近月的价差上升。' },
    '我的单模型请求': '统计账号已预留的请求。未核清的请求仍占次数，估算仅含已收到的用量。研究路由日限由用户共享。',
    '团队顾问': '一次提问计一轮，可能调用多个模型。待核费用暂占团队预算，按开轮时的北京时间归月。',
    'PWA全端推送': { t: 'PWA全端推送', d: '授权后，支持 Web Push 的设备可在工作台关闭时接收风向、私人盯盘和简报通知。iPhone 或 iPad 需从主屏幕打开 Prism 后开启推送。' },
    '慢速演示': { t: '慢速演示', d: '桌面用虚拟鼠标逐步展示 Agent 如何操作工作台。你可以暂停跟随或随时接手。' },
    '极速直达': { t: '极速直达', d: 'Agent 直接完成工作台操作，在回复末尾列出数据修改、后台任务和视图跳转。' },
    'PE(TTM)': { t: 'PE(TTM) · 滚动市盈率', d: '市值 ÷ 最近连续 4 个季度净利润总和，反映“按现在赚钱速度，回本需要几年”。比静态市盈率更能反映最新业绩变化。' },
    'PE(静态)': { t: 'PE(静态) · 静态市盈率', d: '总市值 ÷ 上一完整财年净利润。遇到业绩大增或大降的年份容易失真，建议结合 PE(TTM) 一起看。' },
    '市盈率': { t: '市盈率（PE）', d: '股价 ÷ 每股收益，常用来衡量股票“贵不贵”。一般同行业横向对比最有意义。' },
    '市销率': { t: '市销率（PS-TTM）', d: '总市值 ÷ 最近四个季度营业总收入，适合评估利润尚处拐点或周期底部的公司估值水位。' },
    '市销率(TTM)': { t: '市销率（PS-TTM）', d: '总市值 ÷ 最近四个季度营业总收入，适合评估利润尚处拐点或周期底部的公司估值水位。' },
    'PB': { t: 'PB · 市净率', d: '总市值 ÷ 净资产（公司账面家底）。银行、地产、周期股常看 PB；PB < 1 俗称“破净”。' },
    '市净率': { t: '市净率（PB）', d: '股价 ÷ 每股净资产，衡量买入公司账面净资产的溢价倍数。' },
    '限售解禁': {
      t: '限售解禁',
      what: '原来受限制的股份从解禁日开始可按规则交易。',
      why: '可流通股份增加，股东是否实际卖出仍取决于其安排。',
      act: '查公告中的解禁日期、规模和股东类型，再对照减持披露。',
    },
    '份额净申赎': {
      t: '份额净申赎',
      what: '同一只 ETF 两个连续披露日的总份额之差，增加叫净申购，减少叫净赎回。',
      why: '份额变化反映基金一级市场的申赎，乘当日单位净值可估算人民币金额。',
      act: '对照份额披露日与行情日期，留意滞后和缺失。',
    },
    '聪明钱底背离': {
      t: '聪明钱底背离',
      what: 'ETF 价格回落、成交量未明显放大时，公开份额出现持续净申购。',
      why: '价格与份额方向不同，可以作为进一步核查的线索。',
      act: '用最新披露复核份额、成交量和行情，判断背离是否延续。',
    },
    '五年估值分位': {
      t: '五年估值分位',
      what: '当前 PE、PB 或股息率在本标的近五年有效历史样本中的相对位置。',
      why: '分位越高，说明当前指标相对自身历史越高。',
      act: '结合样本覆盖、报告口径和行业变化核查，再作估值比较。',
    },
    '股息率TTM': {
      t: '股息率 TTM',
      what: '每股过去 12 个月现金分红除以股价，ETF 用每份分配和相同口径价格计算。',
      why: '比例同时受现金分红与价格变化影响。',
      act: '对照分红来源与除权日期，了解是否存在一次性分红。',
    },
    '总市值': { t: '总市值', d: '当前股价 × 公司全部股份总数，代表按现价买下整家公司的总价格，用来区分大盘股/中小盘股。' },
    '流通市值': { t: '流通市值', d: '当前股价 × 可在二级市场自由买卖的股份数（剔除限售股），反映真实筹码盘子大小。' },
    '换手率': { t: '换手率', d: '当日成交股数 ÷ 流通总股数。越高说明资金买卖越活跃、筹码交换越剧烈；极高换手往往意味着分歧加大。' },
    '振幅': { t: '日内振幅', d: '（最高价 − 最低价）÷ 昨收价，衡量当天价格上下波动有多剧烈。' },
    '量比': { t: '量比', d: '当前成交速度 ÷ 过去 5 日平均成交速度。大于 1 说明放量，大于 2~3 说明资金明显异动。' },
    '成交量': { t: '成交量', d: '一段时间内买卖双方成交的股票手数（1 手 = 100 股）或期货合约手数。' },
    '成交额': { t: '成交额', d: '成交量 × 成交价格的总金额，最直观反映真金白银的活跃度与流动性。' },
    '最低成交额': { t: '最低成交额过滤', d: '剔除日成交额太低、流动性差的冷门股，避免选出买不进或卖不出的标的。' },
    'MA5': { t: 'MA5 · 5 日均线', d: '最近 5 个交易日收盘价的平均值，代表极短线（1 周）资金的平均持仓成本。' },
    'MA10': { t: 'MA10 · 10 日均线', d: '最近 10 个交易日收盘价平均值，常作为短线强势股的回调支撑参考线。' },
    'MA20': { t: 'MA20 · 20 日均线', d: '约 1 个月的平均成本线（俗称生命线），股价站稳其上通常视为中期偏多。' },
    'MA60': { t: 'MA60 · 60 日均线', d: '约 1 个季度的平均成本线（季线），用来判断中长期大趋势方向。' },
    '前复权': { t: '前复权（看盘推荐）', d: '保持当前最新股价不变，把历史上因分红/送股造成的跳空缺口向前平滑处理，最适合技术分析和画均线。' },
    '后复权': { t: '后复权', d: '保持上市初期价格不变，把历年分红送股累加上去，最适合看长线持有至今的真实累计涨幅。' },
    '不复权': { t: '不复权', d: '直接展示当年原始成交价，分红除权日会出现真实价格跳空缺口。' },
    '复权因子': { t: '复权因子', d: '衡量历次分红送转对股价折算比例的系数，配合同日不复权原价可同时核对真实成交价与连续收益率。' },
    'BOLL': { t: 'BOLL · 布林带通道 (20,2)', d: '以 20 日均线为中轨、上下各加减 2 倍标准差构成波动率通道：开口放大常伴随趋势加速，缩口极致往往酝酿变盘。' },
    '筹码峰': { t: '筹码峰（VPOC 成交密集区）', d: '统计当前窗口内成交量最密集的价格中枢（VPOC）与 70% 核心价值区：股价在其上方时构成强支撑，在其下方时构成套牢阻力位。' },
    '70%价值区': { t: '70% 筹码价值区', d: '当前可视窗口内 70% 成交筹码集中的价格区间，上下沿常构成震荡支撑与压力边界。' },
    'MACD': { t: 'MACD · 指数平滑异同移动平均线', d: '由快慢均线差 DIF、信号线 DEA 与红绿动能柱组成：水上金叉与红柱扩张代表多头动量增强，底背离常提示下跌动能衰竭。' },
    'KDJ': { t: 'KDJ · 随机摆动指标 (9,3,3)', d: '对短线转折极其敏感的震荡指标：K/D 低于 20 为超卖区、高于 80 为超买区，适合震荡市捕捉波段高低点。' },
    'RSI': { t: 'RSI · 相对强弱指标', d: '衡量近期买盘与卖盘力量对比（0~100）：通常 >70 视为短线过热，≤30 视为超卖区间。' },
    '原料成本锚': { t: '上游大宗原料成本锚', d: '该期货品种主要作为公司的生产原材料（如铜之于服务器/家电）：商品大跌有助于缓和毛利率成本压力，暴涨则考验下游顺价能力。' },
    '产品顺价锚': { t: '主营产品价格顺价锚', d: '该期货品种直接映射公司核心产出价格（如铜金之于矿企、集运指数之于航运）：商品走强通常直接增厚公司当期业绩弹性。' },
    '52周区间': { t: '52 周价格区间', d: '过去一年里的最低价到最高价范围，帮你一眼判断当前股价处于年内高位还是低位。' },
    '股息率': { t: '股息率', d: '年度每股分红 ÷ 当前股价，类似“把钱买成股票吃分红的年化利息”。' },
    '国务院国资委': { t: '国务院国资委', d: '全称国务院国有资产监督管理委员会。筛选时根据公司披露的实际控制人归类。财政部、中央汇金和地方国资委各有对应类别。' },
    '滚动股息率': { t: '滚动股息率', d: '最近一年已实施的每股现金分红除以当前股价。若同一窗口有两个财年的年报分红，年报部分只计较新财年。没有近一年除权记录时，用最近可用财年的分红额。' },
    '连续分红': { t: '连续分红', d: '从最近一个有现金分红的财年往前数，每个财年都实际派过现金才算连续。年中与年末分别分红仍只算同一个财年。' },
    'ROE': { t: 'ROE · 净资产收益率', d: '净利润 ÷ 净资产，衡量公司“用股东的钱赚钱的效率”。长期稳定 >15% 通常是优质白马特征。' },
    '回看 K 线': { t: '回看 K 线根数', d: '指标计算与选股扫描时向前读取的历史交易日数量（例如 120 根约等于半年行情）。' },
    '触发窗口': { t: '信号触发窗口', d: '只筛选最近 N 个交易日内刚刚出现买入/异动信号的股票，过滤掉很久以前的老信号。' },
    '排除 ST 与退市整理股票': { t: '排除 ST 风险警示股', d: 'ST / *ST 代表公司财务或经营存在退市风险警示，勾选后全市场选股会自动跳过这类高风险标的。' },
    '主板': { t: '沪深主板', d: '上交所（60 开头）与深交所（00 开头）成熟大型企业板块，日涨跌幅限制一般为 ±10%。' },
    '创业板': { t: '深交所创业板（300 开头）', d: '以成长型创新企业为主的板块，日涨跌幅限制为 ±20%。' },
    '科创板': { t: '上交所科创板（688 开头）', d: '硬科技与半导体等科创企业板块，日涨跌幅限制为 ±20%。' },
    '北交所': { t: '北京证券交易所（8/4/92 开头）', d: '服务专精特新中小企业的板块，日涨跌幅限制为 ±30%。' },
    '现货基差': { t: '基差（现货价 − 期货价）', d: '正数代表“期货贴水”（期货比现货便宜，多头有贴水保护垫）；负数代表“期货升水”（期货比现货贵）。' },
    '基差': { t: '基差（现货价 − 期货价）', d: '衡量期货和现货的价差：基差 > 0 叫期货贴水（期货偏便宜），基差 < 0 叫期货升水（期货偏贵）。' },
    '基差率（基差 / 现货价）': { t: '基差率（百分比）', d: '把基差除以现货价折成百分比，方便跨品种、跨年份对比期货贴水或升水有多深。' },
    '仓单库存': { t: '交易所注册仓单', d: '已存放在交易所指定仓库、随时可用于交割的现货数量。仓单大幅减少（去库）往往偏利多，激增（累库）偏承压。' },
    '仓单': { t: '交易所仓单', d: '交易所仓库里注册登记、可用于交割的现货库存量，是观察实物紧缺与否的高频窗口。' },
    '期限结构': { t: '期限结构（近月 vs 远月价差）', d: '对比近月与远月合约价格：近高远低（远月贴水）常说明当下现货紧缺；近低远高（远月升水）说明当下供应偏宽松。' },
    '会员持仓': { t: '交易所前 20 会员持仓排名', d: '交易所每日盘后披露的前 20 大期货公司多空持仓与增减变化，反映主力机构资金动向（注意不等于散户净流向）。' },
    '多头持仓': { t: '多头持仓', d: '看涨并持有买入合约的总手数。' },
    '空头持仓': { t: '空头持仓', d: '看跌（或套期保值卖出）并持有卖出合约的总手数。' },
    '持仓量变化': { t: '持仓量日增减', d: '增仓上涨说明新多头主动入场，减仓上涨多为空头止损平仓，是判断行情持续性的关键指标。' },
    '合约乘数': { t: '合约乘数（每手对应实物量）', d: '1 手期货合约代表的现货单位数（如螺纹钢 10 吨/手、黄金 1000 克/手），用来算合约总价值和盈亏。' },
    '投机多头保证金（%）': { t: '投机保证金比例', d: '交易所要求的最低押金比例（例如 10% ≈ 10 倍杠杆）。实际期货公司通常还会在此基础上加收 2%~5%。' },
    '投机空头保证金（%）': { t: '投机保证金比例', d: '做空 1 手合约按交易所标准需要冻结的最低保证金占比。' },
    '历史高位拥挤区（≥82%分位）': { t: '历史高位拥挤区（≥82% 分位）', d: '当前价格高于过去 5 年里 82% 以上的交易日，追多性价比偏低，需警惕高位回撤或基本面证伪。' },
    '历史低位安全垫（≤18%分位）': { t: '历史低位安全垫（≤18% 分位）', d: '当前价格低于过去 5 年里 82% 的交易日，估值接近历史底部区间，往往具备较高的赔率与安全边际。' },
    'T0 顶层核弹': { t: 'T0 · 顶层重磅级信号', d: '央行、国务院、美联储、关税/出口管制等可能改变大盘或行业大方向的最高级别事件，会优先推送强提醒。' },
    'T1 产业催化': { t: 'T1 · 产业强催化信号', d: '停产、涨价、业绩大幅预增、巨头资本开支/新品突破等具体行业和龙头催化事件。' },
    'T2 常规动态': { t: 'T2 · 常规市场快讯', d: '日常滚动财经资讯，适合盘中顺手浏览线索，不建议单独作为追涨杀跌依据。' },
    '全球一手源': { t: '全球一手权威信源', d: '直采美联储（Fed）、CNBC 全球与科技、美国 SEC 8-K 公告等海外一手消息源，提前捕捉隔夜外盘映射。' },
    '离岸人民币': { t: '离岸人民币（USD/CNH）', d: '1 美元兑离岸人民币汇率。数值下跌代表人民币升值（通常利好外资回流 A 股/港股）；上涨代表人民币贬值。' },
    '同日可比': { t: '内外盘同日可比', d: '仅当国内连续日线与同商品外盘基准报价、离岸汇率各自有效且属于同日同计量口径时才计算沪伦比或折算价差，已包含 13% 增值税参考锚并保留合法零差。' },
    '产业链关联参照': { t: '产业链关联参照（非同品种配对）', d: '属于同产业链上下游或替代观察品种（如沪铜与伦锌、沪铝与伦锌），界面保留外盘价格、涨跌与观测日期作为参照，但不计算交叉比价。' },
    '日期待核': { t: '报价或分位日期待核', d: '外盘实时快照缺失有效 YYYY-MM-DD 来源日期（如仅返回报价时刻 HH:MM:SS），或缓存历史分位缺失截止日/样本不足 20 个交易日时，界面显式标明待核，不用采集日或「近5年」替代。' },
    '沪深300': { t: '沪深 300 指数', d: 'A 股最具代表性的 300 只大盘蓝筹股综合指数，用来看全市场核心权重风向。' },
    '恒生科指': { t: '恒生科技指数', d: '港股核心互联网与科技龙头指数，对中国科技股与风险偏好反应最敏感。' },
    '纳斯达克': { t: '纳斯达克综合指数', d: '美股科技成长股核心风向标，直接影响次日 A 股 AI 算力、光模块与半导体开盘情绪。' },
    '已印证支持': { t: '已印证支持', d: '后续真实市场行情达到了你当初设定的目标方向或涨幅门槛，证明本次判断正确。' },
    '触发失效证伪': { t: '触发失效证伪', d: '真实行情跌破（看多时）或突破（看空时）你预设的失效止损线，系统自动标记为证伪并反哺复盘画像。' },
    '区间观察中': { t: '区间观察中', d: '已拉取最新报价核对，价格目前还在目标位与失效线之间震荡，尚未决出胜负。' },
    '待对账': { t: '待对账', d: '尚未触发自动收盘核验或还未到观察窗口，可随时点击「按最新行情对账」立即核查。' },
    '基线待核': { t: '历史基线待核（原依据不可核验）', d: '早期旧记录缺少基准日上海时间 16:00 起的原始收盘采集凭据，系统保留原件但不允许继续推算结果，也不计入印证率统计。' },
    '已对账印证率': { t: '已对账印证率（胜率）', d: '已印证支持次数 ÷（已印证 + 已证伪总次数），用来客观衡量长期多空判断准确率（基线待核与未决记录均不计入分母）。' },
    '投研画像': { t: '个人投研画像', d: '系统记住你的投资风格、仓位纪律和历史偏差，让随行 Agent 每次分析都贴合你的真实风险偏好。' },
    '∞ 无上限': { t: '∞ 无上限特权配额', d: '管理员为你的账号开通了免限流特权：不限制每日调用次数和月度预算，同时仍透明展示消耗明细。' },
    '上下文': { t: '上下文记忆长度', d: '模型单次对话最多能同时读取多少字（如 1M ≈ 50~70 万汉字），越大越适合一次分析长财报和长对话。' },
    'T-1领先': { t: 'T-1 领先共振特征', d: '基于近 60 个交易日实证收益率测算：该上下游标的昨日（T-1）涨跌对本股今日（T）具有显著先行指示效应，适合盘前重点盯防。' },
    '成本锚': { t: '上游原材料成本锚', d: '该大宗商品是本股的重要生产原料：商品大跌通常缓和成本、增厚毛利；商品暴涨则需关注公司能否向下游顺价。' },
    '顺价锚': { t: '主营产品顺价锚', d: '该大宗商品/运价直接挂钩公司主营售价：商品走强往往直接带来业绩与估值弹性。' },
    '+叠K线': { t: '叠加走势到主图 K 线对比', d: '点击即可把该上下游代表股或商品期货的区间涨跌曲线叠加到当前个股主图上，直观对比谁先启动、谁存在补涨或剪刀差。' },
    '换手率': { t: '换手率（当日筹码流转比例）', d: '当日成交股数占流通总股本的百分比。<3% 偏冷清或主力锁仓；5%~10% 交投活跃；>6% 为实战启动严选线；>15% 代表多空筹码剧烈换手分歧。' },
    '换手率区间（%）': { t: '换手率筛选区间', d: '限定当日成交股数占流通盘比例。实战常用：>5% 启动、>6% 严选、5%~10% 行情加速、>10% 巨量异动。' },
    '量比': { t: '量比（相对近5日放量速度）', d: '当前成交速度对比过去 5 个交易日平均成交速度的倍数。2~3 为温和启动信号，2.8~3.8 为严选黄金启动带，3~5 为行情加速，<1 为缩量。' },
    '量比区间（倍）': { t: '量比筛选区间', d: '衡量当日放量速度。2.8~3.8 既有增量资金点火又未过度透支；若换手>5%但量比<2 需防对倒虚涨诱多。' },
    '5日均量线': { t: '5 日均量线（MAVOL5）', d: '最近 5 个交易日平均成交量连成的均线。当日成交量柱站上 5 日均量线，代表资金活跃度突破近期均值、脱离缩量休眠。' },
    '信号回溯': { t: '信号回溯窗口（近N根K线内触发）', d: '填 1 代表“只抓最新一根 K 线（今日）刚刚触发”的标的；填 3~5 代表最近 3~5 个交易日内出过信号都纳入结果，避免漏掉刚启动回踩的股票。' },
    '信号回溯（根K线）': { t: '信号回溯窗口（近N根K线内触发）', d: '填 1 代表“只抓最新一根 K 线（今日）刚刚触发”的标的；填 3~5 代表最近 3~5 个交易日内出过信号都纳入结果。' },
    '最低成交额（万元）': { t: '最低日成交额流动性门槛', d: '10000 万元 = 1 亿元。设置成交额底线可一键剔除全天仅几百万成交、买卖冲击成本极高的冷门“僵尸股”。' },
    '流通市值（亿元）': { t: 'A股可流通市值规模', d: '在二级市场可自由买卖的股票总市值。30~300 亿兼具弹性与承接力；微盘次新股天然换手虚高，千亿大盘股换手 >3% 即算显著放量。' },
    '换手': { t: '换手率（当日筹码流转比例）', d: '当日成交股数占流通总股本的百分比。5%~15% 代表资金活跃承接良好；若高位换手 >30% 需防多空剧烈分歧派发。' },
    '涨跌家数比': { t: '涨跌家数比', d: '用上涨股票家数除以下跌股票家数，观察上涨是否普遍。没有下跌股票时，计算按 1 家作分母。' },
    '涨跌停': { t: '涨停及跌停家数', d: '最新价处于日内上限或下限的股票数量。常规幅度为沪深主板 10%、科创板和创业板 20%、北交所 30%。统计排除 ST、*ST 及可识别的无涨跌幅限制情形。' },
    '炸板率': { t: '炸板率', d: '盘中到过涨停价、观察时已经低于涨停价的股票，占所有曾触及涨停价股票的比例。' },
    '情绪温度': { t: '市场情绪温度', d: '0 到 100 分，综合上涨占比、涨跌停强弱、封板比例及收盘后的量能。缺少的分项按剩余分项权重重新计算。' },
    '融资买入占成交比': { t: '融资买入占成交比', d: '同一交易日的融资买入额占股票总成交额的比例，反映借钱买入的交易活跃度。' },
    '杠杆拥挤预警': { t: '杠杆拥挤预警', d: '近期融资净买入偏强，且融资买入占成交的比例较高。融资活跃可放大价格波动。' },
    '展期收益率': { t: '年化展期收益率', d: '用近月价减远月价，除以近月价，再按两合约交割月的间隔折算成年率。正值对应近月较贵，对多头换至远月有利。' },
    '近强远弱贴水': { t: '近强远弱贴水', d: '同品种近月合约价格高于远月合约。可结合仓单和持仓判断近月供应是否偏紧。' },
    '龙虎榜净额': { t: '龙虎榜前五席位净额（买五 − 卖五）', d: '交易所公开披露的买方前五席位合计买入额减去卖方前五席位合计卖出额（注意仅统计前五头部席位，不等于全市场所有散户净额）。' },
    '全榜资金净额': { t: '全市场当日龙虎榜合计净额', d: '汇总当日沪深京所有上榜股票的前五席位净买卖差额：正值越大说明主力席位做多意愿越强，负值说明头部席位整体兑现净卖出。' },
    '上榜异动家数': { t: '交易所法定异动披露家数', d: '当日因涨跌幅偏离值≥7%（双创≥15%/20%）、换手率≥20% 或振幅异常达到沪深北交易所法定标准的公开披露股票总数。' },
    '机构抢筹榜首': { t: '机构专用席位净买入第一名', d: '当日全市场获得『机构专用』席位合计净买入金额最大的标的，往往反映公募/险资/专户的集中配置关注。' },
    '机构动向': { t: '机构专用席位净买卖动向', d: '统计该股买五与卖五中『机构专用』交易单元的合计净额：红标代表机构净买入抢筹，绿标代表机构逢高净卖出兑现。' },
    '机构专用': { t: '机构专用交易单元', d: '公募基金、保险资管、社保、券商资管及专户使用的专用席位。多家机构同台净买入通常代表基本面或中期逻辑获得机构认可。' },
    '北向资金': { t: '沪股通 / 深股通专用席位', d: '借道香港联交所买卖 A 股的海外机构与量化资金席位。北向席位常同时现身买榜与卖榜做日内价差，重点看右侧净买卖差额。' },
    '深股通专用': { t: '深股通北向资金席位', d: '通过港交所买卖深市主板与创业板股票的境外机构及量化交易汇总席位，需结合买入与卖出双向金额看净流向。' },
    '沪股通专用': { t: '沪股通北向资金席位', d: '通过港交所买卖沪市主板与科创板股票的境外机构及量化交易汇总席位，需结合买入与卖出双向金额看净流向。' },
    '知名游资': { t: '市场活跃一线游资营业部', d: '市场上资金体量大、经常主导连板龙头与题材点火的知名券商营业部席位，爆发力强但次日冲高兑现也快。' },
    '散户/T0集中营': { t: '拉萨散户与量化做 T 集中席位', d: '如东方财富拉萨团结路/东环路等互联网券商全国散户集中托管席位。若买榜前五扎堆出现 3 家以上且无机构加持，常提示筹码趋于分散。' },
    '双创弹性': { t: '创业板(300) + 科创板(688) 20cm 标的', d: '一键筛选日涨跌幅限制为 ±20% 的创业板与科创板上榜股票，资金博弈弹性大，买点需配合 ±2% 价格笼子风控。' },
    '多空持仓比（前20）': { t: '期货前 20 会员多空总持仓比', d: '交易所盘后公布的前 20 名期货公司会员多单总手数 ÷ 空单总手数。>1 代表头部席位多单总量占优，<1 代表空单（常含产业套保空单）体量更大。' },
    '前20多头合计': { t: '前 20 大会员多单持仓总手数', d: '该主力合约持有多单最多的前 20 家期货公司席位合计手数及较上一交易日增减变化。' },
    '前20空头合计': { t: '前 20 大会员空单持仓总手数', d: '该主力合约持有空单最多的前 20 家期货公司席位合计手数（国内商品空头常包含矿山/钢厂/贸易商实物套期保值头寸）。' },
    '多空净持仓差': { t: '前 20 会员净持仓（多单 − 空单）', d: '前 20 名多头总持仓减去空头总持仓的净手数，重点观察其日环比是“净多增加”还是“净空加深”。' },
    '产业链利润/比价极值': { t: '跨品种盘面加工利润与比价极值', d: '用上下游关联期货收盘价按工业单耗公式实时复算的盘面毛利（如螺矿煤差、PTA加工费、MTO利润）。触及近 5 年极端分位时往往引发工厂减产或复产拐点。' },
    '连续序列换月跳空提醒': { t: '主力合约换月价差跳空提示', d: '当主力资金从旧交割月移仓到新交割月时，因远近月合约本身存在升贴水价差而产生的K线跳空，并非当日基本面暴涨暴跌，看均线时需注意甄别。' },
    '卖方主流共识': { t: '卖方研究所主流基本面共识', d: '提炼期货公司与券商大宗研究所近 30 日研报中的供需平衡表、港口/社会库存、开工率及边际成本支撑逻辑。' },
    '买方预期差与抢跑体检': { t: '买方交易台预期差与拥挤度体检', d: '站在一线私募/自营买方视角追问：当前基本面利好或利空是否已被高/低历史分位提前计价（抢跑）？是否存在高贴水安全垫或拥挤踩踏风险？' },
    '进口平价': { t: '外盘折算人民币进口理论成本', d: '按实时离岸汇率（USD/CNH）、重量单位换算与税费口径将海外期货美元价折算为国内人民币口径：内盘高于平价代表进口窗口打开，低于平价代表进口倒挂。' },
    '沪伦比值': { t: '沪伦比值（上期所人民币价 ÷ LME美元价）', d: '有色金属内外盘强弱核心标尺：比值走高代表“内强外弱”（利好进口盈利），比值走低代表“外强内弱”（出口窗口或内外反套占优）。' },
    '现货深度升水': { t: '现货深度升水（期货大幅贴水）', d: '现货价格显著高于期货主力价格（基差 > 0 且幅度较深），通常说明当下现货偏紧或市场对远期悲观；临近交割期货向下空间受现货支撑较强。' },
    '现货升水': { t: '现货升水（期货贴水）', d: '现货价格高于期货价格（基差 > 0），买期货相当于打折买远期现货，多头具备一定贴水修复安全垫。' },
    '期现平水': { t: '期现平水（基差接近 0）', d: '现货价格与期货主力合约价格基本持平，盘面既无明显升水透支也无明显贴水保护，后续主要由供需边际驱动。' },
    '期货深度升水': { t: '期货深度升水（现货大幅贴水）', d: '期货价格显著高于现货价格（基差明显为负），反映盘面高度乐观计价或高持仓成本，无套保盘常逢高锁定卖出交割利润。' },
    '折合实物量': { t: '注册仓单折算实物吨位', d: '郑商所等品种官方按“张”披露仓单（如棉花 1 张≈42吨、PTA 1 张=5吨、白糖 1 张=10吨），系统自动乘以交割单位换算为直观的实物吨数。' },
    '均线系统 (MA5/10/20/60)': { t: '短中长期均线排列诊断', d: 'MA5/10 反映短线成本，MA20 为月度生命线，MA60 为季度牛熊分水岭：短上长下且向上发散为多头排列，反之为空头压制。' },
    'MACD 趋势动能 (12,26,9)': { t: 'MACD 趋势与红绿柱动量', d: 'DIF 上穿 DEA 为金叉（红柱代表多头推升动能），下穿为死叉（绿柱代表空头宣泄）；零轴上方金叉属于顺势主升信号。' },
    'KDJ 随机摆动 (9,3,3)': { t: 'KDJ 短线超买超卖灵敏度', d: 'K/D > 80（或 J > 100）进入短线超买过热区，K/D < 20（或 J < 0）进入超卖区；单边强趋势中会出现钝化，最适合震荡市抓拐点。' },
    'BOLL 布林通道 (20,2)': { t: 'BOLL 波动率通道与带宽收口', d: '上轨为短线压力、下轨为支撑、中轨为 20 日均线。当带宽（Bandwidth）极度收窄时代表多空蓄势收敛，往往预示即将选择方向大变盘。' },
    'RSI 强弱 & ATR 波幅风控': { t: 'RSI14 强弱 × ATR14 波幅 × ADX 趋势度', d: 'RSI14 衡量多空力道（>50偏强）；ATR14（14日平均真实波幅）直接给出每日正常波动点数，实盘常以 1.5~2 倍 ATR 设止损避免被正常洗盘扫出；ADX≥25 代表单边趋势确立。' },
    '交易所会员排名': { t: '交易所盘后前 20 主力席位龙虎榜', d: '上期所、上期能源、大商所、郑商所等每日收盘后公布的成交量与多空持仓前 20 名期货公司席位，用于透视机构与产业主力增减仓方向。' },
    '多席位顾问团': { t: '多席位协同投研顾问团（team_advisory）', d: '面向授权账号开放的多专席协同推演能力：简单问题秒级直返，个股/期货自动由专科+红队排雷，复杂标的召唤多空对抗与终裁联席卡片。' },
    '无状态隔离墙': { t: '特权顾问无状态信息隔离墙', d: '特权客户使用多席位顾问团时，系统仅读取实时公开行情、基本面与期现库存数据，与任何内部资金账户和私有策略指令物理隔离。' },
    '@席位点名': { t: '随行 Agent @ 席位自动联想与引擎切换', d: '获批投研团队权限后，在随行输入框输入 @（或点击 @ 席位按钮）可自动弹出投委会与专席列表，底部选择器也支持在「投研团队引擎」与「单模型直连」之间随时切换。' }
  };

  function matchPrismGlossary(rawText) {
    var txt = String(rawText || '').replace(/\s+/g, ' ').trim();
    if (!txt || txt.length > 34) return null;
    if (PRISM_GLOSSARY[txt]) return PRISM_GLOSSARY[txt];
    var clean = txt
      .replace(/^[\u2713\u2715\u25ce\u2605\u2726\u23f3\ud83d\udd34\ud83d\udfe0\ud83c\udf10\u26a0\s]+/, '')
      .replace(/[：:]\s*$/, '')
      .trim();
    if (clean === 'PS(TTM)') clean = '市销率(TTM)';
    if (PRISM_GLOSSARY[clean]) return PRISM_GLOSSARY[clean];
    if (/^T0(\s|$)/.test(clean)) return PRISM_GLOSSARY['T0 顶层核弹'];
    if (/^T1(\s|$)/.test(clean)) return PRISM_GLOSSARY['T1 产业催化'];
    if (/^T2(\s|$)/.test(clean)) return PRISM_GLOSSARY['T2 常规动态'];
    if (/分位$/.test(clean) && /\d+%/.test(clean)) {
      return { t: '历史价格分位', d: '把当前价格放进过去 5 年所有交易日里排队：0% 是 5 年最低点，100% 是 5 年最高点，50% 在中位数附近。' };
    }
    if (/^同期\s*\d+%/.test(clean)) {
      return { t: '历年同期季节性分位', d: '只和过去几年“同一个月份/季节”的历史价格比高低，专门剔除季节性淡旺季干扰。' };
    }
    if (/^持仓\s*\d+%/.test(clean)) {
      return { t: '持仓拥挤分位', d: '当前全市场总持仓量在近 5 年里的排名分位。越高说明资金博弈越拥挤，波动往往更大。' };
    }
    if (/基差贴水|期货贴水/.test(clean)) {
      return { t: '期货贴水（现货 > 期货）', d: '期货价格比现货便宜，到期交割逻辑下多头往往有“贴水修复”的安全垫保护。' };
    }
    if (/基差升水|期货升水/.test(clean)) {
      return { t: '期货升水（期货 > 现货）', d: '期货价格比现货更贵，说明市场提前透支了涨价预期，追多需防现货跟不上引发回调。' };
    }
    if (/仓单去库|去库/.test(clean)) {
      return { t: '仓单去库（库存下降）', d: '交易所注册仓单持续减少，通常意味着现货提货积极或供应偏紧，对价格偏利多。' };
    }
    if (/仓单累库|累库/.test(clean)) {
      return { t: '仓单累库（库存上升）', d: '交易所注册仓单持续增加，意味着可交割货源充裕或下游承接偏弱，对价格偏压制。' };
    }
    if (/远月升水|Contango/i.test(clean)) {
      return { t: '远月升水（Contango）', d: '远期合约比近期合约贵，通常说明当下现货供应宽松、仓库充裕。' };
    }
    if (/远月贴水|Backwardation/i.test(clean)) {
      return { t: '远月贴水（Backwardation）', d: '近期合约比远期合约贵，通常说明眼下现货紧缺，买方愿意加价抢近月货。' };
    }
    if (/^财报主营与议价水位/.test(clean)) {
      return { t: '财报主营与微笑曲线议价水位', d: '直连最新定期报告主营业务构成，拆解核心产品营收占比、毛利率及环比增减（pct），判断公司在产业链微笑曲线中的定价权强弱。' };
    }
    if (/^r=-?\d+\.\d+$/.test(clean)) {
      return { t: '近 60 日收益率相关系数 (r)', d: '衡量两只股票近 60 个交易日涨跌同步程度（-1 到 +1）：r ≥ 0.5 代表强同向共振，r 越接近 0 代表仅表面概念同框而缺乏真实资金联动。' };
    }
    if (/疑似换月/.test(clean)) {
      return { t: '连续合约换月跳空提醒', d: '该品种连续序列近期因主力月份切换产生了跨月价差跳空，查看涨跌幅、均线与分位时请注意剔除换月跳空干扰。' };
    }
    if (/^机构净买/.test(clean)) {
      return { t: '机构专用席位净买入', d: '当日龙虎榜前五席位中，公募/险资/专户等『机构专用』席位买入总额大于卖出总额的净流入规模。' };
    }
    if (/^机构净卖/.test(clean)) {
      return { t: '机构专用席位净卖出', d: '当日龙虎榜前五席位中，『机构专用』席位卖出总额大于买入总额，提示机构资金逢高兑现减仓。' };
    }
    if (/多源共振/.test(clean)) {
      return { t: '多信源交叉印证去重', d: '同一突发事件被财联社、新浪、东方财富等多个独立信源同步快讯报道，系统已自动合并去重并标注共振次数。' };
    }
    return null;
  }

  var _gPop = null, _gAnchor = null, _gTimer = null;
  var _SKIP_TAGS = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, INPUT: 1, SELECT: 1, OPTION: 1, SVG: 1, CANVAS: 1, CODE: 1, PRE: 1 };

  function ensurePrismTipPop() {
    if (_gPop && _gPop.parentNode) return _gPop;
    if (!document.body) return null;
    _gPop = document.createElement('div');
    _gPop.id = 'prismTipPop';
    _gPop.setAttribute('role', 'tooltip');
    _gPop.setAttribute('aria-hidden', 'true');
    document.body.appendChild(_gPop);
    return _gPop;
  }

  function hidePrismTip() {
    if (_gPop) {
      _gPop.classList.remove('show');
      _gPop.setAttribute('aria-hidden', 'true');
    }
    _gAnchor = null;
  }

  function showPrismTip(target) {
    if (!target) return;
    var desc = target.getAttribute('data-prism-tip-d');
    if (!desc) return;
    var pop = ensurePrismTipPop();
    if (!pop) return;
    var hostDlg = target.closest ? target.closest('dialog[open]') : null;
    var mountTarget = hostDlg || document.body;
    if (pop.parentNode !== mountTarget) mountTarget.appendChild(pop);
    _gAnchor = target;
    var title = target.getAttribute('data-prism-tip-t') || target.textContent || '';
    pop.innerHTML = '<div class="prism-tip-hd">' + esc(title) + '</div><div class="prism-tip-bd">' + esc(desc) + '</div>';
    pop.style.left = '-9999px';
    pop.style.top = '-9999px';
    pop.classList.add('show');
    pop.setAttribute('aria-hidden', 'false');
    var rect = target.getBoundingClientRect();
    var pw = pop.offsetWidth || 260, ph = pop.offsetHeight || 72;
    var left = rect.left + rect.width / 2 - pw / 2;
    left = Math.max(10, Math.min((window.innerWidth || 1024) - pw - 10, left));
    var top = rect.top - ph - 8;
    if (top < 10) top = rect.bottom + 8;
    if (top + ph > (window.innerHeight || 768) - 8) top = Math.max(10, (window.innerHeight || 768) - ph - 8);
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
  }

  function annotatePrismGlossary(root) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    var nodes = root.querySelectorAll('span,th,dt,label,h2,h3,h4,em,b,strong,button,.mfs-item i');
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (!el || el.children.length > 0 || _SKIP_TAGS[el.tagName]) continue;
      if (el.id === 'prismTipPop') continue;
      if (el.hasAttribute && el.hasAttribute('data-prism-tip-static')) {
        if (!el.classList.contains('prism-tip-host')) el.classList.add('prism-tip-host');
        continue;
      }
      if (el.closest && el.closest('.msg-body,.reports-lib-md,#prismTipPop')) continue;
      var glossaryTerm = el.getAttribute('data-prism-tip-term') || el.textContent;
      var hit = matchPrismGlossary(glossaryTerm);
      if (hit) {
        if (!el.classList.contains('prism-tip-host')) el.classList.add('prism-tip-host');
        if (el.getAttribute('data-prism-tip-t') !== hit.t) {
          el.setAttribute('data-prism-tip-t', hit.t);
          el.setAttribute('data-prism-tip-d', hit.d || [hit.what, hit.why, hit.act].join(' '));
        }
      } else if (el.classList.contains('prism-tip-host')) {
        el.classList.remove('prism-tip-host');
        el.removeAttribute('data-prism-tip-t');
        el.removeAttribute('data-prism-tip-d');
      }
    }
  }

  function initPrismGlossary() {
    if (!document.body || typeof document.addEventListener !== 'function') return;
    if (window.__prismGlossaryBound) return;
    window.__prismGlossaryBound = true;
    annotatePrismGlossary(document.body);
    document.addEventListener('mouseover', function (ev) {
      var t = ev.target && ev.target.closest ? ev.target.closest('.prism-tip-host') : null;
      if (t) { if (t !== _gAnchor) showPrismTip(t); }
      else if (_gAnchor) hidePrismTip();
    });
    document.addEventListener('click', function (ev) {
      var q = ev.target && ev.target.closest ? ev.target.closest('.scan-tip-q') : null;
      if (q) {
        ev.preventDefault();
        ev.stopPropagation();
        showPrismTip(q);
        return;
      }
      if (_gAnchor && (!ev.target || !ev.target.closest || !ev.target.closest('.prism-tip-host'))) {
        hidePrismTip();
      }
    });
    document.addEventListener('mouseout', function (ev) {
      if (!_gAnchor) return;
      var rel = ev.relatedTarget;
      if (!rel || !rel.closest || rel.closest('.prism-tip-host') !== _gAnchor) hidePrismTip();
    });
    document.addEventListener('focusin', function (ev) {
      var t = ev.target && ev.target.closest ? ev.target.closest('.prism-tip-host') : null;
      if (t) showPrismTip(t);
    });
    document.addEventListener('focusout', function () { hidePrismTip(); });
    document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') hidePrismTip(); });
    window.addEventListener('scroll', hidePrismTip, true);
    if (typeof MutationObserver === 'function') {
      var mo = new MutationObserver(function () {
        if (_gTimer) return;
        _gTimer = setTimeout(function () {
          _gTimer = null;
          annotatePrismGlossary(document.body);
        }, 160);
      });
      mo.observe(document.body, { childList: true, subtree: true });
    }
  }

  window.PrismGlossary = { scan: annotatePrismGlossary, hide: hidePrismTip };

  /* ── Shared Client Image Compressor & Dedicated Zero-Pollution Bug/Suggestion Channel ── */
  function fileToCompressedDataUrl(file) {
    return new Promise(function (resolve, reject) {
      var rd = new FileReader();
      rd.onerror = reject;
      rd.onload = function () {
        var rawUrl = String(rd.result || '');
        if (typeof Image === 'undefined' || typeof document === 'undefined' || rawUrl.length < 320000) {
          resolve(rawUrl);
          return;
        }
        var img = new Image();
        img.onerror = function () { resolve(rawUrl); };
        img.onload = function () {
          try {
            var maxDim = 1600;
            var w = img.naturalWidth || img.width || 0;
            var h = img.naturalHeight || img.height || 0;
            if (!w || !h || (w <= maxDim && h <= maxDim && rawUrl.length < 1800000)) {
              resolve(rawUrl);
              return;
            }
            var scale = Math.min(1, maxDim / Math.max(w, h));
            var cw = Math.max(1, Math.round(w * scale));
            var ch = Math.max(1, Math.round(h * scale));
            var cv = document.createElement('canvas');
            cv.width = cw;
            cv.height = ch;
            var ctx = cv.getContext('2d');
            if (!ctx) { resolve(rawUrl); return; }
            ctx.drawImage(img, 0, 0, cw, ch);
            var out = cv.toDataURL('image/jpeg', 0.86);
            resolve(out && out.indexOf('data:image/') === 0 ? out : rawUrl);
          } catch (e) {
            resolve(rawUrl);
          }
        };
        img.src = rawUrl;
      };
      rd.readAsDataURL(file);
    });
  }
  window.PrismVisionUtil = { fileToCompressedDataUrl: fileToCompressedDataUrl };

  var _fbState = {
    tab: 'submit',
    category: 'bug',
    imageDataUrl: '',
    submitting: false,
    items: []
  };

  function _fbEsc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function _fbFetch(url, opts) {
    if (window.App && typeof window.App.api === 'function') {
      return window.App.api(url, opts);
    }
    opts = Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts || {});
    var method = (opts.method || 'GET').toUpperCase();
    var headers = Object.assign({ 'X-Requested-With': 'XMLHttpRequest' }, opts.headers || {});
    var fc = document.getElementById('futures-content');
    var acct = (fc && fc.getAttribute('data-account')) || '';
    if (method !== 'GET' && method !== 'HEAD' && acct) headers['X-Prism-Account'] = acct;
    opts.headers = headers;
    return fetch(url, opts);
  }

  function _fbCurrentFeature() {
    var p = (typeof location !== 'undefined' && location.pathname) || '/';
    if (p.indexOf('/futures') === 0) return 'futures';
    if (window.App) {
      var m = window.App._workbenchView ? window.App._workbenchView() : window.App._mode;
      if (['market', 'screener', 'indicators', 'reports', 'preferences', 'chat'].indexOf(m) >= 0) return m;
    }
    return 'unknown';
  }

  function _fbRecentDiagnosticsSummary() {
    if (!window.App || !window.App._diagnosticRecent) return '';
    var keys = Object.keys(window.App._diagnosticRecent || {});
    if (!keys.length) return '';
    return keys.slice(-5).map(function (k) { return k.slice(0, 140); }).join(' ; ');
  }

  function _ensureFeedbackDialog() {
    var dlg = document.getElementById('feedbackReportDialog');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'feedbackReportDialog';
    dlg.className = 'persona-dialog persona-dialog--compact fb-dialog';
    dlg.setAttribute('aria-labelledby', 'fbDialogTitle');
    dlg.innerHTML =
      '<header class="persona-dialog__hd">' +
        '<div class="persona-dialog__hd-copy">' +
          '<span class="persona-dialog__kicker">DEDICATED ISSUE & SUGGESTION CHANNEL</span>' +
          '<h2 id="fbDialogTitle">问题上报与产品建议</h2>' +
          '<p>独立直达运维治理台 · 绝不占用或污染随行 Agent 投研对话上下文</p>' +
        '</div>' +
        '<button type="button" class="copilot-icon-btn" id="fbDialogCloseBtn" aria-label="关闭">✕</button>' +
      '</header>' +
      '<div class="persona-dialog__body" id="fbDialogBody"></div>';
    document.body.appendChild(dlg);
    dlg.addEventListener('click', function (ev) { if (ev.target === dlg && dlg.open) dlg.close(); });
    var cls = dlg.querySelector('#fbDialogCloseBtn');
    if (cls) cls.onclick = function () { dlg.close(); };
    dlg.addEventListener('paste', function (ev) {
      if (_fbState.tab !== 'submit') return;
      var items = ev.clipboardData && ev.clipboardData.items;
      if (!items) return;
      for (var i = 0; i < items.length; i++) {
        if (items[i].type && items[i].type.indexOf('image/') === 0) {
          var f = items[i].getAsFile();
          if (f) {
            ev.preventDefault();
            fileToCompressedDataUrl(f).then(function (u) {
              _fbState.imageDataUrl = u;
              _renderFeedbackBody();
            }).catch(function () {});
            return;
          }
        }
      }
    });
    return dlg;
  }

  function _renderFeedbackBody() {
    var body = document.getElementById('fbDialogBody');
    if (!body) return;
    var verEl = document.getElementById('versionTag');
    var ver = (verEl && verEl.textContent) || '';
    var vp = (typeof window !== 'undefined') ? (window.innerWidth + '×' + window.innerHeight) : '';
    var pagePath = (typeof location !== 'undefined' && location.pathname) || '/';
    var modeHint = (typeof location !== 'undefined' && location.search) ? location.search.slice(0, 48) : '';
    var diagCount = (window.App && window.App._diagnosticRecent) ? Object.keys(window.App._diagnosticRecent).length : 0;

    var tabsHtml =
      '<div class="fb-top-tabs">' +
        '<button type="button" class="' + (_fbState.tab === 'submit' ? 'active' : '') + '" data-fb-tab="submit">新建上报</button>' +
        '<button type="button" class="' + (_fbState.tab === 'history' ? 'active' : '') + '" data-fb-tab="history">我的反馈记录</button>' +
      '</div>';

    if (_fbState.tab === 'history') {
      var rowsHtml = _fbState.items.length
        ? _fbState.items.map(function (it) {
            var stMap = { triaging: '待排查', pending_review: '待评审', in_progress: '处理中', needs_info: '待补充', fixed: '已修复', accepted: '已采纳', deferred: '暂缓', declined: '已关闭' };
            return '<div class="fb-hist-item">' +
              '<div class="fb-hist-top">' +
                '<span class="fb-badge ' + (it.category === 'bug' ? 'bug' : 'sug') + '">' + (it.category === 'bug' ? '异常' : '建议') + ' #' + _fbEsc(it.id) + '</span>' +
                '<strong>' + _fbEsc(it.title) + '</strong>' +
                '<span class="fb-status">' + _fbEsc(stMap[it.status] || it.status) + '</span>' +
              '</div>' +
              '<p>' + _fbEsc(it.description) + '</p>' +
              (it.public_reply ? ('<div class="fb-reply">处理回复：' + _fbEsc(it.public_reply) + '</div>') : '') +
            '</div>';
          }).join('')
        : '<div class="fb-hist-empty"><b>暂无历史反馈记录</b><span>你提交的界面异常或建议会在此展示处理状态。</span></div>';
      body.innerHTML = tabsHtml + '<div class="fb-hist-list">' + rowsHtml + '</div>';
    } else {
      var prevTitle = (document.getElementById('fbTitleInp') && document.getElementById('fbTitleInp').value) || '';
      var prevDesc = (document.getElementById('fbDescInp') && document.getElementById('fbDescInp').value) || '';
      body.innerHTML =
        tabsHtml +
        '<form id="fbSubmitForm" class="fb-form">' +
          '<div class="fb-cat-row">' +
            '<button type="button" class="' + (_fbState.category === 'bug' ? 'active is-bug' : '') + '" data-fb-cat="bug">界面异常 / Bug</button>' +
            '<button type="button" class="' + (_fbState.category === 'suggestion' ? 'active is-sug' : '') + '" data-fb-cat="suggestion">功能与体验建议</button>' +
          '</div>' +
          '<label class="persona-field"><span>问题简述</span><input id="fbTitleInp" maxlength="120" required value="' + _fbEsc(prevTitle) + '" placeholder="' + (_fbState.category === 'bug' ? '例如：移动端选股筛选栏按钮换行错位' : '例如：希望期货页支持按交易所筛选') + '"></label>' +
          '<label class="persona-field"><span>详细说明 / 复现步骤</span><textarea id="fbDescInp" rows="3" maxlength="4000" required placeholder="请简述你看到的异常现象或期望改进方式…">' + _fbEsc(prevDesc) + '</textarea></label>' +
          '<div class="fb-shot-box">' +
            (_fbState.imageDataUrl
              ? ('<div class="fb-shot-preview"><img src="' + _fbEsc(_fbState.imageDataUrl) + '" alt="问题截图"><div><strong>已附问题截图</strong><span>将随反馈加密直传运维台，不进入聊天记录</span></div><button type="button" class="fb-shot-remove" id="fbClearShotBtn">移除截图</button></div>')
              : ('<label class="fb-dropzone"><input type="file" id="fbShotInp" accept="image/png,image/jpeg,image/webp" hidden><span>在此直接按 <b>Ctrl+V / ⌘V</b> 粘贴问题截图，或<u>点击选择图片</u>（选填）</span></label>')) +
          '</div>' +
          '<div class="fb-meta-bar">自动附带诊断上下文：<code>' + _fbEsc(pagePath + modeHint) + '</code> · 版本 <code>' + _fbEsc(ver || 'current') + '</code> · 视口 <code>' + _fbEsc(vp) + '</code>' + (diagCount ? (' · 近期前端诊断 ' + diagCount + ' 条') : '') + '</div>' +
          '<div class="persona-form-footer" style="margin-top:6px;">' +
            '<span class="persona-save-hint" id="fbSubmitHint">提交后生成独立追踪单号</span>' +
            '<button type="submit" class="market-primary-btn" id="fbSubmitBtn"' + (_fbState.submitting ? ' disabled' : '') + '>' + (_fbState.submitting ? '正在提交…' : '提交至治理台') + '</button>' +
          '</div>' +
        '</form>';
    }

    body.querySelectorAll('[data-fb-tab]').forEach(function (b) {
      b.onclick = function () {
        _fbState.tab = b.getAttribute('data-fb-tab');
        if (_fbState.tab === 'history') _loadMyFeedback();
        else _renderFeedbackBody();
      };
    });
    body.querySelectorAll('[data-fb-cat]').forEach(function (b) {
      b.onclick = function () {
        _fbState.category = b.getAttribute('data-fb-cat');
        _renderFeedbackBody();
      };
    });
    var shotInp = document.getElementById('fbShotInp');
    if (shotInp) {
      shotInp.onchange = function () {
        if (shotInp.files && shotInp.files[0]) {
          fileToCompressedDataUrl(shotInp.files[0]).then(function (u) {
            _fbState.imageDataUrl = u;
            _renderFeedbackBody();
          }).catch(function () {});
        }
      };
    }
    var clrBtn = document.getElementById('fbClearShotBtn');
    if (clrBtn) {
      clrBtn.onclick = function () {
        _fbState.imageDataUrl = '';
        _renderFeedbackBody();
      };
    }
    var form = document.getElementById('fbSubmitForm');
    if (form) {
      form.onsubmit = async function (ev) {
        ev.preventDefault();
        if (_fbState.submitting) return;
        var titleVal = (document.getElementById('fbTitleInp').value || '').trim();
        var descVal = (document.getElementById('fbDescInp').value || '').trim();
        var hint = document.getElementById('fbSubmitHint');
        if (!titleVal || !descVal) return;
        var modeSuffix = (typeof location !== 'undefined' && location.search) ? ('\n[视口环境: ' + vp + ' · ' + location.pathname + location.search.slice(0, 60) + ']') : ('\n[视口环境: ' + vp + ']');
        _fbState.submitting = true;
        var btn = document.getElementById('fbSubmitBtn');
        if (btn) btn.disabled = true;
        try {
          var reqUuid = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : undefined;
          var payload = {
            category: _fbState.category,
            title: titleVal.slice(0, 120),
            description: (descVal.slice(0, 5600) + modeSuffix),
            page: (typeof location !== 'undefined' && location.pathname) || '/',
            feature: _fbCurrentFeature()
          };
          if (reqUuid) payload.request_id = reqUuid;
          var res = await _fbFetch('/api/feedback', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
          });
          var data = await res.json().catch(function () { return {}; });
          if (!res.ok || !data.feedback) {
            if (hint) hint.textContent = data.detail || data.error || '提交未成功，请检查内容后重试';
            return;
          }
          var fid = data.feedback.id;
          if (_fbState.imageDataUrl && fid) {
            await _fbFetch('/api/feedback/' + encodeURIComponent(fid) + '/attachment', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                image_data_url: _fbState.imageDataUrl,
                viewport: vp,
                diagnostics_summary: _fbRecentDiagnosticsSummary()
              })
            }).catch(function () {});
          }
          _fbState.imageDataUrl = '';
          if (window.App && App._toast) App._toast('✓ 已提交反馈 #' + fid + '（未占用对话上下文）');
          _fbState.tab = 'history';
          await _loadMyFeedback();
        } catch (err) {
          if (hint) hint.textContent = '网络请求异常，请稍后重试';
        } finally {
          _fbState.submitting = false;
          if (btn) btn.disabled = false;
        }
      };
    }
  }

  async function _loadMyFeedback() {
    try {
      var r = await _fbFetch('/api/feedback?limit=20');
      if (r.ok) {
        var d = await r.json();
        _fbState.items = Array.isArray(d.items) ? d.items : [];
      }
    } catch (e) {}
    _renderFeedbackBody();
  }

  window.PrismFeedback = {
    open: function (opts) {
      opts = opts || {};
      _fbState.tab = opts.tab || 'submit';
      if (opts.category) _fbState.category = opts.category;
      if (opts.imageDataUrl) _fbState.imageDataUrl = opts.imageDataUrl;
      var dlg = _ensureFeedbackDialog();
      if (_fbState.tab === 'history') _loadMyFeedback();
      else _renderFeedbackBody();
      if (!dlg.open) dlg.showModal();
    }
  };

  var PRISM_SHEEN_SELECTOR = [
    '.futures-tile',
    '.futures-global-tile',
    '.futures-card',
    '.futures-fund-col',
    '.futures-insight-box',
    '.market-watch-card',
    '.market-quote-card',
    '.chain-node-card',
    '.chain-comm-card',
    '.market-scan-config',
    '.market-scan-progress',
    '.market-scan-row',
    '.market-bt-card',
    '.market-tvd-card',
    '.market-scan-history-item',
    '.indicator-card',
    '.indicator-editor',
    '.mi-scan-item',
    '.radar-briefing-bar',
    '.radar-card',
    '.radar-side-card',
    '.intel-composer-card',
    '.intel-card',
    '.lhb-hero',
    '.lhb-kpi',
    '.lhb-seat-box',
    '.journal-kpi-card',
    '.journal-card',
    '.reports-lib-hero',
    '.reports-lib-card',
    '.platform-call-card',
    '.cp-starter-card',
    '.persona-arch-card',
    '.persona-tpl-card',
    '.um-kpi-card',
    '.um-model-card',
    '.pa-watch-item',
    '.market-terminal-strip',
    '.market-thermometer',
    '.market-thermometer__pills > div',
    '.market-etf-flows',
    '.market-etf-flows__quote',
    '.futures-breadth-tape',
    '.team-seat-card',
    '.qa-chip'
  ].join(', ');

  function initPrismCardSheen() {
    if (window.__prismSheenBound || typeof window.matchMedia !== 'function') return;
    if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;
    if (!document || typeof document.addEventListener !== 'function') return;
    window.__prismSheenBound = true;
    var rafId = 0, lastEv = null;
    document.addEventListener('pointermove', function (ev) {
      lastEv = ev;
      if (rafId) return;
      rafId = window.requestAnimationFrame(function () {
        rafId = 0;
        var e = lastEv;
        if (!e || !e.target || typeof e.target.closest !== 'function') return;
        var card = e.target.closest(PRISM_SHEEN_SELECTOR);
        if (!card || typeof card.getBoundingClientRect !== 'function') return;
        var rect = card.getBoundingClientRect();
        card.style.setProperty('--prism-mx', Math.round(e.clientX - rect.left) + 'px');
        card.style.setProperty('--prism-my', Math.round(e.clientY - rect.top) + 'px');
      });
    }, { passive: true });
  }

  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    window.PrismRadar.init();
    initPrismGlossary();
    initPrismCardSheen();
  } else {
    document.addEventListener('DOMContentLoaded', function () {
      window.PrismRadar.init();
      initPrismGlossary();
      initPrismCardSheen();
    });
  }
})();
