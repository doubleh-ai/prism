/* Prism - Institutional Multi-Pane K-Line, Chip Profile & Cross-Asset Overlay Renderer */
(function() {
  if (!window.App) return;

  function _dayKey(ts) {
    var d = new Date((ts || 0) * 1000);
    return new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(d);
  }

  function _intradayLabel(ts) {
    var d = new Date((ts || 0) * 1000);
    var parts = new Intl.DateTimeFormat('en-CA', {
      timeZone:'Asia/Shanghai', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23'
    }).formatToParts(d);
    var f = {};
    for (var i = 0; i < parts.length; i++) f[parts[i].type] = parts[i].value;
    return (f.month || '01') + '-' + (f.day || '01') + ' ' + (f.hour || '00') + ':' + (f.minute || '00');
  }

  function _num(v, digits) {
    var n = Number(v);
    return (v == null || isNaN(n)) ? '-' : n.toFixed(digits == null ? 2 : digits);
  }

  function _clampKlineIdx(rawIdx, len) {
    if (!Number.isFinite(rawIdx) || len <= 0) return Math.max(0, len - 1);
    return Math.round(Math.max(0, Math.min(rawIdx, len - 1)));
  }

  function _ma(arr, n) {
    var r = [];
    for (var i = 0; i < arr.length; i++) {
      if (i < n - 1) { r.push(null); continue; }
      var s = 0;
      for (var j = 0; j < n; j++) s += +arr[i - j];
      r.push(+(s / n).toFixed(2));
    }
    return r;
  }

  function _boll(closes, n, mult) {
    var mid = _ma(closes, n), up = [], dn = [];
    for (var i = 0; i < closes.length; i++) {
      if (i < n - 1 || mid[i] == null) { up.push(null); dn.push(null); continue; }
      var m = mid[i], sq = 0;
      for (var j = 0; j < n; j++) {
        var diff = closes[i - j] - m;
        sq += diff * diff;
      }
      var sd = Math.sqrt(sq / n);
      up.push(+(m + mult * sd).toFixed(2));
      dn.push(+(m - mult * sd).toFixed(2));
    }
    return {mid: mid, upper: up, lower: dn};
  }

  function _ema(arr, n) {
    var r = [], k = 2 / (n + 1), prev = null;
    for (var i = 0; i < arr.length; i++) {
      var v = +arr[i];
      prev = prev == null ? v : (v * k + prev * (1 - k));
      r.push(prev);
    }
    return r;
  }

  function _macd(closes) {
    if (!closes.length) return {dif: [], dea: [], hist: []};
    var ema12 = _ema(closes, 12), ema26 = _ema(closes, 26);
    var dif = [];
    for (var i = 0; i < closes.length; i++) dif.push(ema12[i] - ema26[i]);
    var dea = _ema(dif, 9), hist = [];
    for (var j = 0; j < closes.length; j++) {
      dif[j] = +dif[j].toFixed(3);
      dea[j] = +dea[j].toFixed(3);
      hist.push(+((dif[j] - dea[j]) * 2).toFixed(3));
    }
    return {dif: dif, dea: dea, hist: hist};
  }

  function _kdj(kline) {
    var K = [], D = [], J = [], pk = 50, pd = 50;
    for (var i = 0; i < kline.length; i++) {
      var s = Math.max(0, i - 8), lo = Infinity, hi = -Infinity;
      for (var j = s; j <= i; j++) {
        if (+kline[j].low < lo) lo = +kline[j].low;
        if (+kline[j].high > hi) hi = +kline[j].high;
      }
      var rsv = (hi > lo) ? ((+kline[i].close - lo) / (hi - lo) * 100) : 50;
      pk = (2 / 3) * pk + (1 / 3) * rsv;
      pd = (2 / 3) * pd + (1 / 3) * pk;
      var pj = 3 * pk - 2 * pd;
      K.push(+pk.toFixed(2));
      D.push(+pd.toFixed(2));
      J.push(+pj.toFixed(2));
    }
    return {k: K, d: D, j: J};
  }

  function _rsi(closes, period) {
    var r = new Array(closes.length).fill(null);
    if (closes.length <= period) return r;
    var gain = 0, loss = 0;
    for (var i = 1; i <= period; i++) {
      var chg = closes[i] - closes[i - 1];
      if (chg >= 0) gain += chg; else loss -= chg;
    }
    var avgG = gain / period, avgL = loss / period;
    r[period] = avgL === 0 ? 100 : +(100 - 100 / (1 + avgG / avgL)).toFixed(2);
    for (var j = period + 1; j < closes.length; j++) {
      var d = closes[j] - closes[j - 1];
      var g = d > 0 ? d : 0, l = d < 0 ? -d : 0;
      avgG = (avgG * (period - 1) + g) / period;
      avgL = (avgL * (period - 1) + l) / period;
      r[j] = avgL === 0 ? 100 : +(100 - 100 / (1 + avgG / avgL)).toFixed(2);
    }
    return r;
  }

  function _chipProfile(kline) {
    if (!kline || !kline.length) return null;
    var minP = Infinity, maxP = -Infinity, totalVol = 0;
    for (var i = 0; i < kline.length; i++) {
      var lo = +kline[i].low, hi = +kline[i].high;
      if (lo < minP) minP = lo;
      if (hi > maxP) maxP = hi;
    }
    if (!(maxP > minP) || !isFinite(minP)) return null;
    var bins = 24, step = (maxP - minP) / bins;
    var buckets = new Array(bins).fill(0);
    for (var j = 0; j < kline.length; j++) {
      var typ = (+kline[j].high + +kline[j].low + 2 * +kline[j].close) / 4;
      var v = Math.max(0, +kline[j].volume || 0);
      var bi = Math.min(bins - 1, Math.max(0, Math.floor((typ - minP) / step)));
      buckets[bi] += v;
      totalVol += v;
    }
    if (totalVol <= 0) return null;
    var maxIdx = 0;
    for (var b = 1; b < bins; b++) if (buckets[b] > buckets[maxIdx]) maxIdx = b;
    var vpoc = +(minP + (maxIdx + 0.5) * step).toFixed(2);
    var loIdx = maxIdx, hiIdx = maxIdx, acc = buckets[maxIdx];
    while (acc < totalVol * 0.70 && (loIdx > 0 || hiIdx < bins - 1)) {
      var leftV = loIdx > 0 ? buckets[loIdx - 1] : -1;
      var rightV = hiIdx < bins - 1 ? buckets[hiIdx + 1] : -1;
      if (leftV >= rightV && loIdx > 0) { loIdx--; acc += buckets[loIdx]; }
      else if (hiIdx < bins - 1) { hiIdx++; acc += buckets[hiIdx]; }
      else break;
    }
    return {
      vpoc: vpoc,
      vaLow: +(minP + loIdx * step).toFixed(2),
      vaHigh: +(minP + (hiIdx + 1) * step).toFixed(2)
    };
  }

  function _buildQuantCheckup(kline, closes, vols, ma5, ma10, ma20, ma60, vma5, vma10, macdObj, rsi14Arr, chip) {
    var n = closes.length;
    if (!n) return null;
    var last = n - 1, c = closes[last];
    var m5 = ma5[last], m10 = ma10[last], m20 = ma20[last], m60 = ma60[last];
    var trendLbl = '震荡整理', trendTone = 'neutral', dev20 = m20 ? ((c - m20) / m20 * 100) : 0;
    if (m5 != null && m10 != null && m20 != null && c > m5 && m5 > m10 && m10 > m20) {
      trendLbl = '均线多头排列'; trendTone = 'bull';
    } else if (m20 != null && c >= m20 && (m5 == null || m5 >= m20)) {
      trendLbl = '站稳20日生命线'; trendTone = 'bull';
    } else if (m5 != null && m10 != null && m20 != null && c < m5 && m5 < m10 && m10 < m20) {
      trendLbl = '均线空头承压'; trendTone = 'bear';
    } else if (m20 != null && c < m20 && m5 != null && c >= m5) {
      trendLbl = '弱势超跌反抽'; trendTone = 'warn';
    }
    var trendSub = m20 != null
      ? ('偏离 MA20 ' + (dev20 >= 0 ? '+' : '') + dev20.toFixed(1) + '%' + (m60 != null ? (c >= m60 ? ' · 季线上' : ' · 季线下') : ''))
      : '样本不足20根';

    var dif = macdObj.dif[last], dea = macdObj.dea[last], hist = macdObj.hist[last];
    var prevDif = last > 0 ? macdObj.dif[last - 1] : dif;
    var prevDea = last > 0 ? macdObj.dea[last - 1] : dea;
    var prevHist = last > 0 ? macdObj.hist[last - 1] : hist;
    var rsi14 = rsi14Arr[last];
    var momLbl = '动能中性', momTone = 'neutral';
    if (prevDif <= prevDea && dif > dea) {
      momLbl = dif >= 0 ? 'MACD水上金叉' : 'MACD低位金叉'; momTone = 'bull';
    } else if (prevDif >= prevDea && dif < dea) {
      momLbl = 'MACD死叉转弱'; momTone = 'bear';
    } else if (hist > 0 && hist >= prevHist) {
      momLbl = '红柱多头扩张'; momTone = 'bull';
    } else if (hist < 0 && hist > prevHist) {
      momLbl = '绿柱空头收敛'; momTone = 'warn';
    } else if (hist < 0) {
      momLbl = '空头动能主导'; momTone = 'bear';
    }
    var momSub = 'RSI14 ' + (rsi14 != null ? rsi14.toFixed(1) : '-') + (rsi14 >= 72 ? ' (偏热)' : (rsi14 <= 30 ? ' (超卖)' : ''));

    var look60 = Math.min(60, n), lo60 = Infinity, hi60 = -Infinity;
    for (var k = n - look60; k < n; k++) {
      if (+kline[k].low < lo60) lo60 = +kline[k].low;
      if (+kline[k].high > hi60) hi60 = +kline[k].high;
    }
    var pct60 = hi60 > lo60 ? Math.round((c - lo60) / (hi60 - lo60) * 100) : 50;
    var chipLbl = look60 + '根 ' + pct60 + '% 分位';
    var chipTone = pct60 <= 22 ? 'bull' : (pct60 >= 82 ? 'warn' : 'neutral');
    var vpocGap = chip && chip.vpoc ? ((c - chip.vpoc) / chip.vpoc * 100) : null;
    var chipSub = chip && chip.vpoc
      ? ('筹码峰 ' + _num(chip.vpoc) + ' (' + (vpocGap >= 0 ? '上方+' : '下方') + vpocGap.toFixed(1) + '%)')
      : ('区间 ' + _num(lo60) + '~' + _num(hi60));

    var v5 = 0, vCnt = 0;
    for (var vi = Math.max(0, last - 5); vi < last; vi++) { v5 += vols[vi]; vCnt++; }
    var avgV5 = vCnt ? (v5 / vCnt) : vols[last];
    var vRatio = avgV5 > 0 ? (vols[last] / avgV5) : 1;
    var vm5Last = vma5 && vma5[last] != null ? vma5[last] : avgV5;
    var vm10Last = vma10 && vma10[last] != null ? vma10[last] : null;
    var volAboveMa5 = vm5Last > 0 ? (vols[last] > vm5Last) : false;
    var volGapMa5Pct = vm5Last > 0 ? ((vols[last] - vm5Last) / vm5Last * 100) : 0;
    var bullBar = c >= (last > 0 ? closes[last - 1] : +kline[last].open);
    var volLbl = (volAboveMa5 ? '站上5日均量 ' : '低于5日均量 ') + (volGapMa5Pct >= 0 ? '+' : '') + volGapMa5Pct.toFixed(0) + '%';
    var volTone = volAboveMa5 ? (bullBar ? 'bull' : 'warn') : 'neutral';
    var volSub = 'K线量比 ' + vRatio.toFixed(2) + 'x' + (vRatio >= 1.8 ? ' · 显著放量' : (vRatio <= 0.68 ? ' · 缩量沉淀' : ' · 温和交投'));

    return {
      trend: {title: '趋势结构', label: trendLbl, sub: trendSub, tone: trendTone},
      momentum: {title: '动量信号', label: momLbl, sub: momSub, tone: momTone},
      chip: {title: '筹码与分位', label: chipLbl, sub: chipSub, tone: chipTone},
      volume: {title: '均量特征', label: volLbl, sub: volSub, tone: volTone},
      raw: {
        pct60: pct60,
        look60: look60,
        lastVol: vols[last],
        vma5: vm5Last,
        vma10: vm10Last,
        volAboveMa5: volAboveMa5,
        volGapMa5Pct: volGapMa5Pct,
        calcVolRatio: vRatio,
        bullBar: bullBar,
        closeAboveMa5: m5 != null ? (c >= m5) : false
      }
    };
  }

  App.renderKlineChart = function(container, kline) {
    if (typeof echarts === 'undefined') { container.innerHTML = '图表库未加载'; return; }
    if (this._klineChart) { try { this._klineChart.dispose(); } catch (e) {} this._klineChart = null; }
    var subMode = this._klineSubPane || 'macd';
    var hasOscPane = (subMode === 'macd' || subMode === 'kdj' || subMode === 'rsi');
    if (container && container.classList) {
      container.classList.remove('has-indicator-track', 'has-four-panes');
      container.classList.toggle('has-sub-oscillator', hasOscPane);
    }
    var chart = echarts.init(container, null, {renderer: 'canvas'});
    this._klineChart = chart;
    this._lastKline = kline;

    var is60m = this._currentPeriod === '60m';
    var dates = [], dayKeys = [], ohlc = [], vols = [], closes = [], tsIdx = {}, dateIdx = {};
    for (var i = 0; i < kline.length; i++) {
      var k = kline[i];
      var ts = k.ts || k.timestamp || 0;
      var dk = _dayKey(ts);
      var ds = is60m ? _intradayLabel(ts) : dk;
      dates.push(ds);
      dayKeys.push(dk);
      dateIdx[ds] = i;
      tsIdx[ts] = i;
      ohlc.push([+k.open, +k.close, +k.low, +k.high]);
      vols.push(+k.volume || 0);
      closes.push(+k.close);
    }

    // ECharts measures minValueSpan as the distance between the two endpoint indices.
    var minValueSpan = Math.min(16, Math.max(0, dates.length - 1));
    var viewSpan = Math.min(dates.length, Math.max(minValueSpan + 1, Number(this._klineViewBars || this._currentKlineLimit || 120)));
    var zStartVal = _clampKlineIdx(dates.length - viewSpan, dates.length);
    var zEndVal = Math.max(0, dates.length - 1);
    this._klineZoomBounds = {startValue: zStartVal, endValue: zEndVal, total: dates.length};

    var ma5 = _ma(closes, 5), ma10 = _ma(closes, 10), ma20 = _ma(closes, 20), ma60 = _ma(closes, 60);
    var vma5 = _ma(vols, 5), vma10 = _ma(vols, 10);
    var bollObj = _boll(closes, 20, 2);
    var macdObj = _macd(closes);
    var kdjObj = _kdj(kline);
    var rsi6 = _rsi(closes, 6), rsi12 = _rsi(closes, 12), rsi14 = _rsi(closes, 14), rsi24 = _rsi(closes, 24);
    var selfApp = this;
    function updateQuantCheckup(chip) {
      selfApp._lastQuantCheckup = _buildQuantCheckup(kline, closes, vols, ma5, ma10, ma20, ma60, vma5, vma10, macdObj, rsi14, chip);
      if (selfApp._renderQuantCheckupDom) selfApp._renderQuantCheckupDom();
    }

    var P = this._chartPalette();
    var overlays = this._indicatorOverlays || [];
    var markers = this._indicatorMarkers || [];
    var tracks = this._indicatorTracks || [];
    var zones = this._indicatorZones || [];
    var periodName = ({'60m':'60分K', '1d':'日K', '1w':'周K', '1m':'月K'})[this._currentPeriod] || 'K线';
    var legendData = [periodName, 'MA5', 'MA10', 'MA20', 'MA60'];
    var overlayColors = ['#22c55e', '#fbbf24', '#60a5fa', '#f472b6', '#34d399'];
    var overlaySeries = [], overlayAt = {};

    if (this._klineBollVisible) {
      legendData.push('BOLL上轨', 'BOLL下轨');
      overlaySeries.push(
        {name: 'BOLL上轨', type: 'line', data: bollObj.upper, smooth: true, showSymbol: false, lineStyle: {width: 1, type: 'dashed', color: '#f59e0b', opacity: 0.78}, z: 4},
        {name: 'BOLL下轨', type: 'line', data: bollObj.lower, smooth: true, showSymbol: false, lineStyle: {width: 1, type: 'dashed', color: '#38bdf8', opacity: 0.78}, z: 4}
      );
    }

    var cmpMetaAt = null;
    if (this._klineCompare && this._klineCompare.map) {
      var cmpMap = this._klineCompare.map;
      var cmpLabel = '⇄ ' + (this._klineCompare.label || this._klineCompare.code);
      var i0 = -1;
      for (var ci = 0; ci < kline.length; ci++) {
        if (cmpMap[dayKeys[ci]] > 0 && closes[ci] > 0) { i0 = ci; break; }
      }
      if (i0 >= 0) {
        var baseSelf = closes[i0], baseCmp = cmpMap[dayKeys[i0]];
        var cmpScaled = new Array(dates.length).fill(null);
        cmpMetaAt = {};
        var lastValidCmp = null;
        for (var cj = i0; cj < kline.length; cj++) {
          var rawCmp = cmpMap[dayKeys[cj]];
          if (rawCmp > 0) lastValidCmp = rawCmp;
          if (lastValidCmp > 0) {
            cmpScaled[cj] = +(baseSelf * (lastValidCmp / baseCmp)).toFixed(2);
            var cPct = (lastValidCmp / baseCmp - 1) * 100;
            var sPct = (closes[cj] / baseSelf - 1) * 100;
            cmpMetaAt[cj] = {
              label: this._klineCompare.label || this._klineCompare.code,
              raw: lastValidCmp,
              cmpPct: cPct,
              alphaPct: sPct - cPct
            };
          }
        }
        legendData.push(cmpLabel);
        overlaySeries.push({
          name: cmpLabel,
          type: 'line',
          data: cmpScaled,
          smooth: true,
          showSymbol: false,
          lineStyle: {width: 1.8, type: 'dashed', color: '#06b6d4'},
          z: 7
        });
      }
    }

    for (var oi = 0; oi < overlays.length; oi++) {
      var ov = overlays[oi], arr = new Array(dates.length).fill(null);
      var pts = ov.points || [];
      for (var pi = 0; pi < pts.length; pi++) {
        var ix = tsIdx[pts[pi].t];
        if (ix == null) continue;
        arr[ix] = pts[pi].v;
        overlayAt[ix] = overlayAt[ix] || [];
        overlayAt[ix].push({name: ov.name, value: pts[pi].v});
      }
      var col = ov.color || overlayColors[oi % overlayColors.length];
      legendData.push(ov.name);
      overlaySeries.push({
        name: ov.name,
        type: 'line',
        data: arr,
        smooth: true,
        showSymbol: false,
        lineStyle: {width: 1.5, color: col},
        z: 6
      });
    }

    var eventByIdx = {}, eventMarks = [];
    var totalMarkers = markers.length;
    function addEvent(ev, fallbackName, fallbackColor) {
      var idx = tsIdx[ev.t];
      if (idx == null) return;
      eventByIdx[idx] = eventByIdx[idx] || [];
      eventByIdx[idx].push(ev);
      var isAbove = ev.side === 'above' || ev.label === '▼' || ev.label === 'S';
      var anchorY = isAbove ? Number(kline[idx].high) : Number(kline[idx].low);
      var mColor = ev.color || fallbackColor || (isAbove ? P.fall : '#f59e0b');
      var tagTxt = ev.label || (isAbove ? 'S' : 'B');
      if (tagTxt === '▲') tagTxt = 'B';
      if (tagTxt === '▼') tagTxt = 'S';
      eventMarks.push({
        name: '指标信号',
        coord: [dates[idx], anchorY],
        value: tagTxt,
        symbol: 'triangle',
        symbolSize: [8, 7],
        symbolRotate: isAbove ? 180 : 0,
        symbolOffset: [0, isAbove ? -8 : 8],
        itemStyle: {color: mColor},
        label: {
          show: totalMarkers <= 18,
          position: isAbove ? 'top' : 'bottom',
          distance: 2,
          fontSize: 9,
          fontWeight: 700,
          fontFamily: 'monospace',
          color: mColor,
          formatter: '{c}'
        },
        tooltip: {formatter: esc(ev.reason || fallbackName || '指标信号')}
      });
    }
    for (var mi = 0; mi < markers.length; mi++) addEvent(markers[mi], markers[mi].name, markers[mi].color);

    for (var ti = 0; ti < tracks.length; ti++) {
      var tr = tracks[ti] || {};
      var evs = tr.events || [];
      for (var ei = 0; ei < evs.length; ei++) {
        var eidx = tsIdx[evs[ei].t];
        if (eidx == null) continue;
        if (!eventByIdx[eidx]) {
          eventByIdx[eidx] = [evs[ei]];
        }
      }
    }

    var indicatorZones = [];
    for (var zi = 0; zi < zones.length; zi++) {
      var zs = tsIdx[zones[zi].start], ze = tsIdx[zones[zi].end];
      if (zs != null && ze != null) {
        var zCol = zones[zi].bear ? 'rgba(38,166,154,0.085)' : 'rgba(245,158,11,0.085)';
        indicatorZones.push([{xAxis: dates[zs], itemStyle: {color: zCol}}, {xAxis: dates[ze]}]);
      }
    }

    function barVolStats(idx) {
      idx = _clampKlineIdx(idx, kline.length);
      var liveQ = selfApp._currentQuote || null;
      var isLastDaily = (idx === kline.length - 1 && selfApp._currentPeriod === '1d');
      var priorSum = 0, priorCnt = 0;
      for (var pv = Math.max(0, idx - 5); pv < idx; pv++) { priorSum += vols[pv]; priorCnt++; }
      var calcVr = (priorCnt > 0 && priorSum > 0) ? (vols[idx] / (priorSum / priorCnt)) : null;
      var vr = (isLastDaily && liveQ && liveQ.volume_ratio != null) ? Number(liveQ.volume_ratio) : calcVr;
      var fs = (liveQ && liveQ.float_shares > 0) ? Number(liveQ.float_shares) : null;
      var tr = (isLastDaily && liveQ && liveQ.turnover_rate != null)
        ? Number(liveQ.turnover_rate)
        : (fs && selfApp._currentPeriod === '1d' ? (vols[idx] / fs * 100) : null);
      var above5 = vma5[idx] != null && vols[idx] > vma5[idx];
      return {vr: vr, tr: tr, above5: above5};
    }

    function updateKlineHud(idx) {
      idx = _clampKlineIdx(idx, kline.length);
      var hud = typeof document !== 'undefined' && document.getElementById ? document.getElementById('marketKlineHud') : null;
      if (!hud || !kline.length) return;
      var row = kline[idx] || {};
      var prevRow = idx > 0 ? kline[idx - 1] : null;
      var prevC = prevRow && prevRow.close != null ? Number(prevRow.close) : Number(row.open || row.close);
      var cl = Number(row.close);
      var chgVal = prevC ? (cl - prevC) : 0;
      var chgPct = prevC ? (chgVal / prevC * 100) : 0;
      var ampPct = prevC ? ((Number(row.high) - Number(row.low)) / prevC * 100) : 0;
      var dirCol = chgPct >= 0 ? P.rise : P.fall;
      var sign = chgPct >= 0 ? '+' : '';
      var volStr = selfApp._fmtVolume ? selfApp._fmtVolume(row.volume) : _num(row.volume, 0);
      var amtRaw = row.turnover || row.amount;
      var amtStr = amtRaw ? (selfApp._fmtVolume ? selfApp._fmtVolume(amtRaw) : _num(amtRaw, 0)) : '';
      var vst = barVolStats(idx);

      var row1 =
        '<span class="khud-date">' + esc(dates[idx] || '') + '</span>' +
        '<span><i>开</i><b>' + _num(row.open) + '</b></span>' +
        '<span><i>高</i><b style="color:' + (Number(row.high) >= prevC ? P.rise : P.fall) + '">' + _num(row.high) + '</b></span>' +
        '<span><i>低</i><b style="color:' + (Number(row.low) >= prevC ? P.rise : P.fall) + '">' + _num(row.low) + '</b></span>' +
        '<span><i>收</i><b style="color:' + dirCol + '">' + _num(row.close) + '</b></span>' +
        '<span style="color:' + dirCol + ';font-weight:600">' + sign + _num(chgVal) + ' (' + sign + _num(chgPct) + '%)</span>' +
        '<span><i>振</i><b>' + _num(ampPct) + '%</b></span>' +
        '<span><i>量</i><b>' + esc(volStr) + '</b></span>' +
        (amtStr ? ('<span><i>额</i><b>' + esc(amtStr) + '</b></span>') : '') +
        (vst.tr != null ? ('<span><i>换</i><b>' + _num(vst.tr) + '%</b></span>') : '') +
        (vst.vr != null ? ('<span><i>量比</i><b style="color:' + (vst.vr >= 2 ? P.rise : 'inherit') + '">' + _num(vst.vr) + '</b></span>') : '');

      var maBits = [];
      if (selfApp._klineMaVisible && selfApp._klineMaVisible.MA5 !== false) maBits.push('<span style="color:' + P.ma1 + '">MA5 ' + _num(ma5[idx]) + '</span>');
      if (!selfApp._klineMaVisible || selfApp._klineMaVisible.MA10 !== false) maBits.push('<span style="color:#60a5fa">MA10 ' + _num(ma10[idx]) + '</span>');
      if (!selfApp._klineMaVisible || selfApp._klineMaVisible.MA20 !== false) maBits.push('<span style="color:' + P.ma2 + '">MA20 ' + _num(ma20[idx]) + '</span>');
      if (!selfApp._klineMaVisible || selfApp._klineMaVisible.MA60 !== false) maBits.push('<span style="color:#94a3b8">MA60 ' + _num(ma60[idx]) + '</span>');
      if (vma5[idx] != null) {
        maBits.push('<span class="khud-sep">|</span><span style="color:#f59e0b">均量5 ' + esc(selfApp._fmtVolume ? selfApp._fmtVolume(vma5[idx]) : _num(vma5[idx], 0)) + (vst.above5 ? ' ↑量上' : ' ↓量下') + '</span>');
      }
      if (vma10[idx] != null) {
        maBits.push('<span style="color:#a78bfa">均量10 ' + esc(selfApp._fmtVolume ? selfApp._fmtVolume(vma10[idx]) : _num(vma10[idx], 0)) + '</span>');
      }
      if (selfApp._klineBollVisible && bollObj.upper[idx] != null) {
        maBits.push('<span style="color:#f59e0b">BOLL ' + _num(bollObj.lower[idx]) + '~' + _num(bollObj.upper[idx]) + '</span>');
      }
      if (subMode === 'macd' && macdObj.dif[idx] != null) {
        maBits.push('<span class="khud-sep">|</span><span style="color:' + P.ma1 + '">DIF ' + _num(macdObj.dif[idx], 2) + '</span><span style="color:#60a5fa">DEA ' + _num(macdObj.dea[idx], 2) + '</span><span style="color:' + (macdObj.hist[idx] >= 0 ? P.rise : P.fall) + '">MACD ' + _num(macdObj.hist[idx], 2) + '</span>');
      } else if (subMode === 'kdj' && kdjObj.k[idx] != null) {
        maBits.push('<span class="khud-sep">|</span><span style="color:' + P.ma1 + '">K ' + _num(kdjObj.k[idx], 1) + '</span><span style="color:#60a5fa">D ' + _num(kdjObj.d[idx], 1) + '</span><span style="color:#e879f9">J ' + _num(kdjObj.j[idx], 1) + '</span>');
      } else if (subMode === 'rsi') {
        maBits.push('<span class="khud-sep">|</span><span style="color:' + P.ma1 + '">RSI6 ' + _num(rsi6[idx], 1) + '</span><span style="color:#60a5fa">RSI12 ' + _num(rsi12[idx], 1) + '</span><span style="color:#a78bfa">RSI24 ' + _num(rsi24[idx], 1) + '</span>');
      }
      if (cmpMetaAt && cmpMetaAt[idx]) {
        var cm0 = cmpMetaAt[idx];
        var alCol = cm0.alphaPct >= 0 ? P.rise : P.fall;
        maBits.push('<span class="khud-sep">|</span><span style="color:#06b6d4">⇄ ' + esc(cm0.label) + ' ' + (cm0.cmpPct >= 0 ? '+' : '') + cm0.cmpPct.toFixed(2) + '%</span><span style="color:' + alCol + '">超额 ' + (cm0.alphaPct >= 0 ? '+' : '') + cm0.alphaPct.toFixed(2) + '%</span>');
      }
      var sigs = eventByIdx[idx] || [];
      if (sigs.length) {
        maBits.push('<span class="khud-sig">信号：' + esc(sigs[0].reason || sigs[0].name || '触发') + '</span>');
      }
      hud.innerHTML = '<div class="khud-ohlc">' + row1 + '</div><div class="khud-ind">' + maBits.join('') + '</div>';
    }

    function tooltipFormatter(params) {
      params = Array.isArray(params) ? params : [params];
      var axis = params[0] && (params[0].axisValue || params[0].name);
      var idx = dateIdx[axis];
      if (idx == null && params[0]) idx = params[0].dataIndex;
      idx = _clampKlineIdx(idx, kline.length);
      var row = kline[idx] || {};
      var prevRow = idx > 0 ? kline[idx - 1] : null;
      var previousClose = prevRow && prevRow.close != null ? Number(prevRow.close) : Number(row.open || row.close);
      var close = Number(row.close);
      var changePct = previousClose ? (close - previousClose) / previousClose * 100 : 0;
      var amplitude = previousClose ? (Number(row.high) - Number(row.low)) / previousClose * 100 : 0;
      var vRatio = (vma5[idx] && vma5[idx] > 0) ? (vols[idx] / vma5[idx]) : null;
      var lines = ['<b>' + esc(dates[idx] || '') + '</b>'];
      lines.push('开 ' + _num(row.open) + ' · 高 ' + _num(row.high) + ' · 低 ' + _num(row.low) + ' · 收 ' + _num(row.close));
      lines.push('<span style="color:' + (changePct >= 0 ? P.rise : P.fall) + '">涨跌 ' + (changePct >= 0 ? '+' : '') + _num(changePct) + '%</span> · 振幅 ' + _num(amplitude) + '%');
      lines.push('量 ' + (App._fmtVolume ? App._fmtVolume(row.volume) : _num(row.volume, 0)) +
        (vRatio != null ? ' (' + vRatio.toFixed(2) + 'x均量)' : '') +
        (row.turnover || row.amount ? ' · 额 ' + App._fmtVolume(row.turnover || row.amount) : ''));
      lines.push('MA5 ' + _num(ma5[idx]) + ' · MA10 ' + _num(ma10[idx]) + ' · MA20 ' + _num(ma20[idx]) + ' · MA60 ' + _num(ma60[idx]));
      if (App._klineBollVisible && bollObj.upper[idx] != null) {
        lines.push('BOLL 上 ' + _num(bollObj.upper[idx]) + ' · 中 ' + _num(bollObj.mid[idx]) + ' · 下 ' + _num(bollObj.lower[idx]));
      }
      if (subMode === 'macd' && macdObj.dif[idx] != null) {
        lines.push('MACD DIF ' + _num(macdObj.dif[idx], 3) + ' · DEA ' + _num(macdObj.dea[idx], 3) + ' · 柱 ' + _num(macdObj.hist[idx], 3));
      } else if (subMode === 'kdj' && kdjObj.k[idx] != null) {
        lines.push('KDJ K ' + _num(kdjObj.k[idx], 1) + ' · D ' + _num(kdjObj.d[idx], 1) + ' · J ' + _num(kdjObj.j[idx], 1));
      } else if (subMode === 'rsi') {
        lines.push('RSI6 ' + _num(rsi6[idx], 1) + ' · RSI12 ' + _num(rsi12[idx], 1) + ' · RSI24 ' + _num(rsi24[idx], 1));
      }
      if (cmpMetaAt && cmpMetaAt[idx]) {
        var cm = cmpMetaAt[idx];
        var aCol = cm.alphaPct >= 0 ? P.rise : P.fall;
        lines.push('<span style="color:#06b6d4">⇄ ' + esc(cm.label) + ' 区间 ' + (cm.cmpPct >= 0 ? '+' : '') + cm.cmpPct.toFixed(2) + '%</span> · <span style="color:' + aCol + '">本股超额 ' + (cm.alphaPct >= 0 ? '+' : '') + cm.alphaPct.toFixed(2) + '%</span>');
      }
      var ovs = overlayAt[idx] || [];
      for (var oi2 = 0; oi2 < ovs.length; oi2++) lines.push(esc(ovs[oi2].name) + ' ' + _num(ovs[oi2].value));
      var evs2 = eventByIdx[idx] || [];
      for (var ei2 = 0; ei2 < evs2.length; ei2++) {
        lines.push('<span style="color:' + esc(evs2[ei2].color || '#22c55e') + '">' +
          esc(evs2[ei2].label || '▲') + ' ' + esc(evs2[ei2].reason || evs2[ei2].name || '指标触发') +
          (evs2[ei2].days_ago != null ? ' · ' + esc(String(evs2[ei2].days_ago)) + ' 根 K 线前触发' : '') + '</span>');
      }
      return lines.join('<br>');
    }

    function buildCandleAnnotations(startIdx, endIdx) {
      var markData = eventMarks.slice(), markLines = [], zoneData = indicatorZones.slice();
      if (!kline.length) return {chip: null, markData: markData, markLines: markLines, zoneData: zoneData};
      startIdx = _clampKlineIdx(startIdx, kline.length);
      endIdx = Math.max(startIdx, _clampKlineIdx(endIdx, kline.length));
      var chip = _chipProfile(kline.slice(startIdx, endIdx + 1));
      var highIndex = startIdx, lowIndex = startIdx;
      for (var hi = startIdx + 1; hi <= endIdx; hi++) {
        if (Number(kline[hi].high) > Number(kline[highIndex].high)) highIndex = hi;
        if (Number(kline[hi].low) < Number(kline[lowIndex].low)) lowIndex = hi;
      }
      var span = Math.max(1, endIdx - startIdx);
      var hiRatio = (highIndex - startIdx) / span, loRatio = (lowIndex - startIdx) / span;
      var hiPos = hiRatio > 0.82 ? 'left' : (hiRatio < 0.12 ? 'right' : 'top');
      var loPos = loRatio > 0.82 ? 'left' : (loRatio < 0.12 ? 'right' : 'bottom');
      markData.push({coord:[dates[highIndex], Number(kline[highIndex].high)], value:'高 ' + _num(kline[highIndex].high), symbol:'circle', symbolSize:4, itemStyle:{color:P.txt}, label:{show:true, position:hiPos, distance:4, fontSize:9.5, color:P.txt, formatter:'{c}'}});
      markData.push({coord:[dates[lowIndex], Number(kline[lowIndex].low)], value:'低 ' + _num(kline[lowIndex].low), symbol:'circle', symbolSize:4, itemStyle:{color:P.txt}, label:{show:true, position:loPos, distance:4, fontSize:9.5, color:P.txt, formatter:'{c}'}});
      var latestClose = Number(kline[kline.length - 1].close);
      var priorClose = kline.length > 1 ? Number(kline[kline.length - 2].close) : Number(kline[0].open);
      markLines.push(
        {name:'最新 ' + _num(latestClose), yAxis:latestClose, lineStyle:{color:latestClose >= priorClose ? P.rise : P.fall, opacity:.75}}
      );
      if (selfApp._klineVpocVisible !== false && chip) {
        zoneData.push([
          {yAxis: chip.vaLow, itemStyle: {color: 'rgba(139,92,246,0.055)'}},
          {yAxis: chip.vaHigh}
        ]);
        markLines.push({
          name: '筹码峰 ' + _num(chip.vpoc),
          yAxis: chip.vpoc,
          lineStyle: {color: '#a78bfa', type: 'dotted', width: 1.4, opacity: 0.9},
          label: {position: 'insideStartTop', color: '#a78bfa', fontSize: 9.5, formatter: '{b}'}
        });
      }
      var priv = selfApp._privateStockAnnotations;
      if (priv && selfApp._normalizeTicker && priv.ticker === selfApp._normalizeTicker(selfApp._currentTicker)) {
        if (priv.costPrice > 0) {
          var pnlPct = ((latestClose - priv.costPrice) / priv.costPrice * 100);
          markLines.push({
            name: '我的成本 ' + _num(priv.costPrice) + ' (' + (pnlPct >= 0 ? '+' : '') + pnlPct.toFixed(1) + '%)',
            yAxis: priv.costPrice,
            lineStyle: {color: '#f59e0b', type: 'dashed', width: 1.5, opacity: 0.95},
            label: {position: 'insideStartBottom', color: '#f59e0b', fontSize: 9.5, fontWeight: 600, formatter: '{b}'}
          });
        }
        if (priv.targetPrice > 0) {
          markLines.push({
            name: '目标位 ' + _num(priv.targetPrice),
            yAxis: priv.targetPrice,
            lineStyle: {color: P.rise, type: 'dashed', width: 1.2, opacity: 0.85},
            label: {position: 'insideStartBottom', color: P.rise, fontSize: 9.5, formatter: '{b}'}
          });
        }
        if (priv.invalidationPrice > 0) {
          markLines.push({
            name: '失效止损 ' + _num(priv.invalidationPrice),
            yAxis: priv.invalidationPrice,
            lineStyle: {color: '#10b981', type: 'dashed', width: 1.2, opacity: 0.85},
            label: {position: 'insideStartBottom', color: '#10b981', fontSize: 9.5, formatter: '{b}'}
          });
        }
      }
      return {chip: chip, markData: markData, markLines: markLines, zoneData: zoneData};
    }

    var annotations = buildCandleAnnotations(zStartVal, zEndVal);
    updateQuantCheckup(annotations.chip);
    var upHollowFill = document.documentElement && document.documentElement.classList && document.documentElement.classList.contains('dark')
      ? 'rgba(239,83,80,0.12)'
      : 'rgba(214,51,47,0.10)';
    var candleSeries = {
      name: periodName,
      type: 'candlestick',
      barWidth: '66%',
      barMinWidth: 2,
      barMaxWidth: 13,
      data: ohlc,
      itemStyle: {
        color: upHollowFill,
        color0: P.fall,
        borderColor: P.rise,
        borderColor0: P.fall,
        borderWidth: 1.35,
        borderWidth0: 1.2
      },
      markPoint: {data: annotations.markData},
      markLine: {
        symbol:['none','none'], silent:true,
        lineStyle:{type:'dashed', width:1},
        label:{show:true, position:'insideEndTop', color:P.txt, fontSize:9.5, formatter:'{b}'},
        data: annotations.markLines
      },
      markArea: {silent: true, itemStyle: {color: 'rgba(96,165,250,.08)'}, data: annotations.zoneData}
    };

    var grids, xAxes, yAxes, zoomAxis;
    if (hasOscPane) {
      grids = [
        {left: 16, right: 56, top: 8, height: '55%'},
        {left: 16, right: 56, top: '66%', height: '11%'},
        {left: 16, right: 56, top: '80%', height: '11%'}
      ];
      zoomAxis = [0, 1, 2];
    } else {
      grids = [
        {left: 16, right: 56, top: 8, height: '69%'},
        {left: 16, right: 56, top: '80%', height: '11%'}
      ];
      zoomAxis = [0, 1];
    }

    xAxes = [
      {type: 'category', data: dates, boundaryGap: true, axisLine: {lineStyle: {color: P.axl}}, axisTick: {show: false}, splitLine: {show: false}, axisLabel: {show: false}, axisPointer: {label: {show: false}}},
      {type: 'category', gridIndex: 1, data: dates, boundaryGap: true, axisLine: {show: !hasOscPane, lineStyle: {color: P.axl}}, axisTick: {show: false}, axisLabel: {show: !hasOscPane, color: P.txt, fontSize: 9.5, hideOverlap: true, alignMinLabel: 'left', alignMaxLabel: 'right', margin: 6}, splitLine: {show: false}, axisPointer: {label: {show: !hasOscPane}}}
    ];
    yAxes = [
      {position: 'right', scale: true, splitNumber: 5, splitLine: {lineStyle: {color: P.grid, type: 'dashed', opacity: 0.65}}, axisLabel: {color: P.txt, fontSize: 9.5, formatter: function(v) { return Number(v).toFixed(v >= 100 ? 1 : 2); }}},
      {position: 'right', gridIndex: 1, splitNumber: 2, axisLabel: {show: false}, splitLine: {show: false}, axisPointer: {show: false}}
    ];

    var series = [
      candleSeries,
      {name: 'MA5', type: 'line', data: ma5, smooth: false, showSymbol: false, lineStyle: {width: 1.25, color: P.ma1}, z: 5},
      {name: 'MA10', type: 'line', data: ma10, smooth: false, showSymbol: false, lineStyle: {width: 1.2, color: '#60a5fa'}, z: 5},
      {name: 'MA20', type: 'line', data: ma20, smooth: false, showSymbol: false, lineStyle: {width: 1.25, color: P.ma2}, z: 5},
      {name: 'MA60', type: 'line', data: ma60, smooth: false, showSymbol: false, lineStyle: {width: 1.2, color: '#94a3b8'}, z: 5},
      {name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barWidth: '66%', barMinWidth: 2, barMaxWidth: 13,
        data: vols.map(function(v, i) {
          var isUp = closes[i] >= +kline[i].open;
          var above5 = vma5[i] > 0 && v > vma5[i];
          var surge = vma5[i] > 0 && v >= 1.8 * vma5[i];
          return {
            value: v,
            itemStyle: {
              color: isUp ? (above5 ? 'rgba(239,83,80,0.42)' : 'rgba(239,83,80,0.22)') : P.fall,
              opacity: isUp ? 1 : (above5 ? 0.92 : 0.72),
              borderColor: surge ? '#fbbf24' : (isUp ? P.rise : 'transparent'),
              borderWidth: isUp || surge ? 1 : 0
            }
          };
        })},
      {name: 'VMA5', type: 'line', xAxisIndex: 1, yAxisIndex: 1, data: vma5, smooth: false, showSymbol: false, lineStyle: {width: 1.45, color: '#f59e0b', opacity: 0.96}, z: 6},
      {name: 'VMA10', type: 'line', xAxisIndex: 1, yAxisIndex: 1, data: vma10, smooth: false, showSymbol: false, lineStyle: {width: 1.25, color: '#a78bfa', opacity: 0.85}, z: 6}
    ].concat(overlaySeries);

    if (hasOscPane) {
      xAxes.push({type: 'category', gridIndex: 2, data: dates, boundaryGap: true, axisLine: {lineStyle: {color: P.axl}}, axisTick: {show: false}, axisLabel: {show: true, color: P.txt, fontSize: 9.5, hideOverlap: true, alignMinLabel: 'left', alignMaxLabel: 'right', margin: 6}, splitLine: {show: false}});
      yAxes.push({
        position: 'right',
        gridIndex: 2,
        scale: subMode !== 'rsi',
        min: subMode === 'rsi' ? 0 : null,
        max: subMode === 'rsi' ? 100 : null,
        splitNumber: 2,
        axisLabel: {color: P.txt, fontSize: 8.5},
        splitLine: {lineStyle: {color: P.grid, type: 'dashed', opacity: 0.45}}
      });
      if (subMode === 'macd') {
        series.push(
          {name: 'MACD柱', type: 'bar', xAxisIndex: 2, yAxisIndex: 2, barWidth: '58%', barMinWidth: 1.5, barMaxWidth: 9,
            data: macdObj.hist.map(function(hv) { return {value: hv, itemStyle: {color: hv >= 0 ? P.rise : P.fall, opacity: 0.85}}; })},
          {name: 'DIF', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: macdObj.dif, showSymbol: false, lineStyle: {width: 1.2, color: P.ma1}},
          {name: 'DEA', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: macdObj.dea, showSymbol: false, lineStyle: {width: 1.2, color: '#60a5fa'}}
        );
      } else if (subMode === 'kdj') {
        series.push(
          {name: 'K', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: kdjObj.k, showSymbol: false, lineStyle: {width: 1.2, color: P.ma1},
            markLine: {symbol: ['none','none'], silent: true, lineStyle: {type: 'dotted', color: P.axl}, label: {show: false}, data: [{yAxis: 20}, {yAxis: 80}]}},
          {name: 'D', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: kdjObj.d, showSymbol: false, lineStyle: {width: 1.2, color: '#60a5fa'}},
          {name: 'J', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: kdjObj.j, showSymbol: false, lineStyle: {width: 1.2, color: '#e879f9'}}
        );
      } else if (subMode === 'rsi') {
        series.push(
          {name: 'RSI6', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: rsi6, showSymbol: false, lineStyle: {width: 1.2, color: P.ma1},
            markLine: {symbol: ['none','none'], silent: true, lineStyle: {type: 'dotted', color: P.axl}, label: {show: false}, data: [{yAxis: 30}, {yAxis: 70}]}},
          {name: 'RSI12', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: rsi12, showSymbol: false, lineStyle: {width: 1.2, color: '#60a5fa'}},
          {name: 'RSI24', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: rsi24, showSymbol: false, lineStyle: {width: 1.2, color: '#a78bfa'}}
        );
      }
    }

    chart.setOption({
      animation: false,
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        showContent: false,
        axisPointer: {
          type: 'cross',
          lineStyle: {color: P.cross, width: 1, type: 'dashed'},
          crossStyle: {color: P.cross, width: 1, type: 'dashed'},
          label: {backgroundColor: P.tipBg, borderColor: P.tipBd, borderWidth: 1, color: P.tipTxt, fontSize: 9.5, padding: [2, 5]}
        },
        backgroundColor: P.tipBg,
        borderColor: P.tipBd,
        textStyle: {color: P.tipTxt, fontSize: 11},
        formatter: tooltipFormatter
      },
      axisPointer: {link: [{xAxisIndex: 'all'}]},
      legend: {show: false, data: legendData, selected: this._klineMaVisible || {}},
      grid: grids,
      xAxis: xAxes,
      yAxis: yAxes,
      dataZoom: [
        {
          type: 'inside',
          xAxisIndex: zoomAxis,
          startValue: zStartVal,
          endValue: zEndVal,
          minValueSpan: minValueSpan,
          zoomOnMouseWheel: true,
          moveOnMouseMove: true,
          moveOnMouseWheel: false
        }
      ],
      series: series
    });

    updateKlineHud(dates.length - 1);
    this._refreshKlineHudLatest = function() { updateKlineHud(dates.length - 1); };
    function zoomIndex(value, percent, fallback) {
      var index = typeof value === 'string' ? dateIdx[value] : value;
      if (!Number.isFinite(index) && Number.isFinite(percent)) index = percent * (dates.length - 1) / 100;
      return Number.isFinite(index) ? _clampKlineIdx(index, dates.length) : fallback;
    }
    if (typeof chart.on === 'function') {
      chart.on('updateAxisPointer', function(ev) {
        var ai = ev && ev.axesInfo && ev.axesInfo[0];
        if (ai && ai.value != null) {
          var ix0 = typeof ai.value === 'number' ? ai.value : dateIdx[ai.value];
          updateKlineHud(_clampKlineIdx(ix0, kline.length));
        }
      });
      chart.on('globalout', function() {
        updateKlineHud(dates.length - 1);
      });
      chart.on('datazoom', function(ev) {
        if (selfApp._klineChart !== chart || !dates.length) return;
        var opt = typeof chart.getOption === 'function' ? chart.getOption() : null;
        var zoom = (opt && opt.dataZoom && opt.dataZoom[0]) || (ev && ev.batch ? ev.batch[0] : ev);
        if (!zoom) return;
        var startIdx = zoomIndex(zoom.startValue, zoom.start, zStartVal);
        var endIdx = Math.max(startIdx, zoomIndex(zoom.endValue, zoom.end, zEndVal));
        selfApp._klineZoomBounds = {startValue: startIdx, endValue: endIdx, total: dates.length};
        // Toolbar actions can update the shared bounds before ECharts emits datazoom.
        if (startIdx === zStartVal && endIdx === zEndVal) return;
        var next = buildCandleAnnotations(startIdx, endIdx);
        chart.setOption({series: [{
          name: periodName,
          markPoint: {data: next.markData},
          markLine: {data: next.markLines},
          markArea: {data: next.zoneData}
        }]});
        zStartVal = startIdx;
        zEndVal = endIdx;
        updateQuantCheckup(next.chip);
      });
    }

    var self = this;
    if (!this._klineResizeBound) {
      this._klineResizeBound = true;
      window.addEventListener('resize', function() { if (self._klineChart) { try { self._klineChart.resize(); } catch (e) {} } });
    }
  };
})();
