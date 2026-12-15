/* Prism V3.1 — Unified Shell Chrome, Resizable Copilot, Zen Reader & Inline Persona Modal for /futures */
(function () {
  'use strict';

  var AUTO_WIDE_COPILOT_W = 700;
  var MIN_COPILOT_W = 380;
  var WORKSPACE_PATHS = {
    quote: '/prism?mode=market',
    lhb: '/prism?mode=lhb',
    radar: '/prism?mode=radar',
    intel: '/prism?mode=intel',
    screener: '/prism?mode=screener',
    library: '/prism?mode=indicators',
    reports: '/prism?mode=reports&tab=journal'
  };
  var WORKSPACE_FEATURES = { screener: 'quant_screener', library: 'indicator_lab' };

  var _shared = (typeof window !== 'undefined' && window.PrismCopilotShared) || {};
  var PRESET_NEGATIVE_RULES = _shared.PRESET_NEGATIVE_RULES || [
    '排除 ST 与退市整理风险标的',
    '回避近5年 >85% 分位的单边追高',
    '日成交额低于 2 亿元不参与',
    '回避缺少现金流兑现的纯概念题材',
    '触及预设止损失效位无条件离场，不逆势补仓'
  ];

  var PERSONA_TEMPLATES = _shared.PERSONA_TEMPLATES || [];

  var desktopViewport = window.innerWidth > 900;
  var suspendedDesktopState = null;
  var resizeFrame = null;
  var copilotFocusTimer;

  var state = {
    account: '',
    openState: 'closed',
    split: true,
    userWidth: window.PrismAgentSettings?.savedDockWidth?.() ?? 0,
    autoWidened: false,
    convId: '',
    restoringConv: null,
    model: '',
    models: [],
    persona: null,
    features: {},
    responseMode: 'compact',
    selectedArchetype: 'cycle',
    selectedNegativeRules: [],
    streaming: false,
    abortCtrl: null,
    replayingRun: null,
    lastQuestion: '',
    pendingImageDataUrl: '',
    pendingImageMeta: '',
    welcomeStarters: [],
    pageContext: { surface: 'futures_radar', summary: '期货极值与对账雷达' }
  };

  if (typeof window.addEventListener === 'function') {
    var detachFuturesStream = function () { state.abortCtrl?.abort(); };
    window.addEventListener('pagehide', detachFuturesStream);
    window.addEventListener('beforeunload', detachFuturesStream);
  }

  function esc(str) {
    if (_shared.esc) return _shared.esc(str);
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function setCssVar(name, val) {
    if (_shared.setCssVar) { _shared.setCssVar(name, val); return; }
    var root = document.documentElement;
    if (root && root.style && typeof root.style.setProperty === 'function') {
      root.style.setProperty(name, val);
    }
  }

  function syncDefaultDockWidth() {
    if (!state.userWidth && !state.autoWidened) {
      setCssVar('--copilot-w', window.PrismAgentSettings.defaultDockWidth() + 'px');
    }
  }

  function renderSimpleMarkdown(raw) {
    if (_shared.renderSimpleMarkdown) return _shared.renderSimpleMarkdown(raw);
    return '<p>' + esc(raw).replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>') + '</p>';
  }

  function api(url, opts) {
    opts = Object.assign({ credentials: 'same-origin', cache: 'no-store' }, opts || {});
    var method = (opts.method || 'GET').toUpperCase();
    var headers = Object.assign({ 'X-Requested-With': 'XMLHttpRequest' }, opts.headers || {});
    if (method !== 'GET' && method !== 'HEAD' && state.account) {
      headers['X-Prism-Account'] = state.account;
    }
    opts.headers = headers;
    return fetch(url, opts);
  }

  function syncFuturesSpeedMode() {
    var wrap = document.getElementById('futuresSpeedToggle');
    if (!wrap) return;
    wrap.querySelectorAll('[data-fcp-speed]').forEach(function (b) {
      var selected = b.getAttribute('data-fcp-speed') === state.responseMode;
      b.classList.toggle('active', selected);
      b.setAttribute('aria-pressed', String(selected));
    });
  }

  function setFuturesSpeedMode(mode) {
    state.responseMode = mode === 'deep' ? 'deep' : 'compact';
    try { localStorage.setItem('prism-copilot-mode', state.responseMode); } catch (e) {}
    syncFuturesSpeedMode();
  }

  function syncEntry() {
    window.PrismAgentSettings.updateEntry({
      module: 'futures',
      open: state.openState !== 'closed',
      topbar: document.getElementById('futuresTopbarAgentBtn'),
      rail: document.getElementById('futuresRailAgentBtn'),
      label: document.getElementById('futuresTopbarAgentText'),
      modTag: document.getElementById('futuresCopilotModTag'),
      hint: document.getElementById('futuresCopilotLauncherSubHint')
    });
  }

  function syncBodyLayout() {
    var shell = document.getElementById('futuresCopilotShell');
    var launcher = document.getElementById('futuresCopilotLauncher');
    var fShell = document.getElementById('futuresShell');
    if (!shell || !launcher) return;
    var open = state.openState !== 'closed';
    shell.setAttribute('data-copilot-state', state.openState);
    launcher.hidden = open;
    launcher.setAttribute('aria-expanded', String(open));
    syncEntry();
    var splitOn = open && state.split && window.innerWidth > 900;
    var wide = splitOn && state.openState === 'expanded';
    document.body.classList.toggle('copilot-split', splitOn);
    document.body.classList.toggle('copilot-wide', wide);
    if (fShell) {
      if (splitOn !== fShell.classList.contains('copilot-split')) {
        if (splitOn) window.PrismAgentSettings.reclaimChrome(fShell, false);
        else window.PrismAgentSettings.restoreChrome(fShell, false);
      }
      fShell.classList.toggle('copilot-split', splitOn);
      fShell.classList.toggle('copilot-wide', wide);
    }
    syncRailToggle();
  }

  function persistCopilotState() {
    try {
      sessionStorage.setItem('prism_copilot_state', state.openState);
    } catch (e) {}
  }

  function canNavigate(module) {
    var feature = WORKSPACE_FEATURES[module];
    return !feature || !!state.features[feature];
  }

  function navigateWorkspace(module) {
    var path = WORKSPACE_PATHS[module];
    if (!path || !canNavigate(module)) return;
    if (state.openState === 'closed') openCopilot('docked');
    window.location.assign(path);
  }

  function maybeAutoWiden(accText) {
    if (state.openState !== 'docked' || state.userWidth > 0 || state.autoWidened) return;
    if (accText.length > 560 || accText.indexOf('| ---') >= 0 || accText.indexOf('|---') >= 0) {
      var vw = window.innerWidth || 1440;
      var targetW = Math.min(AUTO_WIDE_COPILOT_W, vw - 280);
      if (targetW <= window.PrismAgentSettings.defaultDockWidth()) return;
      state.autoWidened = true;
      setCssVar('--copilot-w', targetW + 'px');
    }
  }

  function buildFuturesStarters(ctx) {
    if (ctx.symbol) {
      var nm = (ctx.name ? ctx.name + '（' + ctx.symbol + '）' : ctx.symbol);
      return [
        {
          title: '推演 ' + nm + ' 多空情景与失效位',
          sub: '结合近 5 年分位、期现基差、社会库存与我的风控纪律给出倾向',
          prompt: '请结合我的投研画像、私人仓位底牌与风控上限，核查 ' + nm + ' 当前分位、基差结构与库存变化，先给核心结论，再列出多空情景与明确失效条件。',
          mode: 'deep'
        },
        {
          title: '反方挑刺与压力测试',
          sub: '排查最容易忽视的基差背离、仓单异动或换月挤压风险',
          prompt: '请对 ' + nm + ' 做反方压力测试：找出当前逻辑下最容易被忽视的库存、基差或换月反证与证伪观察位。',
          mode: 'compact'
        },
        {
          title: '期股产业链利润传导',
          sub: '评估当前商品价格与盘面利润向 A 股上下游龙头的传导节奏',
          prompt: '请简明分析 ' + nm + ' 当前价格分位与盘面利润向 A 股上下游龙头的顺价或挤压影响。',
          mode: 'compact'
        }
      ];
    }
    return [
      {
        title: '扫描今日分位与利润极值品种',
        sub: '结合我的投研画像筛出处于历史高位或低位极值的核心观察方向',
        prompt: '请结合我的投研画像与风险约束，扫描当前处于历史分位极值或盘面利润极值的重点期货品种，先给核心结论再列出 2–3 个观察方向。',
        mode: 'compact'
      },
      {
        title: '复盘我的跨市场判断胜率',
        sub: '对照历史多空判断对账统计，总结优势环节与偏差来源',
        prompt: '请结合我的历史多空判断对账记录与投研画像，简明总结我近期的判断优势与可改进的纪律点。',
        mode: 'compact'
      }
    ];
  }

  function renderFuturesWelcome() {
    var list = document.getElementById('futuresCopilotMsgs');
    if (!list) return;
    if (list.querySelector?.('.msg')) return;
    var ctxBar = document.getElementById('futuresCopilotCtxBar');
    if (ctxBar && !ctxBar.hidden) ctxBar.hidden = true;

    var ctx = state.pageContext || {};
    var desc = ctx.symbol
      ? ((ctx.name || '') + ' ' + ctx.symbol + (ctx.summary ? ' · ' + ctx.summary : '')).trim()
      : '全市场期货极值与对账雷达';
    state.welcomeStarters = buildFuturesStarters(ctx);

    window.PrismAgentSettings.renderWelcome(list, {
      module: 'futures',
      description: desc,
      starterLabel: '针对当前品种的快捷提问',
      starters: state.welcomeStarters,
      starterAttribute: 'data-fcp-starter',
      className: 'fcp-empty cp-welcome',
      canNavigate: canNavigate,
      navigate: navigateWorkspace,
      onStarter: function (idx) {
        var st = state.welcomeStarters[idx];
        if (!st) return;
        if (!state.model) {
          var inp = document.getElementById('futuresCopilotInput');
          if (inp) { inp.value = st.prompt; inp.focus(); }
          return;
        }
        openCopilot('docked');
        sendPrompt(st.prompt, st.mode);
      }
    });
  }

  function renderContextBar() {
    var ctx = state.pageContext || {};
    var label = document.getElementById('futuresCopilotCtxLabel');
    var ctxBar = document.getElementById('futuresCopilotCtxBar');
    var list = document.getElementById('futuresCopilotMsgs');
    var text = ctx.symbol
      ? ('当前关联：' + (ctx.name || '') + ' ' + ctx.symbol + (ctx.summary ? ' · ' + ctx.summary : ''))
      : '当前关联：全市场期货极值与对账雷达';
    syncEntry();
    if (label && label.textContent !== text) label.textContent = text;
    var hasMsgs = !!list?.querySelector?.('.msg');
    if (ctxBar && ctxBar.hidden !== !hasMsgs) ctxBar.hidden = !hasMsgs;
    if (!hasMsgs) renderFuturesWelcome();
  }

  function renderProposalBar() {
    var bar = document.getElementById('futuresProposalBar');
    if (!bar) return;
    var list = (state.persona && state.persona.pending_proposals) || [];
    if (!list.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    var item = list[0];
    bar.hidden = false;
    bar.innerHTML =
      '<div class="copilot-proposal-row">' +
        '<span>画像提议：<b>' + esc(item.trait_text) + '</b></span>' +
        '<span class="copilot-proposal-btns">' +
          '<button type="button" class="primary" data-prop-act="accept">✓ 记入画像</button>' +
          '<button type="button" data-prop-act="dismiss">忽略</button>' +
        '</span>' +
      '</div>';
    bar.querySelectorAll('[data-prop-act]').forEach(function (btn) {
      btn.onclick = async function () {
        var decision = btn.getAttribute('data-prop-act');
        var r = await api('/api/preferences/proposals/' + encodeURIComponent(item.id) + '/decide', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ decision: decision })
        });
        if (r.ok) await loadPersona();
      };
    });
  }

  async function loadPersona() {
    try {
      var r = await api('/api/preferences/persona');
      if (!r.ok) return;
      state.persona = await r.json();
      var prof = (state.persona && state.persona.profile) || {};
      state.selectedArchetype = prof.archetype || (prof.configured ? 'custom' : 'cycle');
      state.selectedNegativeRules = Array.isArray(prof.negative_rules) ? prof.negative_rules.slice() : [];
      window.PrismAgentSettings.syncStatus();
      renderFuturesWelcome();
      renderProposalBar();
      var dlg = document.getElementById('futuresPersonaDialog');
      if (dlg && dlg.open) renderFuturesPersonaBody();
    } catch (e) {}
  }

  function openFuturesPersonaDialog() {
    var dlg = document.getElementById('futuresPersonaDialog');
    if (!dlg) return;
    if (!dlg.open) dlg.showModal();
    loadPersona().then(renderFuturesPersonaBody);
  }

  function renderFuturesPersonaBody() {
    var mount = document.getElementById('futuresPersonaMount');
    if (!mount) return;
    var data = state.persona || {};
    var prof = data.profile || { configured: false, version: 0 };
    var archetypes = data.archetypes || [
      { id: 'value', name: '价值基本面派', tagline: '重财报现金流、ROE 与估值安全边际' },
      { id: 'cycle', name: '产业周期与供需派', tagline: '重上下游产能瓶颈、期现基差与库存利润传导' },
      { id: 'trend', name: '趋势动量与量化派', tagline: '重均线量价共振、波动率带宽与右侧止损纪律' },
      { id: 'defensive', name: '稳健绝对收益 / 套利派', tagline: '回避高分位追涨，偏好低分位安全垫与期现套利' }
    ];
    var traits = data.traits || [];
    var curArch = state.selectedArchetype || prof.archetype || 'cycle';
    var curStyle = prof.configured ? prof.style : 'balanced';
    var curHorizon = prof.configured ? prof.horizon : 'medium';
    var curPos = prof.configured ? prof.max_position_pct : 20;
    var curDd = prof.configured ? prof.max_drawdown_pct : 12;
    var curLev = prof.configured ? !!prof.allow_leverage : false;
    var curNote = prof.decision_style_note || '';
    var allRules = PRESET_NEGATIVE_RULES.slice();
    state.selectedNegativeRules.forEach(function (r) { if (allRules.indexOf(r) < 0) allRules.push(r); });

    mount.innerHTML =
      '<section class="persona-section persona-tpl-section" style="margin-bottom:14px;">' +
        '<div class="persona-section__hd"><div><span class="persona-step-num">模板</span><h3>一键套用成熟画像模板（新手免手填）</h3></div><span class="persona-section__sub">点选自动填充全套参数与推荐纪律，支持二次微调</span></div>' +
        '<div class="persona-tpl-grid">' +
          PERSONA_TEMPLATES.map(function (tp) {
            return '<button type="button" class="persona-tpl-card' + (state.selectedTemplateId === tp.id ? ' active' : '') + '" data-f-tpl="' + esc(tp.id) + '"><strong>' + esc(tp.name) + '</strong><span>' + esc(tp.fit) + '</span></button>';
          }).join('') +
        '</div>' +
      '</section>' +
      '<form id="futuresPersonaForm" class="persona-sections">' +
        '<section class="persona-section">' +
          '<div class="persona-section__hd"><div><span class="persona-step-num">01</span><h3>主导投资流派</h3></div><span class="persona-section__sub">跨股票与期货全局同步生效</span></div>' +
          '<div class="persona-archetype-grid">' +
            archetypes.map(function (a) {
              return '<button type="button" class="persona-arch-card' + (a.id === curArch ? ' active' : '') + '" data-f-arch="' + esc(a.id) + '">' +
                '<div class="persona-arch-card__top"><strong>' + esc(a.name) + '</strong><em class="persona-arch-check">当前流派</em></div>' +
                '<span>' + esc(a.tagline) + '</span></button>';
            }).join('') +
          '</div>' +
        '</section>' +
        '<section class="persona-section">' +
          '<div class="persona-section__hd"><div><span class="persona-step-num">02</span><h3>风控红线与排雷清单</h3></div></div>' +
          '<div class="persona-form-grid">' +
            '<label class="persona-field"><span>风险偏好基调</span><select name="style">' +
              '<option value="conservative"' + (curStyle === 'conservative' ? ' selected' : '') + '>保守 · 优先控制本金回撤</option>' +
              '<option value="balanced"' + (curStyle === 'balanced' ? ' selected' : '') + '>均衡 · 权衡赔率与确定性</option>' +
              '<option value="aggressive"' + (curStyle === 'aggressive' ? ' selected' : '') + '>积极 · 承受波动博取弹性</option>' +
            '</select></label>' +
            '<label class="persona-field"><span>主力持仓周期</span><select name="horizon">' +
              '<option value="short"' + (curHorizon === 'short' ? ' selected' : '') + '>短期波段（数日 ~ 2 周）</option>' +
              '<option value="medium"' + (curHorizon === 'medium' ? ' selected' : '') + '>中期趋势（数周 ~ 季度）</option>' +
              '<option value="long"' + (curHorizon === 'long' ? ' selected' : '') + '>长期配置（季度 ~ 年度）</option>' +
            '</select></label>' +
            '<label class="persona-field"><span>单标的仓位上限</span><div class="persona-num-wrap"><input name="max_position_pct" type="number" min="1" max="100" value="' + Number(curPos) + '" required><b>%</b></div></label>' +
            '<label class="persona-field"><span>账户最大回撤红线</span><div class="persona-num-wrap"><input name="max_drawdown_pct" type="number" min="1" max="50" value="' + Number(curDd) + '" required><b>%</b></div></label>' +
          '</div>' +
          '<label class="persona-toggle-row">' +
            '<div class="persona-toggle-copy"><strong>允许讨论期货杠杆、做空或套保对冲策略</strong><span>开启后可结合保证金与基差讨论套保或单边多空情景</span></div>' +
            '<span class="persona-switch"><input name="allow_leverage" type="checkbox"' + (curLev ? ' checked' : '') + '><i></i></span>' +
          '</label>' +
          '<div class="persona-subblock">' +
            '<span class="persona-sublabel">负面回避清单</span>' +
            '<div class="persona-neg-chips">' +
              allRules.map(function (r) {
                var on = state.selectedNegativeRules.indexOf(r) >= 0;
                return '<button type="button" class="persona-neg-chip' + (on ? ' active' : '') + '" data-f-neg="' + esc(r) + '"><i>' + (on ? '✓' : '＋') + '</i>' + esc(r) + '</button>';
              }).join('') +
            '</div>' +
          '</div>' +
          '<label class="persona-field persona-field--wide" style="margin-top:12px;"><span>输出与决策风格备注（选填）</span><input name="decision_style_note" maxlength="300" value="' + esc(curNote) + '" placeholder="例如：先给明确多空倾向与失效价格线，再列核心证据"></label>' +
          '<div class="persona-form-footer">' +
            '<span class="persona-save-hint" id="futuresPersonaHint">' + (prof.configured ? ('当前生效版本 v' + prof.version) : '尚未保存，点击右侧启用') + '</span>' +
            '<button type="submit" class="market-primary-btn">保存画像与风控设置</button>' +
          '</div>' +
        '</section>' +
      '</form>' +
      '<section class="persona-section" style="margin-top:14px;">' +
        '<div class="persona-section__hd"><div><span class="persona-step-num">03</span><h3>个体化投研记忆卡</h3></div><span class="persona-section__sub">已记录 ' + traits.length + ' / 30 条</span></div>' +
        '<div class="persona-trait-list">' +
          (traits.length
            ? traits.map(function (t) {
                return '<div class="persona-trait-item"><span>' + esc(t.trait_text) + '</span><button type="button" class="copilot-icon-btn" data-f-del-trait="' + esc(t.id) + '">×</button></div>';
              }).join('')
            : '<div class="persona-trait-empty">暂无个体化记忆条目。</div>') +
        '</div>' +
        '<form class="persona-trait-add" id="futuresTraitForm"><input id="futuresTraitInp" maxlength="200" autocomplete="off" placeholder="添加长期研究准则，如：做空高贴水品种前必查仓单变化"><button type="submit" class="market-secondary-btn">＋ 添加准则</button></form>' +
      '</section>';

    mount.querySelectorAll('[data-f-tpl]').forEach(function (btn) {
      btn.onclick = function () {
        var tid = btn.getAttribute('data-f-tpl');
        var tp = PERSONA_TEMPLATES.find(function (x) { return x.id === tid; });
        if (!tp) return;
        state.selectedTemplateId = tp.id;
        state.selectedArchetype = tp.archetype;
        state.selectedNegativeRules = tp.negative_rules.slice();
        state.pendingTemplateTraits = (tp.traits || []).slice();
        renderFuturesPersonaBody();
        var f = document.getElementById('futuresPersonaForm');
        if (f) {
          f.elements.style.value = tp.style;
          f.elements.horizon.value = tp.horizon;
          f.elements.max_position_pct.value = tp.max_position_pct;
          f.elements.max_drawdown_pct.value = tp.max_drawdown_pct;
          f.elements.allow_leverage.checked = !!tp.allow_leverage;
          f.elements.decision_style_note.value = tp.note || '';
        }
        var h = document.getElementById('futuresPersonaHint');
        if (h) h.textContent = '已套用「' + tp.name + '」全套参数 · 点击右侧保存立即生效';
      };
    });

    mount.querySelectorAll('[data-f-arch]').forEach(function (btn) {
      btn.onclick = function () {
        state.selectedArchetype = btn.getAttribute('data-f-arch');
        var found = archetypes.find(function (a) { return a.id === state.selectedArchetype; });
        var f = document.getElementById('futuresPersonaForm');
        if (found && found.defaults && f) {
          f.elements.style.value = found.defaults.style;
          f.elements.horizon.value = found.defaults.horizon;
          f.elements.max_position_pct.value = found.defaults.max_position_pct;
          f.elements.max_drawdown_pct.value = found.defaults.max_drawdown_pct;
          f.elements.allow_leverage.checked = !!found.defaults.allow_leverage;
        }
        mount.querySelectorAll('[data-f-arch]').forEach(function (c) {
          c.classList.toggle('active', c.getAttribute('data-f-arch') === state.selectedArchetype);
        });
      };
    });

    mount.querySelectorAll('[data-f-neg]').forEach(function (btn) {
      btn.onclick = function () {
        var r = btn.getAttribute('data-f-neg');
        var idx = state.selectedNegativeRules.indexOf(r);
        if (idx >= 0) state.selectedNegativeRules.splice(idx, 1);
        else state.selectedNegativeRules.push(r);
        renderFuturesPersonaBody();
      };
    });

    mount.querySelectorAll('[data-f-del-trait]').forEach(function (btn) {
      btn.onclick = async function () {
        var id = btn.getAttribute('data-f-del-trait');
        var res = await api('/api/preferences/traits/' + encodeURIComponent(id), { method: 'DELETE' });
        if (res.ok) await loadPersona();
      };
    });

    var pForm = document.getElementById('futuresPersonaForm');
    if (pForm) {
      pForm.onsubmit = async function (ev) {
        ev.preventDefault();
        var hint = document.getElementById('futuresPersonaHint');
        if (hint) hint.textContent = '正在保存…';
        var res = await api('/api/preferences/research', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            expected_version: Number(prof.version || 0),
            style: pForm.elements.style.value,
            horizon: pForm.elements.horizon.value,
            max_position_pct: Number(pForm.elements.max_position_pct.value),
            max_drawdown_pct: Number(pForm.elements.max_drawdown_pct.value),
            allow_leverage: !!pForm.elements.allow_leverage.checked,
            archetype: state.selectedArchetype || 'cycle',
            focus_markets: ['ashare', 'futures', 'cross_asset'],
            negative_rules: state.selectedNegativeRules.slice(),
            decision_style_note: String(pForm.elements.decision_style_note.value || '').trim()
          })
        });
        if (res.ok) {
          var pTraits = (state.pendingTemplateTraits || []).slice();
          state.pendingTemplateTraits = [];
          var existT = ((state.persona && state.persona.traits) || []).map(function (t) { return t.trait_text; });
          for (var ti = 0; ti < pTraits.length; ti++) {
            if (existT.indexOf(pTraits[ti]) < 0) {
              await api('/api/preferences/traits', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ trait_text: pTraits[ti], category: 'discipline' })
              }).catch(function () {});
            }
          }
          await loadPersona();
          var h2 = document.getElementById('futuresPersonaHint');
          if (h2) h2.textContent = '✓ 已保存并全局生效';
        }
      };
    }

    var tForm = document.getElementById('futuresTraitForm');
    if (tForm) {
      tForm.onsubmit = async function (ev) {
        ev.preventDefault();
        var inp = document.getElementById('futuresTraitInp');
        var txt = inp ? inp.value.trim() : '';
        if (txt.length < 2) return;
        var res = await api('/api/preferences/traits', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ trait_text: txt, category: 'focus' })
        });
        if (res.ok) await loadPersona();
      };
    }
  }

  async function loadModels() {
    var ent = (state.teamEntitlement && typeof state.teamEntitlement === 'object')
      ? state.teamEntitlement
      : { enabled: false, tier: 'standard' };
    var teamEnabled = !!ent.enabled;
    var mentionBtn = document.getElementById('futuresMentionBtn');
    if (mentionBtn) mentionBtn.hidden = !teamEnabled;
    try {
      var r = await api('/api/models');
      if (!r.ok) return;
      var list = await r.json();
      state.models = Array.isArray(list) ? list : [];
      var configured = state.models.filter(function (m) { return m.configured; });
      var def = configured.find(function (m) { return m.default; }) || configured[0];
      state.model = def ? def.id : '';
      var presets = _shared.TEAM_DROPDOWN_PRESETS || [];
      var savedEngine = '';
      try { savedEngine = localStorage.getItem('prism-engine:' + state.account) || ''; } catch (e) {}
      var selVal = state.model;
      var html = '';
      if (teamEnabled && presets.length) {
        if (presets.some(function (p) { return p.value === savedEngine; })) selVal = savedEngine;
        else if (savedEngine === 'native' && state.model) selVal = state.model;
        else selVal = 'team:auto';
        state.engineChoice = selVal;
        html += '<optgroup label="投研团队引擎 (VIP)">' +
          presets.map(function (p) {
            return '<option value="' + esc(p.value) + '"' + (p.value === selVal ? ' selected' : '') + '>' + esc(p.label) + '</option>';
          }).join('') +
        '</optgroup>';
        if (configured.length) {
          html += '<optgroup label="单模型直连 (原生引擎)">' +
            configured.map(function (m) {
              return '<option value="' + esc(m.id) + '"' + (m.id === selVal ? ' selected' : '') + '>' + esc(m.name) + '</option>';
            }).join('') +
          '</optgroup>';
        }
      } else {
        state.engineChoice = state.model;
        html = configured.length
          ? configured.map(function (m) {
              return '<option value="' + esc(m.id) + '"' + (m.id === state.model ? ' selected' : '') + '>' + esc(m.name) + '</option>';
            }).join('')
          : '<option value="">未配置模型</option>';
      }
      var hasSelectable = !!(configured.length || (teamEnabled && presets.length));
      var sel = document.getElementById('futuresCopilotModel');
      var sendBtn = document.getElementById('futuresCopilotSend');
      var notice = document.getElementById('futuresModelNotice');
      if (sel) {
        sel.innerHTML = html;
        sel.value = selVal || state.model;
        sel.hidden = !hasSelectable;
        sel.onchange = function () {
          var v = sel.value;
          if (String(v || '').indexOf('team:') === 0 && teamEnabled) {
            state.engineChoice = v;
            try { if (state.account) localStorage.setItem('prism-engine:' + state.account, v); } catch (e) {}
          } else {
            state.model = v;
            state.engineChoice = 'native';
            try { if (state.account && teamEnabled) localStorage.setItem('prism-engine:' + state.account, 'native'); } catch (e) {}
          }
        };
      }
      if (sendBtn) sendBtn.classList.toggle('is-unconfigured', !hasSelectable);
      if (notice) {
        notice.hidden = hasSelectable;
        notice.textContent = hasSelectable ? '' : '当前未激活可用模型 · 请在运维控制台配置服务商密钥后再发起提问';
      }
    } catch (e) {}
  }

  var fcpAc = { items: [], idx: -1 };

  function hideFuturesAC() {
    var dd = document.getElementById('futuresAcDropdown');
    if (dd) dd.style.display = 'none';
    fcpAc.items = [];
    fcpAc.idx = -1;
  }

  function showFuturesAC() {
    var inp = document.getElementById('futuresCopilotInput');
    var dd = document.getElementById('futuresAcDropdown');
    if (!inp || !dd || !_shared.extractAtMention || !state.teamEntitlement || !state.teamEntitlement.enabled) {
      hideFuturesAC();
      return;
    }
    var pos = typeof inp.selectionStart === 'number' ? inp.selectionStart : inp.value.length;
    var hit = _shared.extractAtMention(inp.value, pos);
    if (!hit) { hideFuturesAC(); return; }
    var seats = _shared.filterTeamMentions(hit.query, state.teamEntitlement);
    if (!seats.length) { hideFuturesAC(); return; }
    fcpAc.items = seats;
    fcpAc.idx = 0;
    dd.innerHTML = '<div class="ac-header"><span>点名投研团队席位 (@)</span><span class="ac-header-hint">Enter/Tab 选择 · ↓↑ 切换</span></div>' +
      seats.map(function (seat, i) {
        return '<div class="ac-item is-team-mention' + (i === fcpAc.idx ? ' sel' : '') + '" data-mention-id="' + esc(seat.id) + '" data-fcp-mention="' + esc(seat.id) + '">' +
          '<span class="ac-mention-badge">' + esc(seat.badge) + '</span>' +
          '<div class="ac-mention-copy">' +
            '<div class="ac-mention-top"><span class="ac-mention-tag">' + esc(seat.mention) + '</span><span class="ac-mention-title">' + esc(seat.name) + '</span></div>' +
            '<div class="ac-mention-role">' + esc(seat.role) + '</div>' +
          '</div>' +
        '</div>';
      }).join('');
    dd.querySelectorAll('[data-fcp-mention]').forEach(function (node) {
      node.onclick = function () { selectFuturesMention(node.getAttribute('data-fcp-mention')); };
    });
    var rect = inp.getBoundingClientRect();
    dd.style.display = 'block';
    var ddW = Math.min(dd.offsetWidth || 280, Math.max(220, window.innerWidth - 24));
    var left = Math.max(12, Math.min(rect.left, window.innerWidth - ddW - 12));
    dd.style.left = left + 'px';
    dd.style.bottom = Math.max(12, window.innerHeight - rect.top + 8) + 'px';
  }

  function moveFuturesAC(dir) {
    var dd = document.getElementById('futuresAcDropdown');
    if (!dd || dd.style.display === 'none' || !fcpAc.items.length) return;
    fcpAc.idx = (fcpAc.idx + dir + fcpAc.items.length) % fcpAc.items.length;
    dd.querySelectorAll('.ac-item').forEach(function (item, i) {
      item.className = 'ac-item is-team-mention' + (i === fcpAc.idx ? ' sel' : '');
    });
  }

  function selectFuturesMention(id) {
    var inp = document.getElementById('futuresCopilotInput');
    var seat = fcpAc.items.find(function (s) { return s.id === id; });
    if (!inp || !seat || !_shared.applyTeamMention) { hideFuturesAC(); return; }
    var pos = typeof inp.selectionStart === 'number' ? inp.selectionStart : inp.value.length;
    var applied = _shared.applyTeamMention(inp.value, pos, seat.mention);
    inp.value = applied.value;
    if (inp.setSelectionRange) inp.setSelectionRange(applied.caret, applied.caret);
    var sel = document.getElementById('futuresCopilotModel');
    if (state.teamEntitlement && state.teamEntitlement.enabled && String(state.engineChoice || '').indexOf('team:') !== 0) {
      state.engineChoice = 'team:auto';
      if (sel && Array.prototype.some.call(sel.options, function (o) { return o.value === 'team:auto'; })) sel.value = 'team:auto';
      try { if (state.account) localStorage.setItem('prism-engine:' + state.account, 'team:auto'); } catch (e) {}
    }
    hideFuturesAC();
    inp.focus();
  }

  function appendUserBubble(text) {
    var list = document.getElementById('futuresCopilotMsgs');
    if (!list) return;
    var empty = list.querySelector('.fcp-empty');
    if (empty) empty.remove();
    var ctxBar = document.getElementById('futuresCopilotCtxBar');
    if (ctxBar) ctxBar.hidden = false;
    var row = document.createElement('div');
    row.className = 'msg user';
    row.innerHTML = '<div class="msg-inner"><div class="bubble">' + esc(text) + '</div></div>';
    list.appendChild(row);
    list.scrollTop = list.scrollHeight;
  }

  function appendAssistantCard(question) {
    var list = document.getElementById('futuresCopilotMsgs');
    if (!list) return null;
    var empty = list.querySelector('.fcp-empty');
    if (empty) empty.remove();
    var row = document.createElement('div');
    row.className = 'msg assistant';
    row.innerHTML =
      '<div class="msg-inner"><div class="msg-card">' +
        '<div class="msg-card__hd"><span class="msg-card__who">PRISM</span><span data-fcp-team-badge></span>' +
          '<span class="msg-card__acts"><span class="fcp-read-btn" title="居中宽屏沉浸阅读">⤢ 精读</span></span>' +
        '</div>' +
        '<div class="bubble"><div class="fcp-tools-slot"></div><div class="fcp-team-slot"></div><div class="fcp-prose-slot"><div class="research-progress" role="status"><span class="rp-orbit" aria-hidden="true"></span><span class="rp-text">正在调取期货与产业链实证数据…</span></div></div><div class="fcp-actions-slot"></div></div>' +
      '</div></div>';
    var readBtn = row.querySelector('.fcp-read-btn');
    if (readBtn) {
      readBtn.onclick = function () {
        var prose = row.querySelector('.bubble');
        if (prose) openFuturesReader(prose.innerHTML, question);
      };
    }
    list.appendChild(row);
    list.scrollTop = list.scrollHeight;
    return row;
  }

  function openFuturesReader(html, titleText) {
    var dlg = document.getElementById('futuresReaderDialog');
    var body = document.getElementById('futuresReaderBody');
    var titleEl = document.getElementById('futuresReaderTitle');
    if (!dlg || !body) return;
    if (titleEl) titleEl.textContent = titleText ? (titleText.length > 42 ? titleText.slice(0, 42) + '…' : titleText) : '投研深度精读视图';
    body.innerHTML = '<article class="reader-prose bubble">' + html + '</article>';
    if (!dlg.open) dlg.showModal();
    body.scrollTop = 0;
  }

  function activeConversationKey() {
    return 'prism_active_conv:' + state.account;
  }

  function savedConversation() {
    if (!state.account) return '';
    try { return sessionStorage.getItem(activeConversationKey()) || ''; } catch (e) { return ''; }
  }

  function renderSavedMessages(messages) {
    var list = document.getElementById('futuresCopilotMsgs');
    if (!list) return;
    list.replaceChildren();
    var question = '';
    var replay = null;
    messages.forEach(function (message) {
      if (message.role === 'user') {
        question = message.content;
        appendUserBubble(question);
      } else if (message.role === 'assistant') {
        var text = message.content;
        var native = null;
        var teamMeta = null;
        var seatCards = [];
        var wbActions = [];
        try {
          var payload = JSON.parse(message.content);
          if (payload && typeof payload.text === 'string') text = payload.text;
          native = payload && payload.native_agent;
          teamMeta = payload && payload.team_meta;
          seatCards = (payload && Array.isArray(payload.seat_cards)) ? payload.seat_cards : [];
          wbActions = (payload && Array.isArray(payload.workbench_actions)) ? payload.workbench_actions : [];
        } catch (e) {}
        var row = appendAssistantCard(question);
        var teamBadge = row && row.querySelector('[data-fcp-team-badge]');
        var teamSlot = row && row.querySelector('.fcp-team-slot');
        var actionsSlot = row && row.querySelector('.fcp-actions-slot');
        if (teamBadge && _shared.renderTeamHeaderBadge && native) {
          teamBadge.innerHTML = _shared.renderTeamHeaderBadge(native.engine, native.triage_level);
        }
        if (teamSlot && _shared.renderTeamBanner) {
          teamSlot.innerHTML = (teamMeta ? _shared.renderTeamBanner(teamMeta, native && native.engine) : '') +
            (seatCards.length ? _shared.renderTeamSeatCards(seatCards) : '');
        }
        if (actionsSlot && _shared.renderWorkbenchActionBar && wbActions.length) {
          actionsSlot.innerHTML = _shared.renderWorkbenchActionBar(wbActions);
        }
        var prose = row && row.querySelector('.fcp-prose-slot');
        if (prose) prose.innerHTML = renderSimpleMarkdown(text) || '<p class="muted">暂无可显示的分析正文。</p>';
        if (row && native && (_shared.isAcceptedEngine ? _shared.isAcceptedEngine(native.engine) : native.engine === 'prism-native') &&
            ['queued', 'running', 'awaiting_user'].includes(native.status) &&
            typeof native.run_id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(native.run_id)) {
          replay = { id: native.run_id, row: row, snapshot: text };
        }
      }
    });
    renderContextBar();
    list.scrollTop = list.scrollHeight;
    if (replay && !state.streaming) followSavedRun(replay);
  }

  function restoreSavedConversation() {
    if (state.restoringConv || state.convId) return state.restoringConv;
    var saved = savedConversation();
    if (!saved) return null;
    state.restoringConv = api('/api/convs/' + encodeURIComponent(saved)).then(async function (r) {
      if (!r.ok) return;
      var conv = await r.json();
      if (savedConversation() !== saved || state.convId) return;
      state.convId = saved;
      renderSavedMessages(Array.isArray(conv.messages) ? conv.messages : []);
    }).catch(function () {}).finally(function () { state.restoringConv = null; });
    return state.restoringConv;
  }

  async function ensureConv() {
    if (state.convId) return state.convId;
    var saved = savedConversation();
    if (saved) {
      var check = await api('/api/convs/' + encodeURIComponent(saved));
      if (check.ok) {
        state.convId = saved;
        return saved;
      }
    }
    var r = await api('/api/convs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ skill: 'futures-research' })
    });
    if (!r.ok) throw new Error('无法创建随行会话');
    var data = await r.json();
    state.convId = data.id;
    try { if (state.account) sessionStorage.setItem(activeConversationKey(), state.convId); } catch (e) {}
    return state.convId;
  }

  function renderFcpImageStrip() {
    var strip = document.getElementById('fcpImageStrip');
    if (!strip) return;
    if (!state.pendingImageDataUrl) {
      strip.hidden = true;
      strip.innerHTML = '';
      return;
    }
    strip.hidden = false;
    strip.innerHTML =
      '<div class="cis-left">' +
        '<img src="' + esc(state.pendingImageDataUrl) + '" alt="附图预览" class="cis-thumb">' +
        '<div class="cis-copy">' +
          '<strong>' + esc(state.pendingImageMeta || '已附图片') + ' · 瞬时摘要</strong>' +
          '<span>仅本轮提取要点，原图阅后即焚不入库</span>' +
        '</div>' +
      '</div>' +
      '<div class="cis-acts">' +
        '<button type="button" class="cis-bug-link" id="fcpToBugBtn">上报异常 →</button>' +
        '<button type="button" class="cis-del-btn" id="fcpDelImgBtn" aria-label="移除附图">✕</button>' +
      '</div>';
    var bugB = document.getElementById('fcpToBugBtn');
    if (bugB) {
      bugB.onclick = function () {
        var img = state.pendingImageDataUrl;
        state.pendingImageDataUrl = '';
        state.pendingImageMeta = '';
        renderFcpImageStrip();
        if (window.PrismFeedback && window.PrismFeedback.open) {
          window.PrismFeedback.open({ imageDataUrl: img, category: 'bug' });
        }
      };
    }
    var delB = document.getElementById('fcpDelImgBtn');
    if (delB) {
      delB.onclick = function () {
        state.pendingImageDataUrl = '';
        state.pendingImageMeta = '';
        renderFcpImageStrip();
      };
    }
  }

  async function attachFcpImageFile(file) {
    if (!file || !/^image\/(png|jpeg|jpg|webp)$/i.test(file.type || '')) return;
    try {
      var dataUrl = window.PrismVisionUtil
        ? await window.PrismVisionUtil.fileToCompressedDataUrl(file)
        : await new Promise(function (resolve, reject) {
            var rd = new FileReader();
            rd.onload = function () { resolve(String(rd.result || '')); };
            rd.onerror = reject;
            rd.readAsDataURL(file);
          });
      if (!dataUrl || dataUrl.length > 5800000) return;
      state.pendingImageDataUrl = dataUrl;
      state.pendingImageMeta = (file.name && file.name !== 'image.png') ? file.name : '剪贴板截图';
      renderFcpImageStrip();
    } catch (e) {}
  }

  async function readFuturesResponse(res, cardRow, snapshot) {
    var toolsSlot = cardRow.querySelector('.fcp-tools-slot');
    var teamBadgeSlot = cardRow.querySelector('[data-fcp-team-badge]');
    var teamSlot = cardRow.querySelector('.fcp-team-slot');
    var actionsSlot = cardRow.querySelector('.fcp-actions-slot');
    var proseSlot = cardRow.querySelector('.fcp-prose-slot');
    var msgList = document.getElementById('futuresCopilotMsgs');
    var reader = res.body.getReader();
    var decoder = new TextDecoder();
    var buffer = '';
    var accText = '';
    var toolNames = [];
    var seatCards = [];
    var teamMeta = null;
    var activeEngine = '';
    var hasNotice = false;
    var terminal = false;

    function syncTeamSlot() {
      if (teamBadgeSlot && _shared.renderTeamHeaderBadge && activeEngine) {
        teamBadgeSlot.innerHTML = _shared.renderTeamHeaderBadge(activeEngine, teamMeta && teamMeta.triage_level);
      }
      if (!teamSlot || !_shared.renderTeamBanner) return;
      teamSlot.innerHTML = (teamMeta ? _shared.renderTeamBanner(teamMeta, activeEngine) : '') +
        (seatCards.length ? _shared.renderTeamSeatCards(seatCards) : '');
    }

    function updateToolsFold(running) {
      if (!toolNames.length || !toolsSlot) return;
      var wasOpen = !!(toolsSlot.querySelector('details') && toolsSlot.querySelector('details').open);
      var lead = running ? ('正在调取：' + toolNames[toolNames.length - 1] + ' (' + toolNames.length + ')') : ('已调取实证数据 · ' + toolNames.length + ' 项');
      var preview = !running ? toolNames.slice(0, 3).join(' · ') : '';
      if (toolsSlot.style && toolsSlot.style.setProperty) {
        toolsSlot.style.setProperty('--stream-delay', '-' + (Date.now() % 2400) + 'ms');
      }
      toolsSlot.innerHTML =
        '<details class="platform-call-fold' + (running ? ' is-running' : ' is-settled') + '"' + (wasOpen ? ' open' : '') + '>' +
          '<summary><span class="pcf-indicator" aria-hidden="true"></span><span class="platform-call-fold__lead">' + esc(lead) + '</span>' +
            (preview ? '<span class="platform-call-fold__preview">' + esc(preview) + '</span>' : '') +
            '<span class="platform-call-fold__toggle">明细</span></summary>' +
          '<div class="platform-call-fold__body">' +
            toolNames.map(function (t) {
              return '<div class="platform-call-mini-row"><span class="platform-call-status completed">已调用</span><strong>' + esc(t) + '</strong></div>';
            }).join('') +
          '</div>' +
        '</details>';
    }

    while (true) {
      var step = await reader.read();
      if (step.done) break;
      buffer += decoder.decode(step.value, { stream: true });
      var lines = buffer.split('\n');
      buffer = lines.pop() || '';
      for (var i = 0; i < lines.length; i++) {
        var line = lines[i].trim();
        if (!line.startsWith('data:')) continue;
        var raw = line.slice(5).trim();
        if (!raw) continue;
        if (raw === '[DONE]') {
          terminal = true;
          continue;
        }
        var ev;
        try { ev = JSON.parse(raw); } catch (e) { continue; }
        if (ev.stream_error) throw new Error('本轮结果仍待确认');
        if (ev.agent && ev.agent.engine) {
          activeEngine = ev.agent.engine;
          syncTeamSlot();
        }
        if (ev.team_meta && typeof ev.team_meta === 'object') {
          teamMeta = ev.team_meta;
          syncTeamSlot();
        }
        if (ev.seat_card && typeof ev.seat_card === 'object') {
          var ci = seatCards.findIndex(function (s) { return s && s.seat_id === ev.seat_card.seat_id; });
          if (ci >= 0) seatCards[ci] = ev.seat_card; else seatCards.push(ev.seat_card);
          syncTeamSlot();
        }
        if (Array.isArray(ev.seat_cards)) {
          seatCards = ev.seat_cards;
          syncTeamSlot();
        }
        if (Array.isArray(ev.workbench_actions) && actionsSlot && _shared.renderWorkbenchActionBar) {
          actionsSlot.innerHTML = _shared.renderWorkbenchActionBar(ev.workbench_actions);
        }
        if (typeof ev.tool === 'string' && ev.tool) {
          if (toolNames.indexOf(ev.tool) < 0) toolNames.push(ev.tool);
          updateToolsFold(!accText);
          if (ev.tool === 'persona_propose_trait') setTimeout(loadPersona, 600);
        }
        if (typeof ev.text === 'string' && ev.text) {
          accText += ev.text;
          updateToolsFold(false);
          // The saved snapshot can be ahead of the first replayed chunk.
          if (!snapshot || !snapshot.startsWith(accText)) proseSlot.innerHTML = renderSimpleMarkdown(accText);
          maybeAutoWiden(accText);
          if (msgList) msgList.scrollTop = msgList.scrollHeight;
        }
        var status = ev.agent && ev.agent.status;
        if (['completed', 'partial', 'failed', 'cancelled'].includes(status)) terminal = true;
        var notice = ev.error || ((status === 'cancelled' || status === 'failed') && ev.status);
        if (typeof notice === 'string' && notice) {
          appendRunNotice(proseSlot, notice);
          hasNotice = true;
        }
      }
    }
    updateToolsFold(false);
    if (!terminal) throw new Error('研究结果仍待确认');
    if (!accText && !snapshot && !hasNotice) {
      proseSlot.textContent = '已完成工具核查，可展开上方明细或继续追问。';
    }
  }

  function appendRunNotice(prose, message) {
    prose.innerHTML += '<p class="research-status-notice">' + esc(message) + '</p>';
  }

  function captureSseDisconnect(err, route, signal) {
    var diagnostics = window.PrismDiagnostics;
    if (!diagnostics || diagnostics.isUnloading?.() ||
        (typeof navigator !== 'undefined' && navigator && navigator.onLine === false)) return;
    if (!err || err.name === 'AbortError' || signal?.aborted) return;
    diagnostics.capture('api_network_error', err.message || 'SSE stream interrupted', {
      severity:'warning', component:'sse', context:{route:route}
    });
  }

  function setFuturesStreaming(streaming) {
    state.streaming = streaming;
    var sendBtn = document.getElementById('futuresCopilotSend');
    var launcher = document.getElementById('futuresCopilotLauncher');
    if (sendBtn) {
      sendBtn.classList.toggle('stop-mode', streaming);
      sendBtn.title = streaming ? '停止生成' : '发送 (Enter)';
      sendBtn.setAttribute('aria-label', streaming ? '停止生成' : '发送');
    }
    if (launcher) launcher.classList.toggle('is-running', streaming);
  }

  async function followSavedRun(run) {
    if (window.PrismDiagnostics?.isUnloading?.()) return;
    state.replayingRun = run;
    setFuturesStreaming(true);
    state.abortCtrl = typeof AbortController === 'function' ? new AbortController() : null;
    var signal = state.abortCtrl?.signal;
    var prose = run.row.querySelector('.fcp-prose-slot');
    if (!run.snapshot) prose.textContent = '正在同步本轮推演…';
    var route = '/api/agent/runs/' + encodeURIComponent(run.id) + '/stream';
    var readingBody = false;
    try {
      var res = await api(route, { signal: signal });
      if (!res.ok || !res.body) throw new Error('无法继续读取当前研究');
      readingBody = true;
      await readFuturesResponse(res, run.row, run.snapshot);
    } catch (err) {
      if (!signal?.aborted) {
        if (readingBody && !run.cancelPending) captureSseDisconnect(err, route, signal);
        appendRunNotice(prose, '研究进度暂时无法同步，已保留已读取的内容。');
      }
    } finally {
      state.abortCtrl = null;
      state.replayingRun = null;
      setFuturesStreaming(false);
    }
  }

  async function stopSavedRun(run) {
    if (run.cancelPending) return;
    run.cancelPending = true;
    try {
      var response = await api('/api/agent/chat/cancel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ conv_id: state.convId, run_id: run.id })
      });
      if (!response.ok) throw new Error('停止请求未完成');
    } catch (e) {
      if (state.replayingRun === run) appendRunNotice(run.row.querySelector('.fcp-prose-slot'), '停止请求未确认，请稍后重试。');
      run.cancelPending = false;
    }
  }

  async function sendPrompt(overrideText, responseMode) {
    if (state.streaming || window.PrismDiagnostics?.isUnloading?.()) return;
    var input = document.getElementById('futuresCopilotInput');
    var attachedImg = overrideText == null ? (state.pendingImageDataUrl || '') : '';
    var question = (overrideText != null ? overrideText : (input ? input.value : '')).trim();
    if (!question && attachedImg) question = '请识别并分析这张期货图表或数据的核心要点';
    if (!question) return;
    if (state.restoringConv) await state.restoringConv;
    if (!state.model && !(state.teamEntitlement && state.teamEntitlement.enabled)) await loadModels();
    if (state.streaming || window.PrismDiagnostics?.isUnloading?.()) return;
    if (!state.model && !(state.teamEntitlement && state.teamEntitlement.enabled)) {
      var fallbackCard = appendAssistantCard(question);
      if (fallbackCard) fallbackCard.querySelector('.fcp-prose-slot').textContent = '当前尚未配置可用研究模型，请先检查模型路由。';
      return;
    }
    if (input && overrideText == null) {
      input.value = '';
      input.style.height = '';
    }
    if (attachedImg) {
      state.pendingImageDataUrl = '';
      state.pendingImageMeta = '';
      renderFcpImageStrip();
    }
    state.lastQuestion = question;
    appendUserBubble(attachedImg ? ('[附图 · 阅后即焚瞬时识别]\n' + question) : question);
    var cardRow = appendAssistantCard(question);
    var proseSlot = cardRow.querySelector('.fcp-prose-slot');
    setFuturesStreaming(true);
    var route = '/api/agent/chat/stream';
    var readingBody = false;
    state.abortCtrl = new AbortController();
    var signal = state.abortCtrl.signal;

    try {
      var cid = await ensureConv();
      if (signal.aborted) return;
      var reqId = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : ('fcp-' + Date.now() + '-' + Math.random().toString(36).slice(2, 10));
      var fcpSel = document.getElementById('futuresCopilotModel');
      var fcpSelVal = (fcpSel && fcpSel.value) ? fcpSel.value : (state.engineChoice || state.model);
      var routeSpec = _shared.resolveQuestionTargetSeat
        ? _shared.resolveQuestionTargetSeat(question, fcpSelVal, state.teamEntitlement, state.model)
        : { isTeam: !!(state.teamEntitlement && state.teamEntitlement.enabled), teamMode: 'auto', targetSeat: null, modelId: state.model };
      var fcpReqBody = {
        conv_id: cid,
        request_id: reqId,
        question: question,
        model: routeSpec.modelId || null,
        skill: 'futures-research',
        workflow: 'futures',
        page_context: Object.assign({}, state.pageContext, { response_mode: responseMode || state.responseMode })
      };
      if (state.teamEntitlement && state.teamEntitlement.enabled) {
        fcpReqBody.team_mode = routeSpec.teamMode;
        if (routeSpec.targetSeat) fcpReqBody.target_seat = routeSpec.targetSeat;
      }
      if (attachedImg) fcpReqBody.image_data_url = attachedImg;
      var res = await api(route, {
        method: 'POST',
        signal: signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(fcpReqBody)
      });
      if (!res.ok || !res.body) {
        var errBody = await res.json().catch(function () { return {}; });
        proseSlot.textContent = errBody.error || errBody.detail || ('请求未完成 (' + res.status + ')');
        return;
      }
      readingBody = true;
      await readFuturesResponse(res, cardRow);
      readingBody = false;
      await loadPersona();
    } catch (err) {
      if (window.PrismDiagnostics?.isUnloading?.()) return;
      if (readingBody) captureSseDisconnect(err, route, signal);
      if (err && err.name === 'AbortError') {
        proseSlot.innerHTML += '<p class="muted">[已停止本轮推演]</p>';
      } else {
        proseSlot.querySelector('.research-progress')?.remove();
        appendRunNotice(proseSlot, '连接中断：' + (err && err.message ? err.message : '请重试'));
      }
    } finally {
      state.abortCtrl = null;
      setFuturesStreaming(false);
    }
  }

  function openCopilot(nextState, silentFocus) {
    state.openState = nextState === 'expanded' ? 'expanded' : 'docked';
    syncDefaultDockWidth();
    syncBodyLayout();
    if (window.innerWidth > 900) {
      suspendedDesktopState = null;
      persistCopilotState();
    }
    restoreSavedConversation();
    clearTimeout(copilotFocusTimer);
    if (!silentFocus) {
      var inp = document.getElementById('futuresCopilotInput');
      if (inp) copilotFocusTimer = setTimeout(function () { if (state.openState !== 'closed') inp.focus(); }, 60);
    }
  }

  function restoreDesktopCopilot() {
    if (!(window.innerWidth > 900) || state.openState !== 'closed') return;
    var saved = suspendedDesktopState;
    try { saved = saved || sessionStorage.getItem('prism_copilot_state'); } catch (e) {}
    if (saved === 'docked' || saved === 'expanded') openCopilot(saved, true);
  }

  function closeCopilot() {
    suspendedDesktopState = null;
    closeCopilotDrawer();
    persistCopilotState();
  }

  function closeCopilotDrawer() {
    clearTimeout(copilotFocusTimer);
    state.openState = 'closed';
    syncBodyLayout();
  }

  function toggleCopilot() {
    if (state.openState === 'closed') openCopilot('docked');
    else closeCopilot();
  }

  function openSettings() {
    window.PrismAgentSettings.open();
  }

  function syncRailToggle() {
    var fShell = document.getElementById('futuresShell');
    var railBtn = document.getElementById('futuresRailCollapseBtn');
    if (!fShell || !railBtn) return;
    var collapsed = fShell.classList.contains('rail-collapsed');
    railBtn.setAttribute('aria-expanded', String(!collapsed));
    railBtn.title = collapsed ? '展开主导航栏' : '收起主导航栏';
  }

  function wireShellChrome() {
    var fShell = document.getElementById('futuresShell');
    var railBtn = document.getElementById('futuresRailCollapseBtn');
    var themeBtn = document.getElementById('futuresThemeBtn');

    try {
      if (fShell && localStorage.getItem('prism-rail-collapsed') === '1') {
        fShell.classList.add('rail-collapsed');
      }
    } catch (e) {}
    if (state.userWidth) setCssVar('--copilot-w', state.userWidth + 'px');
    else syncDefaultDockWidth();

    if (railBtn && fShell) {
      syncRailToggle();
      railBtn.onclick = function () {
        var collapsed = fShell.classList.toggle('rail-collapsed');
        if (!fShell.classList.contains('copilot-split')) {
          try { localStorage.setItem('prism-rail-collapsed', collapsed ? '1' : '0'); } catch (e) {}
        }
        syncRailToggle();
      };
    }

    if (themeBtn) {
      var xfadeTimer = null;
      themeBtn.onclick = function () {
        if (document.body && document.body.setAttribute) {
          document.body.setAttribute('data-theme-xfade', '1');
          clearTimeout(xfadeTimer);
          xfadeTimer = setTimeout(function () {
            if (document.body && document.body.removeAttribute) document.body.removeAttribute('data-theme-xfade');
          }, 300);
        }
        var isDark = document.documentElement.classList.contains('dark') || document.documentElement.getAttribute('data-theme') === 'dark';
        var next = isDark ? 'light' : 'dark';
        document.documentElement.className = next;
        document.documentElement.setAttribute('data-theme', next);
        try { localStorage.setItem('cl-theme', next); } catch (e) {}
      };
    }

    var menuPersonaBtn = document.getElementById('futuresMenuPersonaBtn');
    if (menuPersonaBtn) {
      menuPersonaBtn.addEventListener('click', openFuturesPersonaDialog);
    }
  }

  function bindFuturesResizer(handle) {
    if (!handle) return;
    var fShell = document.getElementById('futuresShell');
    var dragging = false;
    var maxAllowed = 0;
    handle.addEventListener('dblclick', function (ev) {
      ev.preventDefault();
      state.userWidth = 0;
      state.autoWidened = false;
      try { localStorage.removeItem('prism-copilot-width'); } catch (e) {}
      syncDefaultDockWidth();
      if (state.openState === 'expanded') openCopilot('docked');
    });
    handle.addEventListener('pointerdown', function (ev) {
      if (ev.button !== 0 || !(window.innerWidth > 900)) return;
      ev.preventDefault();
      dragging = true;
      maxAllowed = window.PrismAgentSettings.maxDockDragWidth(fShell, window.innerWidth || 1440);
      if (handle.setPointerCapture) { try { handle.setPointerCapture(ev.pointerId); } catch (e) {} }
      document.body.classList.add('copilot-resizing');
      if (state.openState === 'expanded') {
        state.openState = 'docked';
        syncBodyLayout();
        persistCopilotState();
      }
    });
    handle.addEventListener('pointermove', function (ev) {
      if (!dragging) return;
      var vw = window.innerWidth || 1440;
      var nextW = Math.round(Math.max(MIN_COPILOT_W, Math.min(maxAllowed, vw - ev.clientX)));
      state.userWidth = nextW;
      state.autoWidened = false;
      setCssVar('--copilot-w', nextW + 'px');
    });
    function endDrag(ev) {
      if (!dragging) return;
      dragging = false;
      if (handle.releasePointerCapture && ev && ev.pointerId != null) { try { handle.releasePointerCapture(ev.pointerId); } catch (e) {} }
      document.body.classList.remove('copilot-resizing');
      if (state.userWidth >= MIN_COPILOT_W) {
        try { localStorage.setItem('prism-copilot-width', String(state.userWidth)); } catch (e) {}
      }
    }
    handle.addEventListener('pointerup', endDrag);
    handle.addEventListener('pointercancel', endDrag);
  }

  function mountUI() {
    wireShellChrome();
    var content = document.getElementById('futures-content');
    state.account = (content && content.getAttribute('data-account')) || '';

    var personaDlg = document.createElement('dialog');
    personaDlg.id = 'futuresPersonaDialog';
    personaDlg.className = 'persona-dialog';
    personaDlg.innerHTML =
      '<header class="persona-dialog__hd">' +
        '<div class="persona-dialog__hd-copy">' +
          '<span class="persona-dialog__kicker">PERSONALIZED RESEARCH PERSONA</span>' +
          '<h2>我的独立投研画像与风控纪律</h2>' +
          '<p>按账号独立隔离 · 在股票与期货全工作台实时同步生效</p>' +
        '</div>' +
        '<button type="button" class="copilot-icon-btn" id="futuresPersonaClose" aria-label="关闭">✕</button>' +
      '</header>' +
      '<div class="persona-dialog__body"><div id="futuresPersonaMount"></div></div>';

    var readerDlg = document.createElement('dialog');
    readerDlg.id = 'futuresReaderDialog';
    readerDlg.className = 'persona-dialog reader-dialog';
    readerDlg.innerHTML =
      '<header class="persona-dialog__hd reader-dialog__hd">' +
        '<div class="persona-dialog__hd-copy">' +
          '<span class="persona-dialog__kicker">IMMERSIVE RESEARCH READER</span>' +
          '<h2 id="futuresReaderTitle">投研深度精读视图</h2>' +
        '</div>' +
        '<button type="button" class="copilot-icon-btn" id="futuresReaderClose" aria-label="关闭">✕</button>' +
      '</header>' +
      '<div class="reader-dialog__body" id="futuresReaderBody"></div>';

    document.body.append(personaDlg, readerDlg);
    try { state.responseMode = localStorage.getItem('prism-copilot-mode') === 'deep' ? 'deep' : 'compact'; } catch (e) {}
    syncFuturesSpeedMode();
    window.PrismAgentSettings.configure({
      closeCopilot: closeCopilot,
      openPersona: openFuturesPersonaDialog,
      getResponseMode: function () { return state.responseMode; },
      setResponseMode: setFuturesSpeedMode,
      getProfile: function () { return state.persona && state.persona.profile; }
    });

    personaDlg.onclick = function (ev) { if (ev.target === personaDlg) personaDlg.close(); };
    readerDlg.onclick = function (ev) { if (ev.target === readerDlg) readerDlg.close(); };
    document.getElementById('futuresPersonaClose').onclick = function () { personaDlg.close(); };
    document.getElementById('futuresReaderClose').onclick = function () { readerDlg.close(); };
    document.getElementById('futuresSettingsBtn').onclick = openSettings;
    document.getElementById('futuresUnifiedSummaryBtn').onclick = openSettings;

    bindFuturesResizer(document.getElementById('futuresCopilotResizer'));

    document.getElementById('futuresCloseCopilot').onclick = closeCopilot;
    document.getElementById('futuresWideBtn').onclick = function () {
      if (state.openState === 'expanded') {
        state.autoWidened = false;
        openCopilot('docked');
      } else {
        openCopilot('expanded');
      }
    };
    function resetFuturesConv() {
      if (state.replayingRun) return;
      state.convId = '';
      if (state.autoWidened && !state.userWidth) {
        state.autoWidened = false;
        syncDefaultDockWidth();
      }
      try { if (state.account) sessionStorage.removeItem(activeConversationKey()); } catch (e) {}
      var list = document.getElementById('futuresCopilotMsgs');
      if (list) list.innerHTML = '';
      renderFuturesWelcome();
    }
    document.getElementById('futuresNewConvBtn').onclick = resetFuturesConv;
    var fResetBtn = document.getElementById('futuresCtxResetBtn');
    if (fResetBtn) fResetBtn.onclick = resetFuturesConv;
    document.getElementById('futuresCopilotSend').onclick = function () {
      if (state.replayingRun) stopSavedRun(state.replayingRun);
      else if (state.streaming && state.abortCtrl) state.abortCtrl.abort();
      else sendPrompt();
    };
    var inp = document.getElementById('futuresCopilotInput');
    var speedWrap = document.getElementById('futuresSpeedToggle');
    if (speedWrap) {
      speedWrap.querySelectorAll('[data-fcp-speed]').forEach(function (b) {
        b.onclick = function () { setFuturesSpeedMode(b.getAttribute('data-fcp-speed') || 'compact'); };
      });
    }
    inp.addEventListener('input', function () {
      inp.style.height = 'auto';
      inp.style.height = Math.min(168, Math.max(44, inp.scrollHeight)) + 'px';
      showFuturesAC();
    });
    inp.addEventListener('keydown', function (ev) {
      var dd = document.getElementById('futuresAcDropdown');
      var ddOpen = dd && dd.style.display !== 'none' && fcpAc.items.length > 0;
      if (ddOpen) {
        if (ev.key === 'ArrowDown') { ev.preventDefault(); moveFuturesAC(1); return; }
        if (ev.key === 'ArrowUp') { ev.preventDefault(); moveFuturesAC(-1); return; }
        if (ev.key === 'Escape') { ev.preventDefault(); hideFuturesAC(); return; }
        if ((ev.key === 'Tab' || (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing)) && fcpAc.idx >= 0) {
          ev.preventDefault();
          selectFuturesMention(fcpAc.items[fcpAc.idx].id);
          return;
        }
      }
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        sendPrompt();
      }
    });
    var fcpMentionBtn = document.getElementById('futuresMentionBtn');
    if (fcpMentionBtn) {
      fcpMentionBtn.onclick = function () {
        if (!(state.teamEntitlement && state.teamEntitlement.enabled)) return;
        var pos = typeof inp.selectionStart === 'number' ? inp.selectionStart : inp.value.length;
        if (!_shared.extractAtMention || !_shared.extractAtMention(inp.value, pos)) {
          var before = inp.value.slice(0, pos), after = inp.value.slice(pos);
          var prefix = before && !/\s$/.test(before) ? before + ' @' : before + '@';
          inp.value = prefix + after;
          pos = prefix.length;
          if (inp.setSelectionRange) inp.setSelectionRange(pos, pos);
        }
        inp.focus();
        showFuturesAC();
      };
    }
    document.addEventListener('click', function (ev) {
      if (!ev.target.closest || (!ev.target.closest('#futuresAcDropdown') && !ev.target.closest('#futuresCopilotInput') && !ev.target.closest('#futuresMentionBtn'))) {
        hideFuturesAC();
      }
    });
    inp.addEventListener('paste', function (ev) {
      var items = ev.clipboardData && ev.clipboardData.items;
      if (!items) return;
      for (var i = 0; i < items.length; i++) {
        if (items[i].type && items[i].type.indexOf('image/') === 0) {
          var f = items[i].getAsFile();
          if (f) {
            ev.preventDefault();
            attachFcpImageFile(f);
            return;
          }
        }
      }
    });
    var fcpImgBtn = document.getElementById('fcpImgBtn');
    var fcpImgInp = document.getElementById('fcpImageInput');
    if (fcpImgBtn && fcpImgInp) {
      fcpImgBtn.onclick = function () { fcpImgInp.value = ''; fcpImgInp.click(); };
      fcpImgInp.onchange = function () { if (fcpImgInp.files && fcpImgInp.files[0]) attachFcpImageFile(fcpImgInp.files[0]); };
    }
    var fcpFbBtn = document.getElementById('fcpFeedbackBtn');
    if (fcpFbBtn) {
      fcpFbBtn.onclick = function () { if (window.PrismFeedback && window.PrismFeedback.open) window.PrismFeedback.open(); };
    }
    document.addEventListener('keydown', function (ev) {
      if ((ev.metaKey || ev.ctrlKey) && String(ev.key || '').toLowerCase() === 'k') {
        ev.preventDefault();
        if (!document.querySelector('dialog[open]')) toggleCopilot();
      }
    });

    var msgListEl = document.getElementById('futuresCopilotMsgs');
    if (msgListEl && !msgListEl._wbBound) {
      msgListEl._wbBound = true;
      msgListEl.addEventListener('click', function (ev) {
        var wb = ev.target && ev.target.closest && ev.target.closest('.team-wb-action-btn[data-wb-action]');
        if (wb && _shared.triggerWorkbenchAction) {
          ev.preventDefault();
          _shared.triggerWorkbenchAction(wb.dataset.wbAction, wb.dataset.wbTarget);
        }
      });
    }
    var restoredDock = window.PrismAgentSettings.hydrateDock?.('futuresShell', 'futuresCopilotShell', 'futuresCopilotLauncher');
    if (restoredDock) {
      state.openState = restoredDock;
      syncBodyLayout();
    }

    api('/api/me').then(function (r) { return r.ok ? r.json() : null; }).then(function (me) {
      if (me && me.user) state.account = me.user;
      state.features = (me && me.features && typeof me.features === 'object') ? me.features : {};
      state.teamEntitlement = (me && me.team_entitlement && typeof me.team_entitlement === 'object')
        ? me.team_entitlement
        : { enabled: false, tier: 'standard' };
      var gated = document.querySelectorAll('[data-feature-gate]');
      for (var gi = 0; gi < gated.length; gi++) {
        var gk = String(gated[gi].getAttribute('data-feature-gate') || '');
        var anyOn = gk.split(',').some(function (k) { return !!state.features[k.trim()]; });
        gated[gi].hidden = !anyOn;
      }
      renderFuturesWelcome();
      loadPersona();
      loadModels();
      if (state.openState !== 'closed') {
        restoreSavedConversation();
        return;
      }
      restoreDesktopCopilot();
    }).catch(function () {});

    renderContextBar();
  }

  window.PrismFuturesCopilot = {
    open: openCopilot,
    close: closeCopilot,
    toggle: toggleCopilot,
    openSettings: openSettings,
    openPersona: openFuturesPersonaDialog,
    intervene: function (promptText) {
      openCopilot('docked');
      sendPrompt(promptText);
    },
    setContext: function (ctx) {
      state.pageContext = Object.assign({ surface: 'futures_detail' }, ctx || {});
      renderContextBar();
    },
    setModel: function (mid) {
      if (mid) state.model = mid;
    },
    refreshMemory: function () {
      window.PrismAgentSettings.syncStatus();
    }
  };

  window.addEventListener('resize', function () {
    if (resizeFrame !== null) return;
    resizeFrame = window.requestAnimationFrame(function () {
      resizeFrame = null;
      syncDefaultDockWidth();
      var isDesktop = window.innerWidth > 900;
      if (desktopViewport === isDesktop) return;
      desktopViewport = isDesktop;
      if (isDesktop) {
        if (state.openState === 'closed') restoreDesktopCopilot();
        else openCopilot(state.openState, true);
      } else if (document.getElementById('futuresShell')?.classList.contains('copilot-split')) {
        suspendedDesktopState = state.openState;
        closeCopilotDrawer();
      }
    });
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountUI);
  } else {
    mountUI();
  }
}());
