/* ═══════════════════════════════════════════════════════════════════════
   Prism Circle Intelligence Pool & Private Personal Agent Hub
   - window.PrismIntel: Zero-friction street chatter pool + market reality check
   - window.PrismPrivateAgent: 3-tab private cockpit (Position State, Watchman, Personal Push)
   ═══════════════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  function escAttr(s) {
    return esc(s).replace(/'/g, '&#39;');
  }
  function toast(msg) {
    if (window.App && typeof window.App._toast === 'function') {
      window.App._toast(msg);
      return;
    }
    var el = document.getElementById('prismIntelToast');
    if (!el && document.body) {
      el = document.createElement('div');
      el.id = 'prismIntelToast';
      el.className = 'radar-toast';
      document.body.appendChild(el);
    }
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(el._t);
    el._t = setTimeout(function () { el.classList.remove('show'); }, 2800);
  }

  async function api(url, opts) {
    if (window.App && typeof window.App.api === 'function') {
      return window.App.api(url, opts);
    }
    var o = Object.assign({ credentials: 'same-origin' }, opts || {});
    o.headers = Object.assign({ 'X-Requested-With': 'XMLHttpRequest' }, o.headers || {});
    return fetch(url, o);
  }

  function fmtTime(ts) {
    if (!ts) return '';
    try {
      var d = new Date(Number(ts) * 1000);
      var mm = String(d.getMonth() + 1).padStart(2, '0');
      var dd = String(d.getDate()).padStart(2, '0');
      var hh = String(d.getHours()).padStart(2, '0');
      var mi = String(d.getMinutes()).padStart(2, '0');
      return mm + '-' + dd + ' ' + hh + ':' + mi;
    } catch (e) {
      return '';
    }
  }

  var ICONS = {
    shield: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l7 3v6c0 4.6-3 8.4-7 9.8C8 20.4 5 16.6 5 12V6l7-3z"/><path d="M9.5 12l1.8 1.8 3.4-3.6"/></svg>',
    pulse: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12h4l2.4-5 4.2 10 2.4-5H21"/></svg>',
    bell: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9a6 6 0 0 1 12 0c0 5 2 6.5 2 6.5H4S6 14 6 9"/><path d="M10 19a2 2 0 0 0 4 0"/></svg>',
    lock: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>',
    nodes: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="6.5" cy="12" r="2.2"/><circle cx="17.5" cy="6.5" r="2.2"/><circle cx="17.5" cy="17.5" r="2.2"/><path d="M8.5 11l7-3.5M8.5 13l7 3.5"/></svg>',
    chat: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 8.7 8.7 0 0 1-3.8-.9L3 20.5l1.6-4.8A8.3 8.3 0 0 1 3 11.5a8.5 8.5 0 0 1 9-8.4 8.5 8.5 0 0 1 9 8.4z"/></svg>',
    clip: '<svg class="ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="4" rx="1"/><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/></svg>'
  };
  function ico(name) {
    return ICONS[name] || '';
  }

  /* ───────────────────────────────────────────────────────────
     PART 1: Circle Intelligence Pool (window.PrismIntel)
     ─────────────────────────────────────────────────────────── */
  var intelState = {
    scope: 'active',
    category: '',
    query: '',
    items: [],
    counts: { active: 0, private_mine: 0 },
    feedRequest: 0,
    feedLoaded: false,
    loading: false,
    submitting: false,
    draftVis: 'circle',
    draftAnon: true,
    draftTtl: '',
    wxCfg: null
  };

  function cleanWechatClientText(raw) {
    if (!raw) return '';
    var s = String(raw).replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    s = s.replace(/\[(?:合并转发的聊天记录|聊天记录|图片|表情|语音|视频|动画表情)\]/g, '');
    s = s.replace(/@所有人\s*/g, '');
    s = s.replace(/「[^\n：:「」]{1,16}[：:]\s*([^」]+)」/g, '$1');
    var senderRe = /^[\u4e00-\u9fa5A-Za-z0-9_.\-()（）·]{1,20}\s+(?:\d{4}[\/-]\d{1,2}[\/-]\d{1,2}\s+|\d{1,2}-\d{1,2}\s+)?\d{1,2}:\d{2}(?::\d{2})?\s*$/;
    var divRe = /^(?:-\s*){5,}$/;
    var out = [];
    s.split('\n').forEach(function (ln) {
      var t = ln.trim();
      if (!t) {
        if (out.length && out[out.length - 1] !== '') out.push('');
        return;
      }
      if (senderRe.test(t) || divRe.test(t)) return;
      out.push(t);
    });
    return out.join('\n').replace(/\n{3,}/g, '\n\n').trim();
  }

  function renderIntelShell() {
    var root = document.getElementById('intelPanelInner');
    if (!root) return;
    if (!root.querySelector('#intelStudioForm')) {
      root.innerHTML =
        '<div class="intel-page">' +
          '<section class="intel-composer-card">' +
            '<div class="intel-composer-hd">' +
              '<div>' +
                '<h2>圈内情报与策略共享池</h2>' +
                '<p>原封不动粘贴微信群消息、调研线索或盘中应对思路（支持微信多选记录自动脱敏去噪），系统自动提炼条件分支剧本并交叉核验实时盘口。</p>' +
              '</div>' +
              '<div class="intel-hd-actions">' +
                '<button type="button" class="market-qc-btn-secondary intel-nowrap-btn" id="intelPasteClipBtn" title="读取剪贴板并自动剥离微信转发昵称与时间戳">' + ico('clip') + '<span>粘贴剪贴板</span></button>' +
                '<button type="button" class="market-qc-btn-secondary intel-nowrap-btn intel-wx-btn" id="intelWechatBtn">' + ico('chat') + '<span>微信传入</span></button>' +
              '</div>' +
            '</div>' +
            '<form id="intelStudioForm">' +
              '<textarea id="intelRawInput" class="intel-textarea" rows="3" maxlength="4000" placeholder="直接粘贴微信群消息、产业传闻或交易应对策略（自动清理微信转发人昵称/时间，无需手动填标题或股票代码）…"></textarea>' +
              '<div class="intel-composer-ft">' +
                '<div class="intel-composer-opts">' +
                  '<div class="intel-vis-seg" role="group" aria-label="可见范围">' +
                    '<button type="button" class="active" data-vis="circle">' + ico('nodes') + '圈内共享</button>' +
                    '<button type="button" data-vis="private">' + ico('lock') + '仅自己可见</button>' +
                  '</div>' +
                  '<label class="intel-anon-chk" id="intelAnonWrap">' +
                    '<input type="checkbox" id="intelAnonChk" checked> <span>匿名分享</span>' +
                  '</label>' +
                  '<select id="intelTtlSel" class="intel-ttl-select" aria-label="保鲜期">' +
                    '<option value="">智能保鲜期（短线5天 / 调研30天）</option>' +
                    '<option value="3">3 天（盘中快反/短线预期）</option>' +
                    '<option value="7">7 天（周度催化/传闻核验）</option>' +
                    '<option value="30">30 天（产业调研/订单逻辑）</option>' +
                  '</select>' +
                '</div>' +
                '<button type="submit" class="market-primary-btn" id="intelSubmitBtn">结构化入库并体检盘口</button>' +
              '</div>' +
            '</form>' +
          '</section>' +
          '<div class="intel-toolbar">' +
            '<div class="intel-tabs" id="intelFilterTabs">' +
              '<button type="button" class="active" data-scope="active" data-cat="">鲜活有效 <span id="intelCntActive"></span></button>' +
              '<button type="button" data-scope="active" data-cat="strategy">策略剧本</button>' +
              '<button type="button" data-scope="active" data-cat="rumor">产业线索</button>' +
              '<button type="button" data-scope="active" data-cat="macro">宏观政策</button>' +
              '<button type="button" data-scope="active" data-cat="channel">调研纪要</button>' +
              '<button type="button" data-scope="private" data-cat="">我的私密 <span id="intelCntPriv"></span></button>' +
              '<button type="button" data-scope="expired" data-cat="">已到期 / 对账归档</button>' +
            '</div>' +
            '<div class="intel-search-box">' +
              '<input type="search" id="intelSearchInput" placeholder="搜代码、板块或关键词…" autocomplete="off">' +
            '</div>' +
          '</div>' +
          '<div id="intelFeedList" class="intel-feed-list"></div>' +
        '</div>';

      wireIntelEvents(root);
    }
    renderIntelFeedList();
  }

  function wireIntelEvents(root) {
    var pasteBtn = root.querySelector('#intelPasteClipBtn');
    var wxBtn = root.querySelector('#intelWechatBtn');
    var rawInp = root.querySelector('#intelRawInput');
    if (pasteBtn && rawInp) {
      pasteBtn.onclick = async function () {
        if (!navigator.clipboard || !navigator.clipboard.readText) {
          rawInp.focus();
          toast('当前浏览器限制直接读剪贴板，请在输入框内按 ⌘V / Ctrl+V 粘贴');
          return;
        }
        try {
          var clipTxt = await navigator.clipboard.readText();
          var cleaned = cleanWechatClientText(clipTxt);
          if (!cleaned) {
            toast('剪贴板暂无可用文字');
            return;
          }
          if (/(?:^|\s)#(?:私密|私|仅自己|private)(?=\s|$|[，。；：,:])/i.test(cleaned)) {
            cleaned = cleaned.replace(/(?:^|\s)#(?:私密|私|仅自己|private)(?=\s|$|[，。；：,:])/gi, ' ').trim();
            var privBtn = root.querySelector('.intel-vis-seg button[data-vis="private"]');
            if (privBtn) privBtn.click();
          } else if (/(?:^|\s)#(?:实名|署名)(?=\s|$|[，。；：,:])/.test(cleaned)) {
            cleaned = cleaned.replace(/(?:^|\s)#(?:实名|署名)(?=\s|$|[，。；：,:])/g, ' ').trim();
            var cirBtn = root.querySelector('.intel-vis-seg button[data-vis="circle"]');
            var anonChk0 = root.querySelector('#intelAnonChk');
            if (cirBtn) cirBtn.click();
            if (anonChk0) anonChk0.checked = false;
          }
          rawInp.value = cleaned;
          rawInp.focus();
          toast('✓ 已填入并自动清洗微信转发格式');
        } catch (e) {
          rawInp.focus();
          toast('请允许读取剪贴板，或直接按 ⌘V / Ctrl+V 粘贴');
        }
      };
    }
    if (wxBtn) {
      wxBtn.onclick = function () {
        openWechatIngestDialog();
      };
    }

    root.querySelectorAll('.intel-vis-seg button').forEach(function (btn) {
      btn.onclick = function () {
        intelState.draftVis = btn.getAttribute('data-vis') || 'circle';
        root.querySelectorAll('.intel-vis-seg button').forEach(function (b) {
          b.classList.toggle('active', b === btn);
        });
        var anonWrap = root.querySelector('#intelAnonWrap');
        if (anonWrap) anonWrap.style.display = intelState.draftVis === 'private' ? 'none' : 'inline-flex';
      };
    });

    var form = root.querySelector('#intelStudioForm');
    if (form) {
      form.onsubmit = async function (ev) {
        ev.preventDefault();
        if (intelState.submitting) return;
        var text = (rawInp.value || '').trim();
        if (text.length < 4) {
          toast('请先粘贴至少一句完整的情报或观点');
          return;
        }
        intelState.submitting = true;
        var subBtn = root.querySelector('#intelSubmitBtn');
        if (subBtn) { subBtn.disabled = true; subBtn.textContent = '正在拆解并核验盘面…'; }
        try {
          var ttlVal = (root.querySelector('#intelTtlSel') || {}).value || '';
          var anonChk = root.querySelector('#intelAnonChk');
          var r = await api('/api/intel', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              raw_text: text,
              visibility: intelState.draftVis,
              anonymous: intelState.draftVis === 'circle' && !!(anonChk && anonChk.checked),
              ttl_days: ttlVal ? Number(ttlVal) : null
            })
          });
          var data = await r.json().catch(function () { return {}; });
          if (!r.ok) {
            toast(data.detail || '提交失败，请重试');
            return;
          }
          rawInp.value = '';
          toast('✓ 已结构化入库并完成盘口交叉体检');
          await loadIntelFeed();
        } catch (e) {
          toast('网络异常，未能入库');
        } finally {
          intelState.submitting = false;
          if (subBtn) { subBtn.disabled = false; subBtn.textContent = '结构化入库并体检盘口'; }
        }
      };
    }

    root.querySelectorAll('#intelFilterTabs button').forEach(function (tb) {
      tb.onclick = function () {
        intelState.scope = tb.getAttribute('data-scope') || 'active';
        intelState.category = tb.getAttribute('data-cat') || '';
        root.querySelectorAll('#intelFilterTabs button').forEach(function (b) {
          b.classList.toggle('active', b === tb);
        });
        loadIntelFeed();
      };
    });

    var sInp = root.querySelector('#intelSearchInput');
    if (sInp) {
      var deb = null;
      sInp.oninput = function () {
        clearTimeout(deb);
        deb = setTimeout(function () {
          intelState.query = sInp.value.trim();
          loadIntelFeed();
        }, 260);
      };
    }
  }

  async function loadIntelFeed() {
    var request = ++intelState.feedRequest;
    intelState.loading = true;
    renderIntelFeedList();
    try {
      var qs =
        'scope=' + encodeURIComponent(intelState.scope) +
        '&category=' + encodeURIComponent(intelState.category) +
        '&q=' + encodeURIComponent(intelState.query);
      var r = await api('/api/intel/feed?' + qs);
      if (!r.ok) throw new Error('failed');
      var data = await r.json();
      if (request !== intelState.feedRequest) return;
      intelState.items = data.items || [];
      intelState.counts = data.counts || { active: intelState.items.length, private_mine: 0 };
      intelState.feedLoaded = true;
    } catch (e) {
      if (request === intelState.feedRequest) toast('读取圈内情报失败');
    } finally {
      if (request === intelState.feedRequest) {
        intelState.loading = false;
        renderIntelFeedList();
        if (window.App && window.App._refreshCopilotContextBar) window.App._refreshCopilotContextBar();
      }
    }
  }

  function renderIntelFeedList() {
    var listEl = document.getElementById('intelFeedList');
    if (!listEl) return;
    var cAct = document.getElementById('intelCntActive');
    var cPriv = document.getElementById('intelCntPriv');
    if (cAct) cAct.textContent = intelState.counts.active ? '(' + intelState.counts.active + ')' : '';
    if (cPriv) cPriv.textContent = intelState.counts.private_mine ? '(' + intelState.counts.private_mine + ')' : '';

    if (intelState.loading && !intelState.items.length) {
      listEl.innerHTML = '<div class="market-empty-state">正在读取鲜活情报与盘口体检…</div>';
      return;
    }
    if (!intelState.items.length) {
      listEl.innerHTML =
        '<div class="market-empty-state">' +
          '当前筛选下暂无情报记录。<br>可在上方直接粘贴群聊消息，或点击右上角「微信传入」配置微信转发与手机快捷指令秒传。' +
        '</div>';
      return;
    }

    listEl.innerHTML = intelState.items.map(function (it) {
      var mc = it.market_check || {};
      var mcCls = mc.verdict === 'warn_heated' ? 'warn' : (mc.verdict === 'calm' ? 'ok' : 'neutral');
      var cred = it.author_credibility || {};
      var credTxt = cred.hit_rate_pct != null ? (' · 历史印证 ' + cred.hit_rate_pct + '%') : '';
      var visBadge = it.visibility === 'private'
        ? '<span class="intel-pill priv">' + ico('lock') + '仅自己可见</span>'
        : '<span class="intel-pill author">分享者 · ' + esc(it.display_author + credTxt) + '</span>';
      var wxBadge = (it.source_channel === 'wecom_bot' || it.source_channel === 'wechat_webhook')
        ? '<span class="intel-pill wx">微信传入</span>'
        : '';
      var ttlTxt = it.is_expired
        ? '<span class="intel-ttl expired">已到期归档</span>'
        : '<span class="intel-ttl">保鲜剩 ' + esc(it.remaining_days) + ' 天</span>';

      var tagsHtml = '';
      (it.sectors || []).forEach(function (s) {
        tagsHtml += '<span class="intel-tag sector">' + esc(s) + '</span>';
      });
      (it.tickers || []).forEach(function (tk) {
        if (/^\d{6}$/.test(tk)) {
          tagsHtml += '<button type="button" class="intel-tag ticker" onclick="window.PrismIntel.openTicker(\'' + escAttr(tk) + '\')">' + esc(tk) + ' ↗</button>';
        } else {
          tagsHtml += '<a class="intel-tag ticker" href="/futures?symbol=' + escAttr(tk) + '">' + esc(tk) + ' ↗</a>';
        }
      });

      var branchesHtml = '';
      if (it.branches && it.branches.length) {
        branchesHtml =
          '<div class="intel-branches">' +
            it.branches.map(function (b) {
              return '<div class="intel-branch-item"><b>' + esc(b.audience) + '</b><span>' + esc(b.action) + '</span></div>';
            }).join('') +
          '</div>';
      }

      var verifyHtml = (it.verify_signals && it.verify_signals.length)
        ? '<div class="intel-verify-line"><b>后续核验路标：</b>' + esc(it.verify_signals.join(' ｜ ')) + '</div>'
        : '';

      var recMap = {
        supported: ['ok', '✓ 行情对账：已印证'],
        contradicted: ['bad', '✕ 行情对账：已证伪'],
        expired_neutral: ['neutral', '◎ 行情对账：中性结案']
      };
      var recHtml = '';
      if (it.reconcile_status && it.reconcile_status !== 'pending' && recMap[it.reconcile_status]) {
        var rm = recMap[it.reconcile_status];
        recHtml = '<div class="intel-reconcile-bar ' + rm[0] + '"><b>' + rm[1] + '</b> ' + esc(it.reconcile_summary || '') + '</div>';
      }

      return (
        '<article class="intel-card">' +
          '<div class="intel-card__hd">' +
            '<div class="intel-card__meta">' +
              '<span class="intel-pill cat">' + esc(it.category_label) + '</span>' +
              visBadge +
              wxBadge +
              (mc.badge ? '<span class="intel-pill mcheck ' + mcCls + '" title="' + escAttr(mc.summary || '') + '">' + esc(mc.badge) + '</span>' : '') +
            '</div>' +
            '<div class="intel-card__right">' + ttlTxt + '<span>' + esc(fmtTime(it.created_at)) + '</span></div>' +
          '</div>' +
          '<h3 class="intel-card__title">' + esc(it.headline) + '</h3>' +
          (tagsHtml ? '<div class="intel-tags-row">' + tagsHtml + '</div>' : '') +
          branchesHtml +
          '<div class="intel-raw-box">' + esc(it.raw_text) + '</div>' +
          verifyHtml +
          recHtml +
          '<div class="intel-card__ft">' +
            '<div class="intel-actions-left">' +
              (it.visibility === 'circle'
                ? '<button type="button" class="market-qc-btn-secondary' + (it.endorsed_by_me ? ' active-endorse' : '') + '" onclick="window.PrismIntel.endorse(\'' + escAttr(it.id) + '\')">' + (it.endorsed_by_me ? '✓ 已认同参考' : '有参考价值') + (it.endorse_count ? ' · ' + it.endorse_count : '') + '</button>'
                : '') +
              '<button type="button" class="copilot-trigger-chip" onclick="window.PrismIntel.askPersonalAgent(\'' + escAttr(it.id) + '\')">结合我的仓位底牌推演</button>' +
            '</div>' +
            '<div class="intel-actions-right">' +
              '<button type="button" class="market-qc-btn-secondary" onclick="window.PrismIntel.reconcile(\'' + escAttr(it.id) + '\')">按最新行情对账</button>' +
              (it.can_delete
                ? '<button type="button" class="market-qc-btn-secondary" onclick="window.PrismIntel.remove(\'' + escAttr(it.id) + '\')">删除</button>'
                : '') +
            '</div>' +
          '</div>' +
        '</article>'
      );
    }).join('');
  }

  window.PrismIntel = {
    getContextSummary: function () {
      var summary = '圈内情报与策略共享池';
      return intelState.feedLoaded ? summary + '（鲜活 ' + intelState.counts.active + ' 条）' : summary;
    },
    renderWorkspace: function () {
      renderIntelShell();
      loadIntelFeed();
    },
    openTicker: function (code) {
      if (window.App && typeof window.App.switchMode === 'function') {
        window.App._marketWorkspaceTab = 'quote';
        window.App.switchMode('market');
        if (window.App._selectStock) window.App._selectStock(code);
      }
    },
    endorse: async function (id) {
      try {
        var r = await api('/api/intel/' + encodeURIComponent(id) + '/endorse', { method: 'POST' });
        if (r.ok) await loadIntelFeed();
      } catch (e) {}
    },
    reconcile: async function (id) {
      try {
        var r = await api('/api/intel/' + encodeURIComponent(id) + '/reconcile', { method: 'POST' });
        var d = await r.json().catch(function () { return {}; });
        if (!r.ok) {
          toast(d.detail || '暂无法获取对账报价');
          return;
        }
        toast('✓ 已按最新行情完成实盘对账');
        await loadIntelFeed();
      } catch (e) {}
    },
    remove: async function (id) {
      if (!window.confirm('确定删除这条情报记录吗？')) return;
      var r = await api('/api/intel/' + encodeURIComponent(id), { method: 'DELETE' });
      if (r.ok) {
        toast('已移除情报记录');
        await loadIntelFeed();
      }
    },
    askPersonalAgent: function (id) {
      var item = intelState.items.find(function (x) { return x.id === id; });
      if (!item || !window.App || typeof window.App.intervene !== 'function') return;
      var prompt =
        '请结合这条圈内情报与我当前的私人仓位底牌、历史复盘胜率，帮我对号入座给出具体操作建议，并附上反方证伪视角与观察位：\n' +
        '「' + item.raw_text.slice(0, 500) + '」';
      window.App.intervene(prompt, 'prism-research');
    },
    openWechatIngest: openWechatIngestDialog
  };

  function ensureWechatIngestDialog() {
    var dlg = document.getElementById('intelWechatDialog');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'intelWechatDialog';
    dlg.className = 'persona-dialog';
    dlg.setAttribute('aria-label', '微信传入与手机快捷投递配置');
    dlg.innerHTML =
      '<div class="persona-dialog__hd">' +
        '<div>' +
          '<span class="persona-dialog__kicker">WECHAT INBOUND BRIDGE</span>' +
          '<h2>微信秒传与手机快捷投递</h2>' +
          '<p>把微信群里的鲜活消息直接转进情报池：自动剥离群友昵称与时间戳，默认按「圈内共享·匿名」入库，消息加 <code>#私</code> 存仅自己可见。</p>' +
        '</div>' +
        '<button type="button" class="icon-btn" id="intelWxCloseBtn" aria-label="关闭">✕</button>' +
      '</div>' +
      '<div class="pa-body" id="intelWxDialogBody">正在读取专属投递凭证…</div>';
    document.body.appendChild(dlg);
    dlg.querySelector('#intelWxCloseBtn').onclick = function () { dlg.close(); };
    dlg.addEventListener('click', function (ev) {
      if (ev.target === dlg) dlg.close();
    });
    return dlg;
  }

  async function openWechatIngestDialog() {
    var dlg = ensureWechatIngestDialog();
    if (!dlg.open) dlg.showModal();
    await refreshWechatIngestDialog();
  }

  async function refreshWechatIngestDialog() {
    var body = document.getElementById('intelWxDialogBody');
    if (!body) return;
    try {
      var r = await api('/api/intel/wechat-config');
      if (!r.ok) throw new Error('load_failed');
      intelState.wxCfg = await r.json();
    } catch (e) {
      body.innerHTML = '<div class="market-empty-state">读取微信接入配置失败，请稍后重试。</div>';
      return;
    }
    var cfg = intelState.wxCfg || {};
    var fullWebhook = window.location.origin + (cfg.ingest_path || '');
    var gwTag = cfg.wecom_gateway_ready
      ? '<span class="intel-wx-status ok">服务端企微回调已就绪</span>'
      : '<span class="intel-wx-status pending">待管理员在运维台配置企微回调密钥</span>';

    body.innerHTML =
      '<div class="intel-wx-section">' +
        '<div class="intel-wx-sec-hd"><b>1. 外部微信传入默认可见范围</b><span>累计已传入 ' + Number(cfg.ingest_count || 0) + ' 条</span></div>' +
        '<div class="pa-grid-2" style="align-items:end;">' +
          '<label class="pa-field">' +
            '<span>默认入库模式</span>' +
            '<select id="wxDefaultModeSel" class="pa-input">' +
              '<option value="circle_anon"' + (cfg.default_mode === 'circle_anon' ? ' selected' : '') + '>圈内共享 · 匿名（默认推荐）</option>' +
              '<option value="private"' + (cfg.default_mode === 'private' ? ' selected' : '') + '>仅自己可见（私人笔记）</option>' +
              '<option value="circle_named"' + (cfg.default_mode === 'circle_named' ? ' selected' : '') + '>圈内共享 · 实名署名</option>' +
            '</select>' +
          '</label>' +
          '<label class="pa-field">' +
            '<span>企业微信 UserID（选填，用于个人微信直转识别）</span>' +
            '<input type="text" id="wxWecomUserInp" class="pa-input" maxlength="64" placeholder="如 huayu（未绑定时扫码发消息会自动提示你的 ID）" value="' + escAttr(cfg.wecom_userid || '') + '">' +
          '</label>' +
        '</div>' +
        '<div class="intel-wx-hint-bar">' +
          '快捷指令标签：转发文字中带 <code>#私</code> 强制存为「仅自己可见」，带 <code>#实名</code> 署名分享，带 <code>#3天</code> / <code>#30天</code> 指定保鲜期（标签入库前自动抹除）。' +
        '</div>' +
        '<div style="display:flex;justify-content:flex-end;margin-top:8px;">' +
          '<button type="button" class="market-primary-btn" id="wxSavePrefsBtn">保存偏好与企微绑定</button>' +
        '</div>' +
      '</div>' +
      '<div class="intel-wx-section">' +
        '<div class="intel-wx-sec-hd"><b>2. 路线 A · 个人微信原生「长按转发」（企业微信微信插件）</b>' + gwTag + '</div>' +
        '<ol class="intel-wx-steps">' +
          '<li>管理员在企业微信开启「微信插件」并将自建应用接收消息回调指向 <code>' + esc(window.location.origin + '/api/intel/ingest/wecom') + '</code>（零封号风险，无需大家下载企业微信 App）。</li>' +
          '<li>用你的<b>普通个人微信</b>扫码关注后，在任何微信群长按消息点「转发」发给该助手，即可秒级清洗入库并在微信聊天窗收到实时盘口体检回执。</li>' +
        '</ol>' +
      '</div>' +
      '<div class="intel-wx-section">' +
        '<div class="intel-wx-sec-hd"><b>3. 路线 B · 手机快捷指令 / 专属 Webhook（免企微配置 · 立即可用）</b></div>' +
        '<div class="intel-wx-url-row">' +
          '<input type="text" class="pa-input intel-wx-url-inp" id="wxWebhookUrlInp" readonly value="' + escAttr(fullWebhook) + '">' +
          '<button type="button" class="market-qc-btn-secondary intel-nowrap-btn" id="wxCopyUrlBtn">复制专属地址</button>' +
          '<button type="button" class="market-qc-btn-secondary intel-nowrap-btn" id="wxTestWebhookBtn">发一条私密测试</button>' +
          '<button type="button" class="market-qc-btn-secondary intel-nowrap-btn" id="wxRotateKeyBtn">重置口令</button>' +
        '</div>' +
        '<ol class="intel-wx-steps">' +
          '<li><b>iPhone 快捷指令（30 秒配置）</b>：新建快捷指令 → 添加「获取剪贴板」→ 添加「获取 URL 内容」（方法选 <code>POST</code>，请求体选 JSON 字段 <code>text</code> = 剪贴板）→ 添加「显示通知」（选择词典值 <code>reply_text</code>）。</li>' +
          '<li>在「设置 → 辅助功能 → 触控 → 轻点背面」绑定该快捷指令：微信里复制好消息后<b>轻敲手机背面两下</b>，顶部即弹出入库与盘面体检横幅！安卓同样可用 HTTP Shortcuts 挂进系统分享菜单。</li>' +
        '</ol>' +
      '</div>';

    var saveBtn = body.querySelector('#wxSavePrefsBtn');
    if (saveBtn) {
      saveBtn.onclick = async function () {
        saveBtn.disabled = true;
        try {
          var modeVal = (body.querySelector('#wxDefaultModeSel') || {}).value || 'circle_anon';
          var uidVal = ((body.querySelector('#wxWecomUserInp') || {}).value || '').trim();
          var res = await api('/api/intel/wechat-config', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ default_mode: modeVal, wecom_userid: uidVal })
          });
          var d = await res.json().catch(function () { return {}; });
          if (!res.ok) {
            toast(d.detail || '保存失败');
            return;
          }
          toast('✓ 微信传入默认范围与绑定已保存');
          await refreshWechatIngestDialog();
        } finally {
          saveBtn.disabled = false;
        }
      };
    }

    var copyBtn = body.querySelector('#wxCopyUrlBtn');
    if (copyBtn) {
      copyBtn.onclick = async function () {
        var inp = body.querySelector('#wxWebhookUrlInp');
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(fullWebhook);
          } else if (inp) {
            inp.select();
            document.execCommand('copy');
          }
          toast('✓ 已复制专属投递 Webhook 地址');
        } catch (e) {
          if (inp) inp.select();
          toast('请手动复制输入框中的地址');
        }
      };
    }

    var testBtn = body.querySelector('#wxTestWebhookBtn');
    if (testBtn) {
      testBtn.onclick = async function () {
        testBtn.disabled = true;
        try {
          var res = await fetch(cfg.ingest_path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              text: '#私 群友老张 14:20\n[聊天记录]\n微信通道连通自检：关注沪深300与算力龙头回调承接力度，空仓等回踩确认再低吸。'
            })
          });
          var d = await res.json().catch(function () { return {}; });
          if (!res.ok) {
            toast(d.detail || '测试投递失败');
            return;
          }
          toast('✓ 微信通道自检成功（已按 #私 存入我的私密）');
          await loadIntelFeed();
          await refreshWechatIngestDialog();
        } finally {
          testBtn.disabled = false;
        }
      };
    }

    var rotBtn = body.querySelector('#wxRotateKeyBtn');
    if (rotBtn) {
      rotBtn.onclick = async function () {
        if (!window.confirm('重置后旧的手机快捷指令地址将立即失效，确定生成新口令吗？')) return;
        var res = await api('/api/intel/wechat-config/rotate', { method: 'POST' });
        if (res.ok) {
          toast('✓ 已生成全新投递口令，请更新手机快捷指令地址');
          await refreshWechatIngestDialog();
        }
      };
    }
  }

  /* ───────────────────────────────────────────────────────────
     PART 2: Private Personal Agent Cockpit (window.PrismPrivateAgent)
     Tabs: 1) 我的仓位底牌  2) 私人盯盘守望  3) 个人专属通知
     ─────────────────────────────────────────────────────────── */
  var paState = {
    tab: 'position',
    hub: null,
    pushBusy: false,
    pushFeedback: '',
    pushDeviceId: null,
    pushDraft: null,
    refreshRequest: 0,
    draftHoldings: []
  };

  function ensurePrivateDialog() {
    var dlg = document.getElementById('privateAgentDialog');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'privateAgentDialog';
    dlg.className = 'persona-dialog';
    dlg.setAttribute('aria-label', '私人投研助理与盯盘守望中心');
    dlg.innerHTML =
      '<div class="persona-dialog__hd">' +
        '<div>' +
          '<h2>私人投研助理 · 底牌与守望中心</h2>' +
        '</div>' +
        '<button type="button" class="copilot-icon-btn" id="paCloseBtn" aria-label="关闭">✕</button>' +
      '</div>' +
      '<div class="pa-tab-bar" id="paTabBar">' +
        '<button type="button" class="active" data-pa-tab="position">' + ico('shield') + '我的仓位底牌</button>' +
        '<button type="button" data-pa-tab="watchman">' + ico('pulse') + '私人盯盘守望 <span id="paWatchCnt"></span></button>' +
        '<button type="button" data-pa-tab="push">' + ico('bell') + '个人专属通知</button>' +
      '</div>' +
      '<div class="persona-dialog__body" id="paDialogBody"></div>';
    document.body.appendChild(dlg);

    dlg.querySelector('#paCloseBtn').onclick = function () { dlg.close(); };
    dlg.addEventListener('click', function (ev) { if (ev.target === dlg) dlg.close(); });
    dlg.querySelectorAll('#paTabBar button').forEach(function (btn) {
      btn.onclick = function () {
        paState.tab = btn.getAttribute('data-pa-tab') || 'position';
        dlg.querySelectorAll('#paTabBar button').forEach(function (b) { b.classList.toggle('active', b === btn); });
        if (paState.tab === 'push' && window.PrismPWA) window.PrismPWA.prepareSubscription();
        renderPrivateBody();
      };
    });
    return dlg;
  }

  function syncCopilotPrivateContext() {
    if (paState.hub) {
      window._prismPrivateHubSnapshot = paState.hub;
    }
    if (window.App && typeof window.App._refreshCopilotContextBar === 'function') {
      window.App._refreshCopilotContextBar();
    }
    if (window.PrismFuturesCopilot && typeof window.PrismFuturesCopilot.refreshMemory === 'function') {
      window.PrismFuturesCopilot.refreshMemory();
    }
  }

  function renderPrivateBody() {
    var body = document.getElementById('paDialogBody');
    if (!body) return;
    var wCnt = document.getElementById('paWatchCnt');
    var activeN = ((paState.hub && paState.hub.watchman_rules) || []).filter(function (r) { return r.enabled; }).length;
    if (wCnt) wCnt.textContent = activeN ? '(' + activeN + ')' : '';

    if (paState.tab === 'push') {
      renderPersonalPushTab(body);
    } else if (!paState.hub) {
      body.innerHTML = '<div class="radar-empty">正在读取你的私人保险箱与守望规则…</div>';
    } else if (paState.tab === 'position') {
      renderPositionTab(body);
    } else {
      renderWatchmanTab(body);
    }
  }

  function renderPositionTab(body) {
    var pos = paState.hub.position_state || { position_pct: 0, max_single_loss_pct: 8, cash_note: '', holdings: [] };
    paState.draftHoldings = (pos.holdings || []).map(function (h) { return Object.assign({}, h); });

    body.innerHTML =
      '<div class="pa-priv-banner">' +
        '<b>私有仓位保险箱：</b>你的总仓位与核心持仓仅在本人提问时注入你的私人 Agent（用于自动对号入座圈内策略与风控止损），圈内其他成员与运维后台界面均不可见。' +
      '</div>' +
      '<form id="paPosForm" class="pa-form">' +
        '<div class="pa-field">' +
          '<div class="pa-field-top">' +
            '<label>当前总仓位成数</label>' +
            '<strong id="paPctLabel" class="pa-pct-val">' + Number(pos.position_pct || 0) + '%</strong>' +
          '</div>' +
          '<input type="range" id="paPctRange" min="0" max="100" step="5" value="' + Number(pos.position_pct || 0) + '" style="width:100%;accent-color:var(--accent,#1f6f54);">' +
          '<div class="pa-quick-chips">' +
            [['空仓 0%', 0], ['轻仓 25%', 25], ['半仓 50%', 50], ['重仓 80%', 80], ['满仓 95%', 95]].map(function (p) {
              return '<button type="button" class="market-qc-btn-secondary" data-pct="' + p[1] + '">' + p[0] + '</button>';
            }).join('') +
          '</div>' +
        '</div>' +
        '<div class="pa-grid-2">' +
          '<label class="pa-field"><span>单笔最大容忍亏损 (%)</span><input type="number" id="paMaxLoss" min="1" max="50" step="0.5" value="' + Number(pos.max_single_loss_pct || 8) + '"></label>' +
          '<label class="pa-field"><span>仓位节奏备注（选填）</span><input type="text" id="paCashNote" maxlength="160" placeholder="如：留 2 成现金等缩量回调" value="' + escAttr(pos.cash_note || '') + '"></label>' +
        '</div>' +
        '<div class="pa-field">' +
          '<div class="pa-field-top">' +
            '<label>核心持仓标的（选填，方便 Agent 针对性排雷）</label>' +
            '<button type="button" class="market-qc-btn-secondary" id="paAddHoldingBtn">＋ 添加标的</button>' +
          '</div>' +
          '<div id="paHoldingsRows" class="pa-holdings-rows"></div>' +
        '</div>' +
        '<div class="pa-actions">' +
          '<button type="submit" class="market-primary-btn" id="paSavePosBtn">保存私人仓位底牌</button>' +
        '</div>' +
      '</form>';

    var range = body.querySelector('#paPctRange');
    var lbl = body.querySelector('#paPctLabel');
    range.oninput = function () { lbl.textContent = range.value + '%'; };
    body.querySelectorAll('[data-pct]').forEach(function (btn) {
      btn.onclick = function () {
        range.value = btn.getAttribute('data-pct');
        lbl.textContent = range.value + '%';
      };
    });

    function drawHoldings() {
      var wrap = body.querySelector('#paHoldingsRows');
      if (!paState.draftHoldings.length) {
        wrap.innerHTML = '<div class="muted" style="font-size:12px;padding:4px 0;">暂未填写具体持仓（只设总仓位百分比也完全可用）。</div>';
        return;
      }
      wrap.innerHTML = paState.draftHoldings.map(function (h, idx) {
        return (
          '<div class="pa-holding-row" data-idx="' + idx + '">' +
            '<input type="text" placeholder="代码 如 600519 / RB" value="' + escAttr(h.code || '') + '" data-hk="code">' +
            '<input type="text" placeholder="简称（选填）" value="' + escAttr(h.name || '') + '" data-hk="name">' +
            '<input type="number" step="any" placeholder="成本价（选填）" value="' + (h.cost_price != null ? escAttr(h.cost_price) : '') + '" data-hk="cost_price">' +
            '<input type="text" placeholder="备注 如 底仓/重仓" value="' + escAttr(h.weight_note || '') + '" data-hk="weight_note">' +
            '<button type="button" class="market-qc-btn-secondary" data-rm="' + idx + '">✕</button>' +
          '</div>'
        );
      }).join('');
      wrap.querySelectorAll('[data-hk]').forEach(function (inp) {
        inp.oninput = function () {
          var i = Number(inp.parentElement.getAttribute('data-idx'));
          var k = inp.getAttribute('data-hk');
          if (k === 'cost_price') paState.draftHoldings[i][k] = inp.value ? Number(inp.value) : null;
          else paState.draftHoldings[i][k] = inp.value;
        };
      });
      wrap.querySelectorAll('[data-rm]').forEach(function (b) {
        b.onclick = function () {
          paState.draftHoldings.splice(Number(b.getAttribute('data-rm')), 1);
          drawHoldings();
        };
      });
    }
    drawHoldings();

    body.querySelector('#paAddHoldingBtn').onclick = function () {
      if (paState.draftHoldings.length >= 15) return;
      paState.draftHoldings.push({ code: '', name: '', cost_price: null, weight_note: '' });
      drawHoldings();
    };

    body.querySelector('#paPosForm').onsubmit = async function (ev) {
      ev.preventDefault();
      var validHoldings = paState.draftHoldings.filter(function (h) { return h.code && String(h.code).trim(); });
      var btn = body.querySelector('#paSavePosBtn');
      btn.disabled = true;
      try {
        var r = await api('/api/private-agent/state', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            position_pct: Number(range.value || 0),
            max_single_loss_pct: Number(body.querySelector('#paMaxLoss').value || 8),
            cash_note: body.querySelector('#paCashNote').value.trim(),
            holdings: validHoldings
          })
        });
        var d = await r.json().catch(function () { return {}; });
        if (!r.ok) { toast(d.detail || '保存失败'); return; }
        paState.hub.position_state = d.position_state;
        if (window.App) {
          window.App._privHubCache = paState.hub;
          window.App._privHubCacheTs = Date.now();
          window.App._privHubCacheUser = window.App.user;
          if (window.App._currentTicker && window.App._loadPrivateStockAnnotations) {
            window.App._loadPrivateStockAnnotations(window.App._currentTicker);
          }
        }
        syncCopilotPrivateContext();
        toast('✓ 私人仓位底牌已更新，后续 Agent 对话立即生效');
      } finally {
        btn.disabled = false;
      }
    };
  }

  function renderWatchmanTab(body) {
    var rules = paState.hub.watchman_rules || [];
    body.innerHTML =
      '<div class="pa-priv-banner">' +
        '<b>0-Token 全天候私人盯盘：</b>直接用一句大白话写下你要等的条件，后台每 45 秒用纯代码自动核对行情与雷达快讯（平时零模型消耗），条件触发瞬间推送到你绑定的个人微信或手机。' +
      '</div>' +
      '<form id="paWatchForm" class="pa-watch-bar">' +
        '<input type="text" id="paWatchInp" maxlength="240" placeholder="例如：沪深300 跌破 4000 提醒我 ／ 600519 站上 1580 ／ 风向命中 光模块">' +
        '<button type="submit" class="market-primary-btn">＋ 添加守望</button>' +
      '</form>' +
      '<div class="pa-quick-chips" style="margin:8px 0 14px;">' +
        '<span class="muted" style="font-size:12px;">点选示例：</span>' +
        [
          '沪深300 跌破 4000 提醒我',
          '600519 跌破 1480 提醒我',
          '601138 涨幅超过 5% 提醒我',
          '螺纹钢 跌破 3100 提醒我',
          '风向命中 政策细则 提醒我'
        ].map(function (ex) {
          return '<button type="button" class="market-qc-btn-secondary" data-wex="' + escAttr(ex) + '">' + esc(ex) + '</button>';
        }).join('') +
      '</div>' +
      '<div class="pa-field-top" style="margin-bottom:8px;">' +
        '<strong>我的盯盘守望列表 (' + rules.length + ')</strong>' +
        '<button type="button" class="market-qc-btn-secondary" id="paCheckNowBtn">↻ 立即巡检一次</button>' +
      '</div>' +
      '<div id="paWatchList" class="pa-watch-list">' +
        (rules.length
          ? rules.map(function (r) {
              var stBadge = r.triggered_at
                ? '<span class="intel-pill mcheck ok">✓ 已触发提醒</span>'
                : (r.enabled ? '<span class="intel-pill cat"><i class="status-dot live"></i>守望监听中</span>' : '<span class="intel-pill">已停用</span>');
              return (
                '<div class="pa-watch-item">' +
                  '<div class="pa-watch-item__main">' +
                    '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">' +
                      stBadge +
                      '<b>' + esc(r.description) + '</b>' +
                    '</div>' +
                    '<div class="muted" style="font-size:12px;margin-top:4px;">' +
                      (r.triggered_at
                        ? ('触发回执：' + esc(r.trigger_summary) + (r.push_delivered ? ' · 已发送推送' : ''))
                        : ('最新观测：' + esc(r.last_observed || '等待下一轮轮询') + ' · 创建于 ' + esc(fmtTime(r.created_at)))) +
                    '</div>' +
                  '</div>' +
                  '<button type="button" class="market-qc-btn-secondary" data-wdel="' + escAttr(r.id) + '">删除</button>' +
                '</div>'
              );
            }).join('')
          : '<div class="muted" style="padding:18px 0;text-align:center;">还没有私人盯盘规则，在上方输入一句话即可让助理替你盯盘。</div>') +
      '</div>';

    var wInp = body.querySelector('#paWatchInp');
    body.querySelectorAll('[data-wex]').forEach(function (b) {
      b.onclick = function () { wInp.value = b.getAttribute('data-wex'); wInp.focus(); };
    });

    body.querySelector('#paWatchForm').onsubmit = async function (ev) {
      ev.preventDefault();
      var val = wInp.value.trim();
      if (!val) return;
      var r = await api('/api/private-agent/watchman', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ raw_text: val })
      });
      var d = await r.json().catch(function () { return {}; });
      if (!r.ok) { toast(d.detail || '规则解析失败'); return; }
      wInp.value = '';
      paState.hub.watchman_rules = d.rules || [];
      syncCopilotPrivateContext();
      toast('✓ 已启动后台守望：' + (d.rule && d.rule.description ? d.rule.description : ''));
      renderPrivateBody();
    };

    body.querySelector('#paCheckNowBtn').onclick = async function () {
      var r = await api('/api/private-agent/watchman/check-now', { method: 'POST' });
      var d = await r.json().catch(function () { return {}; });
      if (r.ok) {
        paState.hub.watchman_rules = d.rules || [];
        syncCopilotPrivateContext();
        toast('已完成实时核对（触发 ' + ((d.summary && d.summary.triggered) || 0) + ' 条）');
        renderPrivateBody();
      }
    };

    body.querySelectorAll('[data-wdel]').forEach(function (b) {
      b.onclick = async function () {
        var id = b.getAttribute('data-wdel');
        var r = await api('/api/private-agent/watchman/' + encodeURIComponent(id), { method: 'DELETE' });
        if (r.ok) {
          paState.hub.watchman_rules = paState.hub.watchman_rules.filter(function (x) { return x.id !== id; });
          syncCopilotPrivateContext();
          renderPrivateBody();
        }
      };
    });
  }

  var pushErrors = {
    notification_permission_denied: '本机未授权通知。请在浏览器或系统设置中允许 Prism 通知。',
    push_unavailable: '当前浏览器无法开启本机推送。',
    service_worker_inactive: '后台通知服务仍在启动，请稍后重试。',
    subscription_limit_reached: '已达设备数量上限，请移除不用的设备后再开启。',
    endpoint_owned_by_another_account: '此浏览器已为另一账号开启推送。请在原账号中移除此设备后重试。',
    web_push_subscription_not_found: '设备订阅已移除，请刷新设备列表。',
    web_push_subscription_disabled: '该设备的推送已关闭，请开启后再测试。',
    web_push_test_rate_limited: '测试发送过于频繁，请稍后重试。',
    unsupported_push_endpoint: '当前浏览器的推送服务暂不受支持。'
  };

  function installInstructions(state) {
    if (state.isIOS && !state.isStandalone) {
      return '<ol class="pa-pwa-steps">' +
        '<li>用 Safari 打开当前页面，点工具栏的「分享」。</li>' +
        '<li>选「添加到主屏幕」，再点右上角的「添加」。</li>' +
        '<li>从主屏幕打开 Prism，登录后开启本机推送。</li>' +
      '</ol>';
    }
    if (state.isInstalled || state.canInstall) return '';
    return '<p class="pa-pwa-note">可在浏览器地址栏或菜单中查找「安装应用」或「添加到主屏幕」。Mac 上的 Safari 可在「文件」中选择「添加到程序坞」。</p>';
  }

  function localPushMessage(state) {
    if (state.isIOS && !state.isStandalone) return '从主屏幕打开 Prism 后可开启推送。';
    if (!state.canPush) return '当前环境暂不支持推送。请使用支持 Web Push 的浏览器和安全连接。';
    if (state.permission === 'denied') return '系统或浏览器已阻止通知。请在设置中允许 Prism 通知。';
    if (state.localDevice && state.localDevice.enabled) return '本机已开启推送。';
    if (state.preparationFailed) return '后台通知服务连接失败，请重试。';
    if (!state.subscriptionReady) return '正在准备本机通知服务…';
    return '开启后，即使关闭工作台也能收到系统通知。';
  }

  function renderPushPreferences(subscriptions, currentId, localId, busy) {
    var device = subscriptions.find(function (sub) { return sub.id === currentId; });
    if (!device) return '<p class="pa-pwa-note">开启任一设备后，即可设置该设备接收的提醒。</p>';
    var prefs = paState.pushDraft || device;
    var disabled = busy ? ' disabled' : '';
    return '<form id="paPwaPrefsForm" class="pa-pwa-prefs">' +
      '<label class="pa-field"><span>设置设备</span><select id="paPwaDeviceSelect"' + disabled + '>' +
        subscriptions.map(function (sub) {
          return '<option value="' + escAttr(sub.id) + '"' + (sub.id === device.id ? ' selected' : '') + '>' +
            esc(sub.device_label) + (sub.id === localId ? '（本机）' : '') + '</option>';
        }).join('') +
      '</select></label>' +
      '<label class="pa-field"><span>风向等级</span><select id="paPwaMinTier" name="min_tier"' + disabled + '>' +
        '<option value="T0"' + (prefs.min_tier !== 'T1' ? ' selected' : '') + '>T0 重磅事件</option>' +
        '<option value="T1"' + (prefs.min_tier === 'T1' ? ' selected' : '') + '>T0 重磅事件和 T1 产业催化</option>' +
      '</select></label>' +
      '<div class="pa-pwa-prefs__checks">' +
        [['notify_watchlist', '自选命中的风向'], ['notify_watchman', '私人盯盘守望'], ['notify_briefing', '全球简报']].map(function (item) {
          return '<label><input type="checkbox" name="' + item[0] + '"' + (prefs[item[0]] ? ' checked' : '') +
            disabled + '> <span>' + item[1] + '</span></label>';
        }).join('') +
      '</div>' +
      '<button type="submit" class="market-secondary-btn" id="paPwaSavePrefs"' + disabled + '>保存提醒偏好</button>' +
    '</form>';
  }

  function renderPushDevices(subscriptions, state, busy) {
    if (!state.status) {
      return '<div class="pa-pwa-actions"><p class="pa-pwa-note">' +
        (paState.pushFeedback && !busy ? '设备列表暂不可用。' : '正在读取设备列表…') + '</p>' +
        (paState.pushFeedback && !busy ? '<button type="button" class="market-secondary-btn" id="paPwaRefresh">重试</button>' : '') +
      '</div>';
    }
    if (!subscriptions.length) return '<p class="pa-pwa-note">还没有订阅设备。</p>';
    return '<ul class="pa-pwa-devices">' + subscriptions.map(function (sub) {
      var id = escAttr(sub.id);
      var isLocal = state.localDevice && sub.id === state.localDevice.id;
      var lastDelivery = !sub.last_status ? '' : /^ok \(\d+\)$/.test(sub.last_status)
        ? '上次发送成功' : '上次发送失败';
      var lastSentAt = fmtTime(sub.last_sent_at);
      return '<li class="pa-pwa-device">' +
        '<div class="pa-pwa-device__meta">' +
          '<div class="pa-pwa-device__name"><strong>' + esc(sub.device_label) + '</strong>' +
          '<span class="pa-pwa-device__state' + (sub.enabled ? ' is-on' : '') + '">' +
            (isLocal ? '本机 · ' : '') + (sub.enabled ? '已开启' : '已关闭') +
          '</span></div>' +
          '<p class="pa-pwa-note">' + esc(sub.gateway_host) + (lastDelivery ? ' · ' + lastDelivery : '') +
            (lastSentAt && lastDelivery ? ' · ' + esc(lastSentAt) : '') + '</p>' +
        '</div>' +
        '<div class="pa-pwa-actions">' +
          '<button type="button" class="market-secondary-btn" id="paPwaTest-' + id +
            '" aria-label="测试 ' + escAttr(sub.device_label) + '"' + (busy || !sub.enabled ? ' disabled' : '') + '>测试</button>' +
          '<button type="button" class="market-secondary-btn" id="paPwaDelete-' + id +
            '" aria-label="移除 ' + escAttr(sub.device_label) + '"' + (busy ? ' disabled' : '') + '>移除</button>' +
        '</div>' +
      '</li>';
    }).join('') + '</ul>';
  }

  function renderPersonalPushTab(body) {
    var pwa = window.PrismPWA;
    if (!pwa) {
      body.innerHTML = '<p class="pa-pwa-note">暂时无法读取通知设置，请重新打开工作台。</p>';
      return;
    }
    var state = pwa.state();
    var subscriptions = state.status ? state.status.subscriptions : [];
    var busy = paState.pushBusy;
    var disabled = busy ? ' disabled' : '';
    var enabled = !!(state.localDevice && state.localDevice.enabled);
    var retryPreparation = !enabled && state.canPush && state.permission !== 'denied' && state.preparationFailed;
    var canToggle = state.canPush && (enabled || (state.permission !== 'denied' && state.subscriptionReady));
    var localId = state.localDevice ? state.localDevice.id : null;
    if (!subscriptions.some(function (sub) { return sub.id === paState.pushDeviceId; })) {
      paState.pushDeviceId = localId || (subscriptions[0] && subscriptions[0].id);
      paState.pushDraft = null;
    }

    var previousFocus = body.contains(document.activeElement) ? document.activeElement.id : '';
    body.innerHTML = '<div class="pa-pwa-cockpit">' +
      '<p class="pa-pwa-feedback" id="paPwaStatus" role="status">' + esc(paState.pushFeedback) + '</p>' +
      '<section class="pa-pwa-card" aria-labelledby="paPwaInstallTitle">' +
        '<div class="pa-pwa-install">' +
          '<img src="/static/icons/pwa-192.png?v=242" width="42" height="42" alt="">' +
          '<div><h3 id="paPwaInstallTitle">PWA 应用安装</h3>' +
            '<p class="pa-pwa-note">' + (state.isInstalled ? '已安装 Prism 应用' : '将 Prism 添加到主屏幕或应用列表。') + '</p></div>' +
          (state.canInstall && !state.isInstalled ?
            '<button type="button" class="market-secondary-btn" id="paPwaInstall"' + disabled + '>安装 Prism</button>' : '') +
        '</div>' +
        installInstructions(state) +
        '<div class="pa-pwa-local">' +
          '<div><h4>本机推送</h4><p class="pa-pwa-note" id="paPwaLocalNote">' + localPushMessage(state) + '</p></div>' +
          (retryPreparation ? '<button type="button" class="market-secondary-btn" id="paPwaPrepare"' + disabled +
            '>重试连接</button>' : '<button type="button" class="' + (enabled ? 'market-secondary-btn' : 'market-primary-btn') +
            '" id="paPwaToggle" aria-label="本机推送" aria-describedby="paPwaLocalNote" role="switch" aria-checked="' + enabled + '"' +
            (busy || !canToggle || !state.status ? ' disabled' : '') +
            '>' + (enabled ? '关闭本机推送' : '开启本机推送') + '</button>') +
        '</div>' +
      '</section>' +
      '<section class="pa-pwa-card" aria-labelledby="paPwaPrefsTitle">' +
        '<h3 id="paPwaPrefsTitle">提醒触发偏好</h3>' +
        renderPushPreferences(subscriptions, paState.pushDeviceId, localId, busy) +
      '</section>' +
      '<section class="pa-pwa-card" aria-labelledby="paPwaDevicesTitle">' +
        '<h3 id="paPwaDevicesTitle" data-prism-tip-term="PWA全端推送" tabindex="0">Web Push 订阅设备</h3>' +
        renderPushDevices(subscriptions, state, busy) +
      '</section>' +
    '</div>';

    if (previousFocus) {
      var focusTarget = document.getElementById(previousFocus);
      if (focusTarget && !focusTarget.disabled) focusTarget.focus({ preventScroll: true });
    }
    if (window.PrismGlossary) window.PrismGlossary.scan(body);

    async function runPushAction(pending, action, fallback) {
      if (paState.pushBusy) return;
      paState.pushBusy = true;
      paState.pushFeedback = pending;
      var focus = body.contains(document.activeElement) ? document.activeElement.id : '';
      body.querySelector('#paPwaStatus').textContent = pending;
      body.querySelectorAll('button, select, input').forEach(function (el) { el.disabled = true; });
      try {
        paState.pushFeedback = (await action()) || '';
      } catch (error) {
        paState.pushFeedback = Object.hasOwn(pushErrors, error.message) ? pushErrors[error.message] : fallback;
      } finally {
        paState.pushBusy = false;
        if (paState.tab === 'push') {
          renderPersonalPushTab(body);
          var target = focus && document.getElementById(focus);
          if (target && !target.disabled && document.getElementById('privateAgentDialog').open) {
            target.focus({ preventScroll: true });
          }
        }
      }
    }

    var install = body.querySelector('#paPwaInstall');
    if (install) install.onclick = function () {
      return runPushAction('正在打开应用安装…', pwa.install, '无法启动安装，请使用浏览器菜单。');
    };
    var toggle = body.querySelector('#paPwaToggle');
    if (toggle) toggle.onclick = function () {
      return runPushAction('正在更新本机推送…', pwa.toggleLocal, '无法更新本机推送，请重新打开通知设置后查看状态。');
    };
    var prepare = body.querySelector('#paPwaPrepare');
    if (prepare) prepare.onclick = function () {
      return runPushAction('正在连接本机通知服务…', async function () {
        return await pwa.prepareSubscription() ? '本机推送已准备好。' : '';
      }, '后台通知服务连接失败，请重试。');
    };
    var refresh = body.querySelector('#paPwaRefresh');
    if (refresh) refresh.onclick = function () {
      return runPushAction('正在刷新设备…', pwa.refresh, '设备列表读取失败，请稍后重试。');
    };

    var prefsForm = body.querySelector('#paPwaPrefsForm');
    if (prefsForm) {
      var deviceSelect = prefsForm.querySelector('#paPwaDeviceSelect');
      deviceSelect.onchange = function () {
        paState.pushDeviceId = subscriptions.find(function (sub) { return String(sub.id) === deviceSelect.value; }).id;
        paState.pushDraft = null;
        renderPersonalPushTab(body);
      };
      prefsForm.oninput = function (event) {
        if (event.target === deviceSelect) return;
        paState.pushDraft = {
          min_tier: prefsForm.elements.min_tier.value,
          notify_watchlist: prefsForm.elements.notify_watchlist.checked,
          notify_watchman: prefsForm.elements.notify_watchman.checked,
          notify_briefing: prefsForm.elements.notify_briefing.checked
        };
      };
      prefsForm.onsubmit = function (event) {
        event.preventDefault();
        if (!paState.pushDraft) return;
        return runPushAction('正在保存提醒偏好…', async function () {
          await pwa.updateDevice(paState.pushDeviceId, paState.pushDraft);
          paState.pushDraft = null;
          return '已保存提醒偏好。';
        }, '无法保存提醒偏好，请刷新后查看状态。');
      };
    }

    subscriptions.forEach(function (device) {
      var test = document.getElementById('paPwaTest-' + device.id);
      var remove = document.getElementById('paPwaDelete-' + device.id);
      if (test) test.onclick = function () {
        return runPushAction('正在发送测试通知…', function () {
          return pwa.testDevice(device.id);
        }, '测试结果暂未确认，请先查看设备通知。');
      };
      if (remove) remove.onclick = function () {
        return runPushAction('正在移除设备…', function () {
          return pwa.deleteDevice(device.id);
        }, '无法移除设备，请刷新后查看状态。');
      };
    });
  }

  window.addEventListener('prism:pwa-change', function () {
    var dlg = document.getElementById('privateAgentDialog');
    if (dlg && dlg.open && paState.tab === 'push' && !paState.pushBusy) renderPrivateBody();
  });

  window.PrismPrivateAgent = {
    open: async function (initialTab) {
      if (initialTab) paState.tab = initialTab;
      var dlg = ensurePrivateDialog();
      dlg.querySelectorAll('#paTabBar button').forEach(function (b) {
        b.classList.toggle('active', b.getAttribute('data-pa-tab') === paState.tab);
      });
      if (!dlg.open) dlg.showModal();
      if (paState.tab === 'push' && window.PrismPWA) window.PrismPWA.prepareSubscription();
      renderPrivateBody();
      await this.refresh();
    },
    refresh: async function () {
      var request = ++paState.refreshRequest;
      try {
        var response = await api('/api/private-agent/hub');
        if (!response.ok) throw new Error('private_hub_unavailable');
        var data = await response.json();
        if (request !== paState.refreshRequest) return;
        paState.hub = data;
        syncCopilotPrivateContext();
        var dlg = document.getElementById('privateAgentDialog');
        if (dlg && dlg.open && !paState.pushBusy) renderPrivateBody();
        if (window.PrismPWA && data.web_push && !paState.pushBusy) {
          await window.PrismPWA.setStatus(data.web_push);
        }
        return true;
      } catch (error) {
        if (request !== paState.refreshRequest || paState.pushBusy) return;
        var dialog = document.getElementById('privateAgentDialog');
        if (dialog && dialog.open && paState.tab === 'push') {
          paState.pushFeedback = '通知设置读取失败，请稍后重试。';
          renderPrivateBody();
        }
      }
    }
  };

  /* Quietly hydrate pill badge on /prism and /futures after load */
  if (typeof window !== 'undefined' && typeof document !== 'undefined' && window.location && (window.location.pathname.indexOf('/prism') === 0 || window.location.pathname.indexOf('/futures') === 0)) {
    if (document.readyState === 'complete') {
      setTimeout(function () { window.PrismPrivateAgent.refresh(); }, 900);
    } else {
      window.addEventListener('load', function () {
        setTimeout(function () { window.PrismPrivateAgent.refresh(); }, 900);
      });
    }
  }
})();
