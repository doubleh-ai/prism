/* Exercise the shipped diagnostics scripts with isolated DOM, timers and transport. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const endpoint = '/api/diagnostics/client';
const asset = filename => fs.readFileSync(path.join(__dirname, '../static/js', filename), 'utf8');
const load = (browser, ...files) => {
  for (const filename of files) vm.runInContext(asset(filename), browser, { filename });
};

function element(id = '') {
  const attrs = new Map();
  const classes = new Set();
  return Object.assign(new EventTarget(), {
    id, textContent: '', innerHTML: '', value: '', style: {}, offsetParent: {}, hidden: false,
    childrenBySelector: new Map(),
    ancestorsBySelector: new Map(),
    querySelector(selector) { return this.childrenBySelector.get(selector) ?? null; },
    querySelectorAll() { return []; },
    closest(selector) { return this.ancestorsBySelector.get(selector) ?? null; },
    classList: {
      add(name) { classes.add(name); },
      remove(name) { classes.delete(name); },
      contains(name) { return classes.has(name); },
      toggle(name, on) { on ? classes.add(name) : classes.delete(name); },
    },
    setAttribute(name, value) { attrs.set(name, value); },
    getAttribute(name) { return attrs.get(name) ?? null; },
    appendChild() {},
    focus() {},
  });
}

function fixture(pathname, readyState = 'loading') {
  const elements = new Map();
  const textNodes = [];
  const diagnostics = [];
  const nativeCalls = [];
  const timeouts = new Map();
  const intervals = new Map();
  const replies = new Map();
  let timerId = 0;
  const put = id => {
    const node = element(id);
    elements.set(id, node);
    return node;
  };
  const addTimer = (timers, fn, delay) => {
    timers.set(++timerId, { fn, delay });
    return timerId;
  };
  const document = Object.assign(new EventTarget(), {
    readyState,
    body: element(),
    createElement: () => element(),
    getElementById: id => elements.get(id) ?? null,
    createTreeWalker() {
      const nodes = textNodes.values();
      return { nextNode: () => nodes.next().value ?? null };
    },
    querySelectorAll: () => [],
  });
  const windowEvents = new EventTarget();
  const browser = {
    document, URL, URLSearchParams, AbortController, TextDecoder, TextEncoder, Event, WeakSet,
    crypto: require('node:crypto').webcrypto,
    NodeFilter: { SHOW_TEXT: 4 },
    innerWidth: 1280, innerHeight: 800,
    location: new URL('http://localhost' + pathname),
    navigator: { onLine: true },
    addEventListener: windowEvents.addEventListener.bind(windowEvents),
    setTimeout: (fn, delay) => addTimer(timeouts, fn, delay),
    clearTimeout: id => timeouts.delete(id),
    setInterval: (fn, delay) => addTimer(intervals, fn, delay),
    clearInterval: id => intervals.delete(id),
    async fetch(input, init) {
      nativeCalls.push({ input, init });
      const url = new URL(input.url || input, browser.location.href);
      if (url.pathname === endpoint && init?.body) diagnostics.push(JSON.parse(init.body));
      const reply = replies.get(url.pathname);
      if (reply instanceof Error) throw reply;
      if (typeof reply === 'function') return reply(input, init);
      return reply ?? new Response(null, { status: 204 });
    },
  };
  browser.window = browser;
  vm.createContext(browser);
  return { browser, put, textNodes, diagnostics, nativeCalls, timeouts, intervals, replies, windowEvents };
}

function prism() {
  const state = fixture('/prism');
  state.put('msgList');
  state.put('input');
  load(state.browser, 'app.core.js', 'app.diagnostics.js');
  state.browser.App.user = 'synthetic-account';
  return state;
}

function standaloneDiagnostics() {
  const { browser, put, diagnostics, timeouts, intervals, windowEvents } = fixture('/futures');
  const root = put('futures-content');
  const chart = put('futures-chart');
  const retry = put('futures-retry');
  const version = put('versionTag');
  root.setAttribute('aria-busy', 'true');
  root.setAttribute('data-account', '__FUTURES_ACCOUNT__');
  version.textContent = ' __APP_VERSION__ ';
  retry.hidden = true;
  load(browser, 'app.diagnostics.js');
  const api = browser.PrismDiagnostics;
  assert.equal(browser.App, undefined);
  for (const method of ['init', 'capture', 'scanUi', 'isUnloading']) assert.equal(typeof api[method], 'function');
  assert.equal(timeouts.size, 0);
  api.capture('js_error', 'Unrendered account');
  root.setAttribute('data-account', ' ');
  api.capture('js_error', 'Empty account');
  assert.equal(diagnostics.length, 0);

  root.setAttribute('data-account', 'synthetic-account');
  api.capture('js_error', 'Unrendered version');
  assert.equal(diagnostics[0].version, '');
  version.textContent = ' v0.30.2 ';
  browser.document.dispatchEvent(new Event('DOMContentLoaded'));
  api.init();
  assert.deepEqual([...timeouts.values()].map(timer => timer.delay), [12000]);
  const boot = [...timeouts.values()][0];
  boot.fn();
  assert.equal(diagnostics.length, 1, 'the initial watchdog respects futures boot state');
  assert.deepEqual([...intervals.values()].map(timer => timer.delay), [30000]);

  root.setAttribute('aria-busy', 'false');
  retry.hidden = false;
  chart.offsetParent = null;
  api.scanUi();
  assert.equal(diagnostics.length, 1, 'retry and non-visible chart suppress empty signals');
  retry.hidden = true;
  chart.offsetParent = {};
  chart.childrenBySelector.set('canvas,svg', element());
  root.childrenBySelector.set('canvas,svg', element());
  api.scanUi();
  assert.equal(diagnostics.length, 1, 'rendered futures chart content satisfies both watchdogs');
  chart.childrenBySelector.clear();
  root.childrenBySelector.clear();
  [...intervals.values()][0].fn();
  assert.deepEqual(diagnostics.slice(1).map(event => [event.kind, event.component]), [
    ['chart_blank', 'futures-chart'],
    ['blank_panel', 'futures-content'],
  ]);
  const [event] = diagnostics.slice(1);
  assert.equal(event.version, 'v0.30.2');
  assert.equal(event.page, '/futures');
  assert.equal(event.context.mode, 'futures');
  assert.equal(event.context.client_asset_version, '241');
  api.scanUi();
  assert.equal(diagnostics.length, 3, 'unchanged watchdog findings are deduplicated');
  windowEvents.dispatchEvent(Object.assign(new Event('error'), {
    filename: 'http://localhost/static/js/futures.js?v=241', message: 'Render failed', lineno: 7,
  }));
  assert.equal(diagnostics.at(-1).context.source, '/static/js/futures.js');

  const ready = fixture('/futures', 'complete');
  load(ready.browser, 'app.diagnostics.js');
  assert.deepEqual([...ready.timeouts.values()].map(timer => timer.delay), [12000]);
}

function prismWatchdog() {
  const { browser, put, diagnostics, timeouts, intervals, textNodes } = prism();
  const app = browser.App;
  for (const method of ['_initDiagnostics', '_captureDiagnostic', '_scanUiDiagnostics', '_diagnosticVersion']) {
    assert.equal(typeof app[method], 'function');
  }
  assert.equal(app._diagnosticTimer, null);
  assert.equal(Object.keys(app._diagnosticRecent).length, 0);
  put('versionTag').textContent = ' v0.30.1 ';
  assert.equal(app._diagnosticVersion(), 'v0.30.1');
  app._releaseData = { version: 'v0.30.2', deployed_revision: 'synthetic-revision' };
  app._repairScopeForContext = () => 'market';
  app._mode = 'market';
  let feedback = 0;
  app._feedbackProblemDetected = () => feedback++;
  app._initDiagnostics();
  browser.PrismDiagnostics.init();
  assert.deepEqual([...timeouts.values()].map(timer => timer.delay), [12000]);

  const chart = put('marketKlineChart');
  const busyMarker = '[aria-busy="true"]';
  chart.ancestorsBySelector.set(busyMarker, element());
  const panelIds = ['marketPanelInner', 'radarWarroom', 'intelPanelInner', 'lhbPanelInner',
    'journalVaultPanel', 'marketScanResults', 'indicatorList'];
  const panels = panelIds.map(put);
  panels[0].offsetParent = null;
  panels[1].hidden = true;
  panels[2].setAttribute('aria-busy', 'true');
  panels[3].textContent = 'Loaded';
  for (const panel of panels.slice(4)) panel.childrenBySelector.set('canvas,svg,iframe,img', element());
  for (const legacyId of ['analysisPanelInner', 'industryPanelInner', 'adminPanelInner']) put(legacyId);
  const artifact = put('artifact');
  artifact.ancestorsBySelector.set('script,style,pre,code,.release-card', element());
  textNodes.push({ nodeValue: '[object Object]', parentElement: artifact });
  [...timeouts.values()][0].fn();
  assert.equal(diagnostics.length, 0, 'busy, hidden, loaded and inactive legacy elements are ignored');
  assert.equal(intervals.get(app._diagnosticTimer).delay, 30000);

  chart.ancestorsBySelector.delete(busyMarker);
  const wrap = element();
  const loading = element();
  loading.textContent = '加载 K 线中…';
  wrap.childrenBySelector.set('.market-kline-empty', loading);
  chart.ancestorsBySelector.set('.market-kline-wrap', wrap);
  app._scanUiDiagnostics();
  assert.equal(diagnostics.length, 0, 'the market chart loading placeholder suppresses blank findings');
  wrap.childrenBySelector.clear();
  chart.childrenBySelector.set('canvas,svg', element());
  app._scanUiDiagnostics();
  assert.equal(diagnostics.length, 0, 'a rendered chart suppresses blank findings');

  artifact.ancestorsBySelector.clear();
  chart.childrenBySelector.clear();
  for (const panel of panels) {
    panel.offsetParent = {};
    panel.hidden = false;
    panel.setAttribute('aria-busy', 'false');
    panel.textContent = '  ';
    panel.childrenBySelector.clear();
  }
  intervals.get(app._diagnosticTimer).fn();
  assert.deepEqual(diagnostics.map(event => [event.kind, event.component]), [
    ['render_object_artifact', 'artifact'],
    ['chart_blank', 'marketKlineChart'],
    ...panelIds.map(id => ['blank_panel', id]),
  ]);
  assert.equal(feedback, diagnostics.length);
  const [event] = diagnostics;
  assert.equal(event.version, 'v0.30.2');
  assert.equal(event.context.server_revision, 'synthetic-revision');
  assert.equal(event.context.repair_scope, 'market');
  assert.equal(event.context.client_asset_version, '241');
}

async function fetchMonitor() {
  const { browser, diagnostics, nativeCalls, replies, windowEvents } = prism();
  const capture = browser.App._captureDiagnostic;
  let captureCalls = 0;
  browser.App._captureDiagnostic = function (...args) {
    captureCalls++;
    return capture.apply(this, args);
  };
  const monitor = browser.fetch;
  load(browser, 'app.diagnostics.js');
  assert.equal(browser.fetch, monitor);
  assert.equal(monitor.__prismMonitored, true);
  replies.set(endpoint, new Response(null, { status: 500 }));
  const failing = new Response(null, { status: 502, headers: { 'X-Request-ID': 'test-request' } });
  replies.set('/api/managed', failing);
  const callerInit = { method: 'PATCH' };
  assert.equal(await browser.App.api('/api/managed?query=omit', callerInit), failing);
  assert.equal(nativeCalls[0].init.__prismApiManaged, undefined);
  assert.deepEqual(callerInit, { method: 'PATCH' });
  assert.equal(captureCalls, 1, 'the wrapper never reports failures managed by App.api');
  assert.equal(diagnostics.length, 1, 'a managed HTTP failure produces only the App.api report');

  // A manual managed request makes it possible to observe the original init after the wrapper.
  const tagged = { method: 'POST', __prismApiManaged: true };
  await browser.fetch('/api/managed', tagged);
  assert.equal(tagged.__prismApiManaged, true);
  assert.notEqual(nativeCalls.at(-1).init, tagged);
  assert.deepEqual(Object.keys(nativeCalls.at(-1).init), ['method']);
  assert.equal(diagnostics.length, 1);

  replies.set('/api/unmanaged', failing);
  const request = new Request('http://localhost/api/unmanaged?query=omit', { method: 'PUT' });
  assert.equal(await browser.fetch(request), failing);
  const [event] = diagnostics.slice(1);
  assert.equal(event.kind, 'api_http_5xx');
  assert.equal(event.severity, 'error');
  assert.equal(event.component, 'api');
  assert.equal(event.context.route, '/api/unmanaged');
  assert.equal(event.context.method, 'PUT');
  assert.equal(event.context.status, 502);
  assert.equal(event.context.request_id, 'test-request');

  const offline = new TypeError('Connection failed');
  for (const route of ['/api/network', '/api/network-other', '/api/managed-network']) {
    replies.set(route, offline);
  }
  await assert.rejects(browser.fetch('/api/network?query=omit', { method: 'delete' }), error => error === offline);
  await assert.rejects(browser.fetch('/api/network-other'), error => error === offline);
  await assert.rejects(browser.App.api('/api/managed-network'), error => error === offline);
  assert.deepEqual(diagnostics.slice(2).map(item => [item.kind, item.context.route, item.context.method]), [
    ['api_network_error', '/api/network', 'DELETE'],
    ['api_network_error', '/api/network-other', 'GET'],
    ['api_network_error', '/api/managed-network', 'GET'],
  ]);
  assert.equal(diagnostics[2].severity, 'warning');

  replies.set('/api/policy', new Response(null, {
    status: 503, headers: { 'X-Prism-Execution-Policy': 'native-only-analysis-disabled' },
  }));
  for (const route of ['/api/activity', '/api/diagnostics/other', '/not-api/endpoint', '/api/external']) {
    replies.set(route, failing);
  }
  for (const url of ['/api/policy', '/api/activity?source=boot', '/api/diagnostics/other',
    '/not-api/endpoint', 'https://example.com/api/external']) {
    await browser.fetch(url);
  }
  const registered = new Error('Known request cancellation');
  browser.App._expectedRequestCancellations = new WeakSet([registered]);
  const aborts = [Object.assign(new Error('Cancelled'), { name: 'AbortError' }), new Error('request Aborted'), registered];
  for (const [i, error] of aborts.entries()) {
    const route = '/api/abort-' + i;
    replies.set(route, error);
    await assert.rejects(browser.fetch(route), reason => reason === error);
  }
  assert.equal(diagnostics.length, 5, 'policy, exclusions, diagnostic POST failures and expected aborts stay quiet');

  for (const lifecycleEvent of ['pagehide', 'beforeunload', 'offline']) {
    const route = '/api/quiet-' + lifecycleEvent;
    replies.set(route, offline);
    if (lifecycleEvent === 'offline') browser.navigator.onLine = false;
    else windowEvents.dispatchEvent(new Event(lifecycleEvent));
    assert.equal(browser.PrismDiagnostics.isUnloading(), lifecycleEvent !== 'offline');
    const previousCaptureCalls = captureCalls;
    await assert.rejects(browser.fetch(route), error => error === offline);
    assert.equal(captureCalls, previousCaptureCalls, 'unmanaged fetch skips capture');
    await assert.rejects(browser.App.api(route), error => error === offline);
    browser.PrismDiagnostics.capture('api_network_error', 'Direct network capture ' + lifecycleEvent);
    assert.equal(diagnostics.length, 5, 'managed fetch and direct capture stay quiet');
    browser.navigator.onLine = true;
    windowEvents.dispatchEvent(new Event('pageshow'));
    assert.equal(browser.PrismDiagnostics.isUnloading(), false);
  }
  await assert.rejects(browser.fetch('/api/quiet-beforeunload'), error => error === offline);
  assert.equal(diagnostics.at(-1).context.route, '/api/quiet-beforeunload', 'pageshow resumes network reports');

  const futures = fixture('/futures');
  futures.put('futures-content').setAttribute('data-account', 'synthetic-account');
  futures.replies.set('/api/futures/overview', new Response(null, { status: 503 }));
  load(futures.browser, 'app.diagnostics.js');
  await futures.browser.fetch('/api/futures/overview');
  assert.deepEqual(futures.diagnostics.map(event => [event.kind, event.page, event.context.status]), [
    ['api_http_5xx', '/futures', 503],
  ]);
}

function streamResponse(read) {
  return {
    ok: true, status: 200,
    body: { getReader: () => ({ read, cancel: async () => {}, releaseLock() {} }) },
  };
}

async function streamDiagnostics() {
  const startRoute = '/api/agent/chat/stream';
  const replayRoute = '/api/agent/runs/test-run/stream';
  const broken = new TypeError('Stream reader lost the connection');
  const abort = Object.assign(new Error('User stopped stream'), { name: 'AbortError' });
  const earlyEof = streamResponse(async () => ({ done: true }));
  const stock = prism();
  load(stock.browser, 'app.chat.js', 'app.copilot.js');
  const app = stock.browser.App;
  const input = stock.browser.document.getElementById('input');
  input.value = 'Synthetic stock question';
  app.selectAC = () => false;
  let finishConversation;
  app.newConv = () => new Promise(resolve => { finishConversation = resolve; });
  const pendingSend = app.send();
  stock.windowEvents.dispatchEvent(new Event('pagehide'));
  finishConversation(true);
  await pendingSend;
  assert.equal(input.value, 'Synthetic stock question', 'unload preserves the composer while creating a conversation');
  assert.equal(stock.nativeCalls.length, 0, 'no research request starts after the page exits');
  stock.windowEvents.dispatchEvent(new Event('pageshow'));

  stock.replies.set(replayRoute, streamResponse(async () => ({
    done: false, value: new TextEncoder().encode('data: [DONE]\n'),
  })));
  const stream = { runId: 'test-run', lastSeq: 8 };
  await stock.browser.App._readNativeStream(stream, streamResponse(async () => { throw broken; }), () => {});
  assert.equal(stream.doneReceived, true, 'the original durable stream can still replay after a read error');
  assert.deepEqual(stock.diagnostics.map(event => [event.kind, event.component, event.context.route]), [
    ['api_network_error', 'sse', startRoute],
  ]);
  assert.equal(stock.diagnostics[0].severity, 'warning');
  assert.equal(stock.diagnostics[0].message, broken.message);
  assert.equal(stock.nativeCalls.filter(call => call.input === replayRoute + '?after_seq=8').length, 1);
  await assert.rejects(stock.browser.App._readNativeStream({}, earlyEof, () => {}), /连接中断/);
  assert.equal(stock.diagnostics.at(-1).component, 'sse', 'stock EOF before a terminal event is reported');
  assert.equal(stock.diagnostics.length, 2);

  const cancelled = new AbortController();
  cancelled.abort();
  await assert.rejects(stock.browser.App._readNativeStream(
    { transportController: cancelled }, streamResponse(async () => { throw new Error('stopped transport'); }),
    () => {},
  ), /stopped transport/);
  await assert.rejects(stock.browser.App._readNativeStream(
    {}, streamResponse(async () => { throw abort; }), () => {},
  ), error => error === abort);
  assert.equal(stock.diagnostics.length, 2, 'stock SSE suppresses AbortError and aborted signal');

  for (const lifecycleEvent of ['pagehide', 'beforeunload']) {
    const unloadingStream = { active: true, runId: 'test-run', transportController: new AbortController() };
    stock.browser.Streams['test-conversation'] = unloadingStream;
    const callsBeforeUnload = stock.nativeCalls.length;
    await stock.browser.App._readNativeStream(unloadingStream, streamResponse(async () => {
      stock.windowEvents.dispatchEvent(new Event(lifecycleEvent));
      assert.equal(stock.browser.PrismDiagnostics.isUnloading(), true);
      assert.equal(unloadingStream.transportController.signal.aborted, true);
      throw new TypeError('Stock stream transport closed during ' + lifecycleEvent);
    }), () => {});
    assert.equal(unloadingStream.unloading, true);
    assert.equal(stock.nativeCalls.length, callsBeforeUnload, 'unload skips replay, diagnostics and server cancellation');
    stock.windowEvents.dispatchEvent(new Event('pageshow'));
  }
  stock.browser.navigator.onLine = false;
  const offlineStock = new TypeError('Stock stream closed while offline');
  await assert.rejects(stock.browser.App._readNativeStream(
    {}, streamResponse(async () => { throw offlineStock; }), () => {},
  ), error => error === offlineStock);
  assert.equal(stock.diagnostics.length, 2, 'offline stock SSE does not report a disconnect');

  const futures = fixture('/futures');
  futures.put('futures-content').setAttribute('data-account', 'synthetic-account');
  futures.put('futuresCopilotMsgs');
  futures.browser.PrismAgentSettings = { savedDockWidth: () => 450 };
  futures.browser.document.createElement = () => {
    const row = element();
    row.childrenBySelector.set('.fcp-prose-slot', element());
    return row;
  };
  futures.replies.set('/api/convs', Response.json({ id: 'test-conversation' }));
  load(futures.browser, 'app.diagnostics.js', 'futures-copilot.js');
  const copilot = futures.browser.PrismFuturesCopilot;
  copilot.setModel('synthetic-model');
  futures.replies.set(startRoute, streamResponse(async () => { throw broken; }));
  copilot.intervene('Synthetic futures research question');
  await new Promise(setImmediate);
  assert.deepEqual(futures.diagnostics.map(event => [event.kind, event.component, event.context.route]), [
    ['api_network_error', 'sse', startRoute],
  ]);
  futures.replies.set(startRoute, streamResponse(async () => { throw abort; }));
  copilot.intervene('Synthetic futures abort');
  await new Promise(setImmediate);
  assert.equal(futures.nativeCalls.filter(call => call.input === startRoute).length, 2);
  assert.equal(futures.diagnostics.length, 1, 'cancelled futures SSE does not report a disconnect');
  futures.replies.set(startRoute, earlyEof);
  copilot.intervene('Synthetic futures stream that closes early');
  await new Promise(setImmediate);
  assert.equal(futures.diagnostics.at(-1).component, 'sse', 'futures EOF before a terminal event is reported');
  assert.equal(futures.diagnostics.length, 2);

  for (const lifecycleEvent of ['pagehide', 'beforeunload', 'offline']) {
    if (lifecycleEvent === 'offline') futures.browser.navigator.onLine = false;
    let signal;
    futures.replies.set(startRoute, (_input, init) => {
      signal = init.signal;
      return streamResponse(async () => {
        if (lifecycleEvent !== 'offline') futures.windowEvents.dispatchEvent(new Event(lifecycleEvent));
        throw new TypeError('Futures stream transport closed during ' + lifecycleEvent);
      });
    });
    copilot.intervene('Synthetic futures connection loss during ' + lifecycleEvent);
    await new Promise(setImmediate);
    assert.equal(futures.browser.PrismDiagnostics.isUnloading(), lifecycleEvent !== 'offline');
    assert.equal(signal.aborted, lifecycleEvent !== 'offline');
    assert.equal(futures.diagnostics.length, 2, 'expected futures SSE loss does not report a disconnect');
    futures.windowEvents.dispatchEvent(new Event('pageshow'));
  }
  assert.equal(futures.nativeCalls.some(call => call.input === '/api/agent/chat/cancel'), false);
}

async function main() {
  standaloneDiagnostics();
  prismWatchdog();
  await fetchMonitor();
  await streamDiagnostics();
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
