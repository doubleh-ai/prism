/* Real shipped script order, controlled responses and no network or credentials. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const marked = require('../static/lib/marked.min.js');
const template = fs.readFileSync('templates/app.html','utf8');
const scripts = [...template.matchAll(/src="\/static\/js\/([^"?]+)(?:\?[^\"]*)?"/g)].map(m=>m[1]);
function element() {
  const classes=new Set(),children=new Map(),attributes={};
  const style = {setProperty(key, value) { this[key] = value; }, removeProperty(key) { delete this[key]; }};
  return {innerHTML:'',textContent:'',value:'',dataset:{},style,open:false,hidden:false,disabled:false,
    classList:{add(...n){n.forEach(x=>classes.add(x));},remove(...n){n.forEach(x=>classes.delete(x));},contains(n){return classes.has(n);},toggle(n,on){if(on===undefined)on=!classes.has(n);on?classes.add(n):classes.delete(n);return on;}},
    addEventListener(){},setAttribute(k,v){attributes[k]=v;},getAttribute(k){return attributes[k]||'';},hasAttribute(k){return Object.hasOwn(attributes,k);},removeAttribute(k){delete attributes[k];},querySelectorAll(){return [];},querySelector(s){if(!children.has(s))children.set(s,element());return children.get(s);},appendChild(){},contains(el){return el===this;},remove(){},focus(){},scrollTo(){},scrollIntoView(){},showModal(){this.open=true;},close(){this.open=false;}};
}
function env(setup = () => {}) {
  const elements=new Map(),timers=new Map(),listeners={},storageReads=[],charts=[];let timer=0;
  const doc={cookie:'',hidden:false,visibilityState:'visible',documentElement:element(),body:{dataset:{}},addEventListener(k,fn){(listeners[k]||=[]).push(fn);},querySelectorAll(){return [];},querySelector(){return null;},createElement:element,getElementById(id){if(!elements.has(id))elements.set(id,element());return elements.get(id);}};
  const ctx={console,document:doc,marked:marked.marked,TextEncoder,TextDecoder,URL,URLSearchParams,Intl,Date,JSON,Map,Set,Promise,AbortController,Event:class{},innerWidth:1440,
    navigator:{},location:{href:'',pathname:'/prism',search:''},localStorage:{getItem(k){storageReads.push(k);return null;},setItem(){},removeItem(){}},sessionStorage:{getItem(){return null;},setItem(){},removeItem(){}},matchMedia(){return {matches:false};},addEventListener(){},getComputedStyle(){return {getPropertyValue(){return '';}};},requestAnimationFrame(){return 1;},cancelAnimationFrame(){},setTimeout(fn,delay){timers.set(++timer,{fn,delay});return timer;},clearTimeout(id){timers.delete(id);},setInterval(){return 1;},clearInterval(){},fetch(){throw new Error('Network is forbidden in frontend regression');},confirm(){return true;},NodeFilter:{SHOW_TEXT:4},echarts:{init(){const chart={setOption(o){this.option=o;},dispose(){},resize(){},dispatchAction(){}};charts.push(chart);return chart;}}};
  ctx.window=ctx;vm.createContext(ctx);
  setup(ctx);
  for(const script of scripts)vm.runInContext(fs.readFileSync('static/js/'+script,'utf8'),ctx,{filename:script});
  const app=ctx.App,renderWatchlist=app._renderWatchlist;app.user='test-owner';app._toast=()=>{};app._closeMobileSidebar=()=>{};app._renderWatchlist=()=>{};app._refreshWatchlist=()=>{};
  const rawApi=app.api;app.api=()=>{throw new Error('Unexpected API call');};
  return {ctx,app,doc,elements,timers,storageReads,charts,listeners,rawApi,renderWatchlist};
}
const response=data=>({ok:true,status:200,json:async()=>data});
const tick=()=>new Promise(setImmediate);
function delayed(app){const queue=[];app.api=(url,options)=>new Promise(resolve=>queue.push({url,options,resolve}));return queue;}
const bar=close=>({ts:Date.parse('2026-10-21T00:00:00+08:00')/1000,open:close,close,low:close,high:close,volume:1});

function delayedKlineLibraryResumesLatestChart() {
  const {ctx, app, charts} = env();
  const library = ctx.echarts;
  delete ctx.echarts;
  const callbacks = [];
  ctx.document.readyState = 'interactive';
  ctx.addEventListener = (event, fn) => {
    if (event === 'load') callbacks.push(fn);
  };
  const stale = element(), latest = element();
  stale.isConnected = true;
  latest.isConnected = true;
  app.renderKlineChart(stale, [bar(1)]);
  stale.isConnected = false;
  app.renderKlineChart(latest, [bar(2)]);
  assert.equal(charts.length, 0);
  assert.equal(callbacks.length, 1);
  ctx.document.readyState = 'complete';
  ctx.echarts = library;
  callbacks[0]();
  assert.equal(charts.length, 1);
  assert.equal(app._lastKline[0].close, 2);
  delete ctx.echarts;
  app.renderKlineChart(latest, [bar(3)]);
  assert.equal(latest.textContent, '图表库未加载');
  assert.equal(callbacks.length, 1);
}

async function sharedAgentSettingsSwitchLive() {
  const local = new Map([['prism_agent_entry_variant', 'rail'], ['prism_agent_header_variant', 'hybrid']]);
  const session = new Map();
  const settingsMarkup = fs.readFileSync('templates/partials/agent-settings.html', 'utf8');
  assert.deepEqual([...settingsMarkup.matchAll(/data-entry-variant="([^"]+)"/g)].map(match => match[1]),
    ['spotlight', 'edge', 'rail', 'topbar']);
  assert.doesNotMatch(settingsMarkup, /data-header-variant|Agent 顶栏布局/);
  assert.match(template, /class="[^"]*\bagent-header-summary\b/);
  assert.doesNotMatch(template, /agent-header-shortcut/);
  assert.match(template, /id="copilotLauncherModTag">已联动：行情/);
  const withStorage = context => {
    for (const [scope, store] of [[context.localStorage, local], [context.sessionStorage, session]]) {
      scope.getItem = key => store.get(key) ?? null;
      scope.setItem = (key, value) => store.set(key, value);
    }
  };
  const {app, ctx, doc} = env(withStorage);
  const hub = doc.getElementById('copilotSettingsDialog');
  let click;
  hub.addEventListener = (type, listener) => { if (type === 'click') click = listener; };
  app._trackUiEvent = () => {};
  ctx.PrismUserModel.refresh = async () => {};
  app._initCopilot();
  const entry = doc.getElementById('topbarAgentBtn');
  const label = doc.getElementById('topbarAgentText');
  const tag = doc.getElementById('copilotLauncherModTag');
  const hint = doc.getElementById('copilotLauncherHint');
  const root = doc.documentElement.dataset;
  assert.equal(root.agentEntry, 'spotlight');
  assert.equal(label.textContent, '随行 Agent · 已联动行情');
  assert.equal(tag.textContent, '已联动：行情');
  app._mode = 'lhb';
  app._refreshCopilotContextBar();
  assert.equal(label.textContent, '随行 Agent · 已联动龙虎榜');
  assert.equal(tag.textContent, '已联动：龙虎榜');
  app._mode = 'market';
  app._marketWorkspaceTab = 'library';
  app._refreshCopilotContextBar();
  assert.equal(label.textContent, '随行 Agent · 已联动指标库');
  assert.equal(tag.textContent, '已联动：指标库');
  assert.match(hint.textContent, /「指标库」.*点击提问/);
  app.openCopilot('docked', true);
  assert(entry.classList.contains('is-active'));
  assert.equal(entry.getAttribute('aria-expanded'), 'true');
  const welcome = doc.getElementById('msgList').innerHTML;
  assert.match(welcome, /cp-cross-module-card/);
  assert.match(welcome, /is-current" data-agent-module="library"/);
  assert.equal([...welcome.matchAll(/data-agent-module=/g)].length, 8);
  assert.doesNotMatch(welcome, /cp-entry-picker|体验入口方案/);
  app.openCopilotSettings();
  assert(hub.open);
  const press = dataset => {
    const button = {dataset};
    click({currentTarget: hub, target: {closest: () => button}});
  };
  for (const variant of ['spotlight', 'edge', 'rail', 'topbar']) {
    press({entryVariant: variant});
    assert.equal(root.agentEntry, variant);
    assert.equal(local.get('prism_agent_entry_mode'), variant);
  }
  press({agentSettingsAction: 'follow'});
  assert.equal(ctx.PrismActionBus.followEnabled, false);
  assert.equal(doc.getElementById('copilotFollowSwitch').getAttribute('aria-checked'), 'false');
  press({agentResponse: 'deep'});
  assert.equal(app._copilotResponseMode, 'deep');
  assert.equal(local.get('prism-copilot-mode'), 'deep');
  const entryIds = ['copilotLauncher', 'railAgentBtn', 'topbarAgentBtn'];
  let activeTrigger;
  let focused;
  for (const id of entryIds) {
    const button = doc.getElementById(id);
    button.getClientRects = () => id === activeTrigger && !button.hidden ? [{}] : [];
    button.focus = () => { focused = id; };
  }
  doc.querySelectorAll = selector => entryIds
    .filter(id => selector.includes('#' + id))
    .map(id => doc.getElementById(id));
  for (const [variant, width, expected] of [
    ['spotlight', 1440, 'copilotLauncher'],
    ['edge', 1440, 'copilotLauncher'],
    ['edge', 800, 'topbarAgentBtn'],
    ['rail', 1440, 'railAgentBtn'],
    ['topbar', 1440, 'topbarAgentBtn']
  ]) {
    app.openCopilot('docked', true);
    app.openCopilotSettings();
    ctx.innerWidth = width;
    activeTrigger = expected;
    focused = null;
    press({entryVariant: variant});
    press({agentSettingsAction: 'preview'});
    assert.equal(hub.open, false);
    assert.equal(app._copilotState, 'closed');
    assert.equal(entry.getAttribute('aria-expanded'), 'false');
    assert.equal(focused, expected);
  }
  const restored = env(withStorage);
  assert.equal(restored.doc.documentElement.dataset.agentEntry, 'topbar');
  assert.equal(restored.ctx.PrismActionBus.followEnabled, false);
}

async function actualChartOrder() {
  assert(scripts.indexOf('app.indicator-chart.js')>scripts.indexOf('app.market.js'));
  assert(scripts.indexOf('app.copilot.js')>scripts.indexOf('app.chat.js'));
  for(const zone of ['UTC','America/Los_Angeles','Asia/Shanghai']){process.env.TZ=zone;const {app,charts}=env();app.renderKlineChart(element(),[bar(1)]);assert.equal(charts[0].option.xAxis[0].data[0],'2026-10-21');assert.match(app._quoteTimeLabel({data_kind:'daily_close',data_timestamp:bar(1).ts}),/2026.*10.*21/);assert(!app._quoteTimeLabel({data_kind:'daily_close',data_timestamp:bar(1).ts}).includes('00:00'));}

  const handlers = {};
  const {app, charts, doc} = env(ctx => {
    const init = ctx.echarts.init;
    ctx.echarts.init = () => Object.assign(init(), {
      on(name, handler) { handlers[name] = handler; }
    });
  });
  const first = {...bar(10), close: null};
  const second = {...bar(20), open: 18, ts: first.ts + 86400};
  app.renderKlineChart(element(), [first, second]);
  const hud = doc.getElementById('marketKlineHud');
  const tooltip = charts[0].option.tooltip.formatter;
  for (const value of [0.8, 99, NaN, '2026-10-22']) {
    handlers.updateAxisPointer({axesInfo: [{value}]});
    assert.match(hud.innerHTML, /2026-10-22.*\+11\.11%/);
  }
  handlers.updateAxisPointer({axesInfo: [{value: -4}]});
  assert.match(hud.innerHTML, /2026-10-21/);
  for (const dataIndex of [0.8, 99, NaN]) {
    assert.match(tooltip({dataIndex}), /2026-10-22.*涨跌 \+11\.11%/);
  }
}

function klineAnnotationsFollowViewport() {
  const paneAtInit = [], updates = [];
  const {app, charts} = env(ctx => {
    const init = ctx.echarts.init;
    ctx.echarts.init = container => {
      paneAtInit.push(container.classList.contains('has-sub-oscillator'));
      assert(!container.classList.contains('has-four-panes'));
      assert(!container.classList.contains('has-indicator-track'));
      const handlers = {};
      return Object.assign(init(), {
        on(name, handler) { handlers[name] = handler; },
        setOption(option) {
          if (option.dataZoom) this.option = option;
          else updates.push(option);
        },
        getOption() { return {dataZoom: [this.zoom]}; },
        dispatchAction(action) {
          this.zoom = action;
          handlers.datazoom(action);
        }
      });
    };
  });
  const container = element();
  container.classList.add('has-four-panes', 'has-indicator-track');
  const start = bar(20).ts;
  const kline = Array.from({length: 500}, (_, i) => {
    const ts = start + i * 86400;
    if (i < 380) return {...bar(20), ts, volume: 10000};
    const price = 51 + (i - 380) * 28 / 119;
    return {...bar(price), ts, high: price + 1, low: price - 1};
  });
  app._currentTicker = '600000';
  app._currentPeriod = '1d';
  app._klineViewBars = 120;
  app._indicatorMarkers = [{t: kline[410].ts, label: 'B'}];
  app._indicatorZones = [{start: kline[400].ts, end: kline[419].ts}];
  app.renderKlineChart(container, kline);

  const [chart] = charts;
  const candles = chart.option.series[0];
  const vpocLine = series => series.markLine.data.find(line => line.name.startsWith('筹码峰 '));
  const extremes = series => Array.from(series.markPoint.data.filter(mark => mark.value !== 'B'));
  const vpoc = vpocLine(candles);
  assert.equal(chart.option.dataZoom[0].startValue, 380);
  assert(vpoc.yAxis >= 50 && vpoc.yAxis <= 80);
  assert.deepEqual(extremes(candles).map(mark => [mark.coord[1], mark.label.position]), [[80, 'left'], [50, 'right']]);
  assert(candles.markPoint.data.some(mark => mark.value === 'B'));
  const valueArea = candles.markArea.data.find(area => area[0].yAxis != null);
  assert(valueArea[0].yAxis >= 50 && valueArea[1].yAxis <= 80);
  assert(app._lastQuantCheckup.chip.sub.startsWith(vpoc.name));

  assert(app._setKlineViewportBars(60));
  const recent = updates.at(-1).series[0];
  assert.equal(recent.name, candles.name);
  assert.equal(extremes(recent)[1].coord[1], kline[440].low);
  assert(recent.markArea.data.some(area => area[0].xAxis != null));
  assert(app._lastQuantCheckup.chip.sub.startsWith(vpocLine(recent).name));
  app._stepKlineZoom(1.4);
  assert.equal(extremes(updates.at(-1).series[0])[1].coord[1], kline[416].low);
  app._resetKlineZoom();
  assert.equal(extremes(updates.at(-1).series[0])[1].coord[1], kline[440].low);

  const percentZoom = {type: 'dataZoom', start: -10, end: 40};
  chart.dispatchAction(percentZoom);
  assert.equal(app._klineZoomBounds.startValue, 0);
  assert.equal(app._klineZoomBounds.endValue, 200);
  const older = updates.at(-1).series[0];
  assert.deepEqual(extremes(older).map(mark => mark.coord[1]), [20, 20]);
  assert.equal(vpocLine(older), undefined);
  assert(!older.markArea.data.some(area => area[0].yAxis != null));
  const updateCount = updates.length;
  chart.dispatchAction(percentZoom);
  assert.equal(updates.length, updateCount);

  app._klineSubPane = 'vol';
  app.renderKlineChart(container, kline);
  assert.deepEqual(paneAtInit, [true, false]);
  assert.equal(charts[1].option.grid.length, 2);
}

function klineResizeFollowsCanvasHeight() {
  let observeSize;
  const frames = [];
  const {app} = env(ctx => {
    ctx.ResizeObserver = class {
      constructor(callback) { observeSize = callback; }
      observe() {}
      disconnect() {}
    };
    ctx.requestAnimationFrame = fn => frames.push(fn);
  });
  const container = {...element(), clientWidth: 600, clientHeight: 448};
  const resize = height => observeSize([{contentRect: {width: 600, height}}]);
  let resizes = 0;
  app._klineChart = {resize() { resizes++; }};
  app._observeKlineWidth(container);
  resize(0);
  assert.equal(frames.length, 0);
  resize(396);
  resize(356);
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.equal(resizes, 1);
  resize(356);
  assert.equal(frames.length, 0);
}

async function klineIdentityAndReverseResponses() {
  const {app}=env();app._currentTicker='AAA';app._lastKline=[bar(111)];app._klineIdentity={ticker:'AAA',period:'1d'};
  app._showMarketWorkspace=()=>{};app._renderQuoteCard=()=>{};app._renderFundamentals=()=>{};app._renderStockIndustryAnchor=()=>{};
  const queue=delayed(app);app._selectStock('BBB');assert.equal(app._lastKline,null);
  app._selectStock('CCC');queue[1].resolve(response({kline:[bar(333)]}));await tick();queue[0].resolve(response({kline:[bar(222)]}));await tick();
  assert.equal(app._klineIdentity.ticker,'CCC');assert.equal(app._lastKline[0].close,333);
  let payload;app._currentTicker='DDD';app.api=async(url,opts)=>{payload=JSON.parse(opts.body);return response({points:[]});};await app._evalIndicator('indicator','DDD',{});assert(!payload.kline,'old CCC data must never be submitted as DDD');
}
async function lateIndicatorDoesNotApply() {
  const {app}=env();app._currentTicker='A';app._currentPeriod='1d';const queue=delayed(app);
  const first=app._evalIndicator('id','A',{});app._currentTicker='B';app._invalidateKline();queue[0].resolve(response({points:[{t:1,v:9}]}));assert.equal(await first,null);
}
async function savedReportSelection() {
  const {app,doc}=env(),queue=delayed(app);app._renderReportSidebar=()=>{};let rendered;
  app._renderSavedReportDetail=report=>{rendered=report.id;};
  const a=app._openSavedReport('A'),b=app._openSavedReport('B');queue[1].resolve(response({id:'B'}));await b;queue[0].resolve(response({id:'A'}));await a;
  assert.equal(app._activeSavedReportId,'B');assert.equal(rendered,'B');
  const c=app._openSavedReport('C');app._activeSavedReportId='';app._renderReportLibraryHome();queue[2].resolve(response({id:'C'}));await c;assert.notEqual(rendered,'C');assert.match(doc.getElementById('reportsPanelInner').innerHTML,/还没有保存的研究记录/);
}
async function scanTimeoutReadsHistoryWithoutResubmitting() {
  const {app, doc} = env();
  doc.getElementById('marketScanIndicator').value = 'chosen';
  app._scanPayload = () => ({markets:['SH'], boards:['main']});
  app._findIndicator = () => ({});
  const calls = [];
  let finishHistory;
  app.api = async (url, options) => {
    calls.push([options?.method || 'GET', url]);
    if (options?.method === 'POST') throw new Error('timeout');
    return new Promise(resolve => { finishHistory = resolve; });
  };
  const pendingScan = app._startMarketScan();
  await tick();
  assert.equal(doc.getElementById('marketScanStart').disabled, true);
  assert.equal(doc.getElementById('marketScanCancel').disabled, true);
  await app._startMarketScan();
  finishHistory(response({jobs:[{id:'other', status:'running', config:{}, indicator_name:'other'}]}));
  await pendingScan;
  assert.equal(doc.getElementById('marketScanStart').disabled, false);
  assert.equal(doc.getElementById('marketScanCancel').disabled, true);
  assert.deepEqual(calls, [['POST','/api/indicators/chosen/scan-jobs'], ['GET','/api/indicators/scan-jobs?limit=8']]);
  assert.match(doc.getElementById('marketScanHistory').innerHTML, /data-job-id="other"/);
  assert.notEqual(app._scanJobId, 'other');
  app.api = async () => ({ok:false, status:400, json:async () => ({detail:'自选股票池为空'})});
  await app._startMarketScan();
  assert.equal(doc.getElementById('marketScanState').textContent, '自选股票池为空');
}
async function scanSelectionAndReconnect() {
  const {app,doc,timers}=env(),queue=delayed(app);app._loadRecentScans=()=>{};
  const a=app._openScanJob('A'),b=app._openScanJob('B');queue[1].resolve(response({job:{id:'B',status:'running',matches:[]}}));await b;queue[0].resolve(response({job:{id:'A',status:'completed',matches:[]}}));await a;assert.equal(app._scanJobId,'B');
  app.api=async()=>{throw Error('offline');};await app._pollScanJob();assert.match(doc.getElementById('marketScanState').textContent,/连接中断/);assert(timers.size>0);assert.equal(doc.getElementById('marketScanStart').disabled,true);
  let read;app.api=async url=>{read=url;return response({job:{id:'B',status:'partial',evaluated:2,failed:3,matches:[],config:{scope:'custom',candidate_label:'机器人候选池'}}});};const scheduled=[...timers.values()].at(-1);await scheduled.fn();await tick();assert(read.endsWith('/B'));assert.match(doc.getElementById('marketScanState').textContent,/部分完成/);assert.match(doc.getElementById('marketScanStatus').textContent,/机器人候选池/);assert.match(doc.getElementById('marketScanResults').innerHTML,/覆盖不完整/);
}
async function capabilitySnapshotDoesNotReexecute() {
  const {app,doc}=env(),urls=[];app._platformCalls.C={call_id:'C',label:'指标计算',status:'completed',target:{view:'indicators',ticker:'600519',id:'i'}};
  app.api=async url=>{urls.push(url);return response({call:app._platformCalls.C,params:{ticker:'600519',period:'1w',params:{window:8}},result:{points:[{t:1,v:7}]}});};await app._openPlatformCall('C');assert.deepEqual(urls,['/api/capabilities/calls/C']);assert.match(doc.getElementById('capabilityResultBody').innerHTML,/600519/);assert.match(doc.getElementById('capabilityResultBody').innerHTML,/1w/);assert.match(doc.getElementById('capabilityResultBody').innerHTML,/window/);
}
async function accountWatchlistAndFailure() {
  const {app,storageReads}=env();app.api=async()=>response({items:[{ticker:'A',name:'A'}]});await app._loadWatchlist();assert(!storageReads.includes('prism-watchlist'));
  app.api=async(url,opts)=>opts?{ok:false,status:503}:response({items:[{ticker:'A',name:'A'}]});assert.equal(await app._addToWatchlist('B','B'),null);assert.equal(app._watchlist.length,1);assert.equal(app._watchlist[0].ticker,'A');
  app.user='second-owner';app.api=async()=>response({items:[]});await app._loadWatchlist();assert.equal(app._watchlist.length,0);
}
async function watchlistCountFollowsConfirmedAccountData() {
  const {app, doc, renderWatchlist} = env();
  app._renderWatchlist = renderWatchlist;
  app._trackUiEvent = () => {};
  const requests = delayed(app);
  const count = doc.getElementById('watchlistCount');
  const launcher = doc.getElementById('copilotLauncherSub');
  const welcome = doc.getElementById('msgList');
  const stock = {ticker: '600519', name: '贵州茅台'};

  const initialLoad = app._loadWatchlist();
  assert.equal(requests[0].url, '/api/watchlist');
  assert.match(launcher.textContent, /自选股池 0 只/);
  assert.match(welcome.innerHTML, /已感知视口 · 行情工作区（自选股池 0 只）/);
  requests.shift().resolve(response({items: [stock]}));
  assert.equal(await initialLoad, true);
  assert.equal(count.textContent, '(1)');
  assert.match(launcher.textContent, /自选股池 1 只/);
  assert.match(welcome.innerHTML, /已感知视口 · 行情工作区（自选股池 1 只）/);

  const removal = app._removeFromWatchlist(stock.ticker);
  await tick();
  requests.shift().resolve(response({items: [stock]}));
  await tick();
  assert.equal(requests[0].options.method, 'PUT');
  assert.equal(count.textContent, '(1)');
  requests.shift().resolve(response({items: []}));
  assert.equal(await removal, true);
  assert.match(launcher.textContent, /自选股池 0 只/);

  app.user = 'second-owner';
  const nextLoad = app._loadWatchlist();
  assert.match(launcher.textContent, /自选股池 0 只/);
  requests.shift().resolve(response({items: [stock, {ticker: '300750', name: '宁德时代'}]}));
  assert.equal(await nextLoad, true);
  assert.equal(count.textContent, '(2)');
  assert.match(launcher.textContent, /自选股池 2 只/);
}

function prismLinksNavigateInPlace() {
  let currentUrl = new URL('https://prism.example/prism');
  const {app, ctx, doc, listeners} = env(context => {
    context.location = {
      get href() { return currentUrl.href; },
      set href(href) { assert.fail('Unexpected document navigation to ' + href); },
      get origin() { return currentUrl.origin; },
      get pathname() { return currentUrl.pathname; },
      get search() { return currentUrl.search; },
    };
    context.history = {replaceState(state, title, href) { currentUrl = new URL(href, currentUrl); }};
  });
  app._trackUiEvent = () => {};
  app.api = async () => ({ok: false});
  ctx.PrismLhb.open = () => {};
  app._featuresLoaded = true;
  app.features = {indicator_lab: true, quant_screener: true};
  const messages = app.msgs = [{role: 'assistant', content: '查看工作区'}];

  assert.equal(app.navigateInternalUrl('/prism?mode=lhb'), true);
  assert.equal(app._mode, 'lhb');
  assert.equal(doc.getElementById('lhbPanel').style.display, 'flex');
  assert.equal(app.navigateInternalUrl('/prism?mode=indicators'), true);
  assert.equal(app._mode, 'market');
  assert.equal(app._marketWorkspaceTab, 'library');
  assert.equal(currentUrl.searchParams.get('mode'), 'indicators');
  assert.equal(app.msgs, messages);

  assert.equal(app.navigateInternalUrl('/prism?mode=reports&tab=reports'), true);
  assert.equal(app._researchLibraryTab, 'reports');
  assert.match(doc.getElementById('copilotLauncherSub').textContent, /精选投研报告归档库/);
  assert.equal(app.navigateInternalUrl('/prism?claim=historical'), true);
  assert.equal(app._researchLibraryTab, 'journal');
  assert.match(doc.getElementById('copilotLauncherSub').textContent, /全域多空判断与复盘账本/);
  let runId;
  app._openResearchRun = id => { runId = id; };
  assert.equal(app.navigateInternalUrl('/prism?run_id=research-1'), true);
  assert.equal(runId, 'research-1');
  assert.equal(app._mode, 'reports');

  const html = ctx.ChatRender.renderContent('[盘后龙虎榜](/prism?mode=lhb)');
  const anchor = element();
  anchor.setAttribute('href', html.match(/href="([^"]+)"/)[1]);
  const closest = selector => selector === 'a[href]' ||
    (selector === 'a[data-knowledge-claim]' && anchor.hasAttribute('data-knowledge-claim')) ? anchor : null;
  const dispatch = overrides => {
    const event = {button: 0, target: {closest},
      defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...overrides};
    for (const listener of listeners.click) listener(event);
    return event.defaultPrevented;
  };
  assert.equal(dispatch({ctrlKey: true}), false);
  anchor.target = '_blank';
  assert.equal(dispatch({}), false);
  anchor.target = '';
  anchor.setAttribute('download', '');
  assert.equal(dispatch({}), false);
  assert.equal(app._mode, 'reports');
  anchor.removeAttribute('download');
  assert.equal(dispatch({}), true);
  assert.equal(app._mode, 'lhb');
  assert.equal(currentUrl.searchParams.get('mode'), 'lhb');
  assert.equal(app.msgs, messages);

  anchor.setAttribute('href', '#source');
  assert.equal(dispatch({}), false);
  anchor.setAttribute('href', 'https://external.example/prism?mode=radar');
  assert.equal(dispatch({}), false);
  assert.equal(app.navigateInternalUrl('/futures'), false);

  const dialog = doc.getElementById('researchDialog');
  dialog.showModal();
  anchor.setAttribute('href', '/prism?mode=reports&claim=historical');
  anchor.setAttribute('data-knowledge-claim', 'historical');
  assert.equal(dispatch({metaKey: true}), false);
  anchor.setAttribute('download', '');
  assert.equal(dispatch({}), false);
  assert.equal(dialog.open, true);
  anchor.removeAttribute('download');
  assert.equal(dispatch({}), true);
  assert.equal(dialog.open, false);
  assert.equal(app._researchLibraryTab, 'journal');
  assert.equal(currentUrl.searchParams.get('claim'), 'historical');

  currentUrl = new URL('/futures', currentUrl);
  assert.equal(app.navigateInternalUrl('/prism?mode=radar'), false);
}

async function confirmedWatchlistActivityIsPrivate() {
  const {app}=env(),events=[];let items=[],saveFails=false;
  app._trackUiEvent=(...args)=>events.push(args);
  app.api=async(url,options)=>{
    assert.equal(url,'/api/watchlist');
    if(options){if(saveFails)return {ok:false,status:503};items=JSON.parse(options.body).items;}
    return response({items:items.map(item=>({...item}))});
  };
  assert.equal(await app._addToWatchlist('600519','private stock name'),true);
  assert.deepEqual(events,[['market','watchlist_add']]);
  assert.equal(await app._addToWatchlist('600519','private stock name'),false);
  saveFails=true;assert.equal(await app._removeFromWatchlist('600519'),null);assert.equal(events.length,1);
  assert.equal(app._watchlist.length,1,'failed mutation preserves the confirmed account list');
  saveFails=false;assert.equal(await app._removeFromWatchlist('600519'),true);
  assert.deepEqual(events,[['market','watchlist_add'],['market','watchlist_remove']]);
  assert.equal(await app._removeFromWatchlist('600519'),false);assert.equal(events.length,2);
}
async function researchLedgerAndUntrustedData() {
  const {app,doc,ctx}=env();const fixture={run:{run_id:'R',question:'研究',status:'partial',as_of:'2026-10-21T08:00:00+08:00'},documents:[{document_id:'D',title:'<img src=x onerror=evil()>',url:'javascript:evil()',content_scope:'search_snippet',published_at:null}],passages:[{passage_id:'P',document_id:'D',excerpt:'<script>evil()</script>',locator:'搜索摘要'}],claims:[{claim_id:'C',kind:'fact',statement:'候选事实',supports:['P'],citation_status:'valid',semantic_status:'unreviewed'}],report_revisions:[{revision_id:'V',revision:1,created_at:1,narrative:'原版本正文',blocks:[],acceptance_status:'partial'}],relations:[]};
  app.api=async()=>response(fixture);await app._openResearchRun('R');assert.match(doc.getElementById('researchBody').innerHTML,/事实候选/);assert.match(doc.getElementById('researchBody').innerHTML,/语义待核验/);
  app._researchTab='report';app._renderResearch();assert.match(doc.getElementById('researchBody').innerHTML,/原版本正文/);
  app._researchTab='evidence';app._renderResearch();let html=doc.getElementById('researchBody').innerHTML;assert(!html.includes('<img'));assert(!html.includes('href="javascript:'));assert.match(html,/搜索线索/);
  app._showResearchEvidence('claim','C');assert.match(doc.getElementById('researchEvidence').innerHTML,/引用结构有效/);assert(!doc.getElementById('researchEvidence').innerHTML.includes('<script>'));
  app._researchTab='industry';app._renderResearch();html=doc.getElementById('researchBody').innerHTML;for(const label of ['上游供给','认证周期','替代路线','成本传导','下游需求'])assert(html.includes(label));assert.match(html,/尚无可追溯/);
  assert(ctx.ChatRender.renderResearch({run_id:'R',as_of:1}).includes('data-research-run="R"'));
  assert(!/sandbox="[^"]*allow-same-origin/.test(template));
}
async function configuredModelSelection() {
  const {app,doc,ctx}=env();ctx.localStorage.getItem=()=> 'unconfigured';
  app.api=async()=>response([{id:'unconfigured',name:'未配置模型',configured:false,default:false},{id:'configured',name:'可选模型',configured:true,default:true}]);
  await app.loadModels();assert.equal(app.model,'configured');assert.doesNotMatch(doc.getElementById('modelSelect').innerHTML,/unconfigured/);assert.match(doc.getElementById('modelSelect').title,/以执行结果为准/);
  app.setModel('unconfigured');assert.equal(app.model,'configured');
  app.api=async()=>response([{id:'unconfigured',name:'未配置模型',configured:false,default:false}]);await app.loadModels();assert.equal(app.model,'');assert.equal(doc.getElementById('modelConfigurationNotice').hidden,false);
  let requests=0;ctx.fetch=()=>{requests++;throw Error('must not start');};doc.getElementById('input').value='question';await app.send();assert.equal(requests,0);
}
async function restoredConversationShowsItsResearchMethod() {
  const {app,doc}=env();app.skills=[{id:'prism-research',name:'综合研究'},{id:'futures-research',name:'期货研究'}];
  app.loadConvs=()=>{};app._loadConversationCalls=()=>{};app._restoreNativeStream=()=>{};
  app.api=async()=>response({id:'saved-futures',skill:'futures-research',messages:[{role:'user',content:'研究铜'}]});
  app.renderSkillsBar();assert.match(doc.getElementById('composerChips').innerHTML,/综合研究/);
  await app.openConv('saved-futures');
  assert.equal(app.skill,'futures-research');assert.match(doc.getElementById('composerChips').innerHTML,/期货研究/);assert(!doc.getElementById('composerChips').innerHTML.includes('综合研究'));
  app.api=async()=>response({id:'saved-general',skill:'prism-research',messages:[{role:'user',content:'普通问题'}]});
  await app.openConv('saved-general');assert.equal(app.skill,'prism-research');assert.match(doc.getElementById('composerChips').innerHTML,/综合研究/);
}
function workflowPickerSurvivesBubblingClick() {
  const {app, ctx: window, doc, listeners} = env();
  window.MouseEvent = class extends Event {};
  window.KeyboardEvent = class extends Event {
    constructor(type, init) { super(type, init); this.key = init.key; }
  };
  app.skills = [
    {id:'prism-research', name:'综合研究', description:'建立证据并比较解释。'},
    {id:'bottleneck-hunter', name:'产业链研究', description:'追踪供需和利润传导。'},
    {id:'serenity', name:'公司研究', description:'分析公告、财务与经营数据。'},
    {id:'futures-research', name:'期货研究', description:'核对基本面、技术面与成交持仓。'},
  ];

  // Project the rendered buttons into the test DOM and run inline listeners before bubbling.
  function eventTarget(node, ancestry) {
    node.closest = selectors => selectors.split(/,\s*/).some(selector => ancestry.includes(selector)) ? node : null;
    node.dispatchEvent = event => {
      Object.defineProperty(event, 'target', {value: node});
      if (event.type === 'click' && node.onclick) node.onclick();
      if (event.bubbles) for (const listener of listeners[event.type] || []) {
        listener(event);
        if (event.cancelBubble) break;
      }
    };
    return node;
  }
  function buttonFromMarkup(markup, ancestry) {
    const [, attrs, content] = markup.match(/^<button ([^>]+)>([\s\S]*)<\/button>$/);
    const node = eventTarget(element(), ancestry);
    node.textContent = content.replace(/<[^>]*>/g, '');
    for (const [, key, value] of attrs.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(key, value);
    node.dataset.skillId = node.getAttribute('data-skill-id');
    node.onclick = vm.runInContext(`(function() { ${node.getAttribute('onclick')}; })`, window);
    node.focus = () => { doc.activeElement = node; };
    return node;
  }
  const chips = doc.getElementById('composerChips');
  const drawer = doc.getElementById('skillDrawer');
  const options = () => Array.from(drawer.innerHTML.matchAll(/<button [^>]+>[\s\S]*?<\/button>/g), match => match[0]);
  drawer.querySelector = () => null;
  eventTarget(doc.body, []);
  let chip, previousMarkup;
  doc.querySelector = selector => {
    if (selector !== '#composerChips .cmp-chip') return null;
    if (chips.innerHTML !== previousMarkup) {
      previousMarkup = chips.innerHTML;
      chip = buttonFromMarkup(previousMarkup, ['.cmp-chip', '#composerChips']);
    }
    return chip;
  };
  const originalGetById = doc.getElementById;
  doc.getElementById = id => id === 'skillPickerBtn' ? doc.querySelector('#composerChips .cmp-chip') : originalGetById(id);

  app.renderSkillsBar();
  const click = node => node.dispatchEvent(new window.MouseEvent('click', {bubbles: true, cancelable: true}));
  const trigger = () => doc.querySelector('#composerChips .cmp-chip');
  assert.equal(trigger().getAttribute('aria-haspopup'), 'listbox');
  assert.equal(trigger().getAttribute('aria-expanded'), 'false');
  click(trigger());
  assert.equal(drawer.style.display, 'block');
  assert.equal(trigger().getAttribute('aria-expanded'), 'true');
  assert.equal(options().length, 4);
  for (const skill of app.skills) {
    const markup = options().find(option => option.includes(`data-skill-id="${skill.id}"`));
    assert(markup);
    assert.match(markup, new RegExp(`class="skill-drawer-item__name">${skill.name}</span>`));
    assert.match(markup, new RegExp(`class="skill-drawer-item__desc">${skill.description}</span>`));
    assert(markup.includes(`aria-selected="${skill.id === app.skill}"`));
    assert.equal(markup.includes('✓'), skill.id === app.skill);
  }
  click(buttonFromMarkup(options().find(option => option.includes('bottleneck-hunter')), ['#skillDrawer']));
  assert.equal(app.skill, 'bottleneck-hunter');
  assert.equal(trigger().textContent, '产业链研究 ▾');
  assert.equal(trigger().getAttribute('aria-expanded'), 'false');
  assert.equal(drawer.style.display, 'none');

  click(trigger());
  click(doc.body);
  assert.equal(drawer.style.display, 'none');
  assert.equal(trigger().getAttribute('aria-expanded'), 'false');

  click(trigger());
  const input = eventTarget(doc.getElementById('input'), ['#input']);
  input.value = '保留草稿';
  const escape = new window.KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true});
  input.dispatchEvent(escape);
  assert.equal(drawer.style.display, 'none');
  assert.equal(trigger().getAttribute('aria-expanded'), 'false');
  assert.equal(escape.defaultPrevented, true);
  assert.equal(escape.cancelBubble, true);
  assert.equal(input.value, '保留草稿');
}
async function researchReverseResponse() {
  const {app,doc}=env(),queue=delayed(app);const a=app._openResearchRun('A'),b=app._openResearchRun('B');queue[1].resolve(response({run:{run_id:'B',question:'B'},claims:[]}));await b;queue[0].resolve(response({run:{run_id:'A',question:'A'},claims:[]}));await a;assert.equal(app._researchBundle.run.run_id,'B');assert.equal(doc.getElementById('researchTitle').textContent,'B');
}
async function normalApiDeadlineAndCallerCancellation() {
  const {app,ctx,timers,rawApi}=env();app.api=rawApi;app._captureDiagnostic=()=>{};let signal;
  ctx.fetch=(url,options)=>new Promise((resolve,reject)=>{signal=options.signal;signal.addEventListener('abort',()=>reject(new Error('aborted')),{once:true});});
  const pending=app.api('/api/market/kline');const scheduled=[...timers.values()].find(item=>item.delay===30000);assert(scheduled);scheduled.fn();await assert.rejects(pending,/执行结果尚未确认/);assert(signal.aborted);assert.equal(timers.size,0);
  const caller=new AbortController();const cancelled=app.api('/api/reports/library/A',{signal:caller.signal});caller.abort();await assert.rejects(cancelled,/aborted/);assert.equal(timers.size,0);
}
async function copilotThreeStatesAndContextPerception() {
  const {app,doc}=env();
  app._trackUiEvent=()=>{};
  assert.equal(app._copilotState,'closed');
  app.openCopilot('docked');
  assert.equal(app._copilotState,'docked');
  assert.equal(doc.getElementById('copilotShell').getAttribute('data-copilot-state'),'docked');
  assert(doc.getElementById('appShell').classList.contains('copilot-split'));
  app.toggleCopilotWide();
  assert.equal(app._copilotState,'expanded');
  assert(doc.getElementById('appShell').classList.contains('copilot-wide'));
  app._mode='market';app._marketWorkspaceTab='quote';app._currentTicker='600519';app._currentName='贵州茅台';app._currentPeriod='1w';
  const ctx=app._currentPageContext();
  assert.equal(ctx.surface,'stock_quote');assert.equal(ctx.ticker,'600519');assert.match(ctx.summary,/600519.*贵州茅台/);
  app.closeCopilot();
  assert.equal(app._copilotState,'closed');assert(!doc.getElementById('appShell').classList.contains('copilot-split'));
}

