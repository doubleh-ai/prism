/* ═══════════════════════════════════════════════════════════════════════════
   Prism — Volumetric Prismatic Light-Shaft Engine for /login
   Smooth GPU-composited atmospheric caustics, theme-reactive, reduced-motion safe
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

  var SHAFTS = [
    { pos: -0.18, width: 0.22, angle: -0.56, speed: 0.21, amp: 0.055, phase: 0.2, alpha: 0.20, tint: 'cool' },
    { pos: 0.04,  width: 0.16, angle: -0.52, speed: 0.31, amp: 0.045, phase: 1.5, alpha: 0.16, tint: 'jade' },
    { pos: 0.23,  width: 0.28, angle: -0.58, speed: 0.17, amp: 0.065, phase: 2.9, alpha: 0.22, tint: 'silver' },
    { pos: 0.44,  width: 0.19, angle: -0.50, speed: 0.26, amp: 0.050, phase: 4.1, alpha: 0.15, tint: 'cool' },
    { pos: 0.66,  width: 0.25, angle: -0.55, speed: 0.19, amp: 0.060, phase: 5.3, alpha: 0.19, tint: 'jade' },
    { pos: 0.86,  width: 0.21, angle: -0.48, speed: 0.24, amp: 0.042, phase: 0.9, alpha: 0.17, tint: 'silver' }
  ];

  function isDarkTheme() {
    var root = document.documentElement;
    return root.classList.contains('dark') || root.getAttribute('data-theme') === 'dark';
  }

  function resize() {
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var scale = 0.55 * dpr;
    width = Math.max(320, Math.round(window.innerWidth * scale));
    height = Math.max(240, Math.round(window.innerHeight * scale));
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
  }

  function drawFrame(now) {
    var t = (now - startTs) * 0.001;
    pointerX += (pointerTargetX - pointerX) * 0.045;
    pointerY += (pointerTargetY - pointerY) * 0.045;

    var dark = isDarkTheme();
    var w = width;
    var h = height;
    var diag = Math.hypot(w, h);

    ctx.globalCompositeOperation = 'source-over';

    if (dark) {
      // 1. Deep obsidian-charcoal base
      ctx.fillStyle = '#06090d';
      ctx.fillRect(0, 0, w, h);

      // 2. Off-center right atmospheric horizon bloom (silver-slate -> deep cobalt-jade -> black)
      var hx = w * (0.87 + pointerX * 0.028 + Math.sin(t * 0.16) * 0.02);
      var hy = h * (0.44 + pointerY * 0.025 + Math.cos(t * 0.13) * 0.025);
      var horizonGrad = ctx.createRadialGradient(hx, hy, w * 0.02, hx, hy, diag * 0.78);
      horizonGrad.addColorStop(0.0, 'rgba(128, 146, 156, 0.52)');
      horizonGrad.addColorStop(0.24, 'rgba(38, 82, 118, 0.56)');
      horizonGrad.addColorStop(0.48, 'rgba(20, 62, 66, 0.34)');
      horizonGrad.addColorStop(0.76, 'rgba(8, 14, 20, 0.08)');
      horizonGrad.addColorStop(1.0, 'rgba(6, 9, 13, 0)');
      ctx.fillStyle = horizonGrad;
      ctx.fillRect(0, 0, w, h);

      // 3. Upper-left deep sapphire-teal sky depth
      var ulx = w * (0.20 - pointerX * 0.02 + Math.cos(t * 0.14) * 0.03);
      var uly = h * (0.14 - pointerY * 0.02 + Math.sin(t * 0.18) * 0.02);
      var skyGrad = ctx.createRadialGradient(ulx, uly, 0, ulx, uly, diag * 0.66);
      skyGrad.addColorStop(0.0, 'rgba(34, 72, 108, 0.44)');
      skyGrad.addColorStop(0.45, 'rgba(22, 58, 62, 0.22)');
      skyGrad.addColorStop(1.0, 'rgba(6, 9, 13, 0)');
      ctx.fillStyle = skyGrad;
      ctx.fillRect(0, 0, w, h);

      // 4. Lower-left warm silver-champagne caustic reflection
      var llx = w * (0.11 + Math.sin(t * 0.19 + 1.1) * 0.035);
      var lly = h * (0.76 + Math.cos(t * 0.15 + 0.6) * 0.03);
      var warmGrad = ctx.createRadialGradient(llx, lly, 0, llx, lly, diag * 0.44);
      warmGrad.addColorStop(0.0, 'rgba(148, 146, 138, 0.22)');
      warmGrad.addColorStop(0.42, 'rgba(72, 86, 96, 0.12)');
      warmGrad.addColorStop(1.0, 'rgba(6, 9, 13, 0)');
      ctx.fillStyle = warmGrad;
      ctx.fillRect(0, 0, w, h);

      // 5. Diagonal volumetric prismatic light shafts
      ctx.globalCompositeOperation = 'screen';
      for (var i = 0; i < SHAFTS.length; i++) {
        var s = SHAFTS[i];
        var drift = Math.sin(t * s.speed + s.phase) * s.amp;
        var pulse = 0.72 + 0.28 * Math.sin(t * (s.speed * 1.35) + s.phase * 1.7);
        var cx = w * (s.pos + drift + pointerX * 0.022);
        var cy = h * 0.36;
        var bw = diag * s.width * (0.92 + 0.12 * Math.cos(t * s.speed + s.phase));
        var bh = diag * 1.45;
        var a = s.alpha * pulse;

        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(s.angle);

        var beamGrad = ctx.createLinearGradient(-bw * 0.5, 0, bw * 0.5, 0);
        var coreRgb = s.tint === 'jade'
          ? '138, 196, 174'
          : (s.tint === 'silver' ? '186, 202, 216' : '116, 168, 212');
        beamGrad.addColorStop(0.0, 'rgba(' + coreRgb + ', 0)');
        beamGrad.addColorStop(0.28, 'rgba(' + coreRgb + ', ' + (a * 0.42).toFixed(4) + ')');
        beamGrad.addColorStop(0.50, 'rgba(' + coreRgb + ', ' + a.toFixed(4) + ')');
        beamGrad.addColorStop(0.72, 'rgba(' + coreRgb + ', ' + (a * 0.38).toFixed(4) + ')');
        beamGrad.addColorStop(1.0, 'rgba(' + coreRgb + ', 0)');

        ctx.fillStyle = beamGrad;
        ctx.fillRect(-bw * 0.5, -bh * 0.5, bw, bh);
        ctx.restore();
      }

      // 6. Soft bottom vignette grounding
      ctx.globalCompositeOperation = 'source-over';
      var vig = ctx.createLinearGradient(0, h * 0.52, 0, h);
      vig.addColorStop(0.0, 'rgba(6, 9, 13, 0)');
      vig.addColorStop(1.0, 'rgba(5, 7, 10, 0.68)');
      ctx.fillStyle = vig;
      ctx.fillRect(0, h * 0.52, w, h * 0.48);
    } else {
      // Light mode: luminous pearl-mineral atmosphere with jade-slate sunbeams
      ctx.fillStyle = '#edf2ee';
      ctx.fillRect(0, 0, w, h);

      var lhx = w * (0.85 + pointerX * 0.025 + Math.sin(t * 0.16) * 0.02);
      var lhy = h * (0.38 + pointerY * 0.02 + Math.cos(t * 0.13) * 0.02);
      var lHorizon = ctx.createRadialGradient(lhx, lhy, w * 0.02, lhx, lhy, diag * 0.75);
      lHorizon.addColorStop(0.0, 'rgba(45, 107, 88, 0.20)');
      lHorizon.addColorStop(0.36, 'rgba(56, 108, 138, 0.14)');
      lHorizon.addColorStop(0.75, 'rgba(210, 224, 216, 0.08)');
      lHorizon.addColorStop(1.0, 'rgba(237, 242, 238, 0)');
      ctx.fillStyle = lHorizon;
      ctx.fillRect(0, 0, w, h);

      var lulx = w * (0.18 - pointerX * 0.02);
      var luly = h * 0.16;
      var lSky = ctx.createRadialGradient(lulx, luly, 0, lulx, luly, diag * 0.62);
      lSky.addColorStop(0.0, 'rgba(72, 128, 114, 0.16)');
      lSky.addColorStop(0.55, 'rgba(98, 138, 158, 0.08)');
      lSky.addColorStop(1.0, 'rgba(237, 242, 238, 0)');
      ctx.fillStyle = lSky;
      ctx.fillRect(0, 0, w, h);

      for (var j = 0; j < SHAFTS.length; j++) {
        var ls = SHAFTS[j];
        var lDrift = Math.sin(t * ls.speed + ls.phase) * ls.amp;
        var lPulse = 0.72 + 0.28 * Math.sin(t * (ls.speed * 1.3) + ls.phase);
        var lcx = w * (ls.pos + lDrift + pointerX * 0.02);
        var lcy = h * 0.34;
        var lbw = diag * ls.width;
        var lbh = diag * 1.4;
        var la = ls.alpha * 0.95 * lPulse;

        ctx.save();
        ctx.translate(lcx, lcy);
        ctx.rotate(ls.angle);
        var lBeam = ctx.createLinearGradient(-lbw * 0.5, 0, lbw * 0.5, 0);
        var lRgb = ls.tint === 'jade' ? '45, 107, 88' : (ls.tint === 'silver' ? '255, 255, 255' : '58, 112, 146');
        var mult = ls.tint === 'silver' ? 1.85 : 0.52;
        lBeam.addColorStop(0.0, 'rgba(' + lRgb + ', 0)');
        lBeam.addColorStop(0.5, 'rgba(' + lRgb + ', ' + Math.min(0.42, la * mult).toFixed(4) + ')');
        lBeam.addColorStop(1.0, 'rgba(' + lRgb + ', 0)');
        ctx.fillStyle = lBeam;
        ctx.fillRect(-lbw * 0.5, -lbh * 0.5, lbw, lbh);
        ctx.restore();
      }
    }
  }

  function tick(now) {
    if (!running) return;
    drawFrame(now);
    rafId = window.requestAnimationFrame(tick);
  }

  function start() {
    if (reducedQuery.matches || document.hidden) {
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

  if (typeof reducedQuery.addEventListener === 'function') {
    reducedQuery.addEventListener('change', function () {
      if (reducedQuery.matches) {
        stop();
        drawFrame(performance.now());
      } else {
        start();
      }
    });
  }

  window.PrismLoginAmbient = {
    redraw: function () {
      drawFrame(performance.now());
    }
  };

  resize();
  start();
})();
