/* Prism - privacy-aware client anomaly detection */
(function() {
  'use strict';
  if (window.PrismDiagnostics) return;

  var initialized = false;
  var pageUnloading = false;
  if (typeof window.addEventListener === 'function') {
    var markUnloading = function() { pageUnloading = true; };
    window.addEventListener('beforeunload', markUnloading);
    window.addEventListener('pagehide', markUnloading);
    window.addEventListener('pageshow', function() { pageUnloading = false; });
  }

  function isTransportExpectedQuiet() {
    return pageUnloading || (typeof navigator !== 'undefined' && navigator && navigator.onLine === false);
  }

  var diagnostics = {
    _diagnosticRecent: {},
    _diagnosticTimer: null,

    _initDiagnostics: function() {
      if (initialized || this._diagnosticTimer) return;
      initialized = true;
      var self = this;
      window.addEventListener('error', function(event) {
        var rawFilename = String(event.filename || '');
        var source = '';
        try { source = rawFilename ? new URL(rawFilename, location.href).pathname : ''; } catch (e) {}
        var msg = String(event.message || '').trim();
        var lineno = event.lineno || 0;
        var colno = event.colno || 0;
        if (
          (msg === 'Script error.' && !source && !lineno && !colno) ||
          source.indexOf('/u.c.b.r.o.w.s.e.r/') === 0 ||
          /^(?:chrome|moz|safari(?:-web)?)-extension:\/\//i.test(rawFilename)
        ) {
          return;
        }
        self._captureDiagnostic('js_error', msg || 'JavaScript error', {
          severity:'error', component:source || 'window', stack:event.error && event.error.stack || '',
          context:{source:source, line:lineno, column:colno}
        });
      });
      window.addEventListener('unhandledrejection', function(event) {
        var reason = event.reason || {};
        if (expectedRequestCancellation(reason)) return;
        self._captureDiagnostic('promise_rejection', reason.message || 'Unhandled promise rejection', {
          severity:'error', component:'promise', stack:reason.stack || ''
        });
      });
      setTimeout(function() {
        self._scanUiDiagnostics();
        self._diagnosticTimer = setInterval(function() { self._scanUiDiagnostics(); }, 30000);
      }, 12000);
    },

    _diagnosticVersion: function() {
      var release = window.App && window.App._releaseData;
      var version = release && release.version;
      if (version && version !== '__APP_VERSION__') return version;
      var tagVersion = document.getElementById('versionTag')?.textContent?.trim();
      return tagVersion && tagVersion !== '__APP_VERSION__' ? tagVersion : '';
    },

    _captureDiagnostic: function(kind, message, options) {
      if (kind === 'api_network_error' && isTransportExpectedQuiet()) return;
      options = options || {};
      var account = (window.App && window.App.user) ||
        document.getElementById('futures-content')?.getAttribute('data-account')?.trim();
      if (!account || account === '__FUTURES_ACCOUNT__' || !kind || !message) return;
      var extraContext = options.context || {};
      var scope = this._repairScopeForContext ? this._repairScopeForContext(extraContext) : 'unknown';
      var version = this._diagnosticVersion();
      var key = [kind, options.component || '', scope, String(message).slice(0, 180), version,
        extraContext.route || '', extraContext.method || ''].join('|');
      var now = Date.now();
      if (Object.hasOwn(this._diagnosticRecent, key) && now - this._diagnosticRecent[key] < 10 * 60 * 1000) return;
      this._diagnosticRecent[key] = now;
      if (this._feedbackProblemDetected) this._feedbackProblemDetected();
      var context = Object.assign({
        mode:this._mode || (window.App ? 'chat' : 'futures'),
        route:location.pathname,
        client_asset_version:(window.App && window.App._clientAssetVersion) || '250',
        server_revision:(this._releaseData && this._releaseData.deployed_revision) || '',
        viewport:window.innerWidth + 'x' + window.innerHeight
      }, extraContext);
      context.repair_scope = scope;
      window.fetch('/api/diagnostics/client', {
        method:'POST',
        headers:{
          'Content-Type':'application/json',
          'X-Requested-With':'XMLHttpRequest'
        },
        body:JSON.stringify({
          kind:kind,
          severity:options.severity || 'error',
          component:options.component || '',
          page:location.pathname,
          message:String(message).slice(0, 2000),
          stack:String(options.stack || '').slice(0, 8000),
          version:version,
          context:context
        })
      }).catch(function() {});
    },

    _scanUiDiagnostics: function() {
      var artifact = null;
      try {
        var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null);
        var node;
        while ((node = walker.nextNode())) {
          if (!node.nodeValue || node.nodeValue.indexOf('[object Object]') < 0) continue;
          var parent = node.parentElement;
          if (!parent || parent.closest('script,style,pre,code,.release-card') || !parent.offsetParent) continue;
          artifact = parent;
          break;
        }
      } catch (e) {}
      if (artifact) {
        this._captureDiagnostic('render_object_artifact', 'Visible [object Object] placeholder detected', {
          severity:'error', component:artifact.id || artifact.className || 'content',
          context:{selector:artifact.id ? '#' + artifact.id : String(artifact.className || '').slice(0, 120)}
        });
      }

      var futures = document.getElementById('futures-content');
      var futuresReady = futures && futures.getAttribute('aria-busy') === 'false';
      if (futuresReady) {
        var futuresChart = document.getElementById('futures-chart');
        if (futuresChart && futuresChart.offsetParent !== null && !futuresChart.querySelector('canvas,svg')) {
          this._captureDiagnostic('chart_blank', 'Futures chart is visible but has no rendered canvas', {
            severity:'warning', component:'futures-chart', context:{selector:'#futures-chart'}
          });
        }
        var retry = document.getElementById('futures-retry');
        if (futures.offsetParent && retry?.hidden && !futures.textContent.trim() &&
            !futures.querySelector('canvas,svg')) {
          this._captureDiagnostic('blank_panel', 'Active application panel rendered blank', {
            severity:'warning', component:'futures-content', context:{selector:'#futures-content'}
          });
        }
      }

      var chart = document.getElementById('marketKlineChart');
      if (chart && chart.offsetParent !== null && !chart.closest('[aria-busy="true"]') &&
          !chart.querySelector('canvas,svg')) {
        var placeholder = (chart.closest('.market-kline-wrap') || chart).querySelector('.market-kline-empty');
        var loadingText = (placeholder || chart).textContent.trim();
        if (!/^(?:加载.*中|loading\b)/i.test(loadingText)) {
          this._captureDiagnostic('chart_blank', 'K-line container is visible but has no rendered canvas', {
            severity:'warning', component:'marketKlineChart', context:{selector:'#marketKlineChart'}
          });
        }
      }

      var panels = ['marketPanelInner', 'radarWarroom', 'intelPanelInner', 'lhbPanelInner',
        'journalVaultPanel', 'marketScanResults', 'indicatorList'];
      for (var i = 0; i < panels.length; i++) {
        var panel = document.getElementById(panels[i]);
        if (panel && panel.offsetParent && !panel.hidden && panel.getAttribute('aria-busy') !== 'true' &&
            !panel.textContent.trim() && !panel.querySelector('canvas,svg,iframe,img')) {
          this._captureDiagnostic('blank_panel', 'Active application panel rendered blank', {
            severity:'warning', component:panels[i], context:{selector:'#' + panels[i]}
          });
        }
      }
    }
  };

  function expectedRequestCancellation(error) {
    if (!error) return false;
    var expected = window.App && window.App._expectedRequestCancellations;
    return error.name === 'AbortError' || /aborted/i.test(error.message || '') || (expected && expected.has(error));
  }

  function installFetchMonitor() {
    if (!window.fetch || window.fetch.__prismMonitored) return;
    var origFetch = window.fetch.bind(window);
    var monitoredFetch = function(input, init) {
      if (init && init.__prismApiManaged) {
        var cleanInit = Object.assign({}, init);
        delete cleanInit.__prismApiManaged;
        return origFetch(input, cleanInit);
      }

      var url;
      try { url = new URL(input && input.url || input, location.href); }
      catch (e) { return origFetch(input, init); }
      var route = url.pathname;
      if (url.origin !== location.origin || !route.startsWith('/api/') ||
          route.startsWith('/api/diagnostics/') || route === '/api/activity') {
        return origFetch(input, init);
      }

      var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      return origFetch(input, init).then(function(res) {
        if (res.status >= 500 && !(res.status === 503 &&
            res.headers.get('X-Prism-Execution-Policy') === 'native-only-analysis-disabled')) {
          window.PrismDiagnostics.capture('api_http_5xx', 'HTTP ' + res.status + ' from API', {
            severity:'error', component:'api',
            context:{route:route, method:method, status:res.status, request_id:res.headers.get('X-Request-ID') || ''}
          });
        }
        return res;
      }, function(err) {
        if (!expectedRequestCancellation(err) && !isTransportExpectedQuiet()) {
          window.PrismDiagnostics.capture('api_network_error', (err && err.message) || 'API network error', {
            severity:'warning', component:'api', context:{route:route, method:method}
          });
        }
        throw err;
      });
    };
    monitoredFetch.__prismMonitored = true;
    window.fetch = monitoredFetch;
  }

  var target = window.App ? Object.assign(window.App, diagnostics) : diagnostics;
  window.PrismDiagnostics = {
    init: function() { target._initDiagnostics(); },
    capture: function(kind, message, options) { target._captureDiagnostic(kind, message, options); },
    scanUi: function() { target._scanUiDiagnostics(); },
    isUnloading: function() { return pageUnloading; }
  };

  installFetchMonitor();
  if (!window.App) {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', window.PrismDiagnostics.init, {once:true});
    } else {
      window.PrismDiagnostics.init();
    }
  }
})();