async function desktopSplitReclaimsAndRestoresChrome() {
  const snapshotKey = 'prism_presplit_chrome';
  const storage = new Map();
  const {app, ctx, doc} = env(context => {
    context.innerWidth = 1440;
    context.sessionStorage.getItem = key => storage.get(key) ?? null;
    context.sessionStorage.setItem = (key, value) => storage.set(key, value);
    context.sessionStorage.removeItem = key => storage.delete(key);
  });
  app._trackUiEvent = () => {};
  const shell = doc.getElementById('appShell');
  const launcher = doc.getElementById('copilotLauncher');
  doc.getElementById('msgList').querySelector = () => null;
  const chrome = () => ({
    railCollapsed: shell.classList.contains('rail-collapsed'),
    sidebarCollapsed: shell.classList.contains('collapsed')
  });
  assert.equal(doc.documentElement.style['--copilot-w'], '662px');
  shell.classList.add('collapsed');
  const before = chrome();
  app.openCopilot('docked', true);
  assert.deepEqual(JSON.parse(storage.get(snapshotKey)), before);
  assert.deepEqual(chrome(), {railCollapsed: true, sidebarCollapsed: true});
  assert(launcher.hidden);
  app.toggleRailCollapse();
  app.toggleSidebar();
  app.openCopilot('docked', true);
  assert.deepEqual(chrome(), {railCollapsed: false, sidebarCollapsed: false});
  app.toggleCopilotWide();
  assert.deepEqual(chrome(), {railCollapsed: false, sidebarCollapsed: false});
  app.closeCopilot();
  assert.deepEqual(chrome(), before);
  assert(!storage.has(snapshotKey));
  assert(!launcher.hidden);

  ctx.innerWidth = 1600;
  app.openCopilot('docked', true);
  assert.equal(doc.documentElement.style['--copilot-w'], '720px');
  app.closeCopilot();
  assert.deepEqual(chrome(), before);
}

