/* Prism - Apply server-issued workbench intents through the existing views. */
(function () {
  'use strict';

  const FOLLOW_KEY = 'prism_copilot_follow';
  const MANUAL_GRACE_MS = 2500;
  const ID = /^[A-Za-z0-9_.-]{1,128}$/;
  const TICKER = /^\d{6}$/;
  const periods = new Set(['1d', '1w', '1m']);
  const stockTabs = new Set(['quote', 'screener', 'library']);
  const pulseTimers = new WeakMap();
  const pending = [];
  let followEnabled = true;
  let lastManualWorkbenchInputAt = -Infinity;
  let resumeTimer, bannerTimer, bannerFadeTimer, latest, applying = false;

  try { followEnabled = sessionStorage.getItem(FOLLOW_KEY) !== '0'; } catch (error) {}

  const byId = id => document.getElementById(id);
  const mobile = () => App._isCompactViewport();

  const handlers = Object.freeze({
    indicators: async (params, current) => {
      const loading = App._showMarketWorkspace('library');
      if (App._marketWorkspaceTab !== 'library') return [];
      await (loading || App._loadIndicators());
      const indicatorId = params.indicator_id;
      if (!ID.test(indicatorId || '') || !current() || App._marketWorkspaceTab !== 'library') return [];
      App._openIndicatorEditor(indicatorId);
      const card = Array.from(document.querySelectorAll('.indicator-card[data-indicator-id]'))
        .find(item => item.dataset.indicatorId === indicatorId);
      return [card, byId('indicatorPreview')];
    },
    screener: async (params, current) => {
      App._showMarketWorkspace('screener');
      if (App._marketWorkspaceTab !== 'screener') return [];
      const jobId = params.job_id;
      // Start the existing progress poll before refreshing the indicator library.
      const opening = ID.test(jobId || '') ? App._openScanJob(jobId, params.candidate_label) : null;
      await App._loadIndicators();
      const firstIndicator = Array.isArray(params.indicator_ids) && params.indicator_ids[0];
      if (current() && App._marketWorkspaceTab === 'screener' && ID.test(firstIndicator || '')) {
        App._syncScannerIndicators(firstIndicator);
      }
      await opening;
      return [byId('screenerPanel')];
    },
    market: async (params, current) => {
      if (params.reload_watchlist === true) {
        App._showMarketWorkspace('quote');
        await App._loadWatchlist();
        return [byId('watchlist')];
      }
      const ticker = params.ticker || params.symbol;
      if (!TICKER.test(ticker || '')) {
        App._showMarketWorkspace(stockTabs.has(params.tab) ? params.tab : 'quote');
        return [byId('marketPanel')];
      }
      if (periods.has(params.period)) App._currentPeriod = params.period;
      const period = App._currentPeriod;
      await App._selectStock(ticker);
      if (ID.test(params.indicator_id || '')) {
        await App._loadIndicators();
        if (current() && App._mode === 'market' && App._marketWorkspaceTab === 'quote' &&
            App._currentTicker === ticker && App._currentPeriod === period) {
          await App._applyIndicator(params.indicator_id);
        }
      }
      return [document.querySelector('.market-kline-wrap')];
    },
    lhb: async params => {
      await App._navigateTarget({view: 'lhb', tab: params.tab});
      return [byId('lhbPanel')];
    },
    radar: async params => {
      App.switchMode('radar');
      if (ID.test(params.symbol || '') && window.PrismRadar) window.PrismRadar.selectEvent(params.symbol);
      return [byId('radarPanel')];
    },
    intel: () => {
      App.switchMode('intel');
      return [byId('intelPanel')];
    },
    reports: params => {
      App.switchMode('reports');
      App._setResearchLibraryTab(params.tab === 'journal' ? 'journal' : 'reports');
      return [byId('reportsPanel')];
    },
    futures: params => {
      const symbol = typeof params.symbol === 'string' ? params.symbol.toUpperCase() : '';
      const global = symbol.startsWith('HF_') || params.tab === 'global';
      const code = symbol.replace(/^HF_/, '');
      if (global && /^[A-Z0-9]{1,12}$/.test(code) && window.PrismRadar) {
        window.PrismRadar.openTapeTarget('global_futures', code);
      } else {
        App.switchMode('futures', symbol);
      }
      return [];
    }
  });

  function validIntent(intent) {
    return intent && intent.protocol === 'prism.ui_intent.v1' &&
      typeof intent.action_id === 'string' && /^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)+$/.test(intent.action_id) &&
      typeof intent.label === 'string' && intent.label.trim() &&
      Object.hasOwn(handlers, intent.view) && intent.params &&
      typeof intent.params === 'object' && !Array.isArray(intent.params);
  }

  function pulse(element) {
    if (!element) return;
    clearTimeout(pulseTimers.get(element));
    element.classList.add('agent-focus-pulse');
    pulseTimers.set(element, setTimeout(() => element.classList.remove('agent-focus-pulse'), 1400));
  }

  function showBanner(intent, waiting = false) {
    const bar = byId('copilotFollowBar');
    if (!bar || mobile()) return;
    const status = bar.querySelector('[data-follow-status]');
    const jump = bar.querySelector('[data-follow-jump]');
    const toggle = bar.querySelector('[data-follow-toggle]');
    clearTimeout(bannerTimer);
    clearTimeout(bannerFadeTimer);
    bar.classList.remove('is-fading');
    status.textContent = !followEnabled ? 'Agent 已完成后台操作（跟随已暂停）' :
      (waiting ? 'Agent 等待跟随：' : 'Agent 联动操作：') + intent.label;
    jump.hidden = followEnabled && !waiting;
    toggle.textContent = followEnabled ? '暂停跟随' : '恢复跟随';
    bar.hidden = false;
    if (followEnabled && !waiting) {
      const hideWhenIdle = () => {
        if (bar.matches && bar.matches(':hover, :focus-within')) {
          bannerTimer = setTimeout(hideWhenIdle, 6000);
          return;
        }
        bar.classList.add('is-fading');
        bannerFadeTimer = setTimeout(() => { bar.hidden = true; }, 180);
      };
      bannerTimer = setTimeout(hideWhenIdle, 6000);
    }
  }

  async function apply(intent, {force = false} = {}) {
    if (!validIntent(intent) || (!force && mobile())) return;
    const manualInputAt = lastManualWorkbenchInputAt;
    const current = () => manualInputAt === lastManualWorkbenchInputAt && (force || (followEnabled && !mobile()));
    latest = intent;
    showBanner(intent);
    try {
      const elements = await handlers[intent.view](intent.params, current);
      if (current()) elements.forEach(pulse);
    } catch (error) {
      if (App._toast) App._toast('工作台现场暂时无法打开，请重试');
    }
  }

  function drain() {
    clearTimeout(resumeTimer);
    if (applying || !pending.length) return;
    const intent = pending[0];
    if (!followEnabled || mobile()) {
      showBanner(intent, true);
      return;
    }
    const remaining = MANUAL_GRACE_MS - (Date.now() - lastManualWorkbenchInputAt);
    if (remaining > 0) {
      showBanner(intent, true);
      resumeTimer = setTimeout(drain, remaining);
      return;
    }
    pending.shift();
    run(intent);
  }

  async function run(intent, options) {
    applying = true;
    try { await apply(intent, options); }
    finally { applying = false; drain(); }
  }

  function setFollowEnabled(enabled) {
    followEnabled = enabled;
    try { sessionStorage.setItem(FOLLOW_KEY, enabled ? '1' : '0'); } catch (error) {}
    const intent = pending[0] || latest;
    if (intent) showBanner(intent, pending.length > 0);
    drain();
  }

  function handleIntent(intent, {defer = false} = {}) {
    if (!validIntent(intent)) return null;
    if (!defer && !mobile()) {
      pending.push(intent);
      drain();
    }
    return intent;
  }

  function renderReceipts(intents) {
    const cta = mobile() ? '收起对话查看现场 ↗' : '查看工作台现场 ↗';
    return (intents || []).filter(validIntent).map((intent, index) => '<div class="copilot-action-receipt">' +
      '<span role="status">已执行：' + esc(intent.label) + '</span>' +
      '<button type="button" data-action-receipt="' + index + '" onclick="PrismActionBus.openReceipt(this)">' +
      cta + '</button></div>').join('');
  }

  function openReceipt(button) {
    const message = App._assistantMessageFor(button);
    const intent = message && message._actionReceipts && message._actionReceipts[Number(button.dataset.actionReceipt)];
    if (!validIntent(intent)) return;
    if (mobile()) App.closeCopilot();
    return apply(intent, {force: true});
  }

  const bar = byId('copilotFollowBar');
  if (bar) {
    bar.querySelector('[data-follow-toggle]').onclick = () => setFollowEnabled(!followEnabled);
    bar.querySelector('[data-follow-jump]').onclick = () => {
      if (!applying) {
        const intent = pending.shift() || latest;
        if (intent) run(intent, {force: true});
      }
    };
  }

  function recordManualInput(event) {
    const target = event.target;
    if (target && target.closest && target.closest('.main, .sidebar, .icon-rail') &&
        !target.closest('#copilotPane, #copilotShell, #copilotFollowBar')) {
      lastManualWorkbenchInputAt = Date.now();
      if (pending.length) drain();
    }
  }
  document.addEventListener('wheel', recordManualInput, {passive: true, capture: true});
  document.addEventListener('pointerdown', recordManualInput, {passive: true, capture: true});
  window.addEventListener('resize', drain);

  window.PrismActionBus = {
    get followEnabled() { return followEnabled; },
    get lastManualWorkbenchInputAt() { return lastManualWorkbenchInputAt; },
    apply, handleIntent, openReceipt, renderReceipts
  };
})();
