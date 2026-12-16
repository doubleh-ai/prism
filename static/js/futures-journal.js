(() => {
  'use strict';
  const panel = document.getElementById('journal-study');
  if (!panel) return;
  const by = id => panel.querySelector('#journal-' + id);
  const symbol = panel.dataset.symbol;
  const isCU = symbol === 'CU';
  const base = '/api/futures/' + encodeURIComponent(symbol);
  const examples = {
    CU: [
      ['综合研究', '沪铜行情、技术、持仓、仓单、基差、月差和机构观点是否一致？'],
      ['基差与月差', '沪铜基差和月差能否相互印证？'],
    ],
    JM: [
      ['供需原因', '近月相对走强，是进口收紧还是焦企补库？'],
      ['近远月价差', '两份合约的价差怎么走？'],
      ['持仓变化', '持仓变化能说明资金在做多吗？'],
    ],
    RB: [
      ['去库原因', '这周螺纹钢去库，是需求回暖还是钢厂减产？'],
      ['厂库与社库', '社库和厂库的变化一致吗？'],
      ['终端采购', '终端采购能印证需求吗？'],
    ],
    M: [
      ['去库原因', '豆粕去库是需求拉动还是压榨变化？'],
      ['油厂库存', '原料豆和豆粕库存变化一致吗？'],
      ['压榨进度', '实际压榨达到计划了吗？'],
    ],
    EC: [
      ['运价指数', '欧线结算运价指数最近一期怎么变了？'],
      ['交割结算', 'EC2611 的三次定价如何影响交割结算？'],
      ['停航影响', '停航公告能说明运力减少吗？'],
    ],
  };
  const sectionScopes = {
    price: 'CU0 连续日线行情',
    technical: '连续收盘 · EMA20/EMA60',
    positioning: '连续持仓与分列会员席位',
    inventory: '上期所铜仓单总计',
    basis: '现货报价 − 主力合约期价',
    spread: '交易所最远月 − 最近月结算价',
    institutions: '有效期内具名机构研报',
  };
  const sectionStatusLabels = {
    available: '已核对',
    stale: '数据待更新',
    unavailable: '上游缺项',
    conflict: '口径或数据冲突',
  };
  const reviewLabels = {
    supported: '原判断得到支持',
    contradicted: '原判断未获支持',
    observed: '已记录核对结果（不计胜负）',
    pending: '等待目标日盘后披露',
    unverifiable: '原依据不可核验（不计入印证率）',
  };
  let owner = null;
  let generation = 0;
  let listGeneration = 0;
  let current = null;
  let busy = false;
  function make(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, action, cls) {
    const element = make('button', label, cls);
    element.type = 'button';
    element.addEventListener('click', action);
    return element;
  }
  function fmtSigned(val) {
    if (!Number.isFinite(val)) return '待核';
    return val > 0 ? '+' + val : String(val);
  }
  function extractContracts(text, extraRows) {
    const combined = [text || '', ...(extraRows || []).map(r => r && r.value ? r.value : '')].join(' ');
    const found = combined.match(/\bCU\d{4}\b/gi) || [];
    const unique = [];
    for (const code of found) {
      const upper = code.toUpperCase();
      if (!unique.includes(upper)) unique.push(upper);
    }
    return unique;
  }
  function shanghai(value) {
    if (!value) return '';
    const time = new Date(value);
    return Number.isFinite(time.valueOf()) ? new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
    }).format(time) + ' 北京时间' : String(value);
  }
  function status(message) { by('status').textContent = message; }
  function busyForm(value) {
    busy = value;
    by('submit').disabled = value;
    by('presets').querySelectorAll('button').forEach(b => { b.disabled = value; });
  }
  function initCUUi() {
    if (!isCU) return;
    const head = panel.querySelector('.journal-study-head');
    const subtitle = head && head.querySelector('.journal-study-meta');
    if (subtitle) {
      subtitle.textContent = '先看证据，选好方向再保存。到期按原合约复盘。';
    }
    if (head && !panel.querySelector('.journal-cu-help')) {
      const help = make('details', null, 'journal-cu-help');
      help.setAttribute('aria-label', '沪铜多维核对与联合判断规则说明');
      const helpHead = make('summary', '联合判断与核验规则', 'journal-cu-help-head');
      const helpBody = make(
        'p',
        '提问不自动保存。同一天的盘后数据齐备后，可以一起跟踪基差和月差。目标日 16:00 后核对两项变化，缺报就等待，换月或口径变更不判输赢。',
        'journal-study-meta'
      );
      help.append(helpHead, helpBody);
      head.after(help);
    }
    const customBox = by('custom');
    if (customBox) {
      // Keep the answer directly below its input, regardless of the number of saved records.
      panel.append(by('status'), by('analysis'), by('saved'));
      customBox.open = true;
      const customSummary = customBox.querySelector('summary');
      if (customSummary) customSummary.textContent = '沪铜多维提问与联合判断查证';
      const customLabel = customBox.querySelector('label[for="journal-question"]') || by('form')?.querySelector('label');
      if (customLabel) {
        customLabel.textContent = '输入问题或选择下方示例';
      }
    }
  }
  function reset() {
    generation++;
    listGeneration++;
    current = null;
    busyForm(false);
    by('analysis').replaceChildren();
    by('list').replaceChildren();
    status('');
  }
  function clearAccount() {
    reset();
    by('question').value = '';
    owner = null;
    by('saved').open = false;
  }
  async function api(path, method = 'GET', body) {
    const headers = {'X-Requested-With': 'XMLHttpRequest'};
    if (owner) headers['X-Prism-Account'] = owner;
    if (body) headers['Content-Type'] = 'application/json';
    const response = await fetch(path, {method, headers, cache: 'no-store', credentials: 'same-origin',
      body: body ? JSON.stringify(body) : undefined});
    if (response.status === 401) { clearAccount(); location.replace('/login'); throw new Error('请重新登录。'); }
    const data = response.status === 204 ? null : await response.json();
    if (!response.ok) {
      const detail = typeof data?.detail === 'string' ? data.detail : '';
      if (response.status === 409 && detail.includes('账号')) { clearAccount(); status('账号已切换，请重新读取。'); }
      throw new Error(detail || '请求未完成，请稍后再试。');
    }
    return data;
  }
  async function identify() {
    const user = (await api('/api/me')).user;
    if (!user || (owner && owner !== user)) {
      clearAccount(); status('账号已切换，请重新读取。'); throw new Error('账号已切换，请重新读取。');
    }
    owner = user;
  }
  function evidenceList(rows) {
    const list = make('ul', null, 'journal-evidence');
    for (const row of rows) {
      const item = make('li', row.label + ' · ' + row.value);
      const timeLabel = row.as_of ? ('可见于 ' + shanghai(row.as_of) + ' ') : '采集时点待核 ';
      const src = make('small', (row.data_date ? '数据日 ' + row.data_date + ' · ' : '') + timeLabel);
      try {
        const url = new URL(row.source_url);
        if (!['https:', 'http:'].includes(url.protocol)) throw new Error();
        const link = make('a', row.source_name || '来源');
        link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer'; src.append(link);
      } catch (_) { src.append(row.source_name || ''); }
      item.append(src); list.append(item);
    }
    return list;
  }
  function evidence(rows, openByDefault = false) {
    const box = make('details');
    if (openByDefault) box.open = true;
    box.append(make('summary', '查看证据（' + rows.length + '）'));
    box.append(evidenceList(rows));
    return box;
  }
  function renderCallout(kind, title, items) {
    const box = make('div', null, 'journal-callout journal-callout--' + kind);
    box.setAttribute('role', 'note');
    box.append(make('strong', title + '（' + items.length + '）'));
    const list = make('ul', null, 'journal-callout-list');
    for (const text of items) list.append(make('li', text));
    box.append(list);
    return box;
  }
  function renderSectionsView(doc) {
    const wrap = make('div', null, 'journal-sections-wrap');
    if (Array.isArray(doc.conflicts) && doc.conflicts.length) {
      wrap.append(renderCallout('conflict', '信号分歧', doc.conflicts));
    }
    if (Array.isArray(doc.gaps) && doc.gaps.length) {
      wrap.append(renderCallout('gap', '尚不能确认', doc.gaps));
    }
    const grid = make('div', null, 'journal-sections');
    for (const sec of doc.sections || []) {
      const secStatus = sec.status || 'unavailable';
      const card = make('article', null, 'journal-section-card');
      card.dataset.sectionKey = sec.key || '';
      card.dataset.status = secStatus;

      const head = make('div', null, 'journal-section-head');
      const titleGroup = make('div', null, 'journal-section-title');
      titleGroup.append(
        make('h4', sec.label || sec.key),
        make('span', sectionScopes[sec.key] || '同口径核对', 'journal-section-scope')
      );
      const badge = make('span', sectionStatusLabels[secStatus] || secStatus, 'journal-section-badge');
      badge.dataset.status = secStatus;
      head.append(titleGroup, badge);

      const meta = make('div', null, 'journal-section-meta');
      meta.append(make('span', '交易日 ' + (sec.data_date || '待核')));
      if (sec.unit) meta.append(make('span', '单位 ' + sec.unit));
      const contracts = extractContracts(sec.text, sec.evidence);
      if (contracts.length) meta.append(make('span', '合约 ' + contracts.join(' / ')));

      const body = make('p', sec.text || '', 'journal-section-text');
      card.append(head, meta, body);

      const evWrap = make('div', null, 'journal-section-evidence');
      if (Array.isArray(sec.evidence) && sec.evidence.length) {
        const list = make('ul', null, 'journal-evidence journal-evidence--inline');
        for (const row of sec.evidence) {
          const lineText = (sec.evidence.length > 1 || (row.value && row.value !== sec.text))
            ? (row.label + ' · ' + row.value)
            : (row.label + '凭据');
          const item = make('li', lineText);
          const timeLabel = row.as_of ? ('可见于 ' + shanghai(row.as_of) + ' ') : '采集时点待核 ';
          const src = make('small', (row.data_date ? '数据日 ' + row.data_date + ' · ' : '') + timeLabel);
          try {
            const url = new URL(row.source_url);
            if (!['https:', 'http:'].includes(url.protocol)) throw new Error();
            const link = make('a', row.source_name || '来源');
            link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer';
            src.append(link);
          } catch (_) { src.append(row.source_name || ''); }
          item.append(src);
          list.append(item);
        }
        evWrap.append(list);
      } else {
        evWrap.append(make('p', '暂无可核验上游凭据。', 'journal-section-missing'));
      }
      card.append(evWrap);
      grid.append(card);
    }
    wrap.append(grid);
    return wrap;
  }
  function renderCombinedBaseline(baseData, ruleText) {
    const box = make('div', null, 'journal-baseline-box');
    const dirLabel = baseData.direction === 'near_strength'
      ? '近端走强'
      : (baseData.direction === 'near_weakness' ? '近端走弱' : (baseData.direction || '待核'));
    const header = make(
      'p',
      '锁定方向：' + dirLabel + ' · 基准日 ' + (baseData.period || '待核') + ' → 目标日 ' + (baseData.target || '待核') + '（上海时间 16:00 后核对）',
      'journal-baseline-head'
    );
    const grid = make('div', null, 'journal-baseline-grid');
    const basisSrc = baseData.proof?.basis?.source?.name || '';
    const spreadSrc = baseData.proof?.spread?.source?.name || '';
    const unit = baseData.unit || '';

    const basisCard = make('div', null, 'journal-baseline-metric');
    basisCard.append(
      make('span', '基线一 · 期现基差（现货 − ' + (baseData.futures_contract || '主力') + '）', 'journal-baseline-label'),
      make('strong', fmtSigned(baseData.value) + (unit ? ' ' + unit : ''), 'journal-baseline-value'),
      make('small', '锁定主力 ' + (baseData.futures_contract || '待核') + (basisSrc ? ' · 来源 ' + basisSrc : ''), 'journal-study-meta')
    );

    const spreadCard = make('div', null, 'journal-baseline-metric');
    spreadCard.append(
      make('span', '基线二 · 跨期月差（' + (baseData.far_contract || '远月') + ' − ' + (baseData.near_contract || '近月') + '）', 'journal-baseline-label'),
      make('strong', fmtSigned(baseData.spread) + (unit ? ' ' + unit : ''), 'journal-baseline-value'),
      make('small', '锁定远近月 ' + (baseData.far_contract || '待核') + ' / ' + (baseData.near_contract || '待核') + (spreadSrc ? ' · 来源 ' + spreadSrc : ''), 'journal-study-meta')
    );

    grid.append(basisCard, spreadCard);

    const isStrength = baseData.direction === 'near_strength';
    const supportCond = isStrength
      ? ('支持条件：期现基差高于 ' + fmtSigned(baseData.value) + ' ' + unit + '，且跨期月差低于 ' + fmtSigned(baseData.spread) + ' ' + unit + '。')
      : ('支持条件：期现基差低于 ' + fmtSigned(baseData.value) + ' ' + unit + '，且跨期月差高于 ' + fmtSigned(baseData.spread) + ' ' + unit + '。');
    const invalidBox = make('div', null, 'journal-invalidation-box');
    invalidBox.append(
      make('p', supportCond, 'journal-study-meta'),
      make('p', '失效与免判边界 · 两项均反向才算反证，分歧或持平只记录。缺报待核，换月、单位或来源变化不判输赢。', 'journal-study-meta')
    );
    if (ruleText) {
      const original = make('details');
      original.append(make('summary', '查看完整规则'), make('p', ruleText, 'journal-study-meta'));
      invalidBox.append(original);
    }

    box.append(header, grid, invalidBox);
    return box;
  }
  function fillReviewResult(container, next) {
    container.className = 'journal-review';
    container.dataset.status = next.status || 'observed';
    if (next.reason_code) container.dataset.reasonCode = next.reason_code;
    else delete container.dataset.reasonCode;
    const headRow = make('div', null, 'journal-review-head');
    let modeLabel = next.auto_reconciled ? '后台已自动对账' : '到期复盘核对';
    if (next.reason_code === 'cu_contract_roll') modeLabel = '合约换月免判';
    else if (next.status === 'unverifiable' && (next.headline === '计价口径变化' || next.headline === '来源变化')) {
      modeLabel = '口径变更免判';
    } else if (next.status === 'unverifiable') {
      modeLabel = '历史基线待核';
    }
    const badge = make('span', modeLabel + ' · ' + (reviewLabels[next.status] || next.status), 'journal-review-badge');
    badge.dataset.status = next.status || 'observed';
    headRow.append(badge);
    if (next.as_of) headRow.append(make('small', shanghai(next.as_of), 'journal-study-meta'));
    container.replaceChildren(headRow, make('h4', next.headline), make('p', next.explanation));
    if (next.evidence?.length) container.append(evidence(next.evidence, true));
  }
  async function ask() {
    const question = by('question').value.trim();
    if (busy || !question) { if (!question) by('question').focus(); return; }
    const rev = ++generation, session = by('session').value;
    current = null; by('analysis').replaceChildren(); busyForm(true); status('正在核对资料…');
    try {
      await identify();
      if (rev !== generation) return;
      const answer = await api(base + '/research', 'POST', {question, session});
      if (rev !== generation) return;
      current = answer;
      const output = by('analysis');
      const hasSections = Array.isArray(answer.sections) && answer.sections.length > 0;
      output.append(make('p', answer.question, 'journal-study-meta'), make('h3', answer.headline));
      if (hasSections) {
        output.append(renderSectionsView(answer));
      } else {
        output.append(make('p', answer.explanation));
      }
      output.append(make('p', '研究截至 ' + shanghai(answer.as_of), 'journal-study-meta'));
      if (!hasSections && answer.evidence?.length) {
        output.append(evidence(answer.evidence, false));
      }
      if (answer.analysis_id && answer.choices?.length) {
        const row = make('div', null, 'journal-study-actions');
        const select = make('select');
        const preview = make('div', null, 'journal-choice-preview');
        select.setAttribute('aria-label', '选择要跟踪的判断');
        for (const choice of answer.choices) { const opt = make('option', choice.label); opt.value = choice.id; select.append(opt); }
        const showRule = () => {
          const choice = answer.choices[select.selectedIndex];
          const baseData = choice.baseline || {};
          if (baseData.metric === 'basis_spread') {
            preview.replaceChildren(renderCombinedBaseline(baseData, choice.rule));
          } else {
            const dates = baseData.period && baseData.target ? '基准日 ' + baseData.period + ' · 目标日 ' + baseData.target + '。' : '';
            preview.replaceChildren(make('p', dates + choice.rule, 'journal-study-meta'));
          }
        };
        select.onchange = showRule; showRule();
        const save = button('保存判断', async () => {
          if (save.disabled || current !== answer) return;
          save.disabled = true; select.disabled = true;
          try {
            await api(base + '/judgments', 'POST', {analysis_id: answer.analysis_id, choice_id: select.value});
            if (rev !== generation) return;
            status('判断已保存，到期后系统将自动对账。'); save.textContent = '已保存';
            if (by('saved').open) await loadList();
            else by('saved').open = true;
          } catch (err) { if (rev === generation) { status(err.message); save.disabled = false; select.disabled = false; } }
        }, 'journal-study-primary');
        row.append(select, save); output.append(row, preview);
      } else if (hasSections) {
        output.append(make(
          'p',
          '本次没有可跟踪的判断，仅展示证据，不自动保存、不跳转。',
          'journal-no-choice-note'
        ));
      }
      status('');
    } catch (err) { if (rev === generation) status(err.message); }
    finally { if (rev === generation) busyForm(false); }
  }
  function renderRecord(item) {
    const card = make('article', null, 'journal-record'), result = make('div');
    card.append(make('h3', item.choice_label), make('p', item.question));
    const baseData = item.baseline || {};
    if (baseData.metric === 'basis_spread') {
      card.append(make('p', '封存时点 ' + shanghai(item.as_of), 'journal-study-meta'));
      card.append(renderCombinedBaseline(baseData));
    } else {
      card.append(make('p', shanghai(item.as_of) + ' · ' + item.rule, 'journal-study-meta'));
      if (baseData.target) {
        const valuePart = Number.isFinite(baseData.value) ? ' · ' + baseData.value + ' ' + (baseData.unit || '') : '';
        const legsPart = Array.isArray(baseData.legs) && baseData.legs.length ? ' · 合约 ' + baseData.legs.join(' / ') : '';
        card.append(make('p', '基准日 ' + baseData.period + ' · 目标日 ' + baseData.target + valuePart + legsPart, 'journal-study-meta'));
      }
    }
    const original = make('details');
    original.append(make('summary', '当时的研究'), make('p', item.headline));
    if (baseData.metric === 'basis_spread') original.append(make('p', item.rule, 'journal-study-meta'));
    if (Array.isArray(item.sections) && item.sections.length) {
      original.append(renderSectionsView(item));
    } else {
      original.append(make('p', item.explanation));
    }
    if (!item.sections?.length && item.evidence?.length) original.append(evidence(item.evidence, false));
    card.append(original);
    if (item.auto_review) {
      fillReviewResult(result, item.auto_review);
    }
    const actions = make('div', null, 'journal-study-actions');
    const reviewLabelFor = revObj => {
      if (!revObj) return item.session === 'current' ? '检查下一期' : '查看复盘';
      if (revObj.status === 'pending') return '检查下一期';
      if (revObj.status === 'unverifiable') return '查看待核说明';
      return '查看复盘明细';
    };
    const review = button(reviewLabelFor(item.auto_review), async () => {
      if (review.disabled) return;
      review.disabled = true;
      try {
        const next = await api(base + '/judgments/' + encodeURIComponent(item.id) + '/review');
        if (!card.isConnected) return;
        fillReviewResult(result, next);
        review.textContent = reviewLabelFor(next);
      } catch (err) { if (card.isConnected) status(err.message); }
      finally { review.disabled = false; }
    });
    const remove = button('取消跟踪', async () => {
      if (!window.confirm('取消跟踪这条判断？')) return;
      remove.disabled = true;
      try {
        await api(base + '/judgments/' + encodeURIComponent(item.id), 'DELETE');
        if (card.isConnected) { status('已取消跟踪。'); await loadList(); }
      } catch (err) { if (card.isConnected) status(err.message); remove.disabled = false; }
    });
    result.setAttribute('aria-live', 'polite'); actions.append(review, remove); card.append(actions, result); return card;
  }
  async function loadList(cursor) {
    const seq = ++listGeneration, session = by('session').value;
    const list = by('list');
    if (!cursor) list.replaceChildren();
    try {
      await identify(); if (seq !== listGeneration) return;
      const query = new URLSearchParams({session, include_review: '1'}); if (cursor) query.set('cursor', cursor);
      const page = await api(base + '/judgments?' + query);
      if (seq !== listGeneration) return;
      list.querySelector('[data-next]')?.remove();
      if (!page.items.length && !cursor) list.append(make('p', '这个研究时点还没有保存的判断。', 'journal-study-meta'));
      for (const item of page.items) list.append(renderRecord(item));
      if (page.next_cursor) {
        const more = button('更早的判断', () => loadList(page.next_cursor)); more.dataset.next = '1'; list.append(more);
      }
    } catch (err) { if (seq === listGeneration) { status(err.message); } }
  }
  let composing = false, commitTime = -Infinity, suppressSubmit = false;
  const input = by('question');
  input.addEventListener('compositionstart', () => { composing = true; });
  input.addEventListener('compositionend', () => { composing = false; commitTime = performance.now(); });
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && (e.isComposing || composing || e.keyCode === 229 || performance.now() - commitTime < 80)) {
      suppressSubmit = true; setTimeout(() => { suppressSubmit = false; }, 0);
    }
  });
  by('form').onsubmit = e => { e.preventDefault(); if (!composing && !suppressSubmit) ask(); };
  initCUUi();
  const dataPresets = JSON.parse(panel.dataset.presets || '[]');
  const basePresets = examples[symbol] || [];
  const seenLabels = new Set();
  const presets = [];
  for (const pair of [...basePresets, ...dataPresets]) {
    if (!Array.isArray(pair) || !pair[0] || seenLabels.has(pair[0])) continue;
    seenLabels.add(pair[0]);
    presets.push(pair);
  }
  if (presets.length) input.placeholder = '例如：' + presets[0][1];
  for (const [label, question] of presets) {
    by('presets').append(button(label, () => { input.value = question; ask(); }));
  }
  by('saved').addEventListener('toggle', () => { if (by('saved').open) loadList(); });
  by('session').onchange = () => { reset(); if (by('saved').open) loadList(); };
  window.PrismJournalTrackScenario = (scenarioId, scenario) => {
    if (!scenario || scenario.id !== scenarioId || busy) return;
    if (by('session').value !== 'current') {
      by('session').value = 'current';
      by('session').onchange();
    }
    current = null;
    input.value = '';
    by('analysis').replaceChildren(
      make('h3', scenario.title), make('p', scenario.if_condition),
      make(
        'p',
        isCU
          ? '可在上方同时提问基差与月差，选择方向后点击「保存判断」。'
          : '选择下方一项指标核对。复盘只检验你保存的单项规则。',
        'journal-study-meta'
      )
    );
    status('');
    by('custom').open = true;
    panel.scrollIntoView?.({behavior: 'smooth', block: isCU ? 'start' : 'nearest'});
    input.focus({preventScroll: true});
  };
  if (by('saved').open) loadList();
  window.addEventListener('pagehide', clearAccount);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    if (owner) identify().catch(err => status(err.message));
  });
})();
