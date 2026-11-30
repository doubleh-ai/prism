/* ═══════════════════════════════════════
   Prism — Step-by-step Guided Tour (v0.12)
   Spotlight overlay + popup on target elements.
   ═══════════════════════════════════════ */
Object.assign(App, {

  _tourSteps: {
    market: [
      {sel:".icon-rail-btn[data-workbench-view='market']",title:"多维 K 线与筹码复盘",text:"支持 60分/日/周/月前复权切换、BOLL 与 VPOC 筹码峰支撑阻力、MACD/KDJ/RSI 联动副图，并自动为本人持仓标出成本与止损线。"},
      {sel:"#marketChainAnchor",title:"四层穿透式产业链与顺价锚",text:"融合财报 F10 主营构成与微笑曲线毛利水位、近 60 日上下游相关系数与 T-1 领先识别、大宗商品成本/顺价极性叠图，并支持一键穿透二阶隐性卡脖子环节与高频跟踪路标。"},
      {sel:"#marketIndicatorDock",title:"量价体检与胜率回测",text:"自动解算趋势均线、MACD/RSI 动能、筹码峰分位与 5 日均量特征，支持一句话快测历史 T+5 / T+10 胜率。",proTitle:"换手×量比四象限体检与胜率回测",proText:"自动结合实时换手率、量比、5日均量线站稳态与 60 日高低分位给出四象限与实战口诀诊断，支持一句话快测 T+5 / T+10 胜率并一键跳转全市场选股。"},
      {sel:".icon-rail-btn[data-workbench-view='screener']",gate:"quant_screener",title:"全市场量价换手选股舱",text:"支持「成交量在5日线之上 + 换手率>6% + 量比2.8~3.8」等实战战法一键配参，叠加真阳线防长上影、站上 MA20 与流通市值过滤，秒级扫描沪深京 A 股。"},
      {sel:".icon-rail-btn[data-workbench-view='trade']",gate:"exec_ticket,shadow_paper,holdings_ocr",title:"实盘算仓与 T+1 模拟舱",text:"按稳健风控算准 A 股合法手数与双创 ±2% 笼子保护价，生成同花顺/东方财富条件单配方，并在 T+1 影子模拟盘中对账真实税费净值。"},
      {sel:".icon-rail-btn[data-workbench-view='radar']",title:"全球风向雷达",text:"90 秒轮询财联社、新浪、东财及美联储/SEC 8-K 全球一手源，自动划分 T0/T1/T2 级别并联动跨市场实时价格印证。"},
      {sel:".icon-rail-btn[data-workbench-view='intel']",title:"圈内情报与微信秒传",text:"粘贴或从微信转发熟人圈策略观点，自动剥离群友昵称、提炼条件分支并核验盘口涨跌（支持匿名共享或 #私 仅自己可见）。"},
      {sel:"#copilotLauncher",title:"私人投研 Agent (⌘K)",text:"按 ⌘K 呼出伴随助理：严格按账号物理隔离，自动结合你的私人仓位底牌与圈内鲜活情报对号入座，并附反方证伪视角。"},
    ],
    screener: [
      {sel:"#marketScanQuickPresets",title:"实战口诀快选",text:"悬停任一按钮可查看具体量化条件，点击「严选启动」或「右侧防坑」即自动填好换手率、量比与均量线条件。"},
      {sel:"#marketScanExtraBox",title:"核心量价条件与 ? 悬浮提示",text:"保留最常用的均量线、换手率、量比与高低分位 4 项核心控件；鼠标移至任意 ? 图标即可悬浮查看实战阈值说明。"},
      {sel:"#marketScanAdvFold",title:"进阶防骗炮与指标叠加",text:"按需展开可勾选真阳线防冲高回落、站上 20 日生命线、涨跌幅与流通市值区间，或叠加 MACD/均线金叉指标。"},
      {sel:"#marketScanScopeFold",title:"股票池与信号回溯",text:"信号回溯（1=仅看最新，3~5=近几日触发）与最低成交额（10000万=1亿）等范围设置均收纳在此，标题栏实时显示摘要。"},
      {sel:"#marketScanStart",title:"秒级扫描与 Agent 精选",text:"启动扫描后实时输出换手、量比与四象限标签，完成后可点击「按画像优中选优」交由随行 Agent 二次把关。"},
    ],
    radar: [
      {sel:"#radarTopbarPill",title:"顶栏实时风向哨兵",text:"无论在哪个模块看盘，一旦出现 T0 顶层重磅或 T1 产业强催化，顶栏胶囊会第一时间变色提醒。"},
      {sel:"#radarSidebarInner",title:"重要性分级与全球一手源筛选",text:"按 T0 顶层重磅、T1 强催化、GLOBAL 全球一手源或命中自选池一键过滤噪音。"},
      {sel:".radar-warroom__top",title:"全球价格锚与早午报",text:"顶部实时展示离岸人民币、沪深300、恒科、纳指及核心大宗商品涨跌，每个交易日 08:45 与 12:45 自动汇总作战早午报。"},
      {sel:"#copilotLauncher",title:"一键交由私人 Agent 推演",text:"在任意事件剧本底部点击「交给随行 Agent 结合画像推演」，即可结合你当前的真实仓位给出应对纪律。"},
    ],
    intel: [
      {sel:".intel-composer-card",title:"零门槛粘贴与微信自动去噪",text:"直接粘贴群聊策略或调研线索（自动剥离微信转发人昵称与时间戳），系统自动拆解空仓/底仓/重仓应对分支并核验当前盘口冷热。"},
      {sel:"#intelWechatBtn",title:"微信原生转发与手机快捷指令秒传",text:"点击配置企业微信「微信插件」转发或复制专属 Webhook 绑定手机轻点背面快捷指令：默认按「圈内共享·匿名」入库，开头带 #私 自动存为仅自己可见。"},
      {sel:"#intelFilterTabs",title:"保鲜期自动淘汰与行情对账",text:"每条情报均带智能保鲜期，过期自动归档不污染 Agent 判断；随时可点击卡片上的「按最新行情对账」检验历史准度。"},
      {sel:"#copilotLauncher",title:"结合本人底牌对号入座",text:"点击任意情报卡片上的「结合我的仓位底牌推演」，私人 Agent 会按你保密的真实仓位成数直接给出贴身建议。"},
    ],
    reports: [
      {sel:".journal-kpi-grid",title:"跨资产判断胜率统计",text:"统一汇总你在 A 股个股与商品期货中登记的多空观点，按最新真实行情客观统计印证率。"},
      {sel:".journal-bias-banner",title:"画像联动诊断与深度复盘",text:"系统自动识别你的多空偏差倾向，可一键交由随行 Agent 生成阶段性复盘改进建议。"},
    ],
    trade: [
      {sel:".trade-nav-tabs",title:"三大实盘协同模块（按权限独立解锁）",text:"可在 A 股 T+1 影子模拟盘、以损定量条件单配方、同花顺/东财持仓截图识别之间一键切换。"},
      {sel:"#tradeTabMount",title:"零交易密码托管 · 本人确认执行",text:"系统自动处理 A 股 100/200 股手数、双创 ±2% 价格笼子、万 5 印花税与 T+1 隔日交收，支持一键复制或推送条件单配方到手机。"},
    ],
  },

  _tourIdx: 0,
  _tourMode: "",

  _startTour: function(mode) {
    var effMode = mode || ((this._mode === "market" && this._marketWorkspaceTab === "screener") ? "screener" : this._mode);
    var allowPro = !this.hasFeature || this.hasFeature("quant_screener");
    if (effMode === "screener" && !allowPro) effMode = "market";
    var rawSteps = (this._tourSteps[effMode] || []).filter(function(s) {
      return !s.gate || !App.hasFeature || App.hasFeature(s.gate);
    }).map(function(s) {
      if (allowPro && s.proTitle) return {sel: s.sel, title: s.proTitle, text: s.proText || s.text};
      return {sel: s.sel, title: s.title, text: s.text};
    });
    var steps = rawSteps.concat(
      [{sel:null, title:"导览完成", text:"点任意位置关闭指引。随时可在顶部 ? 按钮重看当前模块功能导览。"}]
    );
    if (steps.length <= 1) return;
    this._tourIdx = 0;
    this._tourMode = effMode;
    this._tourStepsActive = steps;
    // mark as seen
    var p = this._loadPrefs(); p.seenTour = p.seenTour || {};
    p.seenTour[this._tourMode] = true;
    this._savePrefs();
    this._renderTourStep();
  },

  _renderTourStep: function() {
    var step = this._tourStepsActive[this._tourIdx];
    if (!step) return this._closeTour();

    // Remove previous highlight
    this._closeTour(false);
    if (step.sel === "#marketChainAnchor" && this._setStockAsideTab) this._setStockAsideTab("chain");
    else if (step.sel === "#marketIndicatorDock" && this._setStockAsideTab) this._setStockAsideTab("quant");
    var target = step.sel ? document.querySelector(step.sel) : null;
    var overlay = document.createElement("div");
    overlay.id = "tourOverlay";
    overlay.className = "tour-overlay";
    overlay.onclick = function() { App._nextTourStep(); };

    var tip = document.createElement("div");
    tip.id = "tourTip"; tip.className = "tour-tip";
    tip.innerHTML = '<div class="tour-tip-hd"><b>' + esc(step.title) +
      '</b><span class="tour-tip-idx">' + (this._tourIdx + 1) + '/' +
      (this._tourStepsActive.length) + '</span></div>' +
      '<div class="tour-tip-body">' + esc(step.text) + '</div>' +
      '<div class="tour-tip-acts">' +
      (this._tourIdx > 0 ? '<button class="tour-btn" onclick="App._prevTourStep()">← 上一步</button>' : '') +
      '<button class="tour-btn tour-btn-next" onclick="App._nextTourStep()">' +
      (this._tourIdx < this._tourStepsActive.length - 1 ? '下一步 →' : '知道了') + '</button>' +
      '</div>';

    document.body.appendChild(tip);
    if (target) {
      // Spotlight: huge box-shadow outside the target
      target.classList.add("tour-spot");
    }
    overlay.style.display = "block";
    document.body.appendChild(overlay);

    // display:none has a zero-sized rect. Lay out invisibly before measuring,
    // then use the visible viewport (including zoom / an on-screen keyboard).
    tip.style.visibility = "hidden";
    tip.style.display = "flex";
    this._tourTarget = target;
    this._positionTourTip();
    tip.style.visibility = "visible";

    var self = this;
    this._tourReposition = function() {
      if (self._tourFrame) return;
      self._tourFrame = window.requestAnimationFrame(function() {
        self._tourFrame = null;
        self._positionTourTip();
      });
    };
    window.addEventListener("resize", this._tourReposition);
    // Capture nested workbench scrolling too, not just document scrolling.
    window.addEventListener("scroll", this._tourReposition, true);
    this._tourViewport = window.visualViewport;
    if (this._tourViewport) {
      this._tourViewport.addEventListener("resize", this._tourReposition);
      this._tourViewport.addEventListener("scroll", this._tourReposition);
    }
    if (window.ResizeObserver) {
      this._tourObserver = new window.ResizeObserver(this._tourReposition);
      this._tourObserver.observe(tip);
      if (target) this._tourObserver.observe(target);
    }
  },

  _positionTourTip: function() {
    var tip = document.getElementById("tourTip");
    if (!tip) return;
    var viewport = window.visualViewport;
    var x = viewport ? viewport.offsetLeft : 0;
    var y = viewport ? viewport.offsetTop : 0;
    var width = viewport ? viewport.width : document.documentElement.clientWidth;
    var height = viewport ? viewport.height : window.innerHeight;
    var margin = 12, gap = 10;
    tip.style.width = Math.max(0, Math.min(340, width - margin * 2)) + "px";
    tip.style.maxHeight = Math.max(0, height - margin * 2) + "px";
    var size = tip.getBoundingClientRect();
    var left = x + (width - size.width) / 2;
    var top = y + (height - size.height) / 2;
    var target = this._tourTarget;
    if (target && target.isConnected) {
      var rect = target.getBoundingClientRect();
      left = rect.left;
      top = rect.bottom + gap;
      if (top + size.height > y + height - margin) {
        top = rect.top - size.height - gap;
      }
    }
    tip.style.left = Math.max(x + margin, Math.min(left, x + width - size.width - margin)) + "px";
    tip.style.top = Math.max(y + margin, Math.min(top, y + height - size.height - margin)) + "px";
  },

  _nextTourStep: function() {
    if (this._tourIdx >= (this._tourStepsActive || []).length - 1) { this._closeTour(); return; }
    this._tourIdx++;
    this._renderTourStep();
  },

  _prevTourStep: function() {
    if (this._tourIdx <= 0) return;
    this._tourIdx--;
    this._renderTourStep();
  },

  _closeTour: function(persist) {
    if (this._tourReposition) {
      window.removeEventListener("resize", this._tourReposition);
      window.removeEventListener("scroll", this._tourReposition, true);
      if (this._tourViewport) {
        this._tourViewport.removeEventListener("resize", this._tourReposition);
        this._tourViewport.removeEventListener("scroll", this._tourReposition);
      }
    }
    if (this._tourFrame) window.cancelAnimationFrame(this._tourFrame);
    if (this._tourObserver) this._tourObserver.disconnect();
    this._tourReposition = this._tourViewport = this._tourObserver = this._tourTarget = this._tourFrame = null;
    var ov = document.getElementById("tourOverlay"); if (ov) ov.remove();
    var tp = document.getElementById("tourTip"); if (tp) tp.remove();
    var spots = document.querySelectorAll(".tour-spot");
    for (var i=0;i<spots.length;i++) spots[i].classList.remove("tour-spot");
  },

  /* ── Contextual Guided Tour wired to topbar ? and account menu ── */
  _toggleTour: function() {
    var p = this._loadPrefs();
    p.seenTour = {};
    this._savePrefs();
    var targetMode = this._tourSteps[this._mode] ? this._mode : "market";
    this._startTour(targetMode);
  },

});
