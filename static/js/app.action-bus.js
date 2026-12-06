/* Prism - Follow server-issued intents through the existing workbench views. */
(function () {
  'use strict';

  const FOLLOW_KEY = 'prism_copilot_follow';
  const EXEC_MODE_KEY = 'prism_copilot_exec_mode';
  const MANUAL_GRACE_MS = 2500;
  const GUIDED_TIMINGS = {enterMs: 260, moveMs: 820, clickMs: 280, dwellMs: 720, finishHoldMs: 950};
  const ID = /^[A-Za-z0-9_.-]{1,128}$/;
  const TICKER = /^\d{6}$/;
  const periods = new Set(['1d', '1w', '1m']);
  const stockTabs = new Set(['quote', 'screener', 'library']);
  const pulseTimers = new WeakMap();
  const pending = [];
  const requests = [];
  let followEnabled = true;
  let execMode = 'guided';
  let lastManualWorkbenchInputAt = -Infinity;
  let timings = {};
  let resumeTimer, bannerTimer, bannerFadeTimer, latest, waiting, active;

  try { followEnabled = sessionStorage.getItem(FOLLOW_KEY) !== '0'; } catch (error) {}
  try { if (localStorage.getItem(EXEC_MODE_KEY) === 'fast') execMode = 'fast'; } catch (error) {}

  const byId = id => document.getElementById(id);
  const query = selector => document.querySelector(selector);
  const mobile = () => App._isCompactViewport();
  const rail = view => view === 'futures' ? query('.icon-rail-btn[href="/futures"]') :
    query('.icon-rail-btn[data-workbench-view="' + view + '"]') || query('.icon-rail-btn[data-mode="' + view + '"]');
  const railTarget = view => () => [rail(view), byId('workbenchPageTitle')];
  const tickerChart = () => [query('.market-kline-wrap'), byId('marketPanel')];

  function indicatorCard(id) {
    return query('.indicator-card[data-indicator-id="' + id + '"]') ||
      Array.from(document.querySelectorAll('.indicator-card[data-indicator-id]'))
        .find(card => card.dataset.indicatorId === id);
  }

  const destinations = Object.freeze({
    market: params => App._showMarketWorkspace(stockTabs.has(params.tab) ? params.tab : 'quote'),
    lhb: params => App._navigateTarget({view: 'lhb', tab: params.tab}),
    radar: params => {
      App.switchMode('radar');
      if (ID.test(params.symbol || '') && window.PrismRadar) window.PrismRadar.selectEvent(params.symbol);
    },
    intel: () => App.switchMode('intel'),
    reports: params => {
      App.switchMode('reports');
      App._setResearchLibraryTab(params.tab === 'journal' ? 'journal' : 'reports');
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
    }
  });

  function navigationPlan({view, label, params}) {
    return [
      {target: railTarget(view), label, run: () => destinations[view](params)},
      {target: () => [byId(view === 'futures' ? 'marketPanel' : view + 'Panel')], label: '已就位'}
    ];
  }

  function indicatorPlan({params}, current, animated) {
    const id = params.indicator_id;
    const steps = [{
      target: railTarget('indicators'),
      label: '点击进入「指标实验室」',
      run() {
        const loading = App._showMarketWorkspace('library');
        if (App._marketWorkspaceTab === 'library') return loading || App._loadIndicators();
      }
    }];
    if (typeof id === 'string' && ID.test(id)) {
      steps.push({
        target: () => [indicatorCard(id), byId('indicatorList')],
        scroll: 'nearest',
        label: '选中指标' + (params.indicator_name ? '「' + params.indicator_name + '」' : ''),
        run() {
          if (current() && App._marketWorkspaceTab === 'library') App._openIndicatorEditor(id);
        }
      }, {
        target: () => [query('.indicator-editor'), byId('indicatorPreview'), indicatorCard(id)],
        focus: () => [query('.indicator-editor') || byId('indicatorPreview'), byId('indicatorPreview')],
        scroll: 'start',
        click: false,
        run() {
          if (animated()) return;
          const editor = query('.indicator-editor') || byId('indicatorPreview');
          editor?.scrollIntoView?.({block: 'start', inline: 'nearest', behavior: 'instant'});
        },
        label: '已展开公式与参数面板'
      });
    } else {
      steps.push({target: () => [byId('indicatorList')], label: '已打开指标实验室'});
    }
    return steps;
  }

  function scanPlan({params}, current, animated) {
    const jobId = params.job_id;
    const openJob = ID.test(jobId || '') ? () => App._openScanJob(jobId, params.candidate_label) : null;
    const firstIndicator = Array.isArray(params.indicator_ids) && params.indicator_ids[0];
    let opening;
    const steps = [{
      target: railTarget('screener'),
      label: '切换至「全市场选股」',
      run() {
        App._showMarketWorkspace('screener');
        // In fast mode, start following progress while the indicator library refreshes.
        if (!animated() && openJob && App._marketWorkspaceTab === 'screener') {
          opening = Promise.resolve(openJob());
          opening.catch(() => {});
        }
      }
    }];
    if (!openJob) {
      steps.push({
        target: () => [byId('screenerPanel')],
        label: '已打开全市场选股',
        run: () => App._marketWorkspaceTab === 'screener' ? App._loadIndicators() : undefined,
        click: false
      });
      return steps;
    }
    steps.push({
      target: () => [byId('marketScanIndicator'), query('#marketScanAdvFold > summary'), byId('screenerPanel')],
      scroll: 'nearest',
      label: '载入指标与板块筛选范围',
      async run() {
        if (App._marketWorkspaceTab !== 'screener') return;
        await App._loadIndicators();
        if (current() && App._marketWorkspaceTab === 'screener' && ID.test(firstIndicator || '')) {
          App._syncScannerIndicators(firstIndicator);
        }
      }
    }, {
      target: () => [byId('marketScanStart'), byId('screenerPanel')],
      focus: () => [byId('screenerPanel')],
      scroll: 'nearest',
      label: '查看后台扫描并实时刷新进度',
      run() {
        if (App._marketWorkspaceTab === 'screener') return opening || openJob();
      }
    });
    return steps;
  }

  function marketPlan(intent, current) {
    const {params} = intent;
    if (params.reload_watchlist === true) {
      return [{
        target: () => [rail('market'), byId('watchlist')],
        label: '打开「行情工作区 · 自选池」',
        run: () => App._showMarketWorkspace('quote')
      }, {
        target: () => [byId('watchlist')],
        label: '刷新「我的自选」列表',
        run: () => App._loadWatchlist()
      }];
    }
    const ticker = params.ticker || params.symbol;
    if (!TICKER.test(ticker || '')) return navigationPlan(intent);
    let period;
    const select = {
      target: () => [byId('marketSidebarQ'), rail('market'), byId('marketPanel')],
      label: '检索定位证券 ' + ticker,
      run() {
        if (periods.has(params.period)) App._currentPeriod = params.period;
        period = App._currentPeriod;
        return App._selectStock(ticker);
      }
    };
    if (!ID.test(params.indicator_id || '')) return [select, {target: tickerChart, label: '已打开个股 K 线图表'}];
    return [select, {
      target: tickerChart,
      label: '在 K 线主图挂载指标信号',
      async run() {
        await App._loadIndicators();
        if (current() && App._mode === 'market' && App._marketWorkspaceTab === 'quote' &&
            App._currentTicker === ticker && App._currentPeriod === period) {
          await App._applyIndicator(params.indicator_id);
        }
      }
    }];
  }

  const plans = Object.freeze({indicators: indicatorPlan, screener: scanPlan, market: marketPlan});

  function validIntent(intent) {
    return intent && intent.protocol === 'prism.ui_intent.v1' &&
      typeof intent.action_id === 'string' && /^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)+$/.test(intent.action_id) &&
      typeof intent.label === 'string' && intent.label.trim() &&
      (Object.hasOwn(plans, intent.view) || Object.hasOwn(destinations, intent.view)) &&
      intent.params && typeof intent.params === 'object' && !Array.isArray(intent.params);
  }

  function pulse(element) {
    if (!element) return;
    clearTimeout(pulseTimers.get(element));
    element.classList.add('agent-focus-pulse');
    pulseTimers.set(element, setTimeout(() => element.classList.remove('agent-focus-pulse'), 1400));
  }

  function showBanner(intent, {paused = false, status: message, controlling = false} = {}) {
    const bar = byId('copilotFollowBar');
    if (!bar || mobile()) return;
    const status = bar.querySelector('[data-follow-status]');
    const jump = bar.querySelector('[data-follow-jump]');
    const toggle = bar.querySelector('[data-follow-toggle]');
    clearTimeout(bannerTimer);
    clearTimeout(bannerFadeTimer);
    bar.classList.remove('is-fading');
    if (status) status.textContent = message || (!followEnabled ? 'Agent 已完成后台操作（跟随已暂停）' :
      (paused ? 'Agent 等待跟随：' : 'Agent 联动操作：') + intent.label);
    if (jump) jump.hidden = !paused && (followEnabled || controlling);
    if (toggle) toggle.textContent = controlling || followEnabled ? '暂停跟随' : '恢复跟随';
    bar.hidden = false;
    if (followEnabled && !paused && !controlling) {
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

  function syncExecMode() {
    const toggle = byId('copilotExecModeToggle');
    if (toggle) {
      for (const button of toggle.querySelectorAll('[data-exec-mode]')) {
        const selected = button.dataset.execMode === execMode;
        button.classList.toggle('active', selected);
        button.setAttribute('aria-pressed', String(selected));
      }
    }
    const hint = byId('copilotExecModeHint');
    if (hint) hint.textContent = execMode === 'guided' ?
      '虚拟鼠标逐步演示每次点击' : '以完成任务为目标，文末汇总全部修改';
    syncFollowMode();
  }

  function syncFollowMode() {
    const mode = byId('copilotFollowBar')?.querySelector('[data-follow-mode]');
    if (mode) mode.textContent = active?.controlling || execMode === 'guided' ? '切为极速' : '切为慢速演示';
  }

  function setExecMode(mode, {silent = false} = {}) {
    execMode = mode === 'fast' ? 'fast' : 'guided';
    try { localStorage.setItem(EXEC_MODE_KEY, execMode); } catch (error) {}
    syncExecMode();
    if (execMode === 'fast' && active?.controlling) {
      active.fast = true;
      hideControl(active);
      showBanner(active.intent);
    }
    if (!silent && App._toast) {
      App._toast(execMode === 'guided' ? '已切换为「慢速演示」：将显示虚拟鼠标与每步点击过程' :
        '已切换为「极速直达」：直接完成操作并在回复末尾列出修改清单');
    }
  }

  function setTimings(overrides) {
    timings = {};
    for (const name of Object.keys(GUIDED_TIMINGS)) {
      if (Number.isFinite(overrides?.[name]) && overrides[name] >= 0) timings[name] = overrides[name];
    }
  }

  function wait(execution, ms) {
    if (!execution.controlling || !ms) return;
    return new Promise(resolve => {
      const timer = setTimeout(finish, ms);
      function finish() {
        clearTimeout(timer);
        execution.wake = null;
        resolve();
      }
      execution.wake = finish;
    });
  }

  function hideControl(execution) {
    if (!execution.controlling) return;
    execution.controlling = false;
    execution.wake?.();
    if (execution.badgeFrame != null) window.cancelAnimationFrame(execution.badgeFrame);
    execution.badgeFrame = null;
    execution.highlight?.classList.remove('agent-step-target');
    execution.highlight = null;
    for (const [ripple, timer] of execution.ripples) {
      clearTimeout(timer);
      ripple.remove();
    }
    execution.ripples.clear();
    const stage = byId('agentCursorStage');
    if (stage) stage.hidden = true;
    byId('agentVirtualCursor')?.classList.remove('is-clicking', 'is-entering');
    byId('copilotFollowBar')?.classList.remove('is-controlling');
    query('.main')?.classList.remove('is-agent-controlling');
    syncFollowMode();
  }

  function rectFor(element) {
    if (!element || element.hidden) return null;
    const rect = element.getBoundingClientRect?.();
    return rect && rect.width > 0 && rect.height > 0 ? rect : null;
  }

  function cursorBounds() {
    const width = window.innerWidth || 1200;
    const height = window.innerHeight || 800;
    const shell = byId('copilotShell');
    const drawer = shell?.dataset?.copilotState === 'closed' ? null : rectFor(shell);
    const right = drawer ? Math.min(width - drawer.width, drawer.left) : width;
    return {height, right, enterX: drawer ? right - 24 : width * 0.68};
  }

  function moveCursor(cursor, x, y, bounds) {
    const point = {
      x: Math.max(16, Math.min(bounds.right - 24, x)),
      y: Math.max(16, Math.min(bounds.height - 24, y))
    };
    cursor?.style.setProperty?.('--cursor-x', point.x + 'px');
    cursor?.style.setProperty?.('--cursor-y', point.y + 'px');
    fitBadge(cursor, point.x, point.y, bounds);
    return point;
  }

  function fitBadge(cursor, x, y, bounds) {
    if (!cursor) return;
    const left = x - 32;
    const right = bounds.right - x - 32;
    const flipped = (x > bounds.right - 220 && left >= 32) || (right < 32 && left > right);
    cursor.classList.toggle('is-flipped-x', flipped);
    cursor.style.setProperty?.('--cursor-badge-max-width', Math.max(0, Math.min(260, flipped ? left : right)) + 'px');
    cursor.style.setProperty?.('--cursor-badge-y', Math.min(10, bounds.height - y - 32) + 'px');
  }

  function trackBadge(execution, cursor) {
    if (!cursor?.getBoundingClientRect || !window.requestAnimationFrame) return;
    const sync = () => {
      if (!execution.controlling) return;
      const rect = cursor.getBoundingClientRect();
      fitBadge(cursor, rect.left, rect.top, cursorBounds());
      execution.badgeFrame = window.requestAnimationFrame(sync);
    };
    sync();
  }

  function showControl(execution, time) {
    execution.controlling = true;
    query('.main')?.classList.add('is-agent-controlling');
    byId('copilotFollowBar')?.classList.add('is-controlling');
    const stage = byId('agentCursorStage');
    const cursor = byId('agentVirtualCursor');
    const bounds = cursorBounds();
    cursor?.classList.add('is-entering');
    cursor?.style.setProperty?.('--cursor-move-ms', time.moveMs + 'ms');
    cursor?.style.setProperty?.('--cursor-enter-ms', time.enterMs + 'ms');
    moveCursor(cursor, bounds.enterX, 180, bounds);
    if (stage) stage.hidden = false;
    syncFollowMode();
  }

  function stepLabel(execution, index, total, label) {
    const cursorLabel = byId('agentVirtualCursor')?.querySelector('[data-cursor-label]');
    if (cursorLabel) cursorLabel.textContent = 'Prism Agent · ' + label;
    showBanner(execution.intent, {
      controlling: true, status: 'Agent 正在控制工作台 (' + (index + 1) + '/' + total + ') · ' + label
    });
  }

  function rippleAt(execution, point) {
    const stage = byId('agentCursorStage');
    if (!stage) return;
    const ripple = document.createElement('div');
    ripple.classList.add('agent-click-ripple');
    ripple.style.left = point.x + 'px';
    ripple.style.top = point.y + 'px';
    stage.appendChild(ripple);
    const timer = setTimeout(() => {
      ripple.remove();
      execution.ripples.delete(ripple);
    }, 560);
    execution.ripples.set(ripple, timer);
  }

  async function animateStep(execution, step, time) {
    const targets = step.target().filter(Boolean);
    const target = targets.find(item => rectFor(item)) || targets[0];
    if (step.scroll) target?.scrollIntoView?.({block: step.scroll, inline: 'nearest', behavior: 'instant'});
    const rect = rectFor(target);
    const bounds = cursorBounds();
    const cursor = byId('agentVirtualCursor');
    const point = moveCursor(cursor,
      rect ? rect.left + rect.width / 2 : bounds.right * 0.6,
      rect ? rect.top + rect.height / 2 : bounds.height * 0.4, bounds);
    trackBadge(execution, cursor);
    execution.highlight?.classList.remove('agent-step-target');
    execution.highlight = null;
    await wait(execution, time.moveMs);
    if (execution.badgeFrame != null) window.cancelAnimationFrame(execution.badgeFrame);
    execution.badgeFrame = null;
    if (execution.controlling) fitBadge(cursor, point.x, point.y, bounds);
    if (!execution.controlling || !step.run || step.click === false) return;
    execution.highlight = target;
    target?.classList.add('agent-step-target');
    cursor?.classList.add('is-clicking');
    rippleAt(execution, point);
    await wait(execution, time.clickMs);
    cursor?.classList.remove('is-clicking');
  }

  async function perform(execution, intent) {
    const {force, mode} = execution;
    const current = () => !execution.stopped && (force || (followEnabled && !mobile()));
    if (!current()) return;
    execution.intent = latest = intent;
    const animated = () => execution.controlling;
    const plan = (plans[intent.view] || navigationPlan)(intent, current, animated);
    let completedStatus;
    let time;
    try {
      if (!execution.fast && (mode || execMode) === 'guided' && !mobile()) {
        const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
        time = {...GUIDED_TIMINGS, ...(reduced ? {moveMs: 180, dwellMs: 650} : {}), ...timings};
        showControl(execution, time);
      } else {
        showBanner(intent);
      }
      for (const [index, step] of plan.entries()) {
        if (!current()) return;
        if (animated()) {
          stepLabel(execution, index, plan.length, step.label);
          if (index === 0) {
            await wait(execution, time.enterMs);
            byId('agentVirtualCursor')?.classList.remove('is-entering');
          }
          if (animated() && current()) await animateStep(execution, step, time);
        }
        if (!current()) return;
        if (step.run) await step.run();
        if (!current()) return;
        if (index === plan.length - 1) {
          new Set((step.focus || step.target)()).forEach(pulse);
          if (!animated()) return;
          completedStatus = '✓ 已完成：' + intent.label;
          stepLabel(execution, index, plan.length, completedStatus);
          await wait(execution, time.finishHoldMs);
        } else if (animated()) {
          await wait(execution, time.dwellMs);
        }
      }
    } catch (error) {
      if (current()) App._toast?.('工作台现场暂时无法打开，请重试');
    } finally {
      if (animated()) {
        hideControl(execution);
        if (current()) showBanner(intent, {status: completedStatus});
      }
    }
  }

  function stopActive(reason) {
    if (!active || active.stopped) return;
    active.stopped = true;
    if (!active.controlling) return;
    hideControl(active);
    if (reason === 'manual' || reason === 'pause') {
      waiting = {intent: active.intent, reason};
      showWaiting();
    }
  }

  function showWaiting() {
    if (!waiting) return;
    const {intent, reason} = waiting;
    const status = reason === 'manual' ? '检测到手动操作，已暂停自动演示：' + intent.label : undefined;
    showBanner(intent, {paused: true, status});
  }

  async function run(request) {
    const execution = {...request, ripples: new Map()};
    active = execution;
    waiting = null;
    try {
      for (const intent of request.intents) {
        if (execution.stopped) break;
        await perform(execution, intent);
      }
    } finally {
      active = null;
      request.resolve?.();
      drain();
    }
  }

  function drain() {
    clearTimeout(resumeTimer);
    if (active) return;
    if (requests.length) {
      run(requests.shift());
      return;
    }
    if (!pending.length) return;
    const intent = pending[0];
    if (!followEnabled || mobile()) {
      if (waiting) showWaiting();
      else showBanner(intent, {paused: true});
      return;
    }
    const remaining = MANUAL_GRACE_MS - (Date.now() - lastManualWorkbenchInputAt);
    if (remaining > 0) {
      if (waiting) showWaiting();
      else showBanner(intent, {paused: true});
      resumeTimer = setTimeout(drain, remaining);
      return;
    }
    run({intents: [pending.shift()]});
  }

  function enqueue(intents, options) {
    if (!intents.length) return;
    if (active?.controlling) stopActive('superseded');
    return new Promise(resolve => {
      requests.push({...options, intents, resolve});
      drain();
    });
  }

  function apply(intent, {force = false, mode} = {}) {
    if (!validIntent(intent) || (!force && mobile())) return;
    return enqueue([intent], {force, mode});
  }

  function setFollowEnabled(enabled) {
    followEnabled = enabled;
    try { sessionStorage.setItem(FOLLOW_KEY, enabled ? '1' : '0'); } catch (error) {}
    window.PrismAgentSettings?.syncControls?.();
    if (!enabled) stopActive('pause');
    if (enabled && waiting?.reason === 'pause') {
      pending.unshift(waiting.intent);
      waiting = null;
    }
    const intent = pending[0] || latest;
    if (waiting) showWaiting();
    else if (intent) showBanner(intent, {paused: pending.length > 0 || !enabled});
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

  const receiptTypes = {
    write: {className: 'is-write', label: '数据修改'},
    task: {className: 'is-task', label: '后台任务'},
    navigate: {className: 'is-nav', label: '视图跳转'}
  };

  function receiptKind(intent) {
    if (intent.change_kind === 'write' || ['indicator.create', 'watchlist.add'].includes(intent.action_id)) return 'write';
    if (intent.change_kind === 'task' || intent.action_id === 'screener.scan') return 'task';
    return 'navigate';
  }

  function validReceipts(intents) {
    return Array.isArray(intents) ? intents.filter(validIntent) : [];
  }

  function renderReceipts(intents) {
    const validIntents = validReceipts(intents);
    if (!validIntents.length) return '';
    const compact = mobile();
    const kinds = validIntents.map(receiptKind);
    const writeCount = kinds.filter(kind => kind === 'write').length;
    const taskCount = kinds.filter(kind => kind === 'task').length;
    const count = '共 ' + validIntents.length + ' 步';
    const meta = writeCount ? count + ' · 含 ' + writeCount + ' 项数据修改' :
      count + '工作台联动' + (taskCount ? ' · ' + taskCount + ' 项后台任务' : '');
    const replay = compact ? '' :
      '<button type="button" class="copilot-manifest-replay" onclick="PrismActionBus.replayReceipts(this)">慢速回放 ▷</button>';
    const cta = compact ? '收起对话查看现场 ↗' : '定位查看 ↗';
    const receipts = validIntents.map((intent, index) => {
      const kind = receiptTypes[kinds[index]];
      const summary = typeof intent.summary === 'string' ? intent.summary.trim() : '';
      const tickers = intent.action_id === 'watchlist.add' && Array.isArray(intent.params.added_tickers) ?
        intent.params.added_tickers.filter(ticker => typeof ticker === 'string' && TICKER.test(ticker)) : [];
      return '<div class="copilot-action-receipt">' +
        '<span class="receipt-step">' + String(index + 1).padStart(2, '0') + '</span>' +
        '<span class="receipt-kind ' + kind.className + '">' + kind.label + '</span>' +
        '<div class="receipt-body"><span class="receipt-title" role="status">已执行：' + esc(intent.label) + '</span>' +
        (summary ? '<span class="receipt-summary">' + esc(summary) + '</span>' : '') +
        (tickers.length > 4 ? '<span class="receipt-summary">证券代码：' + tickers.join('、') + '</span>' : '') +
        '</div><button type="button" data-action-receipt="' + index +
        '" onclick="PrismActionBus.openReceipt(this)">' + cta + '</button></div>';
    }).join('');
    return '<section class="copilot-change-manifest" aria-label="本轮工作台操作与修改清单">' +
      '<div class="copilot-change-manifest__hd"><strong>本轮自动执行与修改汇总</strong>' +
      '<span class="copilot-change-manifest__meta">' + meta + '</span>' + replay + '</div>' + receipts + '</section>';
  }

  function receiptsFor(button) {
    return validReceipts(App._assistantMessageFor(button)?._actionReceipts);
  }

  function openReceipt(button) {
    const intent = receiptsFor(button)[Number(button.dataset.actionReceipt)];
    if (!intent) return;
    const compact = mobile();
    if (compact) App.closeCopilot();
    return apply(intent, {force: true, mode: compact ? 'fast' : execMode});
  }

  function replayReceipts(button) {
    if (mobile()) return;
    return enqueue(receiptsFor(button), {force: true, mode: 'guided'});
  }

  const bar = byId('copilotFollowBar');
  const followToggle = bar?.querySelector('[data-follow-toggle]');
  const jump = bar?.querySelector('[data-follow-jump]');
  const modeToggle = bar?.querySelector('[data-follow-mode]');
  if (followToggle) followToggle.onclick = () => setFollowEnabled(!active?.controlling && !followEnabled);
  if (jump) jump.onclick = () => {
    const intent = waiting?.intent || pending.shift() || latest;
    if (intent) return apply(intent, {force: true, mode: 'fast'});
  };
  if (modeToggle) modeToggle.onclick = () => setExecMode(active?.controlling || execMode === 'guided' ? 'fast' : 'guided');
  syncExecMode();

  function recordManualInput(event) {
    if (event.type === 'pointermove' && (!active?.controlling || Math.hypot(event.movementX || 0, event.movementY || 0) < 5)) return;
    const target = event.target;
    if (target?.closest && target.closest('.main, .sidebar, .icon-rail') &&
        !target.closest('#copilotPane, #copilotShell, #copilotFollowBar')) {
      lastManualWorkbenchInputAt = Date.now();
      stopActive('manual');
      if (pending.length) drain();
    }
  }

  for (const type of ['wheel', 'pointerdown', 'pointermove']) {
    document.addEventListener(type, recordManualInput, {passive: true, capture: true});
  }
  window.addEventListener('resize', () => {
    if (mobile() && active?.controlling) {
      active.fast = true;
      hideControl(active);
    }
    drain();
  });

  window.PrismActionBus = {
    get followEnabled() { return followEnabled; },
    get lastManualWorkbenchInputAt() { return lastManualWorkbenchInputAt; },
    get execMode() { return execMode; },
    get isControlling() { return Boolean(active?.controlling); },
    apply, handleIntent, openReceipt, renderReceipts, replayReceipts, setExecMode, setFollowEnabled, setTimings
  };
})();