async function copilotSuspendsDesktopSplitOnNarrowViewports() {
  const stateKey = 'prism_copilot_state';
  const storage = new Map([[stateKey, 'docked']]);
  const writes = [];
  const resizeListeners = [];
  const frames = [];
  const {app, ctx, doc, timers} = env(context => {
    context.innerWidth = 390;
    context.location.search = '?mode=library';
    context.matchMedia = query => ({matches: query === '(max-width: 900px)' && context.innerWidth <= 900});
    context.localStorage.getItem = key => key === 'prism-sidebar-collapsed' ? '1' : null;
    context.addEventListener = (type, listener) => { if (type === 'resize') resizeListeners.push(listener); };
    context.requestAnimationFrame = callback => frames.push(callback);
    context.sessionStorage.getItem = key => storage.get(key) ?? null;
    context.sessionStorage.setItem = (key, value) => {
      storage.set(key, value);
      if (key === stateKey) writes.push(value);
    };
    context.sessionStorage.removeItem = key => storage.delete(key);
  });
  const shell = doc.getElementById('copilotShell');
  const workbench = doc.getElementById('appShell');
  const launcher = doc.getElementById('copilotLauncher');
  shell.setAttribute('data-copilot-state', 'closed');
  launcher.setAttribute('aria-expanded', 'false');
  app.api = async url => url === '/api/me' ? response({user: 'test-owner'}) : {ok: false};
  await app.init();
  await tick();
  timers.clear();

  let focuses = 0;
  doc.getElementById('input').focus = () => { focuses += 1; };
  const resize = width => {
    ctx.innerWidth = width;
    for (const listener of resizeListeners) listener();
    for (const paint of frames.splice(0)) paint();
    for (const [id, {fn}] of timers) {
      timers.delete(id);
      fn();
    }
  };
  const assertLayout = (state, split = false) => {
    assert.equal(app._copilotState, state);
    assert.equal(shell.getAttribute('data-copilot-state'), state);
    assert.equal(workbench.classList.contains('copilot-split'), split);
    assert.equal(workbench.classList.contains('copilot-wide'), split && state === 'expanded');
    assert.equal(launcher.hidden, state !== 'closed');
    assert.equal(launcher.getAttribute('aria-expanded'), String(state !== 'closed'));
  };
  assertLayout('closed');
  assert.equal(storage.get(stateKey), 'docked');
  assert.deepEqual(writes, []);
  assert.equal(workbench.classList.contains('collapsed'), false);

  resize(1440);
  assertLayout('docked', true);
  assert.equal(focuses, 0);
  assert.equal(workbench.classList.contains('rail-collapsed'), true);
  assert.equal(workbench.classList.contains('collapsed'), true);
  app.openCopilot('expanded', true);
  writes.length = 0;
  resize(390);
  assertLayout('closed');
  assert.equal(storage.get(stateKey), 'expanded');
  assert.deepEqual(writes, []);
  assert.equal(workbench.classList.contains('rail-collapsed'), false);
  assert.equal(workbench.classList.contains('collapsed'), true);

  resize(1440);
  assertLayout('expanded', true);
  assert.equal(focuses, 0);
  resize(390);
  app.closeCopilot();
  assert.equal(storage.get(stateKey), 'closed');
  resize(1440);
  assertLayout('closed');

  resize(390);
  app.toggleCopilot();
  assertLayout('docked');
  app.openCopilot('expanded', true);
  resize(900);
  assertLayout('expanded');
}

