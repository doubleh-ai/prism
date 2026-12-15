/* Prism - full-market indicator screener workspace */
Object.assign(App, {

  _marketWorkspaceTab: "quote",
  _scanJobId: null,
  _scanPollTimer: null,
  _scanParamValues: {},
  _scanWorkbenchWired: false,

  _initMarketWorkbench: function() {
    if (!this._scanWorkbenchWired) {
      this._scanWorkbenchWired = true;
      var self = this;
      var config = document.querySelector(".market-scan-config");
      if (config) {
        config.addEventListener("input", function(ev) {
          var key = ev.target.getAttribute("data-scan-param");
          if (key) self._updateScanParam(key, ev.target.value);
        });
        config.addEventListener("change", function(ev) {
          if (ev.target.id === "marketScanOwnership") self._syncScanExtraLogic();
          if (ev.target.matches('input[name="scanMarket"],input[name="scanBoard"],#marketScanExcludeST,#marketScanOwnership')) {
            self._refreshUniverseSummary();
          }
        });
        config.addEventListener("click", function(ev) {
          var quick = ev.target.closest("button[data-scan-param][data-param-set]");
          if (!quick) return;
          ev.preventDefault();
          self._updateScanParam(quick.getAttribute("data-scan-param"), quick.getAttribute("data-param-set"));
        });
      }
    }
    this._showMarketWorkspace(this._marketWorkspaceTab || "quote");
  },

  _showMarketWorkspace: function(tab) {
    tab = ["quote", "screener", "library"].indexOf(tab) >= 0 ? tab : "quote";
    if (tab === "screener" && this.hasFeature && !this.hasFeature("quant_screener")) tab = "quote";
    if (tab === "library" && this.hasFeature && !this.hasFeature("indicator_lab")) tab = "quote";
    if (this._mode !== "market") {
      this.switchMode("market");
    }
    this._marketWorkspaceTab = tab;
    var shell = typeof document !== "undefined" && document.getElementById ? document.getElementById("appShell") : null;
    if (shell && shell.setAttribute) shell.setAttribute("data-market-subview", tab);
    if (this._syncContextSidebar) this._syncContextSidebar();
    var tabs = document.querySelectorAll("[data-market-tab]");
    for (var i = 0; i < tabs.length; i++) {
      var active = tabs[i].getAttribute("data-market-tab") === tab;
      tabs[i].classList.toggle("active", active);
      tabs[i].setAttribute("aria-selected", active ? "true" : "false");
    }
    var views = document.querySelectorAll("[data-market-view]");
    for (var j = 0; j < views.length; j++) {
      views[j].classList.toggle("active", views[j].getAttribute("data-market-view") === tab);
    }
    var load;
    if (tab === "library") {
      load = this._loadIndicators();
    } else if (tab === "screener") {
      this._syncScannerIndicators();
      this._refreshUniverseSummary();
      this._loadRecentScans();
    }
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
    this._closeMobileSidebar();
    return load;
  },

  _setScanSegment: function(kind, value) {
    var id = kind === "period" ? "marketScanPeriod" : "marketScanScope";
    var hidden = document.getElementById(id);
    if (hidden) hidden.value = value;
    var wrap = document.querySelector('[data-scan-segment="' + kind + '"]');
    if (wrap) {
      var buttons = wrap.querySelectorAll("button[data-value]");
      for (var i = 0; i < buttons.length; i++) {
        var active = buttons[i].getAttribute("data-value") === value;
        buttons[i].classList.toggle("active", active);
        buttons[i].setAttribute("aria-pressed", active ? "true" : "false");
      }
    }
    if (kind === "scope") this._refreshUniverseSummary();
    this._syncScanExtraLogic();
  },

  _syncScannerIndicators: function(preferredId) {
    var select = document.getElementById("marketScanIndicator");
    if (!select) return;
    var current = preferredId || select.value || "";
    var options = [];
    var freeId = "";
    for (var i = 0; i < this._indicators.length; i++) {
      var item = this._indicators[i];
      var isFree = String(item.name || "").indexOf("量价换手自由筛选") === 0;
      if (isFree && !freeId) freeId = item.id;
      var label = isFree ? "不叠加技术指标" : (item.name + (item.kind === "signal" ? " · 信号" : " · 数值"));
      options.push('<option value="' + escAttr(item.id) + '">' + esc(label) + "</option>");
    }
    select.innerHTML = options.join("");
    if (!this._indicators.length) {
      select.innerHTML = '<option value="">请先创建指标</option>';
      this._renderScannerParams(null);
      return;
    }
    var exists = false;
    for (var j = 0; j < this._indicators.length; j++) if (this._indicators[j].id === current) exists = true;
    select.value = exists ? current : (freeId || this._indicators[0].id);
    if (preferredId && preferredId !== freeId) {
      var advFold = document.getElementById("marketScanAdvFold");
      if (advFold) advFold.open = true;
    }
    this._selectScannerIndicator(select.value);
  },

  _selectScannerIndicator: function(id) {
    var indicator = this._findIndicator(id);
    if (!indicator) return;
    var plan = indicator.plan || {};
    var lookback = document.getElementById("marketScanLookback");
    var win = document.getElementById("marketScanWindow");
    var turnover = document.getElementById("marketScanTurnover");
    var maxResults = document.getElementById("marketScanMaxResults");
    if (lookback) lookback.value = plan.lookback || 120;
    if (win) win.value = plan.trigger_window || 5;
    if (turnover) turnover.value = Math.round(Number(plan.min_turnover || 0) / 10000);
    if (maxResults) maxResults.value = plan.max_results || 100;
    this._setScanSegment("scope", plan.universe === "watchlist" ? "watchlist" : "market");
    this._setScanSegment("period", plan.period || "1d");
    this._setScanChecks('input[name="scanMarket"]', plan.markets || ["SH", "SZ", "BJ"]);
    this._setScanChecks('input[name="scanBoard"]', plan.boards || ["main", "gem", "star", "bse"]);
    var exclude = document.getElementById("marketScanExcludeST");
    if (exclude) exclude.checked = plan.exclude_st !== false;
    this._renderScannerParams(indicator);
    var hint = document.getElementById("marketScanResultHint");
    if (hint) hint.textContent = indicator.kind === "signal" ? "结果按信号强度与触发时间排序" : "数值指标将按最新值进行全市场排名";
    this._syncScanExtraLogic();
    this._refreshUniverseSummary();
  },

  _setScanChecks: function(selector, values) {
    var wanted = {};
    for (var i = 0; i < values.length; i++) wanted[String(values[i])] = true;
    var boxes = document.querySelectorAll(selector);
    for (var j = 0; j < boxes.length; j++) boxes[j].checked = !!wanted[boxes[j].value];
  },

  _renderScannerParams: function(indicator) {
    var wrap = document.getElementById("marketScanParams");
    if (!wrap) return;
    this._scanParamValues = {};
    if (!indicator) {
      wrap.innerHTML = '<div class="market-scan-param-empty">暂无可配置参数</div>';
      return;
    }
    var items = this._indicatorParamItems(indicator.params || {});
    var html = '<div class="market-field"><span>本次扫描综合逻辑</span><div class="market-scan-logic" data-scan-logic></div></div>';
    if (!items.length) {
      wrap.innerHTML = html;
      var emptyLogic = wrap.querySelector("[data-scan-logic]");
      if (emptyLogic) emptyLogic.textContent = this._scannerLogicText(indicator);
      return;
    }
    html += '<div class="market-field"><span>核心指标参数</span><div class="market-scan-param-list">';
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      var value = item.value == null ? 0 : item.value;
      this._scanParamValues[item.key] = value;
    }
    html += this._indicatorParamBlocks(items, "data-scan-param");
    wrap.innerHTML = html + "</div></div>";
    var logic = wrap.querySelector("[data-scan-logic]");
    if (logic) logic.textContent = this._scannerLogicText(indicator);
  },

  _readOptFloat: function(id) {
    var el = document.getElementById(id);
    if (!el) return null;
    var raw = String(el.value == null ? "" : el.value).trim();
    if (raw === "") return null;
    var n = Number(raw);
    return isNaN(n) ? null : n;
  },

  _scanOwnershipScope: function() {
    return (document.getElementById("marketScanOwnership") || {}).value || "any";
  },

  _scanOwnershipFilterParts: function() {
    var parts = [];
    var ownership = document.getElementById("marketScanOwnership");
    if (ownership && this._scanOwnershipScope() !== "any") {
      parts.push(ownership.options[ownership.selectedIndex].textContent);
    }
    var minYield = this._readOptFloat("marketScanMinDivYield");
    if (minYield > 0) parts.push("股息率 ≥ " + minYield + "%");
    return parts;
  },

  _extraScanFilterParts: function() {
    var parts = this._scanOwnershipFilterParts();
    var volAbove = (document.getElementById("marketScanVolAboveMa") || {}).checked;
    var mavolWin = Number((document.getElementById("marketScanMavolWin") || {}).value || 5);
    if (volAbove) parts.push("成交量在 " + mavolWin + " 日均量线之上");
    if ((document.getElementById("marketScanRequireYang") || {}).checked) parts.push("收真阳线且防长上影");
    if ((document.getElementById("marketScanRequireMa20") || {}).checked) parts.push("股价站上 MA20");
    var minTr = this._readOptFloat("marketScanMinTurnoverRate");
    var maxTr = this._readOptFloat("marketScanMaxTurnoverRate");
    if (minTr != null && maxTr != null) parts.push("换手率 " + minTr + "%~" + maxTr + "%");
    else if (minTr != null) parts.push("换手率 ≥ " + minTr + "%");
    else if (maxTr != null) parts.push("换手率 ≤ " + maxTr + "%");
    var minVr = this._readOptFloat("marketScanMinVolRatio");
    var maxVr = this._readOptFloat("marketScanMaxVolRatio");
    if (minVr != null && maxVr != null) parts.push("量比 " + minVr + "~" + maxVr);
    else if (minVr != null) parts.push("量比 ≥ " + minVr);
    else if (maxVr != null) parts.push("量比 ≤ " + maxVr);
    var minChg = this._readOptFloat("marketScanMinChangePct");
    var maxChg = this._readOptFloat("marketScanMaxChangePct");
    if (minChg != null && maxChg != null) parts.push("当日涨幅 " + minChg + "%~" + maxChg + "%");
    else if (minChg != null) parts.push("当日涨幅 ≥ " + minChg + "%");
    else if (maxChg != null) parts.push("当日涨幅 ≤ " + maxChg + "%");
    var minFc = this._readOptFloat("marketScanMinFloatMcap");
    var maxFc = this._readOptFloat("marketScanMaxFloatMcap");
    if (minFc != null && maxFc != null) parts.push("流通市值 " + minFc + "~" + maxFc + "亿");
    else if (minFc != null) parts.push("流通市值 ≥ " + minFc + "亿");
    else if (maxFc != null) parts.push("流通市值 ≤ " + maxFc + "亿");
    var pzone = (document.getElementById("marketScanPosZone") || {}).value || "any";
    if (pzone === "low") parts.push("60日低位(≤38%分位)");
    else if (pzone === "mid") parts.push("60日中位(38%~68%分位)");
    else if (pzone === "high") parts.push("60日高位(≥68%分位)");
    return parts;
  },

  _scannerLogicText: function(indicator) {
    var isFreeBase = indicator && String(indicator.name || "").indexOf("量价换手自由筛选") === 0;
    var ui = this._indicatorUi(indicator);
    var template = ui.logic_template || (indicator && indicator.description) || "调整参数后，扫描逻辑会同步更新";
    var values = this._scanParamValues || {};
    var baseTxt = String(template).replace(/\{([a-zA-Z0-9_]+)\}/g, function(match, key) {
      return values[key] == null ? match : String(values[key]);
    });
    var extras = this._extraScanFilterParts();
    var winBars = Number((document.getElementById("marketScanWindow") || {}).value || 5);
    var minAmtWan = Number((document.getElementById("marketScanTurnover") || {}).value || 0);
    var tail = "（回溯近 " + winBars + " 根K线" + (winBars === 1 ? "·仅看最新" : "") +
      (minAmtWan > 0 ? ("，最低成交额 " + (minAmtWan >= 10000 ? ((minAmtWan / 10000) + "亿") : (minAmtWan + "万"))) : "") + "）";
    if (isFreeBase) {
      if (!extras.length) return "请设置筛选条件，或选择上方快捷预设";
      return "同时满足：" + extras.join(" + ") + (extras.length === this._scanOwnershipFilterParts().length && minAmtWan === 0 ? "" : tail);
    }
    return baseTxt + (extras.length ? ("；并叠加过滤：" + extras.join(" + ")) : "") + tail;
  },

  _syncScanExtraLogic: function() {
    var wrap = document.getElementById("marketScanParams");
    var logic = (wrap || document).querySelector("[data-scan-logic]");
    var selectedIndicator = this._findIndicator((document.getElementById("marketScanIndicator") || {}).value);
    var fullText = selectedIndicator ? this._scannerLogicText(selectedIndicator) : "";
    if (logic && selectedIndicator) logic.textContent = fullText;
    var activeBar = document.getElementById("marketScanActiveSummary");
    if (activeBar && fullText) activeBar.textContent = fullText;

    // Update collapsible accordion summary badges
    var advSum = document.getElementById("scanAdvSummary");
    if (advSum) {
      var advBits = this._scanOwnershipFilterParts();
      if ((document.getElementById("marketScanRequireYang") || {}).checked) advBits.push("真阳线");
      if ((document.getElementById("marketScanRequireMa20") || {}).checked) advBits.push("站上MA20");
      if (this._readOptFloat("marketScanMinChangePct") != null || this._readOptFloat("marketScanMaxChangePct") != null) advBits.push("限涨跌");
      if (this._readOptFloat("marketScanMinFloatMcap") != null || this._readOptFloat("marketScanMaxFloatMcap") != null) advBits.push("限市值");
      var isFree = selectedIndicator && String(selectedIndicator.name || "").indexOf("量价换手自由筛选") === 0;
      if (selectedIndicator && !isFree) advBits.push(selectedIndicator.name.slice(0, 10));
      advSum.textContent = advBits.length ? advBits.join(" · ") : "默认未启用";
      advSum.classList.toggle("is-on", advBits.length > 0);
    }

    var scopeSum = document.getElementById("scanScopeSummary");
    if (scopeSum) {
      var sc = (document.getElementById("marketScanScope") || {}).value === "watchlist" ? "自选池" : "全部A股";
      var pdMap = {"1d": "日线", "1w": "周线", "1m": "月线"};
      var pd = pdMap[(document.getElementById("marketScanPeriod") || {}).value || "1d"] || "日线";
      var wb = Number((document.getElementById("marketScanWindow") || {}).value || 5);
      var amt = Number((document.getElementById("marketScanTurnover") || {}).value || 0);
      var sb = [sc, pd, wb === 1 ? "仅最新" : ("回溯" + wb + "根")];
      if (amt > 0) sb.push("≥" + (amt >= 10000 ? ((amt / 10000) + "亿") : (amt + "万")));
      scopeSum.textContent = sb.join(" · ");
    }
  },

  _setScanPosZone: function(zone) {
    zone = ["any", "low", "mid", "high"].indexOf(zone) >= 0 ? zone : "any";
    var hidden = document.getElementById("marketScanPosZone");
    if (hidden) hidden.value = zone;
    var wrap = document.querySelector('[data-scan-segment="pos"]');
    if (wrap) {
      var btns = wrap.querySelectorAll("button[data-value]");
      for (var i = 0; i < btns.length; i++) {
        btns[i].classList.toggle("active", btns[i].getAttribute("data-value") === zone);
      }
    }
    this._syncScanExtraLogic();
  },

  _setScanRangeQuick: function(kind, minVal, maxVal) {
    var map = {
      tr: ["marketScanMinTurnoverRate", "marketScanMaxTurnoverRate"],
      vr: ["marketScanMinVolRatio", "marketScanMaxVolRatio"],
      chg: ["marketScanMinChangePct", "marketScanMaxChangePct"],
      fcap: ["marketScanMinFloatMcap", "marketScanMaxFloatMcap"]
    };
    var pair = map[kind];
    if (!pair) return;
    var a = document.getElementById(pair[0]), b = document.getElementById(pair[1]);
    if (a) a.value = minVal === "" || minVal == null ? "" : String(minVal);
    if (b) b.value = maxVal === "" || maxVal == null ? "" : String(maxVal);
    this._syncScanExtraLogic();
  },

  _setScanFieldVal: function(id, val) {
    var el = document.getElementById(id);
    if (el) el.value = String(val);
    this._syncScanExtraLogic();
  },

  _applyScanQuickPreset: async function(presetKey) {
    if (!this._indicators || !this._indicators.length) {
      await this._loadIndicators();
    }
    var setChk = function(id, on) { var el = document.getElementById(id); if (el) el.checked = !!on; };
    var setVal = function(id, v) { var el = document.getElementById(id); if (el) el.value = v == null ? "" : String(v); };
    var previousOwnership = this._scanOwnershipScope();

    // Reset extra filters first
    setChk("marketScanVolAboveMa", false);
    setVal("marketScanMavolWin", 5);
    setChk("marketScanRequireYang", false);
    setChk("marketScanRequireMa20", false);
    this._setScanRangeQuick("tr", "", "");
    this._setScanRangeQuick("vr", "", "");
    this._setScanRangeQuick("chg", "", "");
    this._setScanRangeQuick("fcap", "", "");
    setVal("marketScanOwnership", "any");
    setVal("marketScanMinDivYield", "");
    this._setScanPosZone("any");

    var pBtns = document.querySelectorAll("#marketScanQuickPresets button[data-preset]");
    for (var pi = 0; pi < pBtns.length; pi++) {
      pBtns[pi].classList.toggle("active", pBtns[pi].getAttribute("data-preset") === presetKey);
    }
    if (presetKey === "clear") {
      this._syncScanExtraLogic();
      if (previousOwnership !== "any") this._refreshUniverseSummary();
      this._toast("已重置过滤条件");
      return;
    }

    // Prefer the free-combination base indicator so presets run exact filter combinations cleanly
    var freeInd = null;
    for (var i = 0; i < (this._indicators || []).length; i++) {
      if (String(this._indicators[i].name || "").indexOf("量价换手自由筛选") === 0) {
        freeInd = this._indicators[i];
        break;
      }
    }
    var select = document.getElementById("marketScanIndicator");
    if (freeInd && select && select.value !== freeInd.id) {
      select.value = freeInd.id;
      this._selectScannerIndicator(freeInd.id);
    }

    if (presetKey === "sasac_dividend") {
      setVal("marketScanOwnership", "central_sasac");
      setVal("marketScanMinDivYield", 3.5);
      setVal("marketScanWindow", 1);
      setVal("marketScanTurnover", 0);
      var advFold = document.getElementById("marketScanAdvFold");
      if (advFold) advFold.open = true;
    } else if (presetKey === "strict_launch") {
      setChk("marketScanVolAboveMa", true);
      setVal("marketScanMavolWin", 5);
      this._setScanRangeQuick("tr", 6, "");
      this._setScanRangeQuick("vr", 2.8, 3.8);
      setVal("marketScanWindow", 1);
      this._toast("已填入：成交量在5日线之上 + 换手≥6% + 量比2.8~3.8（仅抓最新）");
    } else if (presetKey === "strict_bull") {
      setChk("marketScanVolAboveMa", true);
      setVal("marketScanMavolWin", 5);
      setChk("marketScanRequireYang", true);
      setChk("marketScanRequireMa20", true);
      this._setScanRangeQuick("tr", 6, 20);
      this._setScanRangeQuick("vr", 2.8, 3.8);
      this._setScanRangeQuick("chg", 1, 8.5);
      this._setScanRangeQuick("fcap", 25, "");
      setVal("marketScanWindow", 1);
      this._toast("已填入右侧防坑严选：量上5日线 + 换手6~20% + 量比2.8~3.8 + 真阳线站上MA20");
    } else if (presetKey === "std_launch") {
      setChk("marketScanVolAboveMa", true);
      setVal("marketScanMavolWin", 5);
      this._setScanRangeQuick("tr", 5, "");
      this._setScanRangeQuick("vr", 2, 3);
      setVal("marketScanWindow", 1);
      this._toast("已填入口诀一：换手>5% + 量比2~3（启动信号）");
    } else if (presetKey === "accelerate") {
      setChk("marketScanVolAboveMa", true);
      setVal("marketScanMavolWin", 5);
      this._setScanRangeQuick("tr", 5, 10);
      this._setScanRangeQuick("vr", 3, 5);
      setVal("marketScanWindow", 1);
      this._toast("已填入口诀二：换手5%~10% + 量比3~5（行情加速）");
    } else if (presetKey === "surge_low") {
      setChk("marketScanVolAboveMa", true);
      this._setScanRangeQuick("tr", 10, "");
      this._setScanRangeQuick("vr", 5, "");
      this._setScanPosZone("low");
      setVal("marketScanWindow", 1);
      this._toast("已填入：低位 + 换手>10% + 量比>5（低位巨量吸筹）");
    } else if (presetKey === "trap_high") {
      this._setScanRangeQuick("tr", 5, "");
      this._setScanRangeQuick("vr", "", 2);
      this._setScanPosZone("high");
      setVal("marketScanWindow", 1);
      this._toast("已填入：高位 + 换手>5% + 量比<2（虚涨诱多排查）");
    } else if (presetKey === "mavol5") {
      setChk("marketScanVolAboveMa", true);
      setVal("marketScanMavolWin", 5);
      setVal("marketScanWindow", 1);
      this._toast("已填入：成交量在5日均量线之上");
    }
    this._syncScanExtraLogic();
    if (presetKey === "sasac_dividend" || previousOwnership !== "any") this._refreshUniverseSummary();
  },

  _updateScanParam: function(key, value) {
    var number = Number(value);
    this._scanParamValues[key] = isNaN(number) ? value : number;
    var wrap = document.getElementById("marketScanParams");
    var inputs = (wrap || document).querySelectorAll('input[data-scan-param="' + key.replace(/"/g, '\\"') + '"]');
    for (var i = 0; i < inputs.length; i++) {
      if (document.activeElement !== inputs[i]) inputs[i].value = this._scanParamValues[key];
    }
    var quick = (wrap || document).querySelectorAll('button[data-scan-param="' + key.replace(/"/g, '\\"') + '"][data-param-set]');
    for (var q = 0; q < quick.length; q++) {
      var active = Number(quick[q].getAttribute("data-param-set")) === Number(this._scanParamValues[key]);
      quick[q].classList.toggle("active", active);
      quick[q].setAttribute("aria-pressed", active ? "true" : "false");
    }
    var label = (wrap || document).querySelector('[data-param-display="' + key.replace(/"/g, '\\"') + '"]');
    if (label) {
      var unit = "";
      var selected = this._findIndicator((document.getElementById("marketScanIndicator") || {}).value);
      var items = selected ? this._indicatorParamItems(selected.params || {}) : [];
      for (var j = 0; j < items.length; j++) if (items[j].key === key) unit = items[j].unit || "";
      label.textContent = String(this._scanParamValues[key]) + unit;
    }
    var logic = (wrap || document).querySelector("[data-scan-logic]");
    var selectedIndicator = this._findIndicator((document.getElementById("marketScanIndicator") || {}).value);
    if (logic && selectedIndicator) logic.textContent = this._scannerLogicText(selectedIndicator);
  },

  _scanValues: function(selector) {
    var values = [];
    var boxes = document.querySelectorAll(selector);
    for (var i = 0; i < boxes.length; i++) if (boxes[i].checked) values.push(boxes[i].value);
    return values;
  },

  _refreshUniverseSummary: async function() {
    if (this._mode !== "market" || this._marketWorkspaceTab !== "screener") return;
    var meta = document.getElementById("marketUniverseMeta");
    if (!meta) return;
    clearTimeout(this._scanUniverseTimer);
    var sequence = this._scanUniverseSeq = (this._scanUniverseSeq || 0) + 1;
    var scope = (document.getElementById("marketScanScope") || {}).value || "market";
    if (scope === "watchlist") {
      meta.textContent = "本次将扫描 " + (this._watchlist || []).length + " 只自选股";
      return;
    }
    var markets = this._scanValues('input[name="scanMarket"]');
    var boards = this._scanValues('input[name="scanBoard"]');
    if (!markets.length || !boards.length) {
      meta.textContent = "请至少选择一个市场和一个板块";
      return;
    }
    var ownership = this._scanOwnershipScope();
    var excludeST = (document.getElementById("marketScanExcludeST") || {}).checked !== false;
    meta.textContent = "正在计算股票池...";
    var self = this;
    this._scanUniverseTimer = setTimeout(async function() {
      try {
        var url = "/api/indicators/universe/summary?markets=" + encodeURIComponent(markets.join(",")) +
          "&boards=" + encodeURIComponent(boards.join(",")) + "&exclude_st=" + excludeST +
          "&ownership_filter=" + encodeURIComponent(ownership);
        var r = await self.api(url);
        var data = r.ok ? await r.json() : null;
        if (sequence !== self._scanUniverseSeq) return;
        meta.textContent = !data ? "股票池读取失败" : ownership === "any" ?
          ("覆盖 " + data.selected + " / " + data.total + " 只 A 股，后台分批扫描") :
          ("候选池 " + data.selected + " 只，扫描时核验实控人披露");
      } catch (e) {
        if (sequence === self._scanUniverseSeq) meta.textContent = "股票池读取失败";
      }
    }, 220);
  },

  _scanPayload: function() {
    var scope = (document.getElementById("marketScanScope") || {}).value || "market";
    var selected = this._findIndicator((document.getElementById("marketScanIndicator") || {}).value) || {};
    var preferredSort = (selected.plan || {}).score;
    var validSort = ["recent_signal", "latest_value"].indexOf(preferredSort) >= 0;
    var preferredDirection = (selected.plan || {}).direction;
    var names = {};
    var tickers = [];
    if (scope === "watchlist") {
      for (var i = 0; i < (this._watchlist || []).length; i++) {
        tickers.push(this._watchlist[i].ticker);
        names[this._watchlist[i].ticker] = this._watchlist[i].name || this._watchlist[i].ticker;
      }
    }
    return {
      scope: scope,
      tickers: tickers,
      ticker_names: names,
      period: (document.getElementById("marketScanPeriod") || {}).value || "1d",
      lookback: Number((document.getElementById("marketScanLookback") || {}).value || 120),
      trigger_window: Number((document.getElementById("marketScanWindow") || {}).value || 5),
      params: Object.assign({}, this._scanParamValues),
      markets: this._scanValues('input[name="scanMarket"]'),
      boards: this._scanValues('input[name="scanBoard"]'),
      exclude_st: (document.getElementById("marketScanExcludeST") || {}).checked !== false,
      ownership_filter: this._scanOwnershipScope(),
      min_dividend_yield: this._readOptFloat("marketScanMinDivYield"),
      min_turnover: Number((document.getElementById("marketScanTurnover") || {}).value || 0) * 10000,
      require_vol_above_mavol: !!(document.getElementById("marketScanVolAboveMa") || {}).checked,
      mavol_window: Number((document.getElementById("marketScanMavolWin") || {}).value || 5),
      require_yang_candle: !!(document.getElementById("marketScanRequireYang") || {}).checked,
      require_above_ma20: !!(document.getElementById("marketScanRequireMa20") || {}).checked,
      min_turnover_rate: this._readOptFloat("marketScanMinTurnoverRate"),
      max_turnover_rate: this._readOptFloat("marketScanMaxTurnoverRate"),
      min_vol_ratio: this._readOptFloat("marketScanMinVolRatio"),
      max_vol_ratio: this._readOptFloat("marketScanMaxVolRatio"),
      min_change_pct: this._readOptFloat("marketScanMinChangePct"),
      max_change_pct: this._readOptFloat("marketScanMaxChangePct"),
      min_float_mcap: this._readOptFloat("marketScanMinFloatMcap"),
      max_float_mcap: this._readOptFloat("marketScanMaxFloatMcap"),
      position_zone: (document.getElementById("marketScanPosZone") || {}).value || "any",
      max_results: Number((document.getElementById("marketScanMaxResults") || {}).value || 100),
      max_universe: 0,
      sort: validSort ? preferredSort : (selected.kind === "plot" ? "latest_value" : "recent_signal"),
      direction: preferredDirection === "asc" ? "asc" : "desc"
    };
  },

  _startMarketScan: async function() {
    if (this._scanCreateBusy) return;
    var select = document.getElementById("marketScanIndicator");
    var id = select ? select.value : "";
    if (!id) { this._toast("请先选择一个指标"); return; }
    var payload = this._scanPayload();
    var selObj = this._findIndicator(id);
    if (selObj && String(selObj.name || "").indexOf("量价换手自由筛选") === 0 && !this._extraScanFilterParts().length) {
      this._toast("请先设置筛选条件，或选择上方快捷预设");
      return;
    }
    if (payload.min_dividend_yield != null && (payload.min_dividend_yield < 0 || payload.min_dividend_yield > 30)) {
      this._toast("最低股息率须在 0% 至 30% 之间");
      return;
    }
    if (payload.scope === "watchlist" && !payload.tickers.length) { this._toast("自选为空，无法扫描"); return; }
    if (!payload.markets.length || !payload.boards.length) { this._toast("请至少选择一个市场和一个板块"); return; }
    var sequence = this._scanSelectionSeq = (this._scanSelectionSeq || 0) + 1;
    this._scanCreateBusy = true;
    this._setScanBusy(true, false);
    this._setScanStatus("正在创建后台扫描任务", "running");
    try {
      var r = await this.api("/api/indicators/" + encodeURIComponent(id) + "/scan-jobs", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload)
      });
      var data = await r.json().catch(function() { return {}; });
      if (sequence !== this._scanSelectionSeq) { this._loadRecentScans(); return; }
      if (r.status === 409 && data.job) {
        this._scanJobId = data.job.id;
        this._renderScanJob(data.job);
        this._scheduleScanPoll();
        this._toast("已接入正在运行的扫描任务");
        return;
      }
      if (r.status >= 400 && r.status < 500) {
        this._setScanBusy(false);
        var reason = typeof data.error === "string" ? data.error : data.detail;
        this._setScanStatus(typeof reason === "string" ? reason : "创建请求被拒绝（HTTP " + r.status + "）", "unavailable");
        return;
      }
      if (!r.ok || !data.job) throw new Error("创建结果未确认");
      this._scanJobId = data.job.id;
      this._renderScanJob(data.job);
      this._scheduleScanPoll(300);
      this._loadRecentScans();
      if (this._trackUiEvent) this._trackUiEvent("market", "screener_start", "indicator", id, payload.scope);
    } catch (e) {
      if (sequence !== this._scanSelectionSeq) return;
      this._setScanStatus("创建结果未确认，请在最近任务中核对", "unavailable");
      await this._loadRecentScans({historyOnly:true, sequence:sequence});
      if (sequence === this._scanSelectionSeq) this._setScanBusy(false);
    } finally { this._scanCreateBusy = false; }
  },

  _setScanBusy: function(busy, canCancel) {
    var start = document.getElementById("marketScanStart");
    var cancel = document.getElementById("marketScanCancel");
    if (start) start.disabled = !!busy;
    if (cancel) cancel.disabled = !busy || canCancel === false;
  },

  _setScanStatus: function(text, status) {
    var state = document.getElementById("marketScanState");
    if (state) {
      state.textContent = text;
      state.className = "market-scan-state " + (status || "");
    }
  },

  _scheduleScanPoll: function(delay) {
    clearTimeout(this._scanPollTimer);
    var self = this, id = this._scanJobId, sequence = this._scanSelectionSeq;
    if (!this._scanVisBound && typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      this._scanVisBound = true;
      document.addEventListener('visibilitychange', function() {
        if (!document.hidden && self._scanJobId && self._scanPollDeferred) {
          self._scanPollDeferred = false;
          self._pollScanJob();
        }
      });
    }
    if (typeof document !== 'undefined' && document.hidden) {
      this._scanPollDeferred = true;
      return;
    }
    this._scanPollTimer = setTimeout(function() {
      if (id === self._scanJobId && sequence === self._scanSelectionSeq) {
        if (typeof document !== 'undefined' && document.hidden) {
          self._scanPollDeferred = true;
          return;
        }
        self._pollScanJob();
      }
    }, delay == null ? 1500 : delay);
  },

  _pollScanJob: async function() {
    if (!this._scanJobId) return;
    var id = this._scanJobId, sequence = this._scanSelectionSeq;
    var key = id + ':' + sequence;
    if (this._scanPolling === key) return;
    this._scanPolling = key;
    try {
      var r = await this.api("/api/indicators/scan-jobs/" + encodeURIComponent(id), { headers: { "X-Prism-Background": "1" } });
      if (id !== this._scanJobId || sequence !== this._scanSelectionSeq) return;
      if (r.status === 403 || r.status === 404) { this._setScanStatus('记录不存在或无权限', 'unavailable'); this._setScanBusy(false); return; }
      if (!r.ok) throw new Error("任务读取失败");
      var data = await r.json();
      if (id !== this._scanJobId || sequence !== this._scanSelectionSeq) return;
      var job = data.job;
      this._scanReadFailures = 0;
      this._renderScanJob(job);
      if (["queued", "running", "cancelling"].indexOf(job.status) >= 0) this._scheduleScanPoll();
      else this._loadRecentScans();
    } catch (e) {
      if (id !== this._scanJobId || sequence !== this._scanSelectionSeq) return;
      this._scanReadFailures = (this._scanReadFailures || 0) + 1;
      this._setScanStatus("连接中断，正在重读原任务；执行状态待确认", "reconnecting");
      this._scheduleScanPoll(Math.min(30000, 1500 * Math.pow(2, Math.min(this._scanReadFailures, 4))));
    } finally { if (this._scanPolling === key) this._scanPolling = null; }
  },

  _shortScanIndName: function(name) {
    return String(name || "").replace(/[（(]配合[^）)]+[）)]/g, "").trim() || "指标扫描";
  },

  _fmtScanBoardLabel: function(market, board) {
    var m = String(market || "").toUpperCase();
    var b = String(board || "").toLowerCase();
    if (b === "star") return "科创板";
    if (b === "gem") return "创业板";
    if (b === "bse" || m === "BJ") return "北交所";
    if (b === "main" && m === "SH") return "沪主板";
    if (b === "main" && m === "SZ") return "深主板";
    if (b === "main") return "主板";
    var mCn = m === "SH" ? "沪市" : (m === "SZ" ? "深市" : (m === "BJ" ? "北交" : m));
    return b ? (mCn + "·" + b) : (mCn || "A股");
  },

  _scanScopeLabel: function(config) {
    config = config || {};
    if (config.scope === 'custom') return config.candidate_label || '候选股池';
    return config.scope === 'market' ? '全市场' : '自选';
  },

  _renderScanJob: function(job) {
    if (!job) return;
    if (this._scanJobId && this._scanJobId !== job.id) return;
    this._scanJobId = job.id;
    var active = ["queued", "running", "cancelling"].indexOf(job.status) >= 0;
    this._setScanBusy(active);
    var labels = {queued:"等待执行",running:"扫描中",cancelling:"正在停止 · 已有结果保留",completed:"扫描完成",partial:"部分完成 · 覆盖不完整",failed:"扫描失败",cancelled:"已取消",interrupted:"任务已中断"};
    this._setScanStatus(labels[job.status] || job.status, job.status);
    var status = document.getElementById("marketScanStatus");
    var scope = job.config && job.config.scope === 'custom' ? ' · ' + this._scanScopeLabel(job.config) : '';
    if (status) status.textContent = (job.error || (this._shortScanIndName(job.indicator_name) + scope + " · " + (labels[job.status] || job.status))) +
      ' · 有效评估 '+Number(job.evaluated || 0)+' / 资料不足 '+Number(job.insufficient || 0)+' / 条件排除 '+Number(job.excluded || 0)+' / 调用失败 '+Number(job.failed || 0);
    var progress = Number(job.progress || 0);
    var progressText = document.getElementById("marketScanProgressText");
    var progressBar = document.getElementById("marketScanProgressBar");
    if (progressText) progressText.textContent = progress.toFixed(progress % 1 ? 1 : 0) + "%";
    if (progressBar) progressBar.style.width = Math.max(0, Math.min(100, progress)) + "%";
    var total = document.getElementById("marketScanTotal");
    var processed = document.getElementById("marketScanProcessed");
    var matched = document.getElementById("marketScanMatched");
    var failed = document.getElementById("marketScanFailed");
    if (total) total.textContent = job.total || 0;
    if (processed) processed.textContent = job.processed || 0;
    if (matched) matched.textContent = job.matched || 0;
    if (failed) failed.textContent = job.failed || 0;
    this._renderMarketScanResults(job.matches || [], job);
  },

  _fmtScanTurnover: function(value) {
    var n = Number(value || 0);
    if (!n) return "-";
    if (n >= 1e8) return (n / 1e8).toFixed(2) + "亿";
    return (n / 1e4).toFixed(0) + "万";
  },

  _renderMarketScanResults: function(matches, job) {
    this._lastScanMatches = Array.isArray(matches) ? matches.slice(0, 20) : [];
    if (this._refreshCopilotContextBar) this._refreshCopilotContextBar();
    var el = document.getElementById("marketScanResults");
    if (!el) return;
    if (!matches.length) {
      var pending = job && (["queued", "running", "cancelling"].indexOf(job.status) >= 0);
      var incomplete = job && ['failed','partial','interrupted','cancelled'].indexOf(job.status) >= 0;
      el.innerHTML = '<div class="market-scan-empty">' + (pending ? "正在扫描，命中结果会实时出现在这里" : incomplete ? "当前没有已取得的命中结果；覆盖不完整，不能据此判断全部股票均不满足条件" : "在已有效评估的范围内，当前条件暂无命中结果") + "</div>";
      return;
    }
    var html = '<div class="market-scan-table"><div class="market-scan-row market-scan-row-head"><span>股票</span><span>板块</span><span>价格</span><span>命中条件</span><span>成交额</span><span class="scan-col-act">操作</span></div>';
    for (var i = 0; i < matches.length; i++) {
      var row = matches[i];
      var tickerArg = JSON.stringify(row.ticker || "").replace(/"/g, "&quot;");
      var nameArg = JSON.stringify(row.name || row.ticker || "").replace(/"/g, "&quot;");
      var signal = row.fundamental_only ? "符合筛选" : row.value != null ?
        Number(row.value).toFixed(3) : ((row.days_ago || 0) === 0 ? "最新触发" : (row.days_ago + "根前"));
      var sigChips = '<i class="scan-sig-chip trig">' + esc(signal) + '</i>';
      if (row.ownership_label) sigChips += '<span class="scan-sig-chip tone">' + esc(row.ownership_label) + '</span>';
      if (row.ownership_stale) sigChips += '<span class="scan-sig-chip warn">披露缓存</span>';
      if (row.dividend_yield_ttm != null) sigChips += '<span class="scan-sig-chip" data-prism-tip-term="滚动股息率">股息率 ' + Number(row.dividend_yield_ttm).toFixed(2) + '%</span>';
      if (row.quote_status === "stale") sigChips += '<span class="scan-sig-chip warn">报价过期</span>';
      if (row.consecutive_dividend_years != null) sigChips += '<span class="scan-sig-chip" data-prism-tip-term="连续分红">连续分红 ' + esc(String(row.consecutive_dividend_years)) + '年</span>';
      if (row.turnover_rate != null) sigChips += '<i class="scan-sig-chip">换手 ' + Number(row.turnover_rate).toFixed(2) + '%</i>';
      if (row.volume_ratio != null) sigChips += '<i class="scan-sig-chip">量比 ' + Number(row.volume_ratio).toFixed(2) + '</i>';
      if (row.vol_above_ma5) sigChips += '<i class="scan-sig-chip up">量上5日线</i>';
      if (row.quadrant_tag) {
        var qWarn = String(row.quadrant_tag).indexOf("出货") >= 0 || String(row.quadrant_tag).indexOf("诱多") >= 0 || String(row.quadrant_tag).indexOf("不足") >= 0;
        sigChips += '<i class="scan-sig-chip ' + (qWarn ? "warn" : "tone") + '">' + esc(row.quadrant_tag) + '</i>';
      }
      if (row.formula_tag) sigChips += '<i class="scan-sig-chip accent">' + esc(row.formula_tag) + '</i>';

      var rawReason = String(row.reason || "").trim();
      var hasExtraReason = !row.fundamental_only && rawReason && rawReason.indexOf("换手 ") < 0 && rawReason.indexOf("量比 ") < 0 && rawReason !== signal;
      var reasonSubHtml = hasExtraReason ? ('<em>' + esc(rawReason) + '</em>') : '';

      var amtCell = esc(this._fmtScanTurnover(row.turnover)) + (row.float_market_cap != null ? ('<em class="scan-fcap">流通 ' + esc(String(row.float_market_cap)) + '亿</em>') : '');
      var boardCn = this._fmtScanBoardLabel(row.market, row.board);
      html += '<div class="market-scan-row"><span class="market-scan-stock"><b>' + esc(row.ticker || "") + "</b><em>" + esc(row.name || "") + '</em></span><span class="market-scan-board"><i class="market-board-tag">' + esc(boardCn) + '</i></span><span class="market-scan-price mono">' + (row.price == null ? "-" : Number(row.price).toFixed(2)) + '</span><span class="market-scan-signal"><div class="scan-sig-tags">' + sigChips + '</div>' + reasonSubHtml + '</span><span class="market-scan-turnover">' + amtCell + '</span><span class="market-scan-row-actions"><button type="button" class="scan-row-btn" onclick="App._openScanTicker(' + tickerArg + "," + nameArg + ')">行情</button><button type="button" class="scan-row-btn primary-soft" onclick="App._analyzeScanTicker(' + tickerArg + "," + nameArg + ')">分析</button></span></div>';
    }
    el.innerHTML = html + "</div>";
    if (window.PrismGlossary) window.PrismGlossary.scan(el);
  },

  _openScanTicker: function(ticker, name) {
    this._selectStock(ticker, name);
  },

  _analyzeScanTicker: function(ticker, name) {
    this._selectStock(ticker, name);
    if (this.intervene) {
      this.intervene(
        "请结合我的投研画像与风控红线，全面核查量化选股命中标的 " + (name || "") + "（" + ticker + "）的最新估值财务质量、K线量价结构有效性及失效止损条件。",
        "serenity"
      );
    }
  },

  _cancelMarketScan: async function() {
    if (!this._scanJobId) return;
    var id = this._scanJobId;
    try {
      var response = await this.api("/api/indicators/scan-jobs/" + encodeURIComponent(id) + "/cancel", {method:"POST"});
      if (!response.ok) throw new Error('cancel failed');
      if (id === this._scanJobId) { this._setScanStatus('已请求取消，等待任务确认', 'cancelling'); this._scheduleScanPoll(200); }
    } catch (error) { this._toast('取消请求未确认，请读取任务状态后重试'); }
  },

  _loadRecentScans: async function(options) {
    var el = document.getElementById("marketScanHistory");
    if (!el) return;
    try {
      var r = await this.api("/api/indicators/scan-jobs?limit=8");
      if (!r.ok) return;
      var jobs = (await r.json()).jobs || [];
      if (options && options.sequence !== this._scanSelectionSeq) return;
      if (!jobs.length) { el.innerHTML = '<div class="market-scan-empty compact">暂无历史任务</div>'; return; }
      var html = "";
      for (var i = 0; i < jobs.length; i++) {
        var job = jobs[i];
        var jobArg = JSON.stringify(job.id).replace(/"/g, "&quot;");
        html += '<div class="market-scan-history-item' + (job.id === this._scanJobId ? " active" : "") + '" data-job-id="' + escAttr(job.id) + '"><button type="button" class="market-scan-history-open" onclick="App._openScanJob(' + jobArg + ')"><b>' + esc(this._shortScanIndName(job.indicator_name)) + '</b><span>' + esc(this._scanScopeLabel(job.config)) + " · " + esc(String(job.processed || 0)) + "/" + esc(String(job.total || 0)) + " · 命中 " + esc(String(job.matched || 0)) + '</span></button><button type="button" class="market-scan-history-del" title="删除任务" onclick="App._deleteScanJob(' + jobArg + ',event)">×</button></div>';
      }
      el.innerHTML = html;
      if (!this._scanJobId && !(options && options.historyOnly)) {
        for (var j = 0; j < jobs.length; j++) {
          if (["queued", "running", "cancelling"].indexOf(jobs[j].status) >= 0) {
            this._scanJobId = jobs[j].id;
            this._renderScanJob(jobs[j]);
            this._scheduleScanPoll(300);
            break;
          }
        }
      }
    } catch (e) {}
  },

  _openScanJob: async function(id, candidateLabel) {
    clearTimeout(this._scanPollTimer);
    var sequence = this._scanSelectionSeq = (this._scanSelectionSeq || 0) + 1;
    this._scanJobId = id;
    this._scanReadFailures = 0;
    this._renderScanJob({id: id, status: 'queued', indicator_name: '选股任务',
      config: candidateLabel ? {scope: 'custom', candidate_label: candidateLabel} : {}});
    this._setScanStatus('正在读取任务…', 'loading');
    await this._pollScanJob();
    if (sequence !== this._scanSelectionSeq) return;
    this._loadRecentScans();
  },

  _deleteScanJob: async function(id, ev) {
    if (ev) ev.stopPropagation();
    await this.api("/api/indicators/scan-jobs/" + encodeURIComponent(id), {method:"DELETE"});
    if (this._scanJobId === id) {
      this._scanJobId = null;
      this._setScanBusy(false);
      this._setScanStatus("等待配置", "");
      this._renderMarketScanResults([], null);
    }
    this._loadRecentScans();
  },

  _prepareIndicatorScan: function(id) {
    this._showMarketWorkspace("screener");
    this._syncScannerIndicators(id);
  },

  _buildTurnoverVolDiagHtml: function(qc) {
    var raw = (qc && qc.raw) || {};
    var q = this._currentQuote || null;
    var tr = (q && q.turnover_rate != null && !isNaN(Number(q.turnover_rate))) ? Number(q.turnover_rate) : null;
    var vr = (q && q.volume_ratio != null && !isNaN(Number(q.volume_ratio)))
      ? Number(q.volume_ratio)
      : (raw.calcVolRatio != null ? Number(raw.calcVolRatio) : null);
    var pct60 = raw.pct60 != null ? Number(raw.pct60) : 50;
    var posZone = pct60 <= 38 ? "low" : (pct60 >= 68 ? "high" : "mid");
    var posTxt = posZone === "low" ? "低位" : (posZone === "high" ? "高位" : "中位");
    var above5 = !!raw.volAboveMa5;
    var gapPct = raw.volGapMa5Pct != null ? Number(raw.volGapMa5Pct) : 0;
    var mavolPill = '<span class="tvd-mavol-pill ' + (above5 ? "up" : "down") + '">' +
      (above5 ? "量在5日线之上 " : "低于5日均量 ") + (gapPct >= 0 ? "+" : "") + gapPct.toFixed(0) + "%</span>";

    var quadTitle = "换手率读取中 · 量比联动待判", quadAction = "结合60日高低分位与5日均量线综合确认", quadTone = "neutral";
    if (tr != null && vr != null) {
      var hiTr = tr >= 5.0, hiVr = vr >= 2.0;
      if (hiTr && hiVr) {
        quadTitle = "高换手 + 高量比 · " + posTxt;
        if (posZone === "low") { quadAction = "主力吸筹（重点跟踪）"; quadTone = "bull"; }
        else if (posZone === "high") { quadAction = "分歧出货（逢高减仓）"; quadTone = "warn"; }
        else { quadAction = "放量换挡（顺势跟踪）"; quadTone = "bull"; }
      } else if (hiTr && !hiVr) {
        quadTitle = "高换手 + 低量比 · " + posTxt;
        if (posZone === "low") { quadAction = "主力低调洗盘（观望）"; quadTone = "neutral"; }
        else if (posZone === "high") { quadAction = "对倒诱多（果断撤退）"; quadTone = "bear"; }
        else { quadAction = "换手偏高但量比滞后（谨慎观望）"; quadTone = "warn"; }
      } else if (!hiTr && hiVr) {
        quadTitle = "低换手 + 高量比 · " + posTxt;
        if (posZone === "low") { quadAction = "少量资金试盘（观望跟踪）"; quadTone = "bull"; }
        else if (posZone === "high") { quadAction = "承接不足（回落风险）"; quadTone = "warn"; }
        else { quadAction = "脉冲试盘（观察持续放量）"; quadTone = "neutral"; }
      } else {
        quadTitle = "低换手 + 低量比 · " + posTxt;
        if (posZone === "low") { quadAction = "缩量筑底（等待放量站上5日线）"; quadTone = "neutral"; }
        else if (posZone === "high") { quadAction = "主力控盘（锁仓持有，防放量滞涨）"; quadTone = "bull"; }
        else { quadAction = "缩量休整（观望等方向）"; quadTone = "neutral"; }
      }
    }

    var fmlTxt = "暂未触及实战口诀阈值（严选参考：换手>6% · 量比2.8~3.8 · 量上5日线）", fmlTone = "muted";
    if (tr != null && vr != null) {
      if (above5 && tr > 6 && vr >= 2.8 && vr <= 3.8) {
        fmlTxt = "命中严选启动：换手>6% + 量比2.8~3.8 + 量上5日线 → 择机入场";
        fmlTone = "bull";
      } else if (tr > 10 && vr > 5) {
        fmlTxt = "命中口诀：换手>10% + 量比>5 → " + (posZone === "high" ? "高位离场预警" : "低位巨量吸筹");
        fmlTone = posZone === "high" ? "bear" : "bull";
      } else if (tr >= 5 && tr <= 10 && vr >= 3 && vr <= 5) {
        fmlTxt = "命中口诀：换手5%~10% + 量比3~5 → 行情加速（持仓）";
        fmlTone = "bull";
      } else if (tr > 5 && vr >= 2 && vr <= 3) {
        fmlTxt = "命中口诀：换手>5% + 量比2~3 → 启动信号（择机入场）";
        fmlTone = "bull";
      } else if (tr > 5 && vr < 2) {
        fmlTxt = "命中预警：换手>5% + 量比<2 → 虚涨诱多（撤退警惕）";
        fmlTone = "bear";
      }
    }

    var trBadge = tr == null ? "—" : (tr.toFixed(2) + "%");
    var trSub = tr == null ? "等待实时盘口" : (tr > 10 ? "巨量换手(>10%)" : (tr > 6 ? "严选活跃(>6%)" : (tr >= 5 ? "启动活跃(>5%)" : (tr >= 3 ? "温和换手" : "低换手(<3%)"))));
    var vrBadge = vr == null ? "—" : vr.toFixed(2);
    var vrSub = vr == null ? "等待均量" : (vr > 5 ? "巨量异动(>5)" : (vr >= 3 ? "加速放量(3-5)" : (vr >= 2.8 ? "严选区间(2.8-3.8)" : (vr >= 2 ? "启动区间(2-3)" : (vr >= 1 ? "温和常态" : "缩量(<1)")))));

    return '<div class="market-tvd-card" id="marketTurnVolDiag">' +
      '<div class="tvd-hd"><span>换手 × 量比诊断 <i class="scan-tip-q prism-tip-host" tabindex="0" data-prism-tip-static="1" data-prism-tip-t="四象限与实战口诀速查" data-prism-tip-d="【四象限 × 高低位定性】&#10;1. 高换手+高量比：低位→主力吸筹；高位→分歧出货&#10;2. 高换手+低量比：低位→低调洗盘；高位→对倒诱多&#10;3. 低换手+高量比：低位→少量试盘；高位→承接不足&#10;4. 低换手+低量比：低位→缩量筑底；高位→主力控盘&#10;&#10;【实战口诀】&#10;• 严选启动：量上5日线 + 换手>6% + 量比2.8~3.8&#10;• 启动信号：换手>5% + 量比2~3&#10;• 行情加速：换手5%~10% + 量比3~5&#10;• 虚涨诱多：换手>5% + 量比<2">?</i></span>' + mavolPill + '</div>' +
      '<div class="tvd-metrics">' +
        '<div><span>换手率</span><b class="' + (tr != null && tr > 5 ? "up" : "") + '">' + esc(trBadge) + '</b><small>' + esc(trSub) + '</small></div>' +
        '<div><span>量比</span><b class="' + (vr != null && vr >= 2 ? "up" : "") + '">' + esc(vrBadge) + '</b><small>' + esc(vrSub) + '</small></div>' +
        '<div><span>位置分位</span><b>' + esc(posTxt) + ' ' + esc(String(pct60)) + '%</b><small>' + esc(String(raw.look60 || 60)) + '日区间</small></div>' +
      '</div>' +
      '<div class="tvd-verdict tone-' + escAttr(quadTone) + '">' +
        '<div class="tvd-quad"><span>' + esc(quadTitle) + '</span><b>' + esc(quadAction) + '</b></div>' +
        '<div class="tvd-fml tone-' + escAttr(fmlTone) + '">' + esc(fmlTxt) + '</div>' +
      '</div>' +
      '<div class="tvd-pills">' +
        '<button type="button" class="prism-tip-host" data-prism-tip-static="1" data-prism-tip-t="量上5日线" data-prism-tip-d="回测本股「成交量在5日均量线之上」的历史 T+5 / T+10 胜率并标注 B 点" onclick="App._runPresetFormula(\'成交量在5日线之上\')">量上5日线</button>' +
        '<button type="button" class="accent prism-tip-host" data-prism-tip-static="1" data-prism-tip-t="严选启动" data-prism-tip-d="回测本股「站上5日均量 + 换手>6% + 量比2.8~3.8」历史触发胜率" onclick="App._runPresetFormula(\'换手率大于6，量比2.8到3.8，成交量在5日线之上\')">严选启动</button>' +
        '<button type="button" class="prism-tip-host" data-prism-tip-static="1" data-prism-tip-t="行情加速" data-prism-tip-d="回测口诀「换手率 5%~10% 且 量比 3~5」在本股的历史表现" onclick="App._runPresetFormula(\'行情加速\')">行情加速</button>' +
        '<button type="button" class="prism-tip-host" data-prism-tip-static="1" data-prism-tip-t="诱多排查" data-prism-tip-d="排查本股历史上「换手>5% 但 量比<2」出现后的回落风险" onclick="App._runPresetFormula(\'虚涨诱多\')">诱多排查</button>' +
      '</div>' +
    '</div>';
  },

  _renderQuantCheckupDom: function() {
    var box = document.getElementById("marketQuantCheckup");
    if (!box) return;
    var qc = this._lastQuantCheckup;
    if (!qc) {
      box.innerHTML = '<div class="mqc-placeholder">正在解算 K 线四维量价结构…</div>';
      return;
    }
    var keys = ["trend", "momentum", "chip", "volume"];
    var html = '<div class="mqc-grid">';
    for (var i = 0; i < keys.length; i++) {
      var cell = qc[keys[i]];
      if (!cell) continue;
      html += '<div class="mqc-cell tone-' + escAttr(cell.tone || "neutral") + '">' +
        '<span class="mqc-k">' + esc(cell.title) + '</span>' +
        '<b class="mqc-v">' + esc(cell.label) + '</b>' +
        '<small class="mqc-s">' + esc(cell.sub) + '</small>' +
      '</div>';
    }
    var allowPro = !this.hasFeature || this.hasFeature("quant_screener");
    html += '</div>' + (allowPro ? this._buildTurnoverVolDiagHtml(qc) : "");
    box.innerHTML = html;
  },

  _ensureFormulaIndicatorId: async function(text) {
    var tr = await this.api("/api/indicators/translate", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({input: text})
    });
    if (!tr.ok) {
      var err = await tr.json().catch(function() { return {}; });
      this._toast(err.error || "规则翻译未成功，请换一种量化表述");
      return null;
    }
    var preview = await tr.json();
    if (!this._indicators || !this._indicators.length) {
      await this._loadIndicators();
    }
    var existing = null;
    for (var i = 0; i < (this._indicators || []).length; i++) {
      if (this._indicators[i].name === preview.name) { existing = this._indicators[i]; break; }
    }
    if (existing) return existing.id;
    var sr = await this.api("/api/indicators", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        name: preview.name,
        kind: preview.kind || "signal",
        dsl: preview.dsl,
        description: preview.description || text,
        params: preview.params || {},
        plan: preview.plan || {},
        visual: preview.visual || {},
        source: "quick_dock"
      })
    });
    if (!sr.ok) { this._toast("保存战法指标失败"); return null; }
    var newId = (await sr.json()).id;
    await this._loadIndicators();
    return newId;
  },

  _runPresetFormula: async function(text, mode) {
    if (mode === "library") {
      this._showMarketWorkspace("library");
      var libInp = document.getElementById("indicatorInput");
      if (libInp) {
        libInp.value = text;
        await this._translateIndicator();
      }
      return;
    }
    if (mode === "screener") {
      var sid = await this._ensureFormulaIndicatorId(text);
      if (sid) {
        this._showMarketWorkspace("screener");
        this._syncScannerIndicators(sid);
      }
      return;
    }
    if (!this._currentTicker) { this._toast("请先选择一只股票"); return; }
    var targetId = await this._ensureFormulaIndicatorId(text);
    if (targetId) await this._applyIndicator(targetId);
  },

  _quickEvalRuleOnStock: async function() {
    var inp = document.getElementById("marketQuickRuleInp");
    var btn = document.getElementById("marketQuickRuleBtn");
    if (!inp) return;
    var text = (inp.value || "").trim();
    if (!text) { this._toast("请输入一句量价条件，例如：RSI低于35 或 放量突破20日高点"); return; }
    if (!this._currentTicker) { this._toast("请先选择一只股票"); return; }
    if (btn) { btn.disabled = true; btn.textContent = "解算中…"; }
    try {
      var tr = await this.api("/api/indicators/translate", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({input: text})
      });
      if (!tr.ok) {
        var err = await tr.json().catch(function() { return {}; });
        this._toast(err.error || "规则翻译未成功，请换一种量化表述");
        return;
      }
      var preview = await tr.json();
      var existing = null;
      for (var i = 0; i < (this._indicators || []).length; i++) {
        if (this._indicators[i].name === preview.name) { existing = this._indicators[i]; break; }
      }
      var targetId = existing ? existing.id : "";
      if (!targetId) {
        var sr = await this.api("/api/indicators", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            name: preview.name,
            kind: preview.kind || "signal",
            dsl: preview.dsl,
            description: preview.description || text,
            params: preview.params || {},
            plan: preview.plan || {},
            visual: preview.visual || {},
            source: "quick_dock"
          })
        });
        if (!sr.ok) { this._toast("保存临时快测指标失败"); return; }
        targetId = (await sr.json()).id;
        await this._loadIndicators();
      }
      inp.value = "";
      await this._applyIndicator(targetId);
    } catch (e) {
      this._toast("快测执行失败，请稍后重试");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "快测"; }
    }
  },

  _renderIndicatorDock: function() {
    var dock = document.getElementById("marketIndicatorDock");
    if (!dock) return;
    var allowPro = !this.hasFeature || this.hasFeature("quant_screener");
    var allowLab = !this.hasFeature || this.hasFeature("indicator_lab");
    var bt = this._activeDockBacktest;
    var btHtml = "";
    if (bt) {
      if (bt.kind === "signal") {
        var fmtAvg = function(v) { return v == null ? "—" : ((v >= 0 ? "+" : "") + Number(v).toFixed(2) + "%"); };
        var w5Txt = bt.winRate5 == null ? "样本不足" : (bt.winRate5 + "%");
        var w10Txt = bt.winRate10 == null ? "样本不足" : (bt.winRate10 + "%");
        var lastTxt = bt.latestDaysAgo == null ? "未触发" : (bt.latestDaysAgo === 0 ? "最新K线触发" : (bt.latestDaysAgo + " 根前"));
        var scanAct = bt.id ? ('onclick="App._prepareIndicatorScan(\'' + escAttr(bt.id) + '\')"') : 'onclick="App._showMarketWorkspace(\'screener\')"';
        var scanBtn = allowPro ? ('<button type="button" class="primary" ' + scanAct + '>扫全市场 ↗</button>') : "";
        btHtml = '<div class="market-bt-card">' +
          '<div class="mbtc-hd"><b>回测：' + esc(bt.name) + '</b><div><button type="button" onclick="App._clearIndicators()">清除</button>' + scanBtn + '</div></div>' +
          '<div class="mbtc-metrics">' +
            '<div><span>历史触发</span><b>' + esc(String(bt.totalTriggers || 0)) + ' 次</b><small>' + esc(lastTxt) + '</small></div>' +
            '<div><span>T+5 胜率</span><b class="' + (bt.winRate5 >= 55 ? "up" : (bt.winRate5 != null && bt.winRate5 < 45 ? "down" : "")) + '">' + esc(w5Txt) + '</b><small>均值 ' + esc(fmtAvg(bt.avgRet5)) + '</small></div>' +
            '<div><span>T+10 胜率</span><b class="' + (bt.winRate10 >= 55 ? "up" : (bt.winRate10 != null && bt.winRate10 < 45 ? "down" : "")) + '">' + esc(w10Txt) + '</b><small>均值 ' + esc(fmtAvg(bt.avgRet10)) + '</small></div>' +
          '</div>' +
          '<div class="mbtc-foot">基于当前窗口 ' + esc(String(bt.barCount || 0)) + ' 根 K 线收盘价历史样本回测' + (bt.avgMae5 != null ? ' · 5日最大回撤均值 ' + esc(fmtAvg(bt.avgMae5)) : '') + '</div>' +
        '</div>';
      } else {
        btHtml = '<div class="market-bt-card">' +
          '<div class="mbtc-hd"><b>叠加：' + esc(bt.name) + '</b><div><button type="button" onclick="App._clearIndicators()">清除</button></div></div>' +
          '<div class="mbtc-foot">已叠加至主图 · 最新数值 <b>' + (bt.latestValue != null ? Number(bt.latestValue).toFixed(2) : "—") + '</b></div>' +
        '</div>';
      }
    }

    var listHtml = "";
    if (!this._indicators.length) {
      listHtml = '<div class="market-dock-empty">指标库加载中…</div>';
    } else {
      listHtml = '<div class="market-dock-list">';
      for (var i = 0; i < Math.min(5, this._indicators.length); i++) {
        var item = this._indicators[i];
        var isAct = bt && bt.id === item.id;
        listHtml += '<div class="market-dock-item' + (isAct ? " active" : "") + '">' +
          '<span><i class="mi-tag ' + (item.kind === "signal" ? "sig" : "plot") + '">' + (item.kind === "signal" ? "信号" : "数值") + "</i><b>" + esc(this._shortScanIndName(item.name)) + '</b></span>' +
          '<button type="button" onclick="App._applyIndicator(\'' + escAttr(item.id) + '\')">' + (isAct ? "已叠图" : "回测叠图") + '</button>' +
        '</div>';
      }
      listHtml += '</div>';
    }

    var rulePh = (allowPro || allowLab)
      ? "一句话测胜率：如 成交量在5日线之上 / 换手>6且量比2.8到3.8"
      : "一句话测胜率：如 RSI低于35 或 放量突破20日高点";

    dock.innerHTML =
      '<div class="market-dock-head"><h4>量价体检与信号回测</h4>' + (allowLab ? '<button type="button" onclick="App._showMarketWorkspace(\'library\')">指标库</button>' : '') + '</div>' +
      '<div id="marketQuantCheckup"></div>' +
      btHtml +
      '<form class="market-quick-rule" onsubmit="event.preventDefault();App._quickEvalRuleOnStock()">' +
        '<input id="marketQuickRuleInp" type="text" maxlength="100" placeholder="' + escAttr(rulePh) + '">' +
        '<button id="marketQuickRuleBtn" type="submit">快测</button>' +
      '</form>' +
      listHtml +
      (allowPro ? '<button type="button" class="market-dock-scan" onclick="App._showMarketWorkspace(\'screener\')">用指标扫描全市场 ↗</button>' : '');
    var qBadge = typeof document !== "undefined" && document.getElementById ? document.getElementById("marketAsideQuantBadge") : null;
    if (qBadge) {
      qBadge.textContent = bt ? " · 已叠图" : "";
    }
    this._renderQuantCheckupDom();
  }

});
