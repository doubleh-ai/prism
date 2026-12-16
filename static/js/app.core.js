/* ═══════════════════════════════════════
   Prism — Application Logic (v0.8 split)
   ═══════════════════════════════════════ */

var Streams = {}; // Active SSE streams keyed by convId

function _stripObjectArtifactsText(text, trim) {
  var out = String(text || '').replace(/\[object Object\]/g, '').replace(/\n{3,}/g, '\n\n');
  return trim ? out.trim() : out;
}

function _sanitizeArtifactValue(value) {
  if (value === null || value === undefined) return value;
  if (typeof value === 'string') return _stripObjectArtifactsText(value, false);
  if (typeof value === 'number' || typeof value === 'boolean') return value;
  if (Array.isArray(value)) {
    var list = [];
    for (var i = 0; i < value.length; i++) {
      var item = _sanitizeArtifactValue(value[i]);
      if (item !== null && item !== undefined) list.push(item);
    }
    return list;
  }
  if (typeof value === 'object') {
    var out = {};
    for (var k in value) out[k] = _sanitizeArtifactValue(value[k]);
    if ((out.t === 'think' || out.t === 'text') && !_stripObjectArtifactsText(out.c || '', true)) return null;
    return out;
  }
  return value;
}

function _sanitizeConvPayload(data) {
  return _sanitizeArtifactValue(data);
}

/* IndexedDB helper for conversation cache (P5).
   Stores {id, conv} keyed by conversation ID so switching convs
   renders instantly from cache while the network fetch completes. */
var _idb = (function() {
  if (!window.indexedDB) return null;
  var _db = null;
  var DB_VERSION = 3; // Clear legacy shared caches; all current keys include the signed-in account.
  function cacheKey(id) { return String(App.user || '') + ':' + String(id); }
  function open() {
    return new Promise(function(resolve, reject) {
      if (_db) return resolve(_db);
      var req = indexedDB.open('prism_cache', DB_VERSION);
      req.onupgradeneeded = function(e) {
        var db = e.target.result;
        if (db.objectStoreNames.contains('convs')) db.deleteObjectStore('convs');
        db.createObjectStore('convs', {keyPath: 'id'});
      };
      req.onsuccess = function(e) { _db = e.target.result; resolve(_db); };
      req.onerror = function() { reject(); };
    });
  }
  return {
    getConv: function(id) {
      return open().then(function(db) {
        return new Promise(function(resolve) {
          var tx = db.transaction('convs', 'readonly');
          var req = tx.objectStore('convs').get(cacheKey(id));
          req.onsuccess = function() { resolve(req.result ? _sanitizeConvPayload(req.result.data) : null); };
          req.onerror = function() { resolve(null); };
        });
      }).catch(function() { return null; });
    },
    putConv: function(id, data) {
      return open().then(function(db) {
        var tx = db.transaction('convs', 'readwrite');
        tx.objectStore('convs').put({id: cacheKey(id), data: _sanitizeConvPayload(data), ts: Date.now()});
      }).catch(function(){});
    },
    clear: function() {
      return open().then(function(db) {
        return new Promise(function(resolve, reject) {
          var tx = db.transaction('convs', 'readwrite');
          tx.objectStore('convs').clear();
          tx.oncomplete = resolve; tx.onerror = reject;
        });
      });
    },
    listConvs: function() {
      return open().then(function(db) {
        return new Promise(function(resolve) {
          var tx = db.transaction('convs', 'readonly');
          var req = tx.objectStore('convs').getAll();
          req.onsuccess = function() { resolve(req.result || []); };
          req.onerror = function() { resolve([]); };
        });
      }).catch(function() { return []; });
    }
  };
})();

