/* Prism Copilot Shared Engine — Templates, Markdown, Multi-Seat Team Cards & Workbench Action Dispatch */
(function (global) {
  'use strict';

  var PRESET_NEGATIVE_RULES = [
    '排除 ST 与退市整理风险标的',
    '回避近5年 >85% 分位的单边追高',
    '日成交额低于 2 亿元不参与',
    '回避缺少现金流兑现的纯概念题材',
    '触及预设止损失效位无条件离场，不逆势补仓'
  ];

  var PERSONA_TEMPLATES = [
    {
      id: 'steady_core',
      name: '稳健底仓 · 龙头白马',
      fit: '适合日常稳健配置（新手推荐）',
      archetype: 'value',
      style: 'conservative',
      horizon: 'long',
      max_position_pct: 20,
      max_drawdown_pct: 10,
      allow_leverage: false,
      negative_rules: [
        '排除 ST 与退市整理风险标的',
        '回避近5年 >85% 分位的单边追高',
        '回避缺少现金流兑现的纯概念题材'
      ],
      note: '结论先行，优先核查扣非净利与经营现金流匹配度；估值高于历史 70% 分位时主动提示回调风险。',
      traits: [
        '财报分析必查经营现金流净额是否持续覆盖净利润',
        '政策预期快速拉升时不重仓追涨，优先等缩量回调机会'
      ]
    },
    {
      id: 'growth_trend',
      name: '主线景气 · 右侧趋势',
      fit: '适合跟踪 AI 算力 / 科技成长主线波段',
      archetype: 'trend',
      style: 'balanced',
      horizon: 'medium',
      max_position_pct: 25,
      max_drawdown_pct: 12,
      allow_leverage: false,
      negative_rules: [
        '排除 ST 与退市整理风险标的',
        '日成交额低于 2 亿元不参与',
        '触及预设止损失效位无条件离场，不逆势补仓'
      ],
      note: '聚焦订单排产与行业景气边际加速，每次推演必须给出明确的均线支撑位与破位止损线。',
      traits: [
        '优先选择有真实订单与业绩兑现的主线龙头或核心 ETF',
        '高位放量滞涨或有效跌破 20 日均线时果断减仓保护利润'
      ]
    },
    {
      id: 'cycle_cross',
      name: '产业供需 · 股期联动',
      fit: '适合大宗商品周期与上下游顺价研究',
      archetype: 'cycle',
      style: 'balanced',
      horizon: 'medium',
      max_position_pct: 25,
      max_drawdown_pct: 15,
      allow_leverage: true,
      negative_rules: [
        '排除 ST 与退市整理风险标的',
        '回避近5年 >85% 分位的单边追高',
        '触及预设止损失效位无条件离场，不逆势补仓'
      ],
      note: '必查近 5 年价格分位、期现基差与交易所仓单库存，严格区分供给收缩与终端需求真实回暖。',
      traits: [
        '看多周期品前先核对下游利润与开工率能否承接顺价',
        '商品价格处于近 5 年 85% 以上极高分位时重点防范利好兑现'
      ]
    },
    {
      id: 'catalyst_agile',
      name: '催化快反 · 小仓试错',
      fit: '适合结合风向与圈内情报捕捉短线预期差',
      archetype: 'trend',
      style: 'aggressive',
      horizon: 'short',
      max_position_pct: 15,
      max_drawdown_pct: 8,
      allow_leverage: false,
      negative_rules: [
        '排除 ST 与退市整理风险标的',
        '回避近5年 >85% 分位的单边追高',
        '日成交额低于 2 亿元不参与',
        '触及预设止损失效位无条件离场，不逆势补仓'
      ],
      note: '直奔核心催化增量与市场预期差；若盘口已提前抢跑大涨，必须第一时间警示冲高分化风险。',
      traits: [
        '圈内传闻必须交叉比对当日成交量能与前排龙头承接力度',
        '短线试错单笔亏损触及止损线立即离场，绝不拖成被动长线'
      ]
    },
    {
      id: 'defensive_yield',
      name: '低波红利 · 绝对收益',
      fit: '适合大资金防守底仓与期现套保对冲',
      archetype: 'defensive',
      style: 'conservative',
      horizon: 'long',
      max_position_pct: 20,
      max_drawdown_pct: 6,
      allow_leverage: true,
      negative_rules: [
        '排除 ST 与退市整理风险标的',
        '回避近5年 >85% 分位的单边追高',
        '日成交额低于 2 亿元不参与',
        '回避缺少现金流兑现的纯概念题材'
      ],
      note: '以本金安全与赔率确定性为第一优先级，重点评估股息率安全垫、自由现金流与极端情景压力测试。',
      traits: [
        '仅将连续三年分红稳定且自由现金流充沛的标的纳入底仓',
        '市场一致预期过热时主动分批降仓锁定确定性收益'
      ]
    }
  ];

  var PRESET_PERSONA_TRAITS = [
    '财报分析必查经营现金流净额是否持续覆盖净利润',
    '政策预期快速拉升时不重仓追涨，等量能企稳与回调机会',
    '优先选择有业绩兑现的主线龙头或 ETF，回避纯概念后排跟风',
    '圈内传闻必须与客观盘口涨跌、成交量及官方公告交叉核验',
    '单笔亏损触及止损红线无条件认错离场，绝不逆势向下摊平',
    '商品或个股处于近 5 年 85% 以上分位时主动提示冲高分化风险'
  ];

  var ACCEPTED_ENGINES = ['prism-native', 'team-advisory', 'team-owner'];

  var TRIAGE_LABELS = {
    L0_FAST: 'L0 极速直答',
    L1_DUAL: 'L1 专科双席联审',
    L2_ROUNDTABLE: 'L2 投决会圆桌对抗'
  };

  var STANCE_LABELS = {
    bullish: '偏多看涨',
    positive: '验证支持',
    constructive: '积极配置',
    neutral: '中性观察',
    cautious: '谨慎提示',
    bearish: '看空回避',
    veto: '风控一票否决'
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

  function setCssVar(name, val) {
    var root = global.document && global.document.documentElement;
    if (root && root.style && typeof root.style.setProperty === 'function') {
      root.style.setProperty(name, val);
    }
  }

  function renderSimpleMarkdown(raw) {
    var src = String(raw || '').replace(/\r\n/g, '\n').replace(/\$([^$\n]{1,64})\$/g, function (m, inner) {
      var c = inner
        .replace(/\\(?:ge|geq)\b\s*/g, '≥ ')
        .replace(/\\(?:le|leq)\b\s*/g, '≤ ')
        .replace(/\\(?:rightarrow|to)\b\s*/g, '→ ')
        .replace(/\\(?:approx)\b\s*/g, '≈ ')
        .replace(/\\(?:pm)\b\s*/g, '±')
        .replace(/\\(?:times)\b\s*/g, '× ')
        .replace(/\\%/g, '%')
        .replace(/\s{2,}/g, ' ')
        .trim();
      return /\\[a-zA-Z]+/.test(c) ? m : c;
    });
    if (!src.trim()) return '';
    var lines = src.split('\n');
    var out = [];
    var inList = false;
    var inCode = false;
    var codeBuf = [];
    var tableRows = [];

    function flushList() {
      if (inList) { out.push('</ul>'); inList = false; }
    }
    function inlineFmt(text) {
      return esc(text)
        .replace(/`([^`]+)`/g, '<code>$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    }
    function flushTable() {
      if (!tableRows.length) return;
      var header = tableRows[0];
      var body = tableRows.slice(1).filter(function (r) {
        return !r.every(function (c) { return /^[-:\s]+$/.test(c); });
      });
      var ths = header.map(function (c) { return '<th>' + inlineFmt(c) + '</th>'; }).join('');
      var trs = body.map(function (r) {
        return '<tr>' + r.map(function (c) { return '<td>' + inlineFmt(c) + '</td>'; }).join('') + '</tr>';
      }).join('');
      out.push('<table><thead><tr>' + ths + '</tr></thead><tbody>' + trs + '</tbody></table>');
      tableRows = [];
    }

    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (line.trim().indexOf('```') === 0) {
        flushList(); flushTable();
        if (!inCode) { inCode = true; codeBuf = []; }
        else { out.push('<pre><code>' + esc(codeBuf.join('\n')) + '</code></pre>'); inCode = false; }
        continue;
      }
      if (inCode) { codeBuf.push(line); continue; }

      var trimmed = line.trim();
      if (/^\|.+\|$/.test(trimmed)) {
        flushList();
        tableRows.push(trimmed.slice(1, -1).split('|').map(function (c) { return c.trim(); }));
        continue;
      } else {
        flushTable();
      }

      if (!trimmed) { flushList(); continue; }
      if (/^#{1,4}\s+/.test(trimmed)) {
        flushList();
        var lvl = Math.min(4, trimmed.match(/^#+/)[0].length);
        out.push('<h' + lvl + '>' + inlineFmt(trimmed.replace(/^#{1,4}\s+/, '')) + '</h' + lvl + '>');
      } else if (/^>\s?/.test(trimmed)) {
        flushList();
        out.push('<blockquote><p>' + inlineFmt(trimmed.replace(/^>\s?/, '')) + '</p></blockquote>');
      } else if (/^[-*•]\s+/.test(trimmed) || /^\d+\.\s+/.test(trimmed)) {
        if (!inList) { out.push('<ul>'); inList = true; }
        out.push('<li>' + inlineFmt(trimmed.replace(/^([-*•]|\d+\.)\s+/, '')) + '</li>');
      } else {
        flushList();
        out.push('<p>' + inlineFmt(trimmed) + '</p>');
      }
    }
    flushList(); flushTable();
    if (inCode && codeBuf.length) out.push('<pre><code>' + esc(codeBuf.join('\n')) + '</code></pre>');
    return out.join('');
  }

  function isAcceptedEngine(engine) {
    return ACCEPTED_ENGINES.indexOf(String(engine || '')) >= 0;
  }

  function isTeamEngine(engine) {
    return engine === 'team-advisory' || engine === 'team-owner';
  }

  function triageLabel(level) {
    var k = String(level || '').toUpperCase();
    return TRIAGE_LABELS[k] || (k || '');
  }

  function engineBadgeMeta(engine, level) {
    var tLbl = triageLabel(level);
    if (engine === 'team-owner') {
      return { label: '全席位投决团队 · 主理人', badgeClass: 'is-owner', tierText: tLbl };
    }
    if (engine === 'team-advisory') {
      return { label: '投研团队协同 · VIP 席位', badgeClass: 'is-vip', tierText: tLbl };
    }
    return { label: 'PRISM', badgeClass: 'is-native', tierText: tLbl };
  }

  function renderTeamHeaderBadge(engine, level) {
    if (!isTeamEngine(engine)) return '';
    var meta = engineBadgeMeta(engine, level);
    return '<span class="copilot-engine-badge ' + meta.badgeClass + '">' +
      '<svg class="ceb-dot" viewBox="0 0 8 8" width="7" height="7" aria-hidden="true"><circle cx="4" cy="4" r="3.5"/></svg>' +
      '<span>' + esc(meta.label) + '</span>' +
      (meta.tierText ? '<em>' + esc(meta.tierText) + '</em>' : '') +
      '</span>';
  }

  function renderTeamBanner(teamMeta, engine) {
    if (!teamMeta || typeof teamMeta !== 'object') return '';
    var level = teamMeta.triage_level || '';
    var seats = Array.isArray(teamMeta.seats) ? teamMeta.seats : [];
    var wallMode = engine === 'team-advisory'
      ? '独立无状态投顾（隔绝内部账户）'
      : (engine === 'team-owner' ? '全权限主理人视图' : '');
    var label = triageLabel(level) || teamMeta.triage_label_cn || '多席位协同';
    return '<div class="team-triage-banner" data-triage="' + escAttr(level) + '">' +
      '<div class="team-triage-banner__left">' +
        '<span class="team-triage-pill">' + esc(label) + '</span>' +
        (teamMeta.reason_cn ? '<span class="team-triage-reason">' + esc(teamMeta.reason_cn) + '</span>' : '') +
      '</div>' +
      '<div class="team-triage-banner__right">' +
        (seats.length ? '<span class="team-triage-count">' + esc(String(seats.length)) + ' 席协同</span>' : '') +
        (wallMode ? '<span class="team-wall-badge">' + esc(wallMode) + '</span>' : '') +
      '</div>' +
    '</div>';
  }

  function _stanceClass(stance) {
    var s = String(stance || '').toLowerCase();
    if (s === 'bullish' || s === 'positive' || s === 'constructive') return 'is-positive';
    if (s === 'bearish' || s === 'veto' || s === 'cautious' || s === 'warning') return 'is-cautious';
    return 'is-neutral';
  }

  function renderTeamSeatCards(seatCards) {
    if (!Array.isArray(seatCards) || !seatCards.length) return '';
    return '<div class="team-seat-grid">' + seatCards.map(function (card) {
      if (!card || typeof card !== 'object') return '';
      var stanceKey = String(card.stance || 'neutral').toLowerCase();
      var stanceLabel = card.stance_cn || STANCE_LABELS[stanceKey] || card.stance || '研判';
      var speaker = card.speaker_name_cn || card.name || card.seat_id || '投研专席';
      var title = card.seat_title_cn || card.role || '';
      var summary = card.summary_cn || card.summary || '';
      return '<article class="team-seat-card ' + _stanceClass(stanceKey) + '" data-seat-id="' + escAttr(card.seat_id || '') + '">' +
        '<header class="team-seat-card__hd">' +
          '<div class="team-seat-card__who">' +
            '<span class="team-seat-card__avatar" aria-hidden="true">' + esc(String(speaker).slice(0, 1)) + '</span>' +
            '<div class="team-seat-card__titles">' +
              '<strong>' + esc(speaker) + '</strong>' +
              (title ? '<span>' + esc(title) + '</span>' : '') +
            '</div>' +
          '</div>' +
          '<span class="team-seat-pill ' + _stanceClass(stanceKey) + '">' + esc(stanceLabel) + '</span>' +
        '</header>' +
        (summary ? '<p class="team-seat-card__summary">' + esc(summary) + '</p>' : '') +
      '</article>';
    }).join('') + '</div>';
  }

  function renderWorkbenchActionBar(actions) {
    if (!Array.isArray(actions) || !actions.length) return '';
    var btns = actions.map(function (act) {
      if (!act || typeof act !== 'object') return '';
      var kind = String(act.action || act.type || '').trim();
      var params = (act.params && typeof act.params === 'object') ? act.params : {};
      var target = String(act.target || act.symbol || act.ticker || act.mode || params.symbol || params.ticker || params.mode || '').trim();
      var label = String(act.label || target || kind).trim();
      if (!kind || !label) return '';
      return '<button type="button" class="team-wb-action-btn" data-wb-action="' + escAttr(kind) + '" data-wb-target="' + escAttr(target) + '">' +
        esc(label) + ' ↗</button>';
    }).filter(Boolean);
    if (!btns.length) return '';
    return '<div class="team-workbench-actions">' +
      '<span class="team-workbench-actions__lbl">联动跳转</span>' +
      btns.join('') +
    '</div>';
  }

  function triggerWorkbenchAction(kind, target) {
    var k = String(kind || '').trim();
    var t = String(target || '').trim();
    var doc = global.document;
    var loc = global.location;
    if ((k === 'open_stock' || k === 'focus_ticker') && t) {
      if (global.PrismActionBus && typeof global.PrismActionBus.handleIntent === 'function') {
        return global.PrismActionBus.handleIntent({ type: 'open_stock', symbol: t }, {});
      }
      if (global.App && typeof global.App.loadStock === 'function') {
        global.App.loadStock(t);
        return true;
      }
      if (loc) loc.href = '/prism?mode=market&ticker=' + encodeURIComponent(t);
      return true;
    }
    if ((k === 'open_futures' || k === 'focus_futures') && t) {
      if (loc && loc.pathname && loc.pathname.indexOf('/futures') === 0 && doc) {
        loc.href = '/futures?symbol=' + encodeURIComponent(t);
      } else if (loc) {
        loc.href = '/futures?symbol=' + encodeURIComponent(t);
      }
      return true;
    }
    if (k === 'open_workspace' && t) {
      if (global.App && typeof global.App.switchMode === 'function') {
        global.App.switchMode(t);
        return true;
      }
      if (loc) loc.href = '/prism?mode=' + encodeURIComponent(t);
      return true;
    }
    if (k === 'highlight_screener_picks') {
      if (global.PrismActionBus && typeof global.PrismActionBus.handleIntent === 'function') {
        return global.PrismActionBus.handleIntent({ type: 'open_screener', preset: t || '' }, {});
      }
      if (global.App && typeof global.App.switchMode === 'function') {
        global.App.switchMode('market');
        return true;
      }
      if (loc) loc.href = '/prism?mode=screener';
      return true;
    }
    return false;
  }

  function dispatchWorkbenchActions(actions, opts) {
    if (!Array.isArray(actions) || !actions.length) return [];
    var defer = Boolean(opts && opts.defer);
    var receipts = [];
    actions.forEach(function (act) {
      if (!act || typeof act !== 'object') return;
      if (act.ui_intent && global.PrismActionBus && typeof global.PrismActionBus.handleIntent === 'function') {
        var r = global.PrismActionBus.handleIntent(act.ui_intent, { defer: defer });
        if (r) receipts.push(r);
      }
    });
    return receipts;
  }

  var TEAM_MENTION_CATALOG = [
    { id: 'committee', mention: '@投委会', name: '投委会 · 圆桌会诊', role: '多席位联合研判 + 红队挑刺 + 盲审裁决', badge: '圆桌', teamMode: 'roundtable', targetSeat: '', ownerOnly: false },
    { id: 'router', mention: '@阿比', name: '阿比 · 前台分诊官', role: '自动识别问题复杂度并分派对应席位', badge: '分诊', teamMode: 'auto', targetSeat: 'router', ownerOnly: false },
    { id: 'commodities', mention: '@司南', name: '司南 · 大宗与跨市策略官', role: '96 品种期货期限结构、基差、仓单库存与展期', badge: '商品', teamMode: 'direct', targetSeat: 'commodities', ownerOnly: false },
    { id: 'quant', mention: '@织网', name: '织网 · 量化因子与扫描官', role: '全市场因子选股、股息率与技术形态扫描', badge: '量化', teamMode: 'direct', targetSeat: 'quant', ownerOnly: false },
    { id: 'analyst', mention: '@望远', name: '望远 · 深度调研官', role: 'A 股基本面、财报质量与估值分位核验', badge: '调研', teamMode: 'direct', targetSeat: 'analyst', ownerOnly: false },
    { id: 'intel', mention: '@德文', name: '德文 · 盯盘哨兵', role: '事件雷达、龙虎榜席位与突发催化跟踪', badge: '情报', teamMode: 'direct', targetSeat: 'intel', ownerOnly: false },
    { id: 'cio', mention: '@泰山', name: '泰山 · 主投资官', role: '多头核心逻辑、赔率盈亏比与配置建议', badge: '主投', teamMode: 'direct', targetSeat: 'cio', ownerOnly: false },
    { id: 'cro', mention: '@蓝金', name: '蓝金 · 红队挑刺官', role: '逆向证伪、脆弱点压力测试与否决边界', badge: '红队', teamMode: 'direct', targetSeat: 'cro', ownerOnly: false },
    { id: 'arbiter', mention: '@雪豹', name: '雪豹 · 盲审裁判', role: '去身份偏见终裁与破局验证触发条件', badge: '终裁', teamMode: 'direct', targetSeat: 'arbiter', ownerOnly: false },
    { id: 'discipline', mention: '@铁面', name: '铁面 · 纪委督察官', role: '事实溯源审计与无状态投顾隔离边界核查', badge: '督察', teamMode: 'direct', targetSeat: 'discipline', ownerOnly: false },
    { id: 'gatekeeper', mention: '@德牧', name: '德牧 · 风控闸门官', role: '六道风控闸门与集中度上限硬检（主理人）', badge: '风控', teamMode: 'direct', targetSeat: 'gatekeeper', ownerOnly: true },
    { id: 'trader', mention: '@追风', name: '追风 · 持仓执行官', role: '实盘影子组合调仓、滑点与执行复核（主理人）', badge: '交易', teamMode: 'direct', targetSeat: 'trader', ownerOnly: true },
    { id: 'auditor', mention: '@寻迹', name: '寻迹 · 收盘审计官', role: 'T+5/T+20 归因复盘与预测误差审计（主理人）', badge: '审计', teamMode: 'direct', targetSeat: 'auditor', ownerOnly: true },
    { id: 'cfo', mention: '@金毛', name: '金毛 · 首席财务官', role: '算力账本、供应商配额与盈亏平衡核算（主理人）', badge: '财务', teamMode: 'direct', targetSeat: 'cfo', ownerOnly: true },
    { id: 'cto', mention: '@小猎豹', name: '小猎豹 · 自进化工程师', role: '系统工单追踪、缺陷提案与闭环核验（主理人）', badge: '研发', teamMode: 'direct', targetSeat: 'cto', ownerOnly: true },
    { id: 'kaizen', mention: '@观局', name: '观局 · 战略进化官', role: '跨周席位胜率评估与架构演进建言（主理人）', badge: '进化', teamMode: 'direct', targetSeat: 'kaizen', ownerOnly: true }
  ];

  var TEAM_DROPDOWN_PRESETS = [
    { value: 'team:auto', label: '投研团队 · 智能分诊（默认）', teamMode: 'auto', targetSeat: null },
    { value: 'team:roundtable', label: '投委会 · 多席协同圆桌', teamMode: 'roundtable', targetSeat: null },
    { value: 'team:commodities', label: '司南 · 大宗商品与期现', teamMode: 'direct', targetSeat: 'commodities' },
    { value: 'team:quant', label: '织网 · 量化因子与选股', teamMode: 'direct', targetSeat: 'quant' },
    { value: 'team:analyst', label: '望远 · 个股深度调研', teamMode: 'direct', targetSeat: 'analyst' },
    { value: 'team:cro', label: '蓝金 · 红队风险挑刺', teamMode: 'direct', targetSeat: 'cro' }
  ];

  function extractAtMention(value, caretPos) {
    var text = String(value || '');
    var pos = typeof caretPos === 'number' && caretPos >= 0 ? Math.min(caretPos, text.length) : text.length;
    var before = text.slice(0, pos);
    var match = before.match(/(^|[\s([{\u3000,，。；;])@([^\s@/]*)$/);
    if (!match) return null;
    var atStart = before.length - match[2].length - 1;
    return {
      query: match[2],
      start: atStart,
      end: pos
    };
  }

  function filterTeamMentions(query, entitlement) {
    var ent = entitlement && typeof entitlement === 'object' ? entitlement : {};
    if (!ent.enabled) return [];
    var isOwner = ent.tier === 'studio_owner';
    var q = String(query || '').trim().toLowerCase();
    return TEAM_MENTION_CATALOG.filter(function (seat) {
      if (seat.ownerOnly && !isOwner) return false;
      if (!q) return true;
      return (
        seat.id.toLowerCase().indexOf(q) >= 0 ||
        seat.mention.toLowerCase().indexOf(q) >= 0 ||
        seat.name.toLowerCase().indexOf(q) >= 0 ||
        seat.badge.toLowerCase().indexOf(q) >= 0 ||
        seat.role.toLowerCase().indexOf(q) >= 0
      );
    });
  }

  function applyTeamMention(value, caretPos, mentionToken) {
    var text = String(value || '');
    var pos = typeof caretPos === 'number' && caretPos >= 0 ? Math.min(caretPos, text.length) : text.length;
    var hit = extractAtMention(text, pos);
    var token = String(mentionToken || '').trim();
    if (!token) return { value: text, caret: pos };
    if (hit) {
      var prefix = text.slice(0, hit.start);
      var suffix = text.slice(hit.end);
      var inserted = token + (suffix && /^\s/.test(suffix) ? '' : ' ');
      return { value: prefix + inserted + suffix, caret: (prefix + inserted).length };
    }
    var before = text.slice(0, pos);
    var after = text.slice(pos);
    var needSpace = before.length > 0 && !/\s$/.test(before);
    var ins = (needSpace ? ' ' : '') + token + ' ';
    return { value: before + ins + after, caret: (before + ins).length };
  }

  function resolveQuestionTargetSeat(question, selectionValue, entitlement, fallbackModel) {
    var ent = entitlement && typeof entitlement === 'object' ? entitlement : {};
    var enabled = !!ent.enabled;
    var isOwner = ent.tier === 'studio_owner';
    var sel = String(selectionValue || '').trim();
    var q = String(question || '');
    var explicitSeat = null;
    if (enabled) {
      for (var i = 0; i < TEAM_MENTION_CATALOG.length; i++) {
        var item = TEAM_MENTION_CATALOG[i];
        if (item.ownerOnly && !isOwner) continue;
        if (q.indexOf(item.mention) >= 0) {
          explicitSeat = item;
          break;
        }
      }
    }
    if (!enabled) {
      return { isTeam: false, teamMode: 'native', targetSeat: null, modelId: sel && sel.indexOf('team:') !== 0 ? sel : (fallbackModel || null) };
    }
    if (explicitSeat) {
      return {
        isTeam: true,
        teamMode: explicitSeat.teamMode,
        targetSeat: explicitSeat.targetSeat || null,
        modelId: fallbackModel || null
      };
    }
    if (sel.indexOf('team:') === 0) {
      var preset = TEAM_DROPDOWN_PRESETS.find(function (p) { return p.value === sel; }) || TEAM_DROPDOWN_PRESETS[0];
      return {
        isTeam: true,
        teamMode: preset.teamMode,
        targetSeat: preset.targetSeat,
        modelId: fallbackModel || null
      };
    }
    return {
      isTeam: false,
      teamMode: 'native',
      targetSeat: null,
      modelId: sel || fallbackModel || null
    };
  }

  global.PrismCopilotShared = {
    PRESET_NEGATIVE_RULES: PRESET_NEGATIVE_RULES,
    PERSONA_TEMPLATES: PERSONA_TEMPLATES,
    PRESET_PERSONA_TRAITS: PRESET_PERSONA_TRAITS,
    ACCEPTED_ENGINES: ACCEPTED_ENGINES,
    TEAM_MENTION_CATALOG: TEAM_MENTION_CATALOG,
    TEAM_DROPDOWN_PRESETS: TEAM_DROPDOWN_PRESETS,
    esc: esc,
    escAttr: escAttr,
    setCssVar: setCssVar,
    renderSimpleMarkdown: renderSimpleMarkdown,
    isAcceptedEngine: isAcceptedEngine,
    isTeamEngine: isTeamEngine,
    triageLabel: triageLabel,
    engineBadgeMeta: engineBadgeMeta,
    renderTeamHeaderBadge: renderTeamHeaderBadge,
    renderTeamBanner: renderTeamBanner,
    renderTeamSeatCards: renderTeamSeatCards,
    renderWorkbenchActionBar: renderWorkbenchActionBar,
    triggerWorkbenchAction: triggerWorkbenchAction,
    dispatchWorkbenchActions: dispatchWorkbenchActions,
    extractAtMention: extractAtMention,
    filterTeamMentions: filterTeamMentions,
    applyTeamMention: applyTeamMention,
    resolveQuestionTargetSeat: resolveQuestionTargetSeat
  };
}(typeof window !== 'undefined' ? window : globalThis));