async function sidebarFollowsWorkspace() {
  const {app, doc} = env();
  const market = doc.getElementById('sidebarMarket');
  const toggle = doc.getElementById('sidebarToggleBtn');
  app.hasFeature = () => true;
  for (const method of ['_renderWatchlist', '_loadWatchlist', '_showMarketEmpty', '_startWatchlistRefresh',
    '_stopWatchlistRefresh', '_warmupSearch', '_loadIndicators', '_syncScannerIndicators',
    '_refreshUniverseSummary', '_loadRecentScans', '_loadDecisionJournal', '_loadReportLibrary', '_trackUiEvent']) {
    app[method] = () => {};
  }
  for (const tab of ['screener', 'library', 'quote']) {
    app._showMarketWorkspace(tab);
    assert.equal(market.style.display, tab === 'quote' ? '' : 'none');
    assert.equal(toggle.hidden, tab !== 'quote');
  }
  for (const mode of ['lhb', 'intel', 'radar']) {
    app.switchMode(mode);
    assert.equal(market.style.display, 'none');
    assert.equal(toggle.hidden, mode !== 'radar');
  }
  app._researchLibraryTab = 'reports';
  app.switchMode('reports');
  assert.equal(toggle.hidden, false);
  assert(!doc.getElementById('appShell').classList.contains('collapsed'));
  app._openMarketNav('screener');
  assert.equal(toggle.hidden, true);
  app._openMarketNav('quote');
  assert.equal(toggle.hidden, false);
}

