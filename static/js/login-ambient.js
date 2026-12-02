/* ═══════════════════════════════════════════════════════════════════════════
   Prism — Volumetric Prismatic Light-Shaft Engine V2 for /login
   Pure atmospheric DeepSeek-Harness-inspired volumetric curtains & caustics
   with continuous silky flow across both Dark Mode and Light Mode.
   ═══════════════════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  var canvas = document.getElementById('loginAmbientCanvas');
  if (!canvas || typeof canvas.getContext !== 'function') return;
  var ctx = canvas.getContext('2d', { alpha: false });
  if (!ctx) return;

  var reducedQuery = typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-reduced-motion: reduce)')
    : { matches: false };

  var width = 0;
  var height = 0;
  var rafId = 0;
  var running = false;
  var startTs = performance.now();

  var pointerTargetX = 0;
  var pointerTargetY = 0;
  var pointerX = 0;
  var pointerY = 0;

  // Layer 1: Continuously-streaming diagonal volumetric light & shadow curtains
  var CURTAINS = [
    { seed: 0.03, width: 0.24, angle: -0.55, flow: 0.055, alpha: 0.30, tint: 'cool' },
    { seed: 0.20, width: 0.20, angle: -0.50, flow: 0.072, alpha: 0.28, tint: 'jade' },
    { seed: 0.38, width: 0.27, angle: -0.57, flow: 0.046, alpha: 0.34, tint: 'silver' },
    { seed: 0.56, width: 0.21, angle: -0.52, flow: 0.078, alpha: 0.28, tint: 'shadow' },
    { seed: 0.74, width: 0.25, angle: -0.56, flow: 0.060, alpha: 0.31, tint: 'jade' },
    { seed: 0.90, width: 0.22, angle: -0.48, flow: 0.066, alpha: 0.29, tint: 'cool' }
  ];

  // Layer 2: Soft counter-sweeping volumetric shafts for unmistakable caustic motion
  var SHAFTS = [
    { base: -0.04, width: 0.115, angle: -0.55, speed: 0.72, amp: 0.17, dir: 1,  phase: 0.3, alpha: 0.30, tint: 'silver' },
    { base: 0.14,  width: 0.095, angle: -0.50, speed: 0.88, amp: 0.15, dir: -1, phase: 1.5, alpha: 0.25, tint: 'jade' },
    { base: 0.31,  width: 0.130, angle: -0.57, speed: 0.62, amp: 0.18, dir: 1,  phase: 2.8, alpha: 0.32, tint: 'cool' },
    { base: 0.48,  width: 0.105, angle: -0.49, speed: 0.82, amp: 0.16, dir: -1, phase: 3.9, alpha: 0.28, tint: 'shadow' },
    { base: 0.65,  width: 0.125, angle: -0.54, speed: 0.68, amp: 0.17, dir: 1,  phase: 1.1, alpha: 0.31, tint: 'silver' },
    { base: 0.82,  width: 0.100, angle: -0.52, speed: 0.92, amp: 0.15, dir: -1, phase: 2.3, alpha: 0.26, tint: 'jade' },
    { base: 0.96,  width: 0.115, angle: -0.56, speed: 0.74, amp: 0.16, dir: 1,  phase: 4.7, alpha: 0.28, tint: 'cool' }
  ];

  function isDarkTheme() {
    var root = document.documentElement;
    return root.classList.contains('dark') || root.getAttribute('data-theme') === 'dark';
  }

  function resize() {
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var scale = 0.72 * dpr;
    width = Math.max(360, Math.round((window.innerWidth || 1280) * scale));
    height = Math.max(260, Math.round((window.innerHeight || 800) * scale));
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
  }

  function wrap01(v) {
    var r = v % 1;
    return r < 0 ? r + 1 : r;
  }

  // Smooth Gaussian-like bell gradient across [-bw/2, +bw/2] with zero hard crease
  function fillSmoothBellGradient(grad, rgb, peakAlpha) {
    grad.addColorStop(0.00, 'rgba(' + rgb + ', 0)');
    grad.addColorStop(0.18, 'rgba(' + rgb + ', ' + (peakAlpha * 0.18).toFixed(4) + ')');
    grad.addColorStop(0.36, 'rgba(' + rgb + ', ' + (peakAlpha * 0.68).toFixed(4) + ')');
    grad.addColorStop(0.50, 'rgba(' + rgb + ', ' + peakAlpha.toFixed(4) + ')');
    grad.addColorStop(0.64, 'rgba(' + rgb + ', ' + (peakAlpha * 0.68).toFixed(4) + ')');
    grad.addColorStop(0.82, 'rgba(' + rgb + ', ' + (peakAlpha * 0.18).toFixed(4) + ')');
    grad.addColorStop(1.00, 'rgba(' + rgb + ', 0)');
  }

  function drawDarkScene(t, w, h, diag) {
    // 1. Deep abyssal obsidian-navy base gradient
    var baseGrad = ctx.createLinearGradient(0, 0, w, h);
    baseGrad.addColorStop(0.0, '#07111c');
    baseGrad.addColorStop(0.52, '#060c14');
    baseGrad.addColorStop(1.0, '#04070b');
    ctx.fillStyle = baseGrad;
    ctx.fillRect(0, 0, w, h);

    // 2. Orbiting off-center right horizon bloom (silver-slate -> sapphire-cobalt -> jade)
    var hx = w * (0.84 + pointerX * 0.055 + Math.sin(t * 0.54) * 0.095);
    var hy = h * (0.44 + pointerY * 0.045 + Math.cos(t * 0.42) * 0.085);
    var horizonGrad = ctx.createRadialGradient(hx, hy, w * 0.015, hx, hy, diag * 0.78);
    horizonGrad.addColorStop(0.0, 'rgba(146, 168, 186, 0.58)');
    horizonGrad.addColorStop(0.24, 'rgba(40, 92, 142, 0.62)');
    horizonGrad.addColorStop(0.50, 'rgba(22, 74, 78, 0.38)');
    horizonGrad.addColorStop(0.78, 'rgba(8, 16, 24, 0.10)');
    horizonGrad.addColorStop(1.0, 'rgba(5, 8, 13, 0)');
    ctx.fillStyle = horizonGrad;
    ctx.fillRect(0, 0, w, h);

    // 3. Upper-left counter-drifting sapphire-aurora source
    var ulx = w * (0.18 - pointerX * 0.045 + Math.cos(t * 0.48) * 0.10);
    var uly = h * (0.14 - pointerY * 0.035 + Math.sin(t * 0.60) * 0.08);
    var skyGrad = ctx.createRadialGradient(ulx, uly, 0, ulx, uly, diag * 0.68);
    skyGrad.addColorStop(0.0, 'rgba(52, 108, 158, 0.52)');
    skyGrad.addColorStop(0.44, 'rgba(30, 82, 84, 0.28)');
    skyGrad.addColorStop(1.0, 'rgba(6, 9, 14, 0)');
    ctx.fillStyle = skyGrad;
    ctx.fillRect(0, 0, w, h);

    // 4. Lower-left warm champagne-silver caustic reflection
    var llx = w * (0.14 + Math.sin(t * 0.64 + 1.2) * 0.09);
    var lly = h * (0.76 + Math.cos(t * 0.50 + 0.7) * 0.07);
    var warmGrad = ctx.createRadialGradient(llx, lly, 0, llx, lly, diag * 0.48);
    warmGrad.addColorStop(0.0, 'rgba(168, 164, 152, 0.28)');
    warmGrad.addColorStop(0.45, 'rgba(74, 96, 112, 0.14)');
    warmGrad.addColorStop(1.0, 'rgba(6, 9, 13, 0)');
    ctx.fillStyle = warmGrad;
    ctx.fillRect(0, 0, w, h);

    // 5. Streaming volumetric curtains
    for (var i = 0; i < CURTAINS.length; i++) {
      var c = CURTAINS[i];
      var u = wrap01(c.seed + t * c.flow);
      var env = Math.pow(Math.sin(u * Math.PI), 1.4);
      var cx = w * (-0.24 + u * 1.48 + pointerX * 0.04);
      var cy = h * 0.38;
      var bw = diag * c.width;
      var bh = diag * 1.55;

      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(c.angle + Math.sin(t * 0.48 + i) * 0.05);

      var cGrad = ctx.createLinearGradient(-bw * 0.5, 0, bw * 0.5, 0);
      if (c.tint === 'shadow') {
        ctx.globalCompositeOperation = 'source-over';
        fillSmoothBellGradient(cGrad, '3, 6, 10', 0.42 * env);
      } else {
        ctx.globalCompositeOperation = 'screen';
        var cRgb = c.tint === 'jade'
          ? '122, 208, 182'
          : (c.tint === 'silver' ? '196, 214, 228' : '96, 164, 224');
        fillSmoothBellGradient(cGrad, cRgb, c.alpha * env);
      }
      ctx.fillStyle = cGrad;
      ctx.fillRect(-bw * 0.5, -bh * 0.5, bw, bh);
      ctx.restore();
    }

    // 6. Soft counter-sweeping volumetric shafts
    for (var j = 0; j < SHAFTS.length; j++) {
      var r = SHAFTS[j];
      var swing = Math.sin(t * r.speed * r.dir + r.phase) * r.amp;
      var shimmer = 0.62 + 0.38 * Math.sin(t * (r.speed * 1.5) + r.phase * 1.8);
      var rx = w * (r.base + swing + pointerX * 0.045);
      var ry = h * 0.34;
      var rw = diag * r.width * (0.88 + 0.20 * Math.cos(t * r.speed + r.phase));
      var rh = diag * 1.6;

      ctx.save();
      ctx.translate(rx, ry);
      ctx.rotate(r.angle + Math.sin(t * 0.58 + r.phase) * 0.065);

      var rGrad = ctx.createLinearGradient(-rw * 0.5, 0, rw * 0.5, 0);
      if (r.tint === 'shadow') {
        ctx.globalCompositeOperation = 'source-over';
        fillSmoothBellGradient(rGrad, '3, 6, 11', 0.44 * shimmer);
      } else {
        ctx.globalCompositeOperation = 'screen';
        var rRgb = r.tint === 'jade'
          ? '144, 224, 196'
          : (r.tint === 'silver' ? '214, 230, 244' : '118, 184, 238');
        fillSmoothBellGradient(rGrad, rRgb, r.alpha * shimmer);
      }
      ctx.fillStyle = rGrad;
      ctx.fillRect(-rw * 0.5, -rh * 0.5, rw, rh);
      ctx.restore();
    }

    // 7. Soft bottom grounding vignette
    ctx.globalCompositeOperation = 'source-over';
    var vig = ctx.createLinearGradient(0, h * 0.56, 0, h);
    vig.addColorStop(0.0, 'rgba(5, 8, 13, 0)');
    vig.addColorStop(1.0, 'rgba(4, 6, 10, 0.58)');
    ctx.fillStyle = vig;
    ctx.fillRect(0, h * 0.56, w, h * 0.44);
  }

  function drawLightScene(t, w, h, diag) {
    // 1. Rich architectural Nordic cerulean -> pearl-celadon -> mineral-jade sky gradient
    var skyBase = ctx.createLinearGradient(0, 0, w, h);
    skyBase.addColorStop(0.0, '#aec9de');
    skyBase.addColorStop(0.48, '#cce0da');
    skyBase.addColorStop(1.0, '#b4d0c7');
    ctx.fillStyle = skyBase;
    ctx.fillRect(0, 0, w, h);

    // 2. Off-center right deep emerald-cobalt horizon depth bloom
    var lhx = w * (0.83 + pointerX * 0.055 + Math.sin(t * 0.54) * 0.095);
    var lhy = h * (0.45 + pointerY * 0.045 + Math.cos(t * 0.42) * 0.085);
    var lHorizon = ctx.createRadialGradient(lhx, lhy, w * 0.02, lhx, lhy, diag * 0.76);
    lHorizon.addColorStop(0.0, 'rgba(22, 96, 84, 0.48)');
    lHorizon.addColorStop(0.34, 'rgba(32, 84, 138, 0.38)');
    lHorizon.addColorStop(0.68, 'rgba(68, 126, 122, 0.15)');
    lHorizon.addColorStop(1.0, 'rgba(180, 208, 199, 0)');
    ctx.fillStyle = lHorizon;
    ctx.fillRect(0, 0, w, h);

    // 3. Upper-left warm sunlit alpine source glow
    var sunX = w * (0.16 - pointerX * 0.04 + Math.cos(t * 0.46) * 0.085);
    var sunY = h * (0.12 - pointerY * 0.035 + Math.sin(t * 0.56) * 0.07);
    var sunGlow = ctx.createRadialGradient(sunX, sunY, 0, sunX, sunY, diag * 0.60);
    sunGlow.addColorStop(0.0, 'rgba(255, 252, 242, 0.90)');
    sunGlow.addColorStop(0.36, 'rgba(242, 248, 245, 0.48)');
    sunGlow.addColorStop(1.0, 'rgba(204, 224, 218, 0)');
    ctx.fillStyle = sunGlow;
    ctx.fillRect(0, 0, w, h);

    // 4. Lower-left deep slate-jade counterbalance bloom
    var llx = w * (0.14 + Math.sin(t * 0.60 + 1.4) * 0.09);
    var lly = h * (0.82 + Math.cos(t * 0.48 + 0.8) * 0.07);
    var llGrad = ctx.createRadialGradient(llx, lly, 0, llx, lly, diag * 0.52);
    llGrad.addColorStop(0.0, 'rgba(28, 88, 116, 0.32)');
    llGrad.addColorStop(0.52, 'rgba(38, 102, 88, 0.16)');
    llGrad.addColorStop(1.0, 'rgba(180, 208, 199, 0)');
    ctx.fillStyle = llGrad;
    ctx.fillRect(0, 0, w, h);

    // 5. Streaming dual-polarity curtains (luminous white sun-sheets + deep mineral-teal shadow bands)
    ctx.globalCompositeOperation = 'source-over';
    for (var i = 0; i < CURTAINS.length; i++) {
      var c = CURTAINS[i];
      var u = wrap01(c.seed + t * c.flow);
      var env = Math.pow(Math.sin(u * Math.PI), 1.4);
      var cx = w * (-0.24 + u * 1.48 + pointerX * 0.04);
      var cy = h * 0.36;
      var bw = diag * c.width;
      var bh = diag * 1.55;

      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(c.angle + Math.sin(t * 0.48 + i) * 0.05);

      var lGrad = ctx.createLinearGradient(-bw * 0.5, 0, bw * 0.5, 0);
      if (i % 2 === 0) {
        fillSmoothBellGradient(lGrad, '255, 255, 255', 0.62 * env);
      } else {
        var sRgb = c.tint === 'jade' ? '20, 90, 76' : '26, 74, 122';
        fillSmoothBellGradient(lGrad, sRgb, 0.28 * env);
      }
      ctx.fillStyle = lGrad;
      ctx.fillRect(-bw * 0.5, -bh * 0.5, bw, bh);
      ctx.restore();
    }

    // 6. Soft counter-sweeping sunlit volumetric shafts & prismatic teal caustics
    for (var j = 0; j < SHAFTS.length; j++) {
      var r = SHAFTS[j];
      var swing = Math.sin(t * r.speed * r.dir + r.phase) * r.amp;
      var shimmer = 0.65 + 0.35 * Math.sin(t * (r.speed * 1.5) + r.phase * 1.8);
      var rx = w * (r.base + swing + pointerX * 0.045);
      var ry = h * 0.34;
      var rw = diag * r.width * (0.88 + 0.20 * Math.cos(t * r.speed + r.phase));
      var rh = diag * 1.6;

      ctx.save();
      ctx.translate(rx, ry);
      ctx.rotate(r.angle + Math.sin(t * 0.58 + r.phase) * 0.065);

      var rGrad = ctx.createLinearGradient(-rw * 0.5, 0, rw * 0.5, 0);
      if (r.tint === 'shadow' || r.tint === 'jade') {
        ctx.globalCompositeOperation = 'source-over';
        var dRgb = r.tint === 'jade' ? '18, 92, 78' : '24, 70, 118';
        fillSmoothBellGradient(rGrad, dRgb, 0.26 * shimmer);
      } else {
        ctx.globalCompositeOperation = 'screen';
        fillSmoothBellGradient(rGrad, '255, 255, 255', 0.72 * shimmer);
      }
      ctx.fillStyle = rGrad;
      ctx.fillRect(-rw * 0.5, -rh * 0.5, rw, rh);
      ctx.restore();
    }
  }

  function drawFrame(now) {
    var speedScale = reducedQuery.matches ? 0.55 : 1.0;
    var t = (now - startTs) * 0.001 * speedScale;
    pointerX += (pointerTargetX - pointerX) * 0.06;
    pointerY += (pointerTargetY - pointerY) * 0.06;

    var w = width;
    var h = height;
    var diag = Math.hypot(w, h);

    ctx.globalCompositeOperation = 'source-over';
    if (isDarkTheme()) {
      drawDarkScene(t, w, h, diag);
    } else {
      drawLightScene(t, w, h, diag);
    }
  }

  function tick(now) {
    if (!running) return;
    drawFrame(now);
    rafId = window.requestAnimationFrame(tick);
  }

  function start() {
    if (document.hidden) {
      running = false;
      drawFrame(performance.now());
      return;
    }
    if (running) return;
    running = true;
    rafId = window.requestAnimationFrame(tick);
  }

  function stop() {
    running = false;
    if (rafId) {
      window.cancelAnimationFrame(rafId);
      rafId = 0;
    }
  }

  window.addEventListener('resize', function () {
    resize();
    if (!running) drawFrame(performance.now());
  }, { passive: true });

  window.addEventListener('pointermove', function (e) {
    if (!window.innerWidth || !window.innerHeight) return;
    pointerTargetX = ((e.clientX / window.innerWidth) - 0.5) * 2;
    pointerTargetY = ((e.clientY / window.innerHeight) - 0.5) * 2;
  }, { passive: true });

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stop();
    else start();
  });

  window.PrismLoginAmbient = {
    redraw: function () {
      drawFrame(performance.now());
    }
  };

  resize();
  start();
})();
