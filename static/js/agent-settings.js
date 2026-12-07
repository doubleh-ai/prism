/* Shared Agent presentation and settings for the equities and futures workbenches. */
(function () {
  'use strict';

  const root = document.documentElement;
  const entryKey = 'prism_agent_entry_mode';
  const execKey = 'prism_copilot_exec_mode';
  const followKey = 'prism_copilot_follow';
  const chromeKey = 'prism_presplit_chrome';
  const modules = {
    quote: '行情', futures: '期货', lhb: '龙虎榜', radar: '风向', intel: '情报',
    screener: '选股', library: '指标库', reports: '复盘'
  };
  let actions = {};
  let preSplitChrome;

  function byId(id) { return document.getElementById(id); }

  function setText(node, text) {
    if (node && node.textContent !== text) node.textContent = text;
  }

  function read(key, session = false) {
    try { return (session ? sessionStorage : localStorage).getItem(key); } catch (error) { return null; }
  }

  function defaultDockWidth() {
    return window.innerWidth >= 1120 ? Math.round(Math.min(720, Math.max(480, window.innerWidth * 0.46))) : 480;
  }

  function savedDockWidth() {
    const width = parseInt(read('prism-copilot-width') || '', 10);
    return width >= 380 && width <= 920 ? width : 0;
  }

  function maxDockDragWidth(workbench, viewportWidth) {
    let chromeWidth = 0;
    for (const el of workbench?.querySelectorAll(':scope > .icon-rail, :scope > .sidebar') ?? []) {
      chromeWidth += el.offsetWidth || 0;
    }
    return Math.min(920, Math.max(380, viewportWidth - Math.max(300, chromeWidth + 240)));
  }

  // This script runs in the head, before either workspace can paint its shell.
  if (window.innerWidth > 900) {
    root.style?.setProperty?.('--copilot-w', (savedDockWidth() || defaultDockWidth()) + 'px');
    const state = read('prism_copilot_state', true);
    if (state === 'docked' || state === 'expanded') {
      root.dataset.copilotRestore = state;
      root.classList.add('copilot-hydrating');
    }
  }

  function savedSplitChrome() {
    if (preSplitChrome) return preSplitChrome;
    try { return JSON.parse(read(chromeKey, true)); } catch (error) { return null; }
  }

  function reclaimChrome(workbench, withSidebar, hydrating = false) {
    if (!workbench || !(window.innerWidth > 900)) return;
    if (!savedSplitChrome()) {
      preSplitChrome = {
        railCollapsed: workbench.classList.contains('rail-collapsed') ||
          (hydrating && read('prism-rail-collapsed') === '1'),
        sidebarCollapsed: workbench.classList.contains('collapsed') ||
          ((!withSidebar || hydrating) && read('prism-sidebar-collapsed') === '1')
      };
      write(chromeKey, JSON.stringify(preSplitChrome), true);
    }
    workbench.classList.add('rail-collapsed');
    if (withSidebar) workbench.classList.add('collapsed');
  }

  function restoreChrome(workbench, withSidebar) {
    const saved = savedSplitChrome();
    if (!saved && !(window.innerWidth > 900)) return;
    preSplitChrome = null;
    try { sessionStorage.removeItem(chromeKey); } catch (error) {}
    if (!workbench) return;
    workbench.classList.toggle('rail-collapsed', saved?.railCollapsed ?? (read('prism-rail-collapsed') === '1'));
    if (withSidebar) {
      workbench.classList.toggle('collapsed', saved?.sidebarCollapsed ?? (read('prism-sidebar-collapsed') === '1'));
    }
  }

  function hydrateDock(workbenchId, shellId, launcherId) {
    const state = root.dataset.copilotRestore;
    if (!state) return;
    delete root.dataset.copilotRestore;
    if (!(window.innerWidth > 900)) {
      root.classList.remove('copilot-hydrating');
      return;
    }
    const workbench = byId(workbenchId);
    reclaimChrome(workbench, workbenchId === 'appShell', true);
    workbench?.classList.add('copilot-split');
    workbench?.classList.toggle('copilot-wide', state === 'expanded');
    byId(shellId)?.setAttribute('data-copilot-state', state);
    const launcher = byId(launcherId);
    if (launcher) {
      launcher.hidden = true;
      launcher.setAttribute('aria-expanded', 'true');
    }
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => root.classList.remove('copilot-hydrating')));
    return state;
  }

  function write(key, value, session = false) {
    try { (session ? sessionStorage : localStorage).setItem(key, value); } catch (error) {}
  }

  function syncButtons(container, attribute, value) {
    container?.querySelectorAll('[' + attribute + ']').forEach(button => {
      const active = button.getAttribute(attribute) === value;
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
  }

  function setEntryVariant(value, persist = true) {
    const variant = ['spotlight', 'edge', 'rail', 'topbar'].includes(value) ? value : 'spotlight';
    root.dataset.agentEntry = variant;
    if (persist) write(entryKey, variant);
    syncButtons(document, 'data-entry-variant', variant);
  }

  setEntryVariant(read(entryKey), false);
  window.addEventListener('storage', event => {
    if (event.key === entryKey) setEntryVariant(event.newValue, false);
  });

  function followEnabled() {
    return window.PrismActionBus?.followEnabled ?? (read(followKey, true) !== '0');
  }

  function syncControls() {
    const mode = window.PrismActionBus?.execMode ?? (read(execKey) === 'fast' ? 'fast' : 'guided');
    syncButtons(byId('copilotExecModeToggle'), 'data-exec-mode', mode);
    const hint = byId('copilotExecModeHint');
    if (hint) hint.textContent = mode === 'guided' ? '虚拟鼠标逐步演示每次点击' : '以完成任务为目标，文末汇总全部修改';
    const followSwitch = byId('copilotFollowSwitch');
    const following = followEnabled();
    if (followSwitch) {
      followSwitch.setAttribute('aria-checked', String(following));
      followSwitch.textContent = following ? '暂停自动跟随' : '开启自动跟随';
    }
    syncButtons(byId('copilotSettingsDialog'), 'data-agent-response',
      actions.getResponseMode?.() === 'deep' ? 'deep' : 'compact');
  }

  function syncStatus() {
    const dialog = byId('copilotSettingsDialog');
    const hub = window._prismPrivateHubSnapshot;
    const profile = actions.getProfile?.();
    const position = hub?.position_state;
    const watchCount = hub?.watchman_rules?.filter(rule => rule.enabled).length ?? 0;
    const positionText = position?.configured ? '仓位 ' + position.position_pct + '%' : '仓位待配置';
    const positionStatus = dialog?.querySelector('[data-agent-status="position"]');
    const personaStatus = dialog?.querySelector('[data-agent-status="persona"]');
    const modelStatus = dialog?.querySelector('[data-agent-status="model"]');
    setText(positionStatus, hub ? positionText + ' · ' + watchCount + ' 条启用的守望规则' : '状态待读取');
    setText(personaStatus, profile ? (profile.configured ? '画像已启用' : '画像待配置') : '状态待读取');
    setText(modelStatus, window.PrismUserModel?.settingsStatus?.() ?? '状态待读取');

    const summary = document.querySelector('.agent-header-summary');
    if (summary) {
      const text = position?.configured ? positionText : (profile?.configured ? '已定制' : '设置');
      setText(summary, '全域随行 · ' + text);
    }
  }

  function close() {
    const dialog = byId('copilotSettingsDialog');
    if (dialog?.open) dialog.close();
  }

  function open() {
    const dialog = byId('copilotSettingsDialog');
    if (!dialog) return;
    syncControls();
    syncStatus();
    if (!dialog.open) dialog.showModal();
    const body = dialog.querySelector('.agent-settings-body');
    if (body) body.scrollTop = 0;
    window.PrismUserModel?.refresh?.().then(syncStatus);
  }

  function preview(closeCopilot) {
    close();
    closeCopilot?.();
    const selector = '#copilotLauncher, #futuresCopilotLauncher, #railAgentBtn, #futuresRailAgentBtn, ' +
      '#topbarAgentBtn, #futuresTopbarAgentBtn';
    for (const trigger of document.querySelectorAll(selector)) {
      if (trigger.hidden || (typeof trigger.getClientRects === 'function' && !trigger.getClientRects().length)) continue;
      trigger.focus({preventScroll: true});
      break;
    }
  }

  function onSettingsClick(event) {
    const dialog = event.currentTarget;
    if (event.target === dialog) {
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
      return;
    }
    const button = event.target.closest('button');
    if (!button) return;
    const {entryVariant, execMode, agentResponse, agentSettingsAction} = button.dataset;
    if (entryVariant) setEntryVariant(entryVariant);
    if (execMode) {
      if (window.PrismActionBus) window.PrismActionBus.setExecMode(execMode);
      else write(execKey, execMode);
    }
    if (agentResponse) actions.setResponseMode?.(agentResponse);
    if (agentSettingsAction === 'follow') {
      const enabled = !followEnabled();
      if (window.PrismActionBus) window.PrismActionBus.setFollowEnabled(enabled);
      else write(followKey, enabled ? '1' : '0', true);
    }
    syncControls();
    switch (agentSettingsAction) {
      case 'close': close(); break;
      case 'preview': preview(actions.closeCopilot); break;
      case 'position': close(); window.PrismPrivateAgent?.open('position'); break;
      case 'persona': close(); actions.openPersona?.(); break;
      case 'model': close(); window.PrismUserModel?.open(); break;
    }
  }

  function configure(callbacks) {
    actions = callbacks;
    byId('copilotSettingsDialog')?.addEventListener('click', onSettingsClick);
    syncButtons(document, 'data-entry-variant', root.dataset.agentEntry);
    syncControls();
    syncStatus();
  }

  function updateEntry({module, open: isOpen, topbar, rail, label, modTag, hint}) {
    const name = modules[module] || modules.quote;
    setText(label, '随行 Agent · 已联动' + name);
    setText(modTag, '已联动：' + name);
    setText(hint, '当前已同步「' + name + '」盘面上下文，点击提问或让 Agent 代操作工作台…');
    for (const button of [topbar, rail]) {
      if (!button) continue;
      if (button.classList.contains('is-active') !== isOpen) button.classList.toggle('is-active', isOpen);
      if (button.getAttribute?.('aria-expanded') !== String(isOpen)) button.setAttribute('aria-expanded', String(isOpen));
    }
  }

  function welcomeMarkup(module, visibleModules) {
    const pills = visibleModules.map(id =>
      '<button type="button" class="cp-module-pill' + (id === module ? ' is-current' : '') + '" data-agent-module="' + id + '"' +
      (id === module ? ' aria-current="true"' : '') + '>' + modules[id] + '</button>').join('');
    return '<section class="cp-cross-module-card" aria-label="跨模块随行">' +
      '<strong>跨模块全域随行 · 同一会话不断线</strong><nav class="cp-module-pills" aria-label="联动工作区">' + pills + '</nav>' +
      '<p>切换左侧任意工作区会自动同步当前盘面数据，并可让 Agent 直接代建指标、启动选股或定位图表。</p></section>';
  }

  function bindWelcome(container, navigate) {
    const card = container.querySelector?.('.cp-cross-module-card');
    card?.addEventListener?.('click', event => {
      const button = event.target.closest('[data-agent-module]');
      if (button && !button.classList.contains('is-current')) navigate?.(button.dataset.agentModule);
    });
  }

  function displayText(value) {
    return window.redactSourceText ? window.redactSourceText(value) : String(value ?? '');
  }

  function escapeText(value) {
    return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function starterMarkup(starters, attribute) {
    return starters.map((starter, index) =>
      '<button type="button" class="cp-starter-card" ' + attribute + '="' + index + '">' +
      '<div class="cp-starter-card__body"><strong>' + escapeText(displayText(starter.title)) +
      '</strong><span>' + escapeText(displayText(starter.sub)) + '</span></div>' +
      '<i class="cp-starter-card__arr" aria-hidden="true">→</i></button>').join('');
  }

  function bindStarters(container, attribute, onStarter) {
    container.querySelectorAll?.('[' + attribute + ']').forEach((button, index) => {
      button.onclick = () => onStarter(index);
    });
  }

  function capabilityErrorMarkup(error) {
    if (!error) return '';
    return '<div class="cp-welcome__err" role="status"><span>' + escapeText(error) + '</span>' +
      ' <button type="button" class="workbench-inline-retry" data-workbench-retry="capabilities">重试</button></div>';
  }

  function renderWelcome(list, {
    module, description, starterLabel, starters, starterAttribute, onStarter, navigate,
    canNavigate = () => true, className = 'cp-welcome', capabilityError = ''
  }) {
    const visibleModules = Object.keys(modules).filter(id => id === module || canNavigate(id));
    const contextText = '已感知视口 · ' + displayText(description);
    const starterKey = starters.map(starter => starter.title + '\u0001' + starter.sub).join('\u0002');
    const errorText = displayText(capabilityError);
    const first = list.firstElementChild;
    const existing = first?.classList?.contains?.('cp-welcome') ? first : null;
    const card = existing?.querySelector?.('.cp-cross-module-card');
    const context = existing?.querySelector?.('.cp-welcome__ctx span');
    const starterList = existing?.querySelector?.('.cp-starter-list');
    if (!existing?.dataset || !card?.querySelectorAll || !context || !starterList || list.querySelector?.('.msg')) {
      list.innerHTML = '<div class="' + className + '">' + welcomeMarkup(module, visibleModules) +
        '<div class="cp-welcome__ctx"><i class="status-dot live"></i><span>' + escapeText(contextText) + '</span></div>' +
        '<div class="cp-welcome__sec-lbl">' + starterLabel + '</div>' +
        '<div class="cp-starter-list">' + starterMarkup(starters, starterAttribute) + '</div>' +
        capabilityErrorMarkup(errorText) + '</div>';
      if (list.firstElementChild?.dataset) list.firstElementChild.dataset.starterKey = starterKey;
      bindWelcome(list, navigate);
      bindStarters(list, starterAttribute, onStarter);
      return;
    }

    const pills = Array.from(card.querySelectorAll('.cp-module-pill'));
    if (pills.length !== visibleModules.length || pills.some((pill, index) => pill.dataset.agentModule !== visibleModules[index])) {
      card.insertAdjacentHTML('afterend', welcomeMarkup(module, visibleModules));
      card.remove();
      bindWelcome(existing, navigate);
    } else {
      for (const pill of pills) {
        const active = pill.dataset.agentModule === module;
        if (pill.classList.contains('is-current') !== active) pill.classList.toggle('is-current', active);
        if (active && pill.getAttribute('aria-current') !== 'true') pill.setAttribute('aria-current', 'true');
        if (!active && pill.hasAttribute('aria-current')) pill.removeAttribute('aria-current');
      }
    }

    setText(context, contextText);

    if (existing.dataset.starterKey !== starterKey) {
      starterList.innerHTML = starterMarkup(starters, starterAttribute);
      bindStarters(starterList, starterAttribute, onStarter);
      existing.dataset.starterKey = starterKey;
    }

    const error = existing.querySelector('.cp-welcome__err');
    if (!error && errorText) existing.insertAdjacentHTML('beforeend', capabilityErrorMarkup(errorText));
    else if (error && !errorText) error.remove();
    else if (error) setText(error.querySelector('span'), errorText);
  }

  window.PrismAgentSettings = {
    configure, defaultDockWidth, hydrateDock, maxDockDragWidth, open, reclaimChrome, renderWelcome,
    restoreChrome, savedDockWidth, syncControls, syncStatus, updateEntry
  };
})();
