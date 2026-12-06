/* Shared Agent presentation and settings for the equities and futures workbenches. */
(function () {
  'use strict';

  const root = document.documentElement;
  const entryKey = 'prism_agent_entry_variant';
  const headerKey = 'prism_agent_header_variant';
  const execKey = 'prism_copilot_exec_mode';
  const followKey = 'prism_copilot_follow';
  const welcomeKey = 'prism_agent_scheme_picker_dismissed';
  const modules = {
    quote: '行情', futures: '期货', lhb: '龙虎榜', radar: '风向', intel: '情报',
    screener: '选股', library: '指标库', reports: '复盘'
  };
  let actions = {};

  function byId(id) { return document.getElementById(id); }

  function read(key, session = false) {
    try { return (session ? sessionStorage : localStorage).getItem(key); } catch (error) { return null; }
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
    const variant = value === 'spotlight' || value === 'rail' ? value : 'edge';
    root.dataset.agentEntry = variant;
    if (persist) write(entryKey, variant);
    syncButtons(document, 'data-entry-variant', variant);
  }

  function setHeaderVariant(value, persist = true) {
    const variant = value === 'hybrid' ? value : 'unified';
    root.dataset.agentHeader = variant;
    if (persist) write(headerKey, variant);
    syncButtons(document, 'data-header-variant', variant);
  }

  setEntryVariant(read(entryKey), false);
  setHeaderVariant(read(headerKey), false);
  window.addEventListener('storage', event => {
    if (event.key === entryKey) setEntryVariant(event.newValue, false);
    if (event.key === headerKey) setHeaderVariant(event.newValue, false);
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
    if (positionStatus) positionStatus.textContent = hub ? positionText + ' · ' + watchCount + ' 条启用的守望规则' : '状态待读取';
    if (personaStatus) personaStatus.textContent = profile ? (profile.configured ? '画像已启用' : '画像待配置') : '状态待读取';
    if (modelStatus) modelStatus.textContent = window.PrismUserModel?.settingsStatus?.() ?? '状态待读取';

    const summary = document.querySelector('.agent-header-summary');
    if (summary) {
      const text = position?.configured ? positionText : (profile?.configured ? '已定制' : '设置');
      summary.textContent = '全域随行 · ' + text;
    }
  }

  function close() {
    const dialog = byId('copilotSettingsDialog');
    if (dialog?.open) dialog.close();
  }

  function open({schemes = false} = {}) {
    const dialog = byId('copilotSettingsDialog');
    if (!dialog) return;
    syncControls();
    syncStatus();
    if (!dialog.open) dialog.showModal();
    const body = dialog.querySelector('.agent-settings-body');
    if (body) body.scrollTop = 0;
    if (schemes) {
      byId('agentSettingsSchemes')?.scrollIntoView({block: 'start'});
      dialog.querySelector('[data-entry-variant="' + root.dataset.agentEntry + '"]')?.focus({preventScroll: true});
    }
    window.PrismUserModel?.refresh?.().then(syncStatus);
  }

  function preview(closeCopilot) {
    close();
    closeCopilot?.();
    document.querySelector('.topbar-agent-pill')?.focus({preventScroll: true});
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
    const {entryVariant, headerVariant, execMode, agentResponse, agentSettingsAction} = button.dataset;
    if (entryVariant) setEntryVariant(entryVariant);
    if (headerVariant) setHeaderVariant(headerVariant);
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
    syncButtons(document, 'data-header-variant', root.dataset.agentHeader);
    syncControls();
    syncStatus();
  }

  function updateEntry({module, open: isOpen, topbar, rail, label, hint}) {
    const name = modules[module] || modules.quote;
    if (label) label.textContent = '随行 Agent · 已联动' + name;
    if (hint) hint.textContent = '跨全模块随行 Agent · 当前已接入「' + name + '」，点击提问或代操作工作台…';
    for (const button of [topbar, rail]) {
      if (!button) continue;
      button.classList.toggle('is-active', isOpen);
      button.setAttribute('aria-expanded', String(isOpen));
    }
  }

  function welcomeMarkup(module, {canNavigate = () => true} = {}) {
    const pills = Object.entries(modules).filter(([id]) => id === module || canNavigate(id)).map(([id, label]) =>
      '<button type="button" class="cp-module-pill' + (id === module ? ' is-current' : '') + '" data-agent-module="' + id + '"' +
      (id === module ? ' aria-current="true"' : '') + '>' + label + '</button>').join('');
    const options = [['edge', '方案一', '右侧分屏拉手'], ['spotlight', '方案二', '底部居中唤起岛'], ['rail', '方案三', '左栏置顶席位']];
    const picker = read(welcomeKey, true) === '1' ? '' :
      '<div class="cp-entry-picker" role="group" aria-label="体验入口方案"><span>体验入口方案</span>' +
      options.map(([id, label, title]) => '<button type="button" class="cp-entry-option' +
        (root.dataset.agentEntry === id ? ' active' : '') + '" title="' + title + '" data-entry-variant="' + id +
        '" aria-pressed="' + (root.dataset.agentEntry === id) + '">' + label + '</button>').join('') +
      '<button type="button" class="cp-entry-preview" data-agent-welcome-action="preview" aria-label="收起面板查看入口效果">查看 ↗</button>' +
      '<button type="button" class="copilot-icon-btn" data-agent-welcome-action="dismiss" aria-label="隐藏体验入口方案">✕</button></div>';
    return '<section class="cp-cross-module-card" aria-label="跨模块随行">' +
      '<strong>跨模块全域随行 · 同一会话不断线</strong><nav class="cp-module-pills" aria-label="联动工作区">' + pills + '</nav>' +
      '<p>切换左侧任意工作区会自动同步当前盘面数据，并可让 Agent 直接代建指标、启动选股或定位图表。</p>' + picker + '</section>';
  }

  function bindWelcome(container, {navigate, closeCopilot}) {
    const card = container?.querySelector('.cp-cross-module-card');
    card?.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      const {agentModule, entryVariant, agentWelcomeAction} = button.dataset;
      if (agentModule && !button.classList.contains('is-current')) navigate?.(agentModule);
      if (entryVariant) setEntryVariant(entryVariant);
      if (agentWelcomeAction === 'preview') preview(closeCopilot);
      if (agentWelcomeAction === 'dismiss') {
        write(welcomeKey, '1', true);
        button.closest('.cp-entry-picker').remove();
        card.querySelector('.is-current')?.focus({preventScroll: true});
      }
    });
  }

  window.PrismAgentSettings = {
    configure, open, updateEntry, welcomeMarkup, bindWelcome, syncControls, syncStatus
  };
})();