async function stockChartPrecedesResearchDeck() {
  const {app, doc} = env();
  app._currentTicker = '600519';
  app._watchlist = [{ticker: '600519', name: '贵州茅台'}, {ticker: '300750', name: '宁德时代'}];
  app._loadMarketRiskCalendar = () => {};
  app._loadPrivateStockAnnotations = () => {};
  app.api = async url => {
    assert.equal(url, '/api/quote/600519');
    return response({name: '贵州茅台', price: 1513, change: 28, change_pct: 1.89});
  };
  await app._renderQuoteCard('600519', '贵州茅台');
  const inner = doc.getElementById('marketPanelInner');
  assert.match(inner.innerHTML,
    /class="market-detail-primary">\s*<div class="market-quote-card"[\s\S]*?class="market-kline-wrap"[\s\S]*?class="market-detail-aside"/);
  assert.match(inner.innerHTML,
    /id="marketValuationPanel"[^>]*>[\s\S]*class="market-fundamentals market-fund-strip"[\s\S]*id="marketRiskCalendar"/);
  assert.match(inner.innerHTML, /<select[^>]*class="market-qc-switcher"[^>]*aria-label="切换自选股"/);
  const quote = inner.querySelector('.market-quote-card');
  const switcher = quote.querySelector('.market-qc-switcher');
  assert.match(switcher.innerHTML, /<option value="300750">宁德时代 300750<\/option>/);
  assert.equal(switcher.value, '600519');
  assert.equal(quote.querySelector('.market-qc-price').textContent, '1513.00');
  assert.equal([...quote.querySelector('.market-qc-data').innerHTML.matchAll(/class="market-qc-cell"/g)].length, 8);
  const tabs = new Map([
    ['chain', 'marketChainAnchor'], ['quant', 'marketIndicatorDock'], ['valuation', 'marketValuationPanel']
  ]);
  const buttons = [...tabs.keys()].map(tab => {
    const button = element();
    button.setAttribute('data-stock-aside-tab', tab);
    return button;
  });
  doc.querySelectorAll = selector => selector === '[data-stock-aside-tab]' ? buttons : [];
  for (const selected of ['valuation', 'quant', 'chain']) {
    app._setStockAsideTab(selected);
    for (const [tab, id] of tabs) {
      assert.equal(doc.getElementById(id).classList.contains('aside-tab-hidden'), selected !== tab, id);
    }
  }
}

async function copilotHistoryClosesAndSyncsTrigger() {
  const {app, doc, listeners} = env();
  const pop = doc.getElementById('copilotHistoryPopover');
  const btn = doc.getElementById('copilotHistoryBtn');
  let loads = 0;
  app.loadConvs = () => { loads++; };
  app.loadPersona = () => {};
  app._loadConversationCalls = () => {};
  app._restoreNativeStream = () => {};
  app.api = async url => url === '/api/convs/history-conversation'
    ? response({id: 'history-conversation', messages: []})
    : {ok: false};
  pop.hidden = true;
  app._initCopilot();

  const assertOpen = open => {
    assert.equal(pop.hidden, !open);
    assert.equal(btn.getAttribute('aria-expanded'), String(open));
    assert.equal(btn.classList.contains('active'), open);
  };
  app.toggleCopilotHistory();
  assertOpen(true);
  assert.equal(loads, 1);
  app.toggleCopilotHistory();
  assertOpen(false);
  assert.equal(loads, 1);

  app.toggleCopilotHistory();
  doc.activeElement = pop;
  btn.focus = () => { doc.activeElement = btn; };
  listeners.keydown.forEach(fn => fn({key: 'Escape'}));
  assert.equal(doc.activeElement, btn);
  assertOpen(false);

  for (const close of [
    () => listeners.click.forEach(fn => fn({target: {closest: () => null}})),
    () => app.closeCopilot(),
    () => app.openPersonaDialog(),
    () => app.openTrash(),
    () => app.newConv(),
    () => app.openConv('history-conversation')
  ]) {
    app.toggleCopilotHistory();
    const pending = close();
    assertOpen(false);
    await pending;
  }
}

async function copilotRestoresAccountConversationAcrossWorkbenches() {
  for (const [openState, linked, expected] of [
    ['expanded', '', 'from-futures'],
    ['docked', 'explicit', 'explicit'],
    ['closed', '', '']
  ]) {
    const {app, ctx, doc} = env();
    const storage = new Map([
      ['prism_copilot_state', openState],
      ['prism_active_conv:test-owner', 'from-futures'],
      ['prism_active_conv:other-owner', 'foreign-conversation']
    ]);
    ctx.sessionStorage.getItem = key => storage.get(key) ?? null;
    ctx.sessionStorage.setItem = (key, value) => storage.set(key, value);
    ctx.location.search = '?mode=library' + (linked ? '&conv=' + linked : '');
    doc.documentElement.style.setProperty = () => {};
    const read = [];
    app.api = async url => {
      if (url === '/api/me') return response({user: 'test-owner', features: {indicator_lab: true}});
      if (!url.startsWith('/api/convs/')) return {ok: false};
      const id = url.split('/').at(-1);
      read.push(id);
      return response({id, skill: 'futures-research', messages: [{role: 'user', content: '继续研究铜'}]});
    };
    await app.init();
    await tick();

    assert.equal(app._copilotState, openState);
    assert.equal(app._marketWorkspaceTab, 'library');
    assert.equal(app.convId, expected);
    assert.deepEqual(read, expected ? [expected] : []);
    if (expected) {
      assert.equal(app.msgs[0].content, '继续研究铜');
      assert.equal(storage.get('prism_active_conv:test-owner'), expected);
    }
    assert.equal(storage.get('prism_active_conv:other-owner'), 'foreign-conversation');
  }
}

async function retiredWorkspaceFallsBackToMarket() {
  for (const [requestedMode, savedPillar] of [['trade', 'reports'], [null, 'trade']]) {
    const {app, ctx, doc} = env();
    const params = new URLSearchParams();
    if (requestedMode) params.set('mode', requestedMode);
    ctx.location.search = params.toString();
    ctx.localStorage.getItem = key => key === 'prism-last-pillar:test-owner' ? savedPillar : null;
    doc.documentElement.style.setProperty = () => {};
    app.api = async url => url === '/api/me' ? response({user: 'test-owner'}) : {ok: false};

    await app.init();

    assert.equal(app._mode, 'market');
    assert.equal(app._marketWorkspaceTab, 'quote');
    assert.equal(doc.getElementById('marketPanel').style.display, 'flex');
    assert.match(doc.getElementById('marketPanelInner').innerHTML, /选择或搜索标的开始看盘/);
  }
}

async function dragonTigerTabsRefreshCopilot() {
  const {app, ctx, doc} = env();
  const summary = () => doc.getElementById('copilotLauncherSub').textContent;
  app.msgs = [{role: 'user', content: '复盘'}];
  app._mode = 'lhb';
  const futures = element(), ashare = element(), row = element();
  futures.setAttribute('data-lhb-tab', 'futures');
  ashare.setAttribute('data-lhb-tab', 'ashare');
  row.setAttribute('data-lhb-pick', '600519');
  const root = doc.getElementById('lhbPanelInner');
  root.querySelectorAll = selector => {
    if (selector === '[data-lhb-tab]') return [futures, ashare];
    if (selector === '[data-lhb-pick]') return [row];
    return [];
  };
  const requests = delayed(app);
  ctx.PrismLhb.open();
  assert.match(summary(), /A股异动席位汇总/);
  requests[0].resolve(response({trade_date: '2026-12-01', items: []}));
  await tick();
  assert.match(summary(), /2026-12-01/);
  row.onclick();
  assert.match(summary(), /焦点 600519/);
  futures.onclick();
  assert.match(summary(), /期货主力席位榜/);
  assert.doesNotMatch(summary(), /2026-12-01|600519/);
  requests.find(r => r.url.startsWith('/api/lhb/futures')).resolve(response({data_as_of: '2026-12-02'}));
  await tick();
  assert.match(summary(), /期货主力席位榜.*2026-12-02/);
  ashare.onclick();
  assert.match(summary(), /A股异动席位汇总.*2026-12-01.*600519/);
}