var App = {
  _clientAssetVersion: '259',
  user: '', skill: 'prism-research', convId: '', msgs: [], acIdx: -1, acItems: [], skills: [],
  model: '',
  features: {},
  _featuresLoaded: false,
  _userScrolledUp: false, // Smart scroll — true when user manually scrolls away from bottom
  _activeReader: null,    // AbortController for stop button
  _bulkMode: false,       // Bulk select mode — true when checkboxes are visible
  _bulkChecked: {},       // {convId: true} for checked items
  _activeSkills: new Set(['prism-research']), // One native research workflow.
  _telemetryRecent: {},

  hasFeature: function(key) {
    if (!this._featuresLoaded) return true;
    var parts = String(key || '').split(',');
    for (var i = 0; i < parts.length; i++) {
      var k = parts[i].trim();
      if (k && this.features && this.features[k]) return true;
    }
    return false;
  },

  _applyFeatureGates: function() {
    if (typeof document === 'undefined' || !document.querySelectorAll) return;
    var nodes = document.querySelectorAll('[data-feature-gate]');
    for (var i = 0; i < nodes.length; i++) {
      var gate = nodes[i].getAttribute('data-feature-gate');
      nodes[i].hidden = !this.hasFeature(gate);
    }
  },

  /* ═══ Init ═══ */
  init: async function() {
    var r = await this.api('/api/me'); if (!r.ok) return;
    var me = await r.json();
    this.user = me.user;
    this.isAdmin = false;
    this.features = (me && me.features && typeof me.features === 'object') ? me.features : {};
    this.teamEntitlement = (me && me.team_entitlement && typeof me.team_entitlement === 'object')
      ? me.team_entitlement
      : { enabled: false, tier: 'standard' };
    this._featuresLoaded = true;
    this._applyFeatureGates();
    if (this._initDiagnostics) this._initDiagnostics();
    var ub = document.getElementById('userBadge');
    if (ub) ub.textContent = this.user;
    var av = document.getElementById('userAvatarLetter');
    if (av && this.user) av.textContent = String(this.user).slice(0, 1).toUpperCase();
    var mn = document.getElementById('accountMenuName');
    if (mn) mn.textContent = this.user;
    document.addEventListener('click', function(ev) {
      if (!ev.target.closest || !ev.target.closest('#accountMenuWrap')) App._closeAccountMenu();
    });
    var savedTheme = localStorage.getItem('cl-theme') === 'dark' ? 'dark' : 'light';
    document.documentElement.classList.toggle('dark', savedTheme === 'dark');
    document.documentElement.classList.toggle('light', savedTheme === 'light');
    document.documentElement.setAttribute('data-theme', savedTheme);
    localStorage.removeItem('cl-wide');
    this._restoreShellChromeState();
    this.loadSkills(); this.loadModels(); this.loadConvs(); this.showWelcome();
    this.renderSkillsBar();
    if (this._initReleaseNotes) this._initReleaseNotes();
    this._bindScroll();
    this._bindGlossClicks();
    this._bindMarketPanel();
    if (this._initWorkbench) this._initWorkbench();
    if (this._initCopilot) this._initCopilot();
    var params = new URLSearchParams(location.search);
    if ('serviceWorker' in navigator) {
      Promise.resolve().then(function() {
        return window.PrismPWA ? window.PrismPWA.register() :
          navigator.serviceWorker.register('/static/sw.js', { scope: '/', updateViaCache: 'none' });
      }).then(function(reg) { return reg.update(); }).catch(function(){});
    }
    var savedPillar = '';
    try { savedPillar = localStorage.getItem('prism-last-pillar:' + this.user) || ''; } catch(e) {}
    this._mode = '';
    this._openPrismWorkspace(params, ['radar', 'lhb', 'intel', 'reports'].includes(savedPillar) ? savedPillar : 'market');
    var linkedConversation = params.get('conv');
    if (params.get('copilot') === 'persona' && this.openPersonaDialog) {
      this.openPersonaDialog();
    } else if ((params.get('copilot') === 'open' || linkedConversation) && this.openCopilot) {
      this.openCopilot('docked');
    }
    if (!linkedConversation && this._copilotState && this._copilotState !== 'closed') {
      try { linkedConversation = sessionStorage.getItem('prism_active_conv:' + this.user); } catch (e) {}
    }
    if (linkedConversation) this.openConv(linkedConversation);
    if (params.get('run_id') && this._openResearchRun) {
      this._openResearchRun(params.get('run_id'));
    }
  },

  _toggleAccountMenu: function() {
    var pop = document.getElementById('accountMenuPopover');
    var btn = document.getElementById('accountMenuBtn');
    if (!pop) return;
    var opening = pop.hidden;
    pop.hidden = !opening;
    if (btn) btn.setAttribute('aria-expanded', opening ? 'true' : 'false');
  },
  _closeAccountMenu: function() {
    var pop = document.getElementById('accountMenuPopover');
    var btn = document.getElementById('accountMenuBtn');
    if (pop) pop.hidden = true;
    if (btn) btn.setAttribute('aria-expanded', 'false');
  },

  api: async function(url, opts) {
    opts = Object.assign({}, opts || {});
    // Custom headers prevent cross-site form submissions without CORS preflight.
    opts.headers = Object.assign({
      'X-Requested-With': 'XMLHttpRequest',
    }, opts.headers || {});
    var method = (opts.method || 'GET').toUpperCase();
    if (method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS') {
      if (this.user && !opts.headers['X-Prism-Account']) opts.headers['X-Prism-Account'] = this.user;
    }
    var r, deadline, expired = false, upstream = opts.signal;
    var controller = new AbortController();
    var cancel = function() { controller.abort(); };
    if (upstream) {
      if (upstream.aborted) cancel();
      else upstream.addEventListener('abort', cancel, {once:true});
    }
    opts.signal = controller.signal;
    deadline = setTimeout(function() { expired = true; controller.abort(); }, 30000);
    try {
      opts.__prismApiManaged = true;
      r = await fetch(url, opts);
    } catch (error) {
      if (expired) error = new Error('请求超时，执行结果尚未确认。请刷新相关历史后再决定是否重试。');
      var expectedCancel = upstream && upstream.aborted && !expired;
      if (expectedCancel && error && typeof error === 'object') {
        if (!this._expectedRequestCancellations) this._expectedRequestCancellations = new WeakSet();
        this._expectedRequestCancellations.add(error);
      }
      if (!expectedCancel && this._captureDiagnostic && String(url).indexOf('/api/diagnostics/') < 0) {
        this._captureDiagnostic('api_network_error', error.message || 'API network error', {
          severity:'warning', component:'api', stack:error.stack || '',
          context:{route:String(url).split('?')[0], method:method}
        });
      }
      throw error;
    } finally {
      clearTimeout(deadline);
      if (upstream) upstream.removeEventListener('abort', cancel);
    }
    if (r.status >= 500 && this._captureDiagnostic && String(url).indexOf('/api/diagnostics/') < 0) {
      this._captureDiagnostic('api_http_5xx', 'HTTP ' + r.status + ' from API', {
        severity:'error', component:'api',
        context:{route:String(url).split('?')[0], method:method, status:r.status, request_id:r.headers.get('X-Request-ID') || ''}
      });
    }
    if (r.status === 401) window.location.href = '/login'; return r;
  },

  _trackUiEvent: function(feature, action, targetType, targetId, targetLabel) {
    if (!feature || !action || !this.user) return;
    var key = feature + ':' + action + ':' + (targetId || '');
    var now = Date.now();
    if (action === 'open' && now - Number(this._telemetryRecent[key] || 0) < 60000) return;
    this._telemetryRecent[key] = now;
    this.api('/api/activity', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        feature: feature,
        action: action,
        target_type: targetType || '',
        target_id: targetId || '',
        target_label: targetLabel || ''
      })
    }).catch(function() {});
  },

  /* ═══ Theme ═══ */
  toggleTheme: function() {
    if (document.body && document.body.setAttribute) {
      document.body.setAttribute('data-theme-xfade', '1');
      clearTimeout(this._themeXfadeTimer);
      this._themeXfadeTimer = setTimeout(function() {
        if (document.body && document.body.removeAttribute) document.body.removeAttribute('data-theme-xfade');
      }, 300);
    }
    var n = document.documentElement.classList.contains('dark') ? 'light' : 'dark';
    document.documentElement.className = n;
    document.documentElement.setAttribute('data-theme', n);
    localStorage.setItem('cl-theme', n);
    if (this._mode === 'market' && this._currentTicker) {
      this._renderKline(this._currentTicker, this._currentPeriod || '1d');
    }
  },

  _isCompactViewport: function() {
    return !!(window.matchMedia && window.matchMedia('(max-width: 900px)').matches);
  },

  _restoreShellChromeState: function() {
    var shell = document.getElementById('appShell');
    if (!shell) return;
    if (!shell.classList.contains('copilot-split')) {
      try {
        if (localStorage.getItem('prism-rail-collapsed') === '1') {
          shell.classList.add('rail-collapsed');
        }
        if (!this._isCompactViewport() && localStorage.getItem('prism-sidebar-collapsed') === '1') {
          shell.classList.add('collapsed');
        }
      } catch (e) {}
    }
    this._syncSidebarToggleUi();
    var self = this;
    if (!this._shellKeyBound) {
      this._shellKeyBound = true;
      document.addEventListener('keydown', function(ev) {
        if ((ev.metaKey || ev.ctrlKey) && !ev.shiftKey && !ev.altKey && String(ev.key || '').toLowerCase() === 'b') {
          var tag = ev.target && ev.target.tagName ? ev.target.tagName.toLowerCase() : '';
          if (tag === 'input' || tag === 'textarea' || (ev.target && ev.target.isContentEditable)) return;
          ev.preventDefault();
          self.toggleSidebar();
        }
      });
    }
  },

  _syncSidebarToggleUi: function() {
    var shell = document.getElementById('appShell');
    var btn = document.getElementById('sidebarToggleBtn');
    var railBtn = document.getElementById('railCollapseBtn');
    if (btn && shell) {
      var isCollapsed = shell.classList.contains('collapsed');
      btn.setAttribute('aria-expanded', String(!isCollapsed));
      btn.classList.toggle('is-collapsed', isCollapsed);
    }
    if (railBtn && shell) {
      var railCollapsed = shell.classList.contains('rail-collapsed');
      railBtn.setAttribute('aria-expanded', String(!railCollapsed));
      railBtn.title = railCollapsed ? '展开主导航栏' : '收起主导航栏';
    }
  },

  toggleRailCollapse: function() {
    var shell = document.getElementById('appShell');
    if (!shell) return;
    var next = shell.classList.toggle('rail-collapsed');
    if (!shell.classList.contains('copilot-split')) {
      try { localStorage.setItem('prism-rail-collapsed', next ? '1' : '0'); } catch (e) {}
    }
    this._syncSidebarToggleUi();
    var self = this;
    setTimeout(function() {
      if (self._klineChart) { try { self._klineChart.resize(); } catch (e) {} }
    }, 200);
  },

  navigateInternalUrl: function(rawHref) {
    if (window.location.pathname !== '/prism') return false;
    var url;
    try { url = new URL(rawHref, window.location.origin); } catch (e) { return false; }
    if (url.origin !== window.location.origin || url.pathname !== '/prism') return false;

    var params = url.searchParams;
    var runId = params.get('run_id');
    this._openPrismWorkspace(params, runId ? '' : 'market');
    var conv = params.get('conv');
    var copilot = params.get('copilot');
    if (copilot === 'persona') this.openPersonaDialog();
    else if (copilot === 'open' || conv) this.openCopilot('docked', true);
    if (conv) this.openConv(conv);
    if (runId) this._openResearchRun(runId);

    try {
      if (window.history && window.location.href !== url.href) {
        window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
      }
    } catch (e) {}
    return true;
  },

  _openPrismWorkspace: function(params, fallbackMode) {
    var mode = params.get('mode');
    var radar = params.get('radar');
    var ticker = params.get('ticker');
    var hasClaim = params.has('claim');
    if (mode === 'radar' || radar) {
      this.switchMode('radar');
      if (radar && window.PrismRadar) window.PrismRadar.selectEvent(radar);
    } else if (mode === 'lhb' || mode === 'intel') {
      this.switchMode(mode);
    } else if (mode === 'reports' || hasClaim) {
      var tab = params.get('tab') || (hasClaim ? 'journal' : (this._researchLibraryTab || 'reports'));
      if (this._mode !== 'reports') {
        this._researchLibraryTab = tab;
        this.switchMode('reports');
      } else if (tab !== this._researchLibraryTab) {
        this._setResearchLibraryTab(tab);
      }
    } else if (mode === 'screener' && this.hasFeature('quant_screener')) {
      this._openMarketNav('screener');
    } else if ((mode === 'indicators' || mode === 'library') && this.hasFeature('indicator_lab')) {
      this._openMarketNav('library');
    } else if (params.has('mode') || ticker || fallbackMode === 'market') {
      this._openMarketNav('quote');
      if (ticker) this._selectStock(ticker, params.get('name') || '');
    } else if (fallbackMode) {
      this.switchMode(fallbackMode);
    }
  },

  _openMarketNav: function(tab) {
    var target = ['quote', 'screener', 'library'].indexOf(tab) >= 0 ? tab : 'quote';
    if (target === 'screener' && !this.hasFeature('quant_screener')) target = 'quote';
    if (target === 'library' && !this.hasFeature('indicator_lab')) target = 'quote';
    if (this._mode !== 'market') {
      this._marketWorkspaceTab = target;
      this.switchMode('market');
      return;
    }
    if (this._showMarketWorkspace) {
      this._showMarketWorkspace(target);
    }
  },

  toggleSidebar: function(force) {
    var shell = document.getElementById('appShell');
    if (!shell || this._hasContextSidebar?.() === false) return;
    if (this._isCompactViewport()) {
      var open = force;
      if (open === undefined) open = !shell.classList.contains('mobile-sidebar-open');
      shell.classList.toggle('mobile-sidebar-open', !!open);
    } else {
      shell.classList.remove('mobile-sidebar-open');
      var nextCollapsed = force !== undefined ? !force : !shell.classList.contains('collapsed');
      shell.classList.toggle('collapsed', nextCollapsed);
      if (!shell.classList.contains('copilot-split')) {
        try { localStorage.setItem('prism-sidebar-collapsed', nextCollapsed ? '1' : '0'); } catch (e) {}
      }
    }
    this._syncSidebarToggleUi();
    var self = this;
    setTimeout(function() {
      if (self._klineChart) { try { self._klineChart.resize(); } catch (e) {} }
    }, 220);
  },

  _closeMobileSidebar: function() {
    var shell = document.getElementById('appShell');
    if (shell) shell.classList.remove('mobile-sidebar-open');
  },

  /* ═══ Welcome ═══ */
  loadConvs: async function() {
    var r = await this.api('/api/convs'); if (!r.ok) return;
    var convs = await r.json(), el = document.getElementById('convList');
    var badge = document.getElementById('convBadge');
    if (!convs.length) {
      el.innerHTML = '<div class="conv-empty">暂无随行会话</div>'; badge.textContent = '';
      this._bulkMode = false;
      this._bulkChecked = {};
      this._renderBulkBar();
    } else {
      var self = this;
      el.innerHTML = convs.map(function(c){
        var checked = self._bulkChecked[c.id] ? ' checked' : '';
        return '<div class="conv-item'+(c.id===self.convId?' active':'')+'" data-id="'+escAttr(c.id)+'" onclick="App.openConv(\''+escAttr(c.id)+'\')" title="'+escAttr(c.title)+'">' +
          '<input type="checkbox" class="conv-cb'+(self._bulkMode?' visible':'')+'" ' + checked +
          ' onclick="event.stopPropagation();App._toggleCheck(\''+c.id+'\',event)" title="选择">' +
          esc(c.title) +
          '<span class="del" onclick="event.stopPropagation();App.delConv(\''+escAttr(c.id)+'\')">×</span></div>';
      }).join('');
      badge.textContent = convs.length;
    }
    this._updateTrashLink();
    this._renderBulkBar();
  },

  _toggleCheck: function(id, ev) {
    if (ev.target.checked) this._bulkChecked[id] = true;
    else delete this._bulkChecked[id];
    this._renderBulkBar();
  },

  _selectAll: function() {
    var self = this;
    var cbs = document.querySelectorAll('#convList .conv-cb');
    var allChecked = cbs.length > 0 && Object.keys(this._bulkChecked).length >= cbs.length;
    cbs.forEach(function(cb) {
      cb.checked = !allChecked;
      var id = cb.parentElement.getAttribute('data-id');
      if (!allChecked) self._bulkChecked[id] = true; else delete self._bulkChecked[id];
    });
    this._renderBulkBar();
  },

  _renderBulkBar: function() {
    var bar = document.getElementById('bulkBar');
    if (!bar) return;
    var hasItems = !!document.querySelector('#convList .conv-item');
    if (!hasItems && !this._bulkMode) {
      bar.className = 'bulk-bar';
      bar.innerHTML = '';
      return;
    }
    var count = Object.keys(this._bulkChecked).length;
    if (this._bulkMode) {
      bar.className = 'bulk-bar show';
      bar.innerHTML = '<span class="bulk-bar-count">' + count + ' 项</span>' +
        '<div class="bulk-bar-actions">' +
        '<button class="bulk-act" onclick="App._selectAll()">全选</button>' +
        '<button class="bulk-act danger" onclick="App._bulkDelete()">删除</button>' +
        '<button class="bulk-act" onclick="App._toggleBulkMode()">完成</button>' +
        '</div>';
    } else {
      bar.className = 'bulk-bar show';
      bar.innerHTML = '<button class="bulk-act" onclick="App._toggleBulkMode()">选择</button>';
    }
  },

  _toggleBulkMode: function() {
    this._bulkMode = !this._bulkMode;
    this._bulkChecked = {};
    this.loadConvs();
  },

  _bulkDelete: async function() {
    var ids = Object.keys(this._bulkChecked);
    if (!ids.length) return;
    if (!confirm('将 ' + ids.length + ' 个分析移到回收站？')) return;
    var self = this;
    var r = await this.api('/api/convs/batch-delete', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ids: ids})
    });
    if (r.ok) {
      this._bulkChecked = {};
      // If current conversation was deleted, reset
      if (ids.indexOf(this.convId) >= 0) {
        this.convId = ''; this.msgs = [];
        this._rememberCopilotConversation('');
        this.showWelcome();
      }
      this.loadConvs();
    }
  },

  _updateTrashLink: async function() {
    var r = await this.api('/api/trash', { headers: { 'X-Prism-Background': '1' } }); if (!r.ok) return;
    var trash = await r.json();
    var link = document.getElementById('trashLink');
    if (trash.length) {
      link.classList.remove('hidden');
      link.style.display = '';
      link.setAttribute('data-count', String(trash.length));
      link.setAttribute('title', '回收站 ' + trash.length);
    } else {
      link.classList.add('hidden');
      link.removeAttribute('data-count');
      link.setAttribute('title', '回收站');
    }
    // Show/hide analysis graph link based on whether a conv is active
    var gl = document.getElementById('graphLink');
    if (gl) gl.style.display = this.convId ? '' : 'none';
  },

  _rememberCopilotConversation: function(id) {
    if (!this.user) return;
    try {
      var key = 'prism_active_conv:' + this.user;
      if (id) sessionStorage.setItem(key, id);
      else sessionStorage.removeItem(key);
    } catch (e) {}
  },

  newConv: async function(skipWelcome) {
    if (this._closeCopilotHistory) this._closeCopilotHistory();
    var requestId = this._convRequestId = (this._convRequestId || 0) + 1;
    var skillForNew = ['prism-research','bottleneck-hunter','serenity','futures-research'].indexOf(this.skill) >= 0 ? this.skill : 'prism-research';
    var r = await this.api('/api/convs', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({skill: skillForNew})});
    if (!r.ok) return false; var c = await r.json();
    if (requestId !== this._convRequestId) return false;
    this.convId = c.id; this.msgs = [];
    this._rememberCopilotConversation(c.id);
    if (this._syncChatStreamControls) this._syncChatStreamControls();
    if (this.openCopilot && !skipWelcome) this.openCopilot('docked', true);
    if (!skipWelcome) this.showWelcome();
    await this.loadConvs();
    this._closeMobileSidebar();
    return requestId === this._convRequestId;
  },

  openConv: async function(id) {
    if (this._closeCopilotHistory) this._closeCopilotHistory();
    var requestId = this._convRequestId = (this._convRequestId || 0) + 1;
    var prevId = this.convId, prevMsgs = this.msgs, prevSkill = this.skill;
    this.convId = id;
    if (this._syncChatStreamControls) this._syncChatStreamControls();
    var s = Streams[id];
    if (s && s.active) {
      this.msgs = s.msgs; this.skill = s.skill || 'prism-research';
      this._rememberCopilotConversation(id);
      this.renderAll(); this.loadConvs();
      this._reattachStream();
      this._closeMobileSidebar();
      return;
    }
    // Try IndexedDB cache first for instant render (P5)
    var cached = _idb ? await _idb.getConv(id) : null;
    if (requestId !== this._convRequestId || this.convId !== id) return;
    if (cached) {
      this.msgs = cached.messages || [];
      this.skill = cached.skill || 'prism-research';
      this.renderAll();
    }
    var r;
    try { r = await this.api('/api/convs/'+encodeURIComponent(id)); }
    catch (error) {
      if (requestId !== this._convRequestId || this.convId !== id) return;
      this.convId = prevId; this.msgs = prevMsgs; this.skill = prevSkill;
      if (this._syncChatStreamControls) this._syncChatStreamControls();
      this.renderAll();
      if (this._toast) this._toast('会话加载失败，请检查连接后重试');
      return;
    }
    if (requestId !== this._convRequestId || this.convId !== id) return;
    if (!r.ok) {
      this.convId = prevId; this.msgs = prevMsgs; this.skill = prevSkill;
      if (this._syncChatStreamControls) this._syncChatStreamControls();
      this.renderAll();
      if (this._toast) this._toast('该会话不可用，已返回上一会话');
      console.error('openConv failed: ' + r.status + ' for ' + id);
      return;
    }
    var c = await r.json();
    if (requestId !== this._convRequestId || this.convId !== id) return;
    this.msgs = c.messages; this.skill = c.skill || 'prism-research';
    this._rememberCopilotConversation(id);
    // Cache in IndexedDB for next time
    if (_idb) _idb.putConv(id, c).catch(function(){});
    if (cached) this.renderAll(); // re-render with fresh data
    else this.renderAll();
    this.loadConvs();
    this._closeMobileSidebar();
    if (this._restoreNativeStream) this._restoreNativeStream(id);
  },

  delConv: async function(id) {
    if (!confirm('将对话移到回收站？')) return;
    try {
      var r = await this.api('/api/convs/'+id, {method:'DELETE'});
      if (!r.ok) {
        var err = '删除失败 (' + r.status + ')';
        try { var b = await r.json(); err = b.detail || b.error || err; } catch(e) {}
        alert(err); return;
      }
      if (this.convId===id) {
        this.convId=''; this.msgs=[];
        this._rememberCopilotConversation('');
        this.showWelcome();
      }
    } catch(e) {
      console.error('delConv error:', e);
      alert('删除失败：网络异常，请检查网络后重试');
    } finally {
      this.loadConvs();
    }
  },

  /* ═══ Trash ═══ */
  openTrash: async function() {
    if (this._closeCopilotHistory) this._closeCopilotHistory();
    var r = await this.api('/api/trash'); if (!r.ok) return;
    var trash = await r.json();
    var body = document.getElementById('trashList');
    if (!trash.length) { body.innerHTML = '<div class="trash-empty">回收站为空</div>'; }
    else {
      var self = this;
      body.innerHTML = trash.map(function(t) {
        var d = new Date(t.deleted_at * 1000);
        var ds = d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
        return '<div class="trash-item"><span class="trash-title">'+esc(t.title)+'</span><span class="trash-date">'+ds+'</span><div class="trash-acts"><button onclick="App.restoreConv(\''+t.id+'\')">恢复</button><button class="danger" onclick="App.permDeleteConv(\''+t.id+'\')">永久删除</button></div></div>';
      }).join('');
    }
    document.getElementById('trashModal').style.display = 'flex';
  },

  _toast: function(msg) {
    var t = document.getElementById('appToast');
    if (!t) return;
    var openDialogs = document.querySelectorAll('dialog[open]');
    var focusedDialog = document.activeElement && document.activeElement.closest('dialog:modal');
    var targetParent = focusedDialog || openDialogs[openDialogs.length - 1] || document.body;
    if (t.parentNode !== targetParent) targetParent.appendChild(t);
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(this._toastT);
    this._toastT = setTimeout(function() { t.classList.remove('show'); }, 2400);
  },
  closeTrash: function() { document.getElementById('trashModal').style.display = 'none'; },

  /* ═══ Market search modal (v0.6) ═══ */
  restoreConv: async function(id) {
    await this.api('/api/convs/'+id+'/restore', {method:'POST'});
    this.openTrash(); this.loadConvs();
  },
  permDeleteConv: async function(id) {
    if (!confirm('永久删除后无法恢复，确定？')) return;
    await this.api('/api/convs/'+id+'/permanent', {method:'DELETE'});
    this.openTrash(); this.loadConvs();
  },

  /* ═══ Skill ═══ */
  setSkill: function(s) {
    this.skill = ['prism-research','bottleneck-hunter','serenity','futures-research'].indexOf(s) >= 0 ? s : 'prism-research';
    this._activeSkills = new Set([this.skill]);
  },

  /* ═══ Smart Scroll ═══ */
  logout: async function() {
    try {
      var response = await this.api('/api/logout', {method:'POST'});
      if (!response.ok) throw new Error('Logout failed');
      this._convRequestId = (this._convRequestId || 0) + 1;
      if (_idb && _idb.clear) { try { await _idb.clear(); } catch(e) {} }
      this.msgs = []; this.convId = ''; this.user = '';
      this._watchlist = []; this._watchlistOwner = '';
      try { sessionStorage.removeItem('prism_analysis'); } catch(e) {}
      window.location.href = '/login';
    } catch (error) {
      if (this._toast) this._toast('退出未完成，请检查网络后重试');
    }
  },

  /* ═══ Preferences (used by the guided tour) ═══ */
  _prefs: null,
  _loadPrefs: function() { if (!this._prefs) { try { this._prefs = JSON.parse(localStorage.getItem("prism_prefs") || "{}"); } catch(e) { this._prefs = {}; } } return this._prefs; },
  _savePrefs: function() { try { localStorage.setItem("prism_prefs", JSON.stringify(this._prefs)); } catch(e) {} },

  /* ═══ Scroll TOC ═══ */
};

