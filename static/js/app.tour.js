/* ═══════════════════════════════════════
   Prism — Step-by-step Guided Tour (v0.12)
   Spotlight overlay + popup on target elements.
   ═══════════════════════════════════════ */
Object.assign(App, {

  _tourSteps: {
    market: [
      {sel:".icon-rail-btn[data-workbench-view='market']",title:"多维 K 线与筹码复盘",text:"支持 60 分钟、日、周、月前复权 K 线与 BOLL。缩放图表时，VPOC 筹码峰、70% 价值区和区间高低点随可视窗口更新。MACD、KDJ、RSI 副图可平滑切换，图中也会标出本人持仓的成本与止损线。"},
      {sel:"#omniJumpBtn",title:"全域速查与秒跳 (/ 或 ⌘P)",text:"点击顶栏『速查 /』或按 /、⌘P，可跨市场搜索沪深北 A 股、自选股、80 个国内期货主力与 16 个全球外盘基准，也可直达七大工作区。"},
      {sel:"#marketEtfFlowsBox",title:"ETF 份额申赎与底背离观测",text:"回到市场全景，可核对核心 ETF 的份额申赎金额、单位净值和披露日期。价格回落、成交量偏低而份额持续净申购时会标出底背离。点击 ETF 卡片打开详情。"},
      {sel:"#marketThermometer",title:"市场情绪温度计",text:"在市场全景查看沪深京 A 股涨跌家数、涨跌停和炸板率。情绪温度综合上涨占比、涨跌停强弱、封板表现与收盘量能。"},
      {sel:"#marketValuationPercentiles, #marketRiskCalendar",title:"五年估值分位与防雷日历",text:"选择个股后，在核心估值查看 PE、PB 与股息率的五年历史分位，在下方防雷日历查看财报预约及改期、限售解禁、分红除权。"},
      {sel:"#marketChainAnchor",title:"四层穿透式产业链与顺价锚",text:"融合财报 F10 主营构成与微笑曲线毛利水位、近 60 日上下游相关系数与 T-1 领先识别、大宗商品成本/顺价极性叠图，并支持一键穿透二阶隐性卡脖子环节与高频跟踪路标。"},
      {sel:"#marketIndicatorDock",title:"量价体检与胜率回测",text:"自动解算趋势均线、MACD/RSI 动能、筹码峰分位与 5 日均量特征，支持一句话快测历史 T+5 / T+10 胜率。",proTitle:"换手×量比四象限体检与胜率回测",proText:"自动结合实时换手率、量比、5日均量线站稳态与 60 日高低分位给出四象限与实战口诀诊断，支持一句话快测 T+5 / T+10 胜率并一键跳转全市场选股。"},
      {sel:".icon-rail-btn[data-workbench-view='screener']",gate:"quant_screener",title:"全市场量价换手选股舱",text:"支持「成交量在5日线之上 + 换手率>6% + 量比2.8~3.8」等实战战法一键配参，叠加真阳线防长上影、站上 MA20 与流通市值过滤，秒级扫描沪深京 A 股。"},
      {sel:".icon-rail-btn[data-mode='lhb']",title:"盘后龙虎榜与期货主力席位榜",text:"每日收盘汇总沪深京异动股机构专用/北向/知名游资买五卖五席位与拉萨散户集中营预警，并联动上期/上期能源/郑商所前 20 主力多空持仓榜。"},
      {sel:".icon-rail-btn[data-workbench-view='radar']",title:"全球风向雷达",text:"持续汇总财联社、新浪、东财、美联储和 SEC 等快讯，多源近似快讯自动去重合并。在风向雷达点击「PWA 推送」可设置设备通知。"},
      {sel:".icon-rail-btn[data-workbench-view='intel']",title:"圈内情报与微信秒传",text:"粘贴或从微信转发熟人圈策略观点，自动剥离群友昵称、提炼条件分支并核验盘口涨跌（支持匿名共享或 #私 仅自己可见）。"},
      {sel:"#copilotLauncher, .copilot-hd, #railAgentBtn, #topbarAgentBtn",title:"跨模块随行 Agent (⌘K)",text:"点击底部浮岛或按 ⌘K 唤起 Agent。切换行情、期货或其他工作区时可继续同一会话。获批「多席位投研顾问团」权限的账号输入 @ 或点击「@ 席位」即可点名投委会与各专席，也可在模型下拉中自由切换「投研团队引擎」或「单模型直连」。在 Agent 设置中可选入口与演示速度，分开查看单模型请求与团队轮次。有月预算时可核对进行中、待核销与已预留金额。"},
    ],
    screener: [
      {sel:"#marketScanQuickPresets",title:"快捷选股预设",text:"悬停按钮可查看筛选条件。点击「央企高股息」会填入国务院国资委控股、股息率至少 3.5% 的条件。"},
      {sel:"#marketScanExtraBox",title:"核心量价条件与 ? 悬浮提示",text:"保留最常用的均量线、换手率、量比与高低分位 4 项核心控件；鼠标移至任意 ? 图标即可悬浮查看实战阈值说明。"},
      {sel:"#marketScanAdvFold",title:"进阶筛选与指标叠加",text:"展开后可设置实控人属性和最低股息率，也可按需要增加涨跌幅、流通市值或技术指标条件。"},
      {sel:"#marketScanScopeFold",title:"股票池与信号回溯",text:"信号回溯（1=仅看最新，3~5=近几日触发）与最低成交额（10000万=1亿）等范围设置均收纳在此，标题栏实时显示摘要。"},
      {sel:"#marketScanStart",title:"启动扫描与查看命中",text:"结果按所选条件展示技术信号、实控人类别或分红指标。完成后可点击「优中选优」，让随行 Agent 比较候选股。"},
    ],
    indicators: [
      {sel:"#indicatorInput",title:"生成量化指标",text:"输入中文条件或通达信、同花顺公式，也可让随行 Agent 代为编译并保存指标。"},
      {sel:".library-presets",title:"实战量价口诀模板",text:"一键套用严选启动、启动信号、行情加速或虚涨诱多等常用量价口诀，快速生成基准指标。"},
      {sel:"#indicatorList",title:"已保存指标库",text:"集中管理内置与自定义指标，点击任意条目即可打开参数面板修改阈值并保存。"},
      {sel:".indicator-editor",title:"参数调优与单股/全市场联动",text:"实时调整周期、阈值与绘线样式，保存后可直接用于个股 K 线回测或全市场条件选股叠加。"},
    ],
    radar: [
      {sel:"#radarTopbarPill",title:"顶栏实时风向哨兵",text:"无论在哪个模块看盘，一旦出现 T0 顶层重磅或 T1 产业强催化，顶栏胶囊会第一时间变色提醒。"},
      {sel:".radar-mobile-filters, #radarSidebarInner",title:"重要性分级与全球一手源筛选",text:"按 T0 顶层重磅、T1 强催化、GLOBAL 全球一手源或命中自选池一键过滤噪音。"},
      {sel:".radar-pwa-btn",title:"PWA 全端推送",text:"点击「PWA 推送」，开启本机通知并设置风向等级、自选、私人盯盘和简报。iPhone 或 iPad 需先添加到主屏幕并从那里打开。用设备列表中的「测试」核对通知。"},
      {sel:".radar-warroom__top",title:"24h 外盘资金锚与全球作战简报",text:"顶部实时展示离岸人民币、沪深300、恒科、纳指及 24h WTI油/布油/美黄金/伦铜涨跌（点击直跳外盘详情），每个交易日自动汇总早/午/晚作战简报。"},
      {sel:"#copilotLauncher, .copilot-hd, #railAgentBtn, #topbarAgentBtn",title:"一键交由随行 Agent 推演",text:"在事件剧本底部点击「交给随行 Agent 结合画像推演」，可结合当前真实仓位整理应对纪律。切换工作区后可从底部浮岛或按 ⌘K 继续同一会话，入口可在 Agent 设置中切换。"},
    ],
    intel: [
      {sel:".intel-composer-card",title:"零门槛粘贴与微信自动去噪",text:"直接粘贴群聊策略或调研线索（自动剥离微信转发人昵称与时间戳），系统自动拆解空仓/底仓/重仓应对分支并核验当前盘口冷热。"},
      {sel:"#intelWechatBtn",title:"微信原生转发与手机快捷指令秒传",text:"点击配置企业微信「微信插件」转发或复制专属 Webhook 绑定手机轻点背面快捷指令：默认按「圈内共享·匿名」入库，开头带 #私 自动存为仅自己可见。"},
      {sel:"#intelFilterTabs",title:"保鲜期自动淘汰与行情对账",text:"每条情报均带智能保鲜期，过期自动归档不污染 Agent 判断；随时可点击卡片上的「按最新行情对账」检验历史准度。"},
      {sel:"#copilotLauncher, .copilot-hd, #railAgentBtn, #topbarAgentBtn",title:"结合私人仓位推演",text:"点击情报卡片上的「结合我的仓位底牌推演」，可请随行 Agent 按真实仓位分析。点击底部浮岛或按 ⌘K 即可打开 Agent，在设置中配置仓位和研究偏好。"},
    ],
    reports: [
      {sel:".icon-rail-btn[data-workbench-view='reports']",title:"研报归档",text:"在 Agent 回答上点击「收藏研报」，即可在这里回看。符合归档条件的深度回答会在正文下方提示。随行 Agent 支持对已归档的研究与知识库做全文检索，也可用标的别名查询。"},
      {sel:".journal-kpi-grid",title:"跨资产判断胜率统计",text:"统一汇总你在 A 股个股与商品期货中登记的多空观点，按可核验收盘或最新行情客观统计印证率；缺原始采集时点的历史记录会单列「基线待核」且不计入胜率。"},
      {sel:".journal-bias-banner",title:"画像联动诊断与深度复盘",text:"系统自动识别你的多空偏差倾向，可一键交由随行 Agent 生成阶段性复盘改进建议。"},
    ],
    lhb: [
      {sel:".lhb-top-tabs",title:"A 股龙虎榜 × 期货主力持仓双榜合一",text:"一站式查看沪深北每日收盘异动公开龙虎榜，或一键切换至上期所/上期能源/郑商所前 20 名会员多空持仓龙虎榜。"},
      {sel:".lhb-hero",title:"盘后全市场主力资金一页总结",text:"自动统计当日上榜家数、龙虎榜总净额、机构专用席位净买入总额与抢筹榜首，也可切换历史披露日回溯。"},
      {sel:".lhb-filter-bar",title:"机构抢筹与散户集中营快速筛选",text:"支持按机构净买、资金净流入、净流出排雷或双创弹性筛选，并可实时搜索股票代码、简称或上榜原因。"},
      {sel:"#lhbSeatInspector",title:"买五 vs 卖五营业部席位穿透",text:"点击任意上榜股票即展示买方前五与卖方前五席位柱状拆解，自动识别机构专用、北向、知名游资及拉萨散户T0集中营，并可一键跳转 K 线。"},
    ],
  },

  _tourIdx: 0,
  _tourMode: "",

  _startTour: function(mode) {
    var effMode = mode || (this._mode === "market" ? (this._marketWorkspaceTab === "screener" ? "screener" : this._marketWorkspaceTab === "library" ? "indicators" : "market") : this._mode);
    if (!this._tourSteps[effMode]) effMode = "market";
    var allowPro = !this.hasFeature || this.hasFeature("quant_screener");
    if (effMode === "screener" && !allowPro) effMode = "market";
    if (effMode === "indicators" && this.hasFeature && !this.hasFeature("indicator_lab")) effMode = "market";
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

  _findVisibleTourTarget: function(sel) {
    if (!sel) return null;
    var rendered = null;
    for (var el of document.querySelectorAll(sel)) {
      if (el.hidden) continue;
      if (typeof el.getClientRects !== 'function') return el;
      var rect = el.getClientRects()[0];
      if (!rect) continue;
      if (!rendered) rendered = el;
      if (rect.right > 0 && rect.bottom > 0 && rect.left < window.innerWidth && rect.top < window.innerHeight) return el;
    }
    return rendered || document.querySelector(sel);
  },

  _renderTourStep: function() {
    var step = this._tourStepsActive[this._tourIdx];
    if (!step) return this._closeTour();

    // Remove previous highlight
    this._closeTour(false);
    if (step.sel === "#marketChainAnchor" && this._setStockAsideTab) this._setStockAsideTab("chain");
    else if (step.sel === "#marketIndicatorDock" && this._setStockAsideTab) this._setStockAsideTab("quant");
    else if (step.sel && /#marketValuationPercentiles|#marketRiskCalendar/.test(step.sel) && this._setStockAsideTab) {
      this._setStockAsideTab("valuation");
    }
    var target = this._findVisibleTourTarget(step.sel);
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
      (this._tourIdx < this._tourStepsActive.length - 1 ? '<button type="button" class="tour-btn" onclick="App._closeTour()">跳过</button>' : '') +
      (this._tourIdx > 0 ? '<button type="button" class="tour-btn" onclick="App._prevTourStep()">← 上一步</button>' : '') +
      '<button type="button" class="tour-btn tour-btn-next" onclick="App._nextTourStep()">' +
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
    this._startTour();
  },

});