async function personaProposalHumanDecisionAndEscaping() {
  const {app,doc}=env();const calls=[];
  app.api=async(url,opts)=>{
    calls.push({url,opts});
    if(url==='/api/preferences/persona'){
      return response({
        profile:{configured:true,version:2,archetype:'value',style:'conservative',horizon:'long',max_position_pct:25,max_drawdown_pct:15,allow_leverage:false,negative_rules:['排除 ST']},
        archetypes:[{id:'value',name:'价值基本面派',tagline:'ROE'}],
        traits:[{id:'t1',category:'focus',trait_text:'关注经营现金流',source:'confirmed'}],
        pending_proposals:calls.length===1?[{id:'prop-1',trait_text:'<img src=x onerror=alert(1)>严控商誉占比',category:'avoid'}]:[],
        journal_stats:{total:3,supported:2,contradicted:1,win_rate_pct:66.7,bias_hint:'胜率 66.7%'}
      });
    }
    return response({ok:true,decision:'accepted'});
  };
  app._initCopilot();
  await tick();
  const personaStatus = doc.getElementById('copilotSettingsDialog').querySelector('[data-agent-status="persona"]');
  assert.equal(personaStatus.textContent, '画像已启用');
  const banner=doc.getElementById('copilotProposalBar');
  assert.equal(banner.hidden,false);
  assert(!banner.innerHTML.includes('<img'));assert(banner.innerHTML.includes('&lt;img'));
  await app.decidePersonaProposal('prop-1','accept');
  assert.equal(calls[1].url,'/api/preferences/proposals/prop-1/decide');
  assert.equal(JSON.parse(calls[1].opts.body).decision,'accept');
  assert.equal(banner.hidden,true);
}
async function marketOverviewCockpitAndJournalVaultRenderSafely() {
  const {app,doc}=env();
  app._currentTicker=null;
  app._watchlist=[];
  app._showMarketEmpty();
  const emptyHtml=doc.getElementById('marketPanelInner').innerHTML;
  assert.match(emptyHtml,/选择或搜索标的开始看盘/);
  assert.match(emptyHtml,/id="marketEtfFlowsBox"/);
  assert.match(emptyHtml,/id="marketThermometer"/);
  app._watchlist=[{ticker:'300750',name:'<script>bad()</script>宁德时代',price:250.5,pct:2.35}];
  app._showMarketEmpty();
  const marketHtml=doc.getElementById('marketPanelInner').innerHTML;
  assert.match(marketHtml,/我的自选股/);
  assert.match(marketHtml,/id="marketEtfFlowsBox"/);
  assert.match(marketHtml,/id="marketThermometer"/);
  assert(!marketHtml.includes('<script>'));
  app.api=async()=>response({
    stats:{total:2,supported:1,contradicted:0,pending:1,equity_total:1,futures_total:1,win_rate_pct:100,bias_hint:'多空平衡'},
    items:[{id:'eq-1',asset_class:'equity',code:'300750',name:'宁德时代',direction:'bullish',headline:'<img src=x>缩量企稳',choice_label:'看多 · 参考价 240.00',status:'pending',saved_at:'2026-11-27T10:00:00+08:00',href:'/prism?mode=market&ticker=300750'}]
  });
  await app._loadDecisionJournal();
  const journalHtml=doc.getElementById('journalVaultPanel').innerHTML;
  assert.match(journalHtml,/累计记录判断/);assert(!journalHtml.includes('<img'));assert(journalHtml.includes('&lt;img'));
}
async function marketThermometerRendersZeroMissingAndStale() {
  const {app,ctx}=env();
  const scans=[];
  ctx.PrismGlossary.scan=box=>scans.push(box);
  const queue=delayed(app),box=element(), secondBox=element();
  const current=app._loadMarketThermometer(box), shared=app._loadMarketThermometer(secondBox);
  assert.equal(queue.length,1);
  assert.equal(queue[0].url,'/api/market/thermometer?bg=1');
  queue[0].resolve(response({breadth_summary:{
    status:'stale',advancers:0,decliners:102,limit_up_count:0,limit_down_count:21,
    broken_limit_rate_pct:0,sentiment_score:0,sentiment_regime:'<script>不可信内容</script>',
    data_as_of:'2026-12-01T15:00:00+08:00',
  }}));
  await Promise.all([current,shared]);
  const html=box.querySelector('.market-thermometer__body').innerHTML;
  for(const label of ['涨跌家数','涨跌停','炸板率','情绪温度'])assert(html.includes(label));
  assert.match(html,/涨 0 \/ 跌 102/);
  assert.match(html,/0\.0%/);
  assert.match(html,/0 分/);
  assert.match(html,/2026-12-01 15:00（上海时间） · 行情已延迟/);
  assert(!html.includes('<script>'));
  assert.deepEqual(scans,[box,secondBox]);
  app.user='other-owner';
  const missing=app._loadMarketThermometer(box);
  queue[1].resolve(response({breadth_summary:{status:'unavailable'}}));
  await missing;
  assert.match(box.querySelector('.market-thermometer__body').innerHTML,/市场广度暂不可用/);
}
async function marketSensorsKeepLatestSelectionAndSurfaceCoverage() {
  const {app,ctx,doc}=env();
  const scans=[];
  ctx.PrismGlossary.scan=box=>scans.push(box);
  const queue=delayed(app);
  const flowBox=element();
  const flowBody=flowBox.querySelector('.market-etf-flows__body');
  const button=element();
  let open;
  button.setAttribute('data-flow-symbol','512480');
  button.addEventListener=(event,fn)=>{if(event==='click')open=fn;};
  flowBody.querySelectorAll=()=>[button];
  const started=app._loadMarketEtfFlows(flowBox);
  assert.equal(queue[0].url,'/api/market/etf-flows?limit=8&bg=1');
  queue[0].resolve(response({
    items:[
      {symbol:'510300',name:'沪深300ETF',flow_status:'available',date:'2026-11-27',net_creation_cny:100000000,nav_per_share:3.9},
      {symbol:'510300',name:'沪深300ETF',flow_status:'zero_change',date:'2026-11-30',net_creation_cny:0,nav_per_share:4.01},
    ],
    summary_signals:[{
      symbol:'512480',name:'半导体ETF<kbd>',flow_status:'update_lag',date:'2026-11-30',latest_quote_date:'2026-12-01',
      net_creation_cny:125000000,nav_per_share:1.035,divergence_code:'bullish_share_divergence',
      divergence_tag:'缩量期价格回落但份额连续净申购（底背离）',
    }],
    unavailable_symbols:['511990'],
  }));
  await started;
  assert.match(flowBody.innerHTML,/份额持平/);
  assert.match(flowBody.innerHTML,/披露T-1滞后/);
  assert.match(flowBody.innerHTML,/\+1\.25亿/);
  assert.match(flowBody.innerHTML,/单位净值 1\.0350/);
  assert.match(flowBody.innerHTML,/缩量期价格回落但份额连续净申购（底背离）/);
  assert.match(flowBody.innerHTML,/暂缺份额或净值披露/);
  assert(!flowBody.innerHTML.includes('<kbd>'));
  let selected;
  app._selectStock=(...args)=>{selected=args;};
  open();
  assert.deepEqual(selected,['512480','半导体ETF<kbd>']);
  assert(scans.includes(flowBox));

  const calendar=element();
  const calendarBody=calendar.querySelector('.market-risk-calendar__body');
  app._currentTicker='600519';
  app._marketSelectionSeq=1;
  const old=app._loadMarketRiskCalendar('600519',calendar,1);
  app._marketSelectionSeq=2;
  const fresh=app._loadMarketRiskCalendar('600519',calendar,2);
  assert.equal(queue[2].url,'/api/market/calendar?symbols=600519');
  queue[2].resolve(response({status:'available',items:[{
    event_type:'earnings_disclosure',scheduled_date:'2026-12-29',status:'revised',revision_count:1,
    detail:'改期 <b>说明</b>',source:'公开来源',source_url:'javascript:alert(1)',
  }]}));
  await fresh;
  queue[1].resolve(response({status:'unavailable',items:[]}));
  await old;
  assert.match(calendarBody.innerHTML,/预约改期/);
  assert.match(calendarBody.innerHTML,/2026-12-29/);
  assert.match(calendarBody.innerHTML,/&lt;b&gt;/);
  assert(!calendarBody.innerHTML.includes('javascript:'));
  const quiet=app._loadMarketRiskCalendar('600519',calendar,2);
  queue[3].resolve(response({status:'available',items:[],checked_symbols:['600519']}));
  await quiet;
  assert.match(calendarBody.innerHTML,/近期窗口未见预约财报\/解禁\/除权披露/);

  const fundamentals=doc.getElementById('marketPanelInner').querySelector('.market-fundamentals');
  const valuation=fundamentals.querySelector('#marketValuationPercentiles');
  const core=fundamentals.querySelector('.market-fund-core');
  const detail=app._renderFundamentals('600519');
  assert.equal(queue[4].url,'/api/valuation-percentiles/600519');
  assert.equal(queue[5].url,'/api/fundamentals/600519');
  queue[4].resolve(response({items:[{
    symbol:'600519',pb_pct_5y:0,dividend_yield:1.25,dividend_yield_pct_5y:72.5,
    metric_reasons:{pe_ttm:'negative_or_zero_pe_loss_making'},
  }]}));
  await tick();
  assert.match(valuation.innerHTML,/PB五年分位.*0\.0%/);
  assert.match(valuation.innerHTML,/1\.25%（分位 72\.5%）/);
  assert.match(valuation.innerHTML,/亏损股PE分位不适用/);
  queue[5].resolve({ok:false});
  await detail;
  assert.match(core.innerHTML,/估值数据暂不可用/);
  assert.match(valuation.innerHTML,/PB五年分位/);
  assert(scans.includes(valuation));
}
async function switchedConversationCoalescesFragmentedTableChunks() {
  const {app,doc}=env();
  app.convId='conv-table';
  const savedPayload=JSON.stringify({
    text:'【“到底”的三个检验条件】\n\n| 检验项 | 当前状态（2026-11-27收盘） | 尚未满足的部分 |\n|---|---|---|\n| 价格结构 | 由3878点反弹到4063点，+4.8%，仍在60日均线下方 | 需要回踩不破3950点后再创新高 |\n',
    chunks:[
      {t:'research',research:{as_of:1795849000,run_id:'r1'}},
      {t:'text',c:'【“到底”的三个检验条件】\n\n| '},
      {t:'text',c:'检验项 '},
      {t:'text',c:'| 当前状态（2026-11-27收盘） | 尚未满足的部分 |\n'},
      {t:'text',c:'|---|---|---|\n| 价格结构 | 由3878点反弹到4063点，'},
      {t:'ref',title:'沪深300行情',url:'https://finance.sina.com.cn/realstock/',source_kind:'platform_market'},
      {t:'text',c:'+4.8%，仍在60日均线下方 | 需要回踩不破3950点后再创新高 |\n'}
    ]
  });
  app.msgs=[{role:'user',content:'现在算到底了吗？'},{role:'assistant',content:savedPayload}];
  app.renderAll();
  const html=doc.getElementById('msgList').innerHTML;
  assert(html.includes('<table>'), 'fragmented text chunks must coalesce into a real HTML <table> on conversation switch');
  assert(html.includes('<th>检验项</th>'));
  assert(html.includes('需要回踩不破3950点后再创新高'));
  assert(!html.includes('<p>|'), 'table pipes must never shatter into standalone <p>| paragraphs');
}