/* ═══ Event Bindings ═══ */
window.__PRISM_ASSET_V__ = App._clientAssetVersion;
document.addEventListener('DOMContentLoaded', function() { App.init(); });

document.addEventListener('click', function(event) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  var anchor = event.target && event.target.closest && event.target.closest('a[href]');
  if (!anchor || (anchor.target && anchor.target.toLowerCase() !== '_self') ||
      anchor.hasAttribute('download') || anchor.hasAttribute('data-knowledge-claim')) return;
  if (App.navigateInternalUrl(anchor.getAttribute('href'))) event.preventDefault();
});
document.getElementById('msgList').addEventListener('scroll', function() {
  if (App._updateTOC) App._updateTOC();
});
window.addEventListener('resize', function() {
  if (App._buildTOC) App._buildTOC();
});
document.addEventListener('click', function(e) {
  if (!e.target.closest('#acDropdown')&&!e.target.closest('#input')&&!e.target.closest('#mentionBtn')) App.hideAC();
  var sd = document.getElementById('skillDrawer');
  if (sd && sd.style.display === 'block' && !e.target.closest('#skillDrawer, #composerChips, .cmp-chip, #cmpTools')) {
    if (App._closeSkillDrawer) App._closeSkillDrawer();
    else sd.style.display = 'none';
  }
});
document.addEventListener('keydown', function(e) {
  if (e.key !== 'Escape' || e.isComposing) return;
  var tt = document.getElementById('tourTip');
  if (tt && tt.style.display === 'flex' && App._closeTour) {
    e.preventDefault();
    e.stopPropagation();
    App._closeTour();
    return;
  }
  var sd = document.getElementById('skillDrawer');
  if (!sd || sd.style.display !== 'block') return;
  e.preventDefault();
  e.stopPropagation();
  if (App._closeSkillDrawer) App._closeSkillDrawer(sd.contains(document.activeElement));
  else sd.style.display = 'none';
}, true);
(function bindComposerKeys(input) {
  var composing = false;
  var imeEnterDown = false;
  var compositionEndedAt = 0;
  input.addEventListener('compositionstart', function() {
    composing = true; imeEnterDown = false; compositionEndedAt = 0;
  });
  input.addEventListener('compositionend', function() {
    composing = false; compositionEndedAt = Date.now();
  });
  input.addEventListener('blur', function() {
    composing = false; imeEnterDown = false; compositionEndedAt = 0;
  });
  input.addEventListener('keyup', function() {
    imeEnterDown = false; compositionEndedAt = 0;
  });
  input.addEventListener('keydown', function(e) {
    var enter = e.key === 'Enter' || e.code === 'Enter' || e.code === 'NumpadEnter' || e.keyCode === 13;
    if (composing || e.isComposing || e.keyCode === 229) {
      if (enter) imeEnterDown = true;
      return;
    }
    // The same confirmation may emit an unflagged Enter after compositionend.
    // Hold it until keyup; a short grace also covers composition-end-first order.
    var sinceCompositionEnd = Date.now() - compositionEndedAt;
    if (enter && !e.shiftKey && (imeEnterDown ||
        (compositionEndedAt && sinceCompositionEnd >= 0 && sinceCompositionEnd < 80))) {
      e.preventDefault(); imeEnterDown = true; return;
    }
    if (!enter) { imeEnterDown = false; compositionEndedAt = 0; }

    var key = e.key || e.code || '';
    if (key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      if (!e.repeat && !App.selectAC()) App.send();
      return;
    }
    if (key==='Tab'||e.keyCode===9) { e.preventDefault(); var dd=document.getElementById('acDropdown'); if (dd.style.display!=='none') { if (App.acIdx<0) { App.moveAC(1); } else { App.selectAC(); } return; } App.showAC(); return; }
    if (key==='ArrowDown'||e.keyCode===40) { e.preventDefault(); App.moveAC(1); return; }
    if (key==='ArrowUp'||e.keyCode===38) { e.preventDefault(); App.moveAC(-1); return; }
    if (key==='Escape'||e.keyCode===27) { App.hideAC(); return; }
  });
})(document.getElementById('input'));
document.getElementById('input').addEventListener('input', function() { App.showAC(); this.style.height='auto'; this.style.height=Math.min(140,Math.max(24,this.scrollHeight))+'px'; });