async function smartReportArchiveFromChat() {
  const {app, ctx, doc} = env();
  const cache = new Map();
  ctx.localStorage.getItem = key => cache.get(key) || null;
  ctx.localStorage.setItem = (key, value) => cache.set(key, value);
  app.convId = 'archive-conv';
  const savedMessage = (runId, extra) => ({role:'assistant', content:JSON.stringify({
    text:'研究正文', native_agent:{run_id:runId, status:'completed'}, report_status:'completed', ...extra,
  })});
  const buttonFor = index => ({closest: () => ({dataset:{messageIndex:String(index)}})});
  const markup = () => doc.getElementById('msgList').innerHTML;

  app.msgs = [savedMessage('ordinary', {report_status:'partial'})];
  app.renderAll();
  assert.match(markup(), /收藏研报/);
  assert.doesNotMatch(markup(), /建议留档/);
  let exportBlob;
  const download = {click() { this.clicked = true; }};
  ctx.Blob = Blob;
  ctx.URL = class extends URL { static createObjectURL(blob) { exportBlob = blob; return 'blob:report'; } };
  doc.createElement = tag => tag === 'a' ? download : element();
  app._exportMsg(buttonFor(0));
  assert.equal(download.download, 'prism-report.html');
  assert.equal(download.clicked, true);
  assert.match(await exportBlob.text(), /研究正文/);

  app.msgs = [{role:'assistant',content:'研究正文'}];
  const stream = {msgIdx:0, convId:app.convId, msgs:app.msgs, full:'研究正文'};
  const finalized = {
    agent:{engine:'prism-native', run_id:'live-deep', seq:1, status:'running', event:'research_finalized'},
    report_status:'completed', report_worthy:true,
  };
  assert(app._acceptNativeFrame(stream,finalized));
  app._applyNativeFrame(stream,finalized);
  const finished = {agent:{...finalized.agent, seq:2, status:'completed', event:'run_finished'}};
  assert(app._acceptNativeFrame(stream,finished));
  app._applyNativeFrame(stream,finished);
  app.renderAll();
  assert.match(markup(), /建议留档/);

  app.msgs = [savedMessage('deep', {report_worthy:true})];
  app.renderAll();
  assert.match(markup(), /本篇包含完整实证数据与推演逻辑/);
  app._dismissArchivePrompt(buttonFor(0));
  app.msgs = [savedMessage('deep', {report_worthy:true})];
  app.renderAll();
  assert.doesNotMatch(markup(), /建议留档/);
  assert.match(markup(), /收藏研报/);

  app.msgs = [savedMessage('second-deep', {report_worthy:true})];
  app.renderAll();
  const requests = delayed(app);
  const archiving = app._archiveMessage(buttonFor(0));
  await app._archiveMessage(buttonFor(0));
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/reports/archive-message');
  assert.equal(requests[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(requests[0].options.body), {run_id:'second-deep'});
  requests[0].resolve(response({ok:true, report:{id:'saved-1'}}));
  await archiving;
  app.renderAll();
  assert.match(markup(), /✓ 已归档/);
  assert.match(markup(), /✓ 已存入研报库/);
  assert.match(markup(), /前往查看 ↗/);

  const opened = [];
  app.switchMode = mode => opened.push(mode);
  app._setResearchLibraryTab = tab => opened.push(tab);
  app._openSavedReport = id => opened.push(id);
  await app._viewArchivedMessage(buttonFor(0));
  assert.deepEqual(opened, ['reports','reports','saved-1']);
  app.msgs = [savedMessage('second-deep', {report_worthy:true, archived_report_id:'saved-1'})];
  app.renderAll();
  assert.match(markup(), /✓ 已归档/);
  assert.doesNotMatch(markup(), /建议留档/);
  assert(!/id="reports(?:Btn|Modal)"/.test(template));
}

async function followWorkbenchIntentsWithManualAndMobileControls() {
  const {app, ctx, doc, timers, listeners} = env();
  const events = [];
  let now = 10000;
  ctx.Date = class extends Date { static now() { return now; } };
  ctx.sessionStorage.setItem = (key, value) => events.push([key, value]);
  const actionBus = ctx.PrismActionBus;
  actionBus.setExecMode('fast', {silent:true});
  const banner = doc.getElementById('copilotFollowBar');
  const status = banner.querySelector('[data-follow-status]');
  const intent = (view, label, params) => ({protocol:'prism.ui_intent.v1', action_id:'test.action', view, label, params});
  const indicator = intent('indicators', '指标已创建', {indicator_id:'volume-breakout'});
  app._showMarketWorkspace = tab => { app._marketWorkspaceTab = tab; events.push(['show',tab]); };
  app._loadIndicators = async () => events.push(['indicators']);
  app._openIndicatorEditor = id => events.push(['editor',id]);
  app._openScanJob = async (id, label) => events.push(['scan',id,label]);
  app._syncScannerIndicators = id => events.push(['sync',id]);
  const target = {closest: selector => selector.startsWith('.main') ? target : null};
  listeners.pointerdown.forEach(listener => listener({target}));
  actionBus.handleIntent(indicator);
  assert.deepEqual(events, []);
  assert.match(status.textContent, /等待跟随/);
  now += 2500;
  [...timers.values()].find(timer => timer.delay === 2500).fn();
  await tick();
  assert.deepEqual(events, [['show','library'], ['indicators'], ['editor','volume-breakout']]);
  assert(doc.getElementById('indicatorPreview').classList.contains('agent-focus-pulse'));

  banner.querySelector('[data-follow-toggle]').onclick();
  assert.equal(actionBus.followEnabled, false);
  const scan = intent('screener', '候选池正在扫描', {job_id:'job-a', indicator_ids:['volume-breakout'], candidate_label:'机器人候选'});
  actionBus.handleIntent(scan);
  assert.match(status.textContent, /跟随已暂停/);
  assert.deepEqual(events.at(-1), ['prism_copilot_follow','0']);
  banner.querySelector('[data-follow-jump]').onclick();
  await tick();
  assert.deepEqual(events.slice(-4), [['show','screener'], ['scan','job-a','机器人候选'], ['indicators'], ['sync','volume-breakout']]);

  app._isCompactViewport = () => true;
  app.closeCopilot = () => events.push(['close-copilot']);
  app._selectStock = async ticker => {
    app._mode = 'market'; app._marketWorkspaceTab = 'quote'; app._currentTicker = ticker;
    events.push(['ticker', ticker, app._currentPeriod]);
  };
  app._applyIndicator = async id => events.push(['overlay',id]);
  app.convId = 'conv-a';
  app.msgs = [{role:'assistant', content:''}];
  const stream = {msgIdx:0, convId:app.convId, msgs:app.msgs};
  const frame = {
    agent:{engine:'prism-native', run_id:'run-a', seq:1, status:'running', event:'ui_intent'},
    ui:{ui_intent:intent('market', '<img src=x onerror=evil()>', {ticker:'600519', period:'1w', indicator_id:'volume-breakout'})},
  };
  assert(app._acceptNativeFrame(stream,frame));
  app._applyNativeFrame(stream,frame);
  assert(!app._acceptNativeFrame(stream,frame), 'replayed sequence must not dispatch twice');
  app.renderAll();
  const receipt = doc.getElementById('msgList').innerHTML;
  assert.match(receipt, /收起对话查看现场/);
  assert.doesNotMatch(receipt, /慢速回放/);
  assert.match(receipt, /&lt;img/);
  assert.doesNotMatch(receipt, /<img src=x/);
  assert(!events.some(item => item[0] === 'ticker'));
  const button = {dataset:{actionReceipt:'0'},closest:() => ({dataset:{messageIndex:'0'}})};
  await actionBus.openReceipt(button);
  assert.deepEqual(events.slice(-4), [['close-copilot'], ['ticker','600519','1w'], ['indicators'], ['overlay','volume-breakout']]);
}

async function dualModeGuidedCursorAndChangeManifest() {
  const storage = new Map(), clock = new Map(), modeButtons = {};
  const rippleNodes = new Set();
  const main = element(), railButton = element(), indicatorCard = element();
  indicatorCard.dataset.indicatorId = 'breakout';
  let now = 10000, nextTimer = 0, scrolled = false;
  let settingsClick;
  const settingsMarkup = fs.readFileSync('templates/partials/agent-settings.html', 'utf8');
  indicatorCard.scrollIntoView = () => { scrolled = true; };

  function place(node, left, top, width, height) {
    node.getBoundingClientRect = () => ({left, top, width, height, right:left + width, bottom:top + height});
  }

  const {app, ctx, doc, listeners} = env(context => {
    const document = context.document;
    const stage = document.getElementById('agentCursorStage');
    const cursor = document.getElementById('agentVirtualCursor');
    const toggle = document.getElementById('copilotExecModeToggle');
    const dialog = document.getElementById('copilotSettingsDialog');
    dialog.addEventListener = (type, handler) => { if (type === 'click') settingsClick = handler; };
    stage.hidden = true;
    stage.appendChild = node => {
      rippleNodes.add(node);
      node.remove = () => rippleNodes.delete(node);
      return node;
    };
    cursor.style.setProperty = (name, value) => { cursor.style[name] = value; };

    for (const [, mode] of settingsMarkup.matchAll(/<button\b[^>]*\bdata-exec-mode="(guided|fast)"[^>]*>/g)) {
      const button = element();
      button.dataset.execMode = mode;
      button.setAttribute('data-exec-mode', mode);
      button.closest = selector => selector === 'button' ? button : null;
      button.onclick = () => settingsClick({target: button, currentTarget: dialog});
      modeButtons[mode] = button;
    }
    toggle.querySelectorAll = () => Object.values(modeButtons);
    const targets = new Map([
      ['.main', main],
      ['.icon-rail-btn[data-workbench-view="indicators"]', railButton],
      ['.indicator-card[data-indicator-id="breakout"]', indicatorCard],
    ]);
    document.querySelector = selector => targets.get(selector) || null;
    document.querySelectorAll = selector => selector === '.indicator-card[data-indicator-id]' ? [indicatorCard] : [];
    place(main, 60, 0, 960, 900);
    place(document.getElementById('copilotShell'), 1020, 0, 420, 900);
    place(railButton, 8, 110, 40, 40);
    place(indicatorCard, 120, 245, 240, 80);
    place(document.getElementById('indicatorPreview'), 890, 190, 470, 450);
    context.innerWidth = 1440;
    context.innerHeight = 900;
    context.localStorage.getItem = key => storage.get(key) ?? null;
    context.localStorage.setItem = (key, value) => storage.set(key, value);
    context.Date = class extends Date { static now() { return now; } };
    context.setTimeout = (fn, delay = 0) => { clock.set(++nextTimer, {fn, at:now + delay}); return nextTimer; };
    context.clearTimeout = id => clock.delete(id);
  });

  async function advanceUntil(predicate, description) {
    await tick();
    for (let attempts = 0; !predicate() && attempts < 60; attempts++) {
      const next = [...clock].sort((a, b) => a[1].at - b[1].at)[0];
      assert(next, `No timer left while waiting for ${description}`);
      const [id, timer] = next;
      clock.delete(id);
      now = timer.at;
      timer.fn();
      await tick();
    }
    assert(predicate(), `Did not reach ${description}`);
  }

  ctx.PrismAgentSettings.configure({});
  const actionBus = ctx.PrismActionBus;
  const stage = doc.getElementById('agentCursorStage');
  const cursor = doc.getElementById('agentVirtualCursor');
  const cursorLabel = cursor.querySelector('[data-cursor-label]');
  const banner = doc.getElementById('copilotFollowBar');
  const status = banner.querySelector('[data-follow-status]');
  const quickMode = banner.querySelector('[data-follow-mode]');
  const jump = banner.querySelector('[data-follow-jump]');
  const hint = doc.getElementById('copilotExecModeHint');
  const controlling = () => actionBus.isControlling && main.classList.contains('is-agent-controlling') &&
    banner.classList.contains('is-controlling') && !stage.hidden;
  const released = () => !actionBus.isControlling && !main.classList.contains('is-agent-controlling') &&
    !banner.classList.contains('is-controlling') && stage.hidden;
  const intent = (action_id, view, label, params, change_kind, summary) => ({
    protocol:'prism.ui_intent.v1', action_id, view, label, params, change_kind, summary,
  });
  const indicator = intent('indicator.create', 'indicators', '新增指标',
    {indicator_id:'breakout', indicator_name:'定妖起爆'}, 'write',
    '写入指标库：定妖起爆 <img src=x onerror=evil()> · 适用范围：沪深主板');
  const scan = intent('screener.scan', 'screener', '候选池正在扫描',
    {job_id:'job-a', indicator_ids:['breakout'], candidate_label:'机器人候选'}, 'task', '周线 · 回溯 3 根 K 线');
  const reports = intent('workspace.navigate', 'reports', '切换到研报库', {tab:'reports'}, 'navigate', '切换工作区：研报库');
  const effects = [];
  app._showMarketWorkspace = tab => { app._marketWorkspaceTab = tab; effects.push(`view:${tab}`); };
  app._loadIndicators = async () => effects.push('indicators');
  app._openIndicatorEditor = id => effects.push(`editor:${id}`);
  app._syncScannerIndicators = id => effects.push(`scanner:${id}`);
  app._openScanJob = async id => effects.push(`job:${id}`);
  app.switchMode = mode => effects.push(`mode:${mode}`);
  app._setResearchLibraryTab = tab => effects.push(`tab:${tab}`);
  actionBus.setTimings({enterMs:11, moveMs:23, clickMs:37, dwellMs:47, finishHoldMs:59});

  assert.equal(actionBus.execMode, 'guided');
  assert.equal(modeButtons.guided.getAttribute('aria-pressed'), 'true');
  assert.equal(hint.textContent, '虚拟鼠标逐步演示每次点击');
  assert.equal(quickMode.textContent, '切为极速');
  modeButtons.fast.onclick();
  assert.equal(actionBus.execMode, 'fast');
  assert.equal(storage.get('prism_copilot_exec_mode'), 'fast');
  assert.equal(hint.textContent, '以完成任务为目标，文末汇总全部修改');
  assert.equal(modeButtons.fast.getAttribute('aria-pressed'), 'true');
  assert.equal(modeButtons.guided.getAttribute('aria-pressed'), 'false');
  assert(modeButtons.fast.classList.contains('active'));
  assert.equal(quickMode.textContent, '切为慢速演示');
  const restored = env(context => { context.localStorage.getItem = key => storage.get(key) ?? null; });
  assert.equal(restored.ctx.PrismActionBus.execMode, 'fast');
  modeButtons.guided.onclick();
  assert.equal(storage.get('prism_copilot_exec_mode'), 'guided');

  const guidedAt = now;
  place(doc.getElementById('copilotShell'), 1120, 0, 420, 900);
  actionBus.handleIntent(indicator);
  assert(controlling());
  assert.equal(cursor.style['--cursor-x'], '996px', 'the cursor starts at the resting drawer edge');
  place(doc.getElementById('copilotShell'), 1020, 0, 420, 900);
  await advanceUntil(() => /\(1\/3\).*指标实验室/.test(status.textContent), 'the indicator workspace step');
  assert.match(cursorLabel.textContent, /指标实验室/);
  assert.deepEqual(effects, []);
  await advanceUntil(() => [...rippleNodes].some(node => node.className === 'agent-click-ripple' ||
    node.classList.contains('agent-click-ripple')), 'a click ripple');
  assert(cursor.classList.contains('is-clicking'));
  assert(railButton.classList.contains('agent-step-target'));
  await advanceUntil(() => /\(2\/3\).*定妖起爆/.test(status.textContent), 'the new indicator card step');
  assert.match(cursorLabel.textContent, /定妖起爆/);
  assert.deepEqual(effects, ['view:library', 'indicators']);
  assert(scrolled);
  await advanceUntil(() => /\(3\/3\).*公式与参数面板/.test(status.textContent), 'the formula panel step');
  assert.deepEqual(effects, ['view:library', 'indicators', 'editor:breakout']);
  assert(parseFloat(cursor.style['--cursor-x']) <= 1020 - 24, 'the cursor stays left of the open drawer');
  assert(cursor.classList.contains('is-flipped-x'));
  await advanceUntil(() => /已完成/.test(cursorLabel.textContent), 'the completion callout');
  assert(controlling());
  assert(doc.getElementById('indicatorPreview').classList.contains('agent-focus-pulse'));
  await advanceUntil(released, 'the guided control state to clear');
  assert.equal(rippleNodes.size, 0);
  assert(now - guidedAt < 500, 'test timing overrides must control guided pacing');

  effects.length = 0;
  actionBus.handleIntent(indicator);
  actionBus.handleIntent(reports);
  assert(controlling());
  assert.deepEqual(effects, []);
  const switchedAt = now;
  modeButtons.fast.onclick();
  assert(released());
  await tick();
  assert.equal(now, switchedAt);
  assert.deepEqual(effects, ['view:library', 'indicators', 'editor:breakout', 'mode:reports', 'tab:reports']);

  assert.equal(actionBus.renderReceipts([]), '');
  const receipts = [indicator, scan, reports];
  const manifest = actionBus.renderReceipts(receipts);
  assert.match(manifest, /<section class="copilot-change-manifest"/);
  assert.match(manifest, /本轮自动执行与修改汇总/);
  assert.match(manifest, /共 3 步 · 含 1 项数据修改/);
  assert.match(manifest, /receipt-kind is-write">数据修改/);
  assert.match(manifest, /receipt-kind is-task">后台任务/);
  assert.match(manifest, /receipt-kind is-nav">视图跳转/);
  assert.match(manifest, /&lt;img src=x onerror=evil\(\)&gt;/);
  assert.doesNotMatch(manifest, /<img src=x/);
  assert.match(manifest, /onclick="PrismActionBus\.replayReceipts\(this\)">慢速回放 ▷/);
  const legacyManifest = actionBus.renderReceipts(receipts.map(({change_kind, summary, ...receipt}) => receipt));
  assert.match(legacyManifest, /共 3 步 · 含 1 项数据修改/);
  assert.match(legacyManifest, /receipt-kind is-task">后台任务/);
  assert.doesNotMatch(legacyManifest, /receipt-summary/);

  effects.length = 0;
  app.msgs = [{role:'assistant', content:'', _actionReceipts:receipts}];
  const replay = actionBus.replayReceipts({closest:() => ({dataset:{messageIndex:'0'}})});
  await advanceUntil(controlling, 'guided replay under the fast preference');
  assert.equal(actionBus.execMode, 'fast');
  assert.equal(storage.get('prism_copilot_exec_mode'), 'fast');
  await advanceUntil(() => effects.includes('tab:reports'), 'all replayed destinations');
  await advanceUntil(released, 'replay completion');
  await replay;
  assert.deepEqual(effects, ['view:library', 'indicators', 'editor:breakout', 'view:screener', 'indicators',
    'scanner:breakout', 'job:job-a', 'mode:reports', 'tab:reports']);

  effects.length = 0;
  quickMode.onclick();
  actionBus.handleIntent(indicator);
  assert(controlling());
  const manualTarget = {closest:selector => selector.startsWith('.main') ? main : null};
  for (const listener of listeners.pointermove || []) {
    listener({type:'pointermove', target:manualTarget, isTrusted:true, pointerType:'mouse', movementX:5, movementY:2});
  }
  assert(released());
  assert.match(status.textContent, /检测到手动操作，已暂停自动演示：新增指标/);
  assert.equal(jump.hidden, false);
  await tick();
  assert.deepEqual(effects, []);

  now += 2500;
  actionBus.handleIntent(reports);
  assert(controlling());
  banner.querySelector('[data-follow-toggle]').onclick();
  assert(released());
  assert.equal(actionBus.followEnabled, false);
  assert.equal(jump.hidden, false);
  await tick();
  assert.deepEqual(effects, []);
}

(async()=>{const cases=[scanTimeoutReadsHistoryWithoutResubmitting,delayedKlineLibraryResumesLatestChart,restoredConversationShowsItsResearchMethod,workflowPickerSurvivesBubblingClick,normalApiDeadlineAndCallerCancellation,sharedAgentSettingsSwitchLive,actualChartOrder,klineAnnotationsFollowViewport,klineResizeFollowsCanvasHeight,klineIdentityAndReverseResponses,lateIndicatorDoesNotApply,savedReportSelection,scanSelectionAndReconnect,capabilitySnapshotDoesNotReexecute,accountWatchlistAndFailure,watchlistCountFollowsConfirmedAccountData,prismLinksNavigateInPlace,confirmedWatchlistActivityIsPrivate,researchLedgerAndUntrustedData,researchReverseResponse,configuredModelSelection,copilotThreeStatesAndContextPerception,desktopSplitReclaimsAndRestoresChrome,copilotSuspendsDesktopSplitOnNarrowViewports,sidebarFollowsWorkspace,stockChartPrecedesResearchDeck,copilotHistoryClosesAndSyncsTrigger,copilotRestoresAccountConversationAcrossWorkbenches,retiredWorkspaceFallsBackToMarket,dragonTigerTabsRefreshCopilot,personaProposalHumanDecisionAndEscaping,marketOverviewCockpitAndJournalVaultRenderSafely,marketThermometerRendersZeroMissingAndStale,marketSensorsKeepLatestSelectionAndSurfaceCoverage,switchedConversationCoalescesFragmentedTableChunks,smartReportArchiveFromChat,followWorkbenchIntentsWithManualAndMobileControls,dualModeGuidedCursorAndChangeManifest];for(const test of cases)await test();console.log('frontend journeys ok: '+cases.length+' scenarios');})().catch(error=>{console.error(error);process.exitCode=1;});
