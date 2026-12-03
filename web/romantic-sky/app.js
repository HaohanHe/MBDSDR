/* MBDSDR · 星穹 —— 浪漫层渲染与交互
 * 事实源：MB.celestial / MB.astro（仓库 MIT，跨语言金标准对拍）。
 * 本文件只负责「看」与「摸」：不产生任何天文数值，不伪造任何观测数据。
 */
(function () {
  "use strict";
  const C = window.MBDSDR.celestial, A = window.MBDSDR.astro, CAT = window.MBDSDR.SKYCAT;
  const D2R = Math.PI / 180, R2D = 180 / Math.PI;
  const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
  const $ = (s) => document.querySelector(s);

  /* ---------------- 状态 ---------------- */
  const S = {
    site: { lat: 40.0, lon: 116.4, name: "北京" },
    time: { minutes: 0 },
    rate: 1,                 // 模拟倍率；1 = 实时
    running: true,
    glow: 1.0,
    twinkle: true,
    lines: true,
    labels: true,
    dso: true,
    atmosphere: true,
    theme: "midnight",
    picked: null,
    muted: false,
    audioReady: false,
  };
  C.TIME.baseUnix = Date.now() / 1000;   // 缺省＝真实此刻（实时口径）
  C.TIME.kernelAttached = false;
  C.TIME.demoStart = false;
  C.V.bortle = 3;

  /* 首屏观测条件：若真实此刻当地是白天，把模拟时刻种子设为当地 22:00。
   * 这是**观测条件设定**（与上游 31-celestial 同口径），不是伪造观测数据；
   * HUD 明写「夜间设定」，「回到此刻」一键回到真实时刻。 */
  S.nightSeed = false;
  function seedNight() {
    const sun = C.sunAltAz({ site: S.site, time: { minutes: 0 } });
    S.nightSeed = false;
    if (sun.alt <= -6) return;
    const d = new Date();
    let base = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) / 1000
      + (22 - S.site.lon / 15) * 3600;
    if (base > Date.now() / 1000) base -= 86400;
    C.TIME.baseUnix = base;
    S.nightSeed = true;
  }
  seedNight();

  const THEMES = {
    midnight: { name: "子夜", zenith: [4, 6, 15], mid: [10, 16, 36], horizon: [24, 34, 66], line: [245, 199, 106], accent: "#59e3ff" },
    dusk:     { name: "晨昏", zenith: [10, 8, 24], mid: [38, 20, 44], horizon: [122, 52, 62], line: [255, 176, 120], accent: "#ff7a9c" },
    polar:    { name: "极夜", zenith: [2, 8, 10], mid: [6, 22, 26], horizon: [16, 48, 52], line: [157, 255, 87], accent: "#9dff57" },
  };

  /* ---------------- 画布 ---------------- */
  const cv = $("#sky"), ctx = cv.getContext("2d");
  let W = 0, H = 0, DPR = 1;
  function resize() {
    DPR = clamp(window.devicePixelRatio || 1, 1, 2);
    W = cv.clientWidth; H = cv.clientHeight;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  }
  window.addEventListener("resize", resize);

  /* 星点精灵：按色温桶预渲染辉光，避免每帧 25k 次 radialGradient */
  const SPRITES = [];
  function sprite(warm, r) {
    const key = Math.round(clamp(warm, -0.09, 0.09) * 100) + "|" + Math.round(r * 2);
    if (SPRITES[key]) return SPRITES[key];
    const size = Math.ceil(r * 8) + 4;
    const c = document.createElement("canvas");
    c.width = c.height = size * 2;
    const g = c.getContext("2d");
    const t = clamp((warm + 0.09) / 0.18, 0, 1);
    const cr = Math.round(214 + t * 41), cg = Math.round(228 - t * 26), cb = Math.round(255 - t * 74);
    const grad = g.createRadialGradient(size, size, 0, size, size, size);
    grad.addColorStop(0, `rgba(255,255,255,1)`);
    grad.addColorStop(0.18, `rgba(${cr},${cg},${cb},0.95)`);
    grad.addColorStop(0.42, `rgba(${cr},${cg},${cb},0.28)`);
    grad.addColorStop(1, `rgba(${cr},${cg},${cb},0)`);
    g.fillStyle = grad; g.fillRect(0, 0, size * 2, size * 2);
    SPRITES[key] = c; return c;
  }

  /* ---------------- 天空底色（真实晨昏亮度模型 → 色带） ---------------- */
  function skyColors(sunAlt) {
    const th = THEMES[S.theme];
    const L = A.skyBrightnessMagArcsec2(sunAlt);          // mag/arcsec²，真实模型
    const night = clamp((L - 8) / (21.6 - 8), 0, 1);      // 0=白昼 1=全夜
    const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
    const dayZ = [126, 168, 214], dayH = [214, 226, 236];
    const zen = mix(dayZ, th.zenith, night);
    const hor = mix(dayH, th.horizon, night);
    const mid = mix(mix(dayZ, dayH, 0.5), th.mid, night);
    // 晨昏玫瑰带：太阳在 -8°..+2° 时地平附近泛玫瑰/琥珀
    const rose = clamp(1 - Math.abs(sunAlt + 3) / 7, 0, 1);
    return { zen, mid, hor, night, rose, sunAlt };
  }

  function drawBackground(sc) {
    const g = ctx.createLinearGradient(0, 0, 0, H);
    const rgb = (a) => `rgb(${a[0]},${a[1]},${a[2]})`;
    g.addColorStop(0, rgb(sc.zen));
    g.addColorStop(0.62, rgb(sc.mid));
    g.addColorStop(1, rgb(sc.hor));
    ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
    if (sc.rose > 0.02 && S.atmosphere) {
      const sun = C.sunAltAz(state());
      const p = C.projectAltAz(sun.az, Math.max(sun.alt, -6), W, H);
      const cx = p ? p.x : W / 2, cy = p ? p.y : H;
      const rg = ctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(W, H) * 0.75);
      rg.addColorStop(0, `rgba(255,138,96,${0.34 * sc.rose})`);
      rg.addColorStop(0.35, `rgba(255,122,156,${0.16 * sc.rose})`);
      rg.addColorStop(1, "rgba(255,122,156,0)");
      ctx.fillStyle = rg; ctx.fillRect(0, 0, W, H);
    }
  }

  /* 地平与方位：示意地平（不是实测地形），如实标注 */
  function drawHorizon() {
    const pts = [];
    for (let az = 0; az <= 360; az += 4) {
      const p = C.projectAltAz(az, 0, W, H);
      if (p) pts.push(p);
    }
    if (pts.length > 2) {
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (const p of pts) ctx.lineTo(p.x, p.y);
      ctx.lineTo(W + 40, H + 40); ctx.lineTo(-40, H + 40); ctx.closePath();
      ctx.fillStyle = "rgba(3,5,10,0.88)"; ctx.fill();
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (const p of pts) ctx.lineTo(p.x, p.y);
      ctx.strokeStyle = "rgba(245,199,106,0.35)"; ctx.lineWidth = 1; ctx.stroke();
    }
    ctx.font = "11px 'Noto Sans SC',system-ui,sans-serif";
    ctx.textAlign = "center";
    const cards = [[0, "北"], [90, "东"], [180, "南"], [270, "西"]];
    for (const [az, t] of cards) {
      const p = C.projectAltAz(az, 1.6, W, H);
      if (!p) continue;
      ctx.fillStyle = "rgba(244,234,216,0.62)";
      ctx.fillText(t, p.x, p.y);
    }
  }

  /* ---------------- 主绘制 ---------------- */
  let shownPositions = [];
  function state() { return { site: S.site, time: S.time }; }

  function draw(dt) {
    C.step(dt, state());
    const st = state();
    const sun = C.sunAltAz(st);
    const sc = skyColors(sun.alt);
    drawBackground(sc);

    const L = C.effectiveLimit(C.V.fov, C.V.bortle, sun.alt);
    const th = THEMES[S.theme];
    const now = performance.now() / 1000;

    /* 星座连线：真实星表连线表，金色细线 */
    if (S.lines) {
      ctx.lineWidth = 1;
      ctx.strokeStyle = `rgba(${th.line[0]},${th.line[1]},${th.line[2]},0.30)`;
      const nv = {};
      for (const key of Object.keys(CAT.lines)) {
        for (const [a, b] of CAT.lines[key]) {
          const va = nv[a] || (nv[a] = C.namedVector(a, st));
          const vb = nv[b] || (nv[b] = C.namedVector(b, st));
          if (!va || !vb) continue;
          const seg = C.projectSegment(va, vb, W, H);
          if (!seg) continue;
          ctx.beginPath(); ctx.moveTo(seg[0].x, seg[0].y); ctx.lineTo(seg[1].x, seg[1].y); ctx.stroke();
        }
      }
    }

    /* 恒星：真实星表 + 真实消光/极限星等；辉光与闪烁只改显示不改数据 */
    shownPositions = [];
    const glow = S.glow;
    const res = C.eachStar(st, W, H, (sx, sy, sty, mag, bv, altDeg, i) => {
      let a = sty.a * (0.35 + 0.65 * sc.night);
      if (S.twinkle) a *= 0.86 + 0.14 * Math.sin(now * (1.7 + (i % 7) * 0.31) + i);
      const r = sty.r * (0.8 + 0.5 * glow);
      const sp = sprite(sty.warm, r);
      const size = r * 8 * (0.7 + 0.6 * glow);
      ctx.globalAlpha = clamp(a, 0, 1);
      ctx.drawImage(sp, sx - size / 2, sy - size / 2, size, size);
      shownPositions.push([sx, sy, i, mag]);
    });
    ctx.globalAlpha = 1;

    /* 深空天体：真实 Messier/NGC 子集，环标记＋中文名，不画假贴图 */
    if (S.dso) {
      const ds = C.dsoScreen(st, W, H, L);
      ctx.font = "10px 'Noto Sans SC',system-ui,sans-serif";
      for (const d of ds) {
        const rad = clamp((d.d.size || 6) * 0.16 * (100 / C.V.fov), 2.5, 26);
        ctx.strokeStyle = "rgba(122,162,255,0.55)";
        ctx.lineWidth = 1;
        ctx.beginPath(); ctx.ellipse(d.p.x, d.p.y, rad, rad * 0.72, 0.4, 0, Math.PI * 2); ctx.stroke();
        if (C.V.fov < 70) {
          ctx.fillStyle = "rgba(122,162,255,0.75)";
          ctx.textAlign = "left";
          ctx.fillText(d.d.zh || d.d.n, d.p.x + rad + 3, d.p.y + 3);
        }
      }
    }

    /* 太阳：真实低精度位置；在地平上才画盘 */
    if (sun.alt > -1.5) {
      const p = C.projectAltAz(sun.az, sun.alt, W, H);
      if (p) {
        const rg = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, 90);
        rg.addColorStop(0, "rgba(255,236,190,0.95)");
        rg.addColorStop(0.12, "rgba(255,196,110,0.55)");
        rg.addColorStop(1, "rgba(255,176,84,0)");
        ctx.fillStyle = rg; ctx.beginPath(); ctx.arc(p.x, p.y, 90, 0, 7); ctx.fill();
        ctx.fillStyle = "#fff6dd"; ctx.beginPath(); ctx.arc(p.x, p.y, 7, 0, 7); ctx.fill();
      }
    }

    /* 命名星标签：真实中文名 */
    if (S.labels) {
      const ns = C.namedScreen(st, W, H);
      ctx.font = "11px 'Noto Serif SC','Songti SC',serif";
      ctx.textAlign = "left";
      for (const k of Object.keys(ns)) {
        const e = ns[k];
        if (e.s.mag > 2.6 && C.V.fov > 60) continue;
        ctx.fillStyle = "rgba(244,234,216,0.78)";
        ctx.fillText(e.s.zh || e.s.name, e.p.x + 7, e.p.y - 6);
      }
    }

    drawHorizon();

    /* 选中星标记 */
    if (S.picked) {
      const v = C.namedVector(S.picked, st);
      const p = v && C.toScreen(v, W, H);
      if (p) {
        ctx.strokeStyle = "#ff7a9c"; ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.arc(p.x, p.y, 13 + 2 * Math.sin(now * 2.4), 0, 7); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(p.x - 20, p.y); ctx.lineTo(p.x - 13, p.y);
        ctx.moveTo(p.x + 13, p.y); ctx.lineTo(p.x + 20, p.y);
        ctx.moveTo(p.x, p.y - 20); ctx.lineTo(p.x, p.y - 13);
        ctx.moveTo(p.x, p.y + 13); ctx.lineTo(p.x, p.y + 20); ctx.stroke();
      }
    }
    return { shown: res.shown, L, sunAlt: sun.alt };
  }

  /* ---------------- HUD / 信息卡 ---------------- */
  function fmtTime(unix) {
    const d = new Date(unix * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())} UTC`;
  }
  function updateHud(info) {
    const unix = C.simUnix(state());
    $("#hudTime").textContent = fmtTime(unix);
    $("#hudMode").textContent = S.rate !== 1 ? `模拟 ×${S.rate}` : (!S.running ? "暂停" : (S.nightSeed ? "夜间设定 ×1" : "实时"));
    $("#hudMode").className = "chip " + (S.rate === 1 && S.running && !S.nightSeed ? "live" : "sim");
    $("#hudSun").textContent = `太阳 ${info.sunAlt.toFixed(1)}°`;
    $("#hudLimit").textContent = `极限 ${info.L.toFixed(2)} 等`;
    $("#hudCount").textContent = `${info.shown} 颗在画`;
    $("#hudLst").textContent = `LST ${(C.lstDeg(C.nowJd(state()), S.site.lon) / 15).toFixed(2)} h`;
    $("#hudSite").textContent = `${S.site.name} ${S.site.lat.toFixed(1)}°, ${S.site.lon.toFixed(1)}°`;
  }

  const NAMED_BY_NAME = {}; for (const s of CAT.named) NAMED_BY_NAME[s.n] = s;
  function showCard(name) {
    const s = NAMED_BY_NAME[name];
    const card = $("#card");
    if (!s) { card.classList.remove("on"); return; }
    S.picked = name;
    $("#cardZh").textContent = s.zh || s.n;
    $("#cardEn").textContent = s.n;
    $("#cardCon").textContent = (CAT.constellations[conOf(name)] || {}).zh || "";
    $("#cardMag").textContent = s.m.toFixed(2);
    $("#cardLy").textContent = s.ly ? `${s.ly} 光年` : "距离缺测";
    $("#cardSp").textContent = s.sp || "光谱缺测";
    $("#cardNote").textContent = s.note || "该星暂无注记。";
    card.classList.add("on");
    chime();
  }
  function conOf(name) {
    for (const k of Object.keys(CAT.lines))
      if (CAT.lines[k].some(([a, b]) => a === name || b === name)) return k;
    return "";
  }

  /* ---------------- 声音：环境_pad + 选星铃 ---------------- */
  let AC = null, padGain = null;
  function audio() {
    if (AC) return AC;
    AC = new (window.AudioContext || window.webkitAudioContext)();
    padGain = AC.createGain(); padGain.gain.value = S.muted ? 0 : 0.05;
    padGain.connect(AC.destination);
    const mk = (f, type, g) => {
      const o = AC.createOscillator(), gn = AC.createGain();
      o.type = type; o.frequency.value = f; gn.gain.value = g;
      o.connect(gn); gn.connect(padGain); o.start();
      return o;
    };
    mk(55, "sine", 0.5); mk(82.4, "sine", 0.32); mk(110, "triangle", 0.12);
    const lfo = AC.createOscillator(), lg = AC.createGain();
    lfo.frequency.value = 0.07; lg.gain.value = 0.02;
    lfo.connect(lg); lg.connect(padGain.gain); lfo.start();
    S.audioReady = true;
    return AC;
  }
  function chime() {
    if (S.muted) return;
    const ac = audio(); if (ac.state === "suspended") ac.resume();
    const o = ac.createOscillator(), g = ac.createGain();
    o.type = "sine"; o.frequency.value = 880 + Math.random() * 220;
    g.gain.setValueAtTime(0.0001, ac.currentTime);
    g.gain.exponentialRampToValueAtTime(0.12, ac.currentTime + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, ac.currentTime + 1.1);
    o.connect(g); g.connect(ac.destination); o.start(); o.stop(ac.currentTime + 1.2);
  }
  function setMuted(m) {
    S.muted = m;
    if (padGain) padGain.gain.value = m ? 0 : 0.05;
    const b = $("#mute");
    b.textContent = m ? "🔇 声音关" : "🔊 声音开";
    b.classList.toggle("off", m);
  }

  /* ---------------- 交互 ---------------- */
  let drag = null;
  cv.addEventListener("pointerdown", (e) => {
    audio(); if (AC.state === "suspended") AC.resume();
    drag = { x: e.clientX, y: e.clientY, az: C.V.azTarget, alt: C.V.altTarget, moved: 0 };
    cv.setPointerCapture(e.pointerId);
  });
  cv.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    drag.moved += Math.abs(dx) + Math.abs(dy);
    const k = C.V.fov / H;
    C.panTo(drag.az - dx * k, drag.alt + dy * k);
    drag.x = e.clientX; drag.y = e.clientY; drag.az = C.V.azTarget; drag.alt = C.V.altTarget;
  });
  cv.addEventListener("pointerup", (e) => {
    const wasDrag = drag && drag.moved > 6;
    drag = null;
    if (wasDrag) return;
    const r = cv.getBoundingClientRect();
    const px = e.clientX - r.left, py = e.clientY - r.top;
    let best = null, bd = 14;
    for (const [sx, sy, i, mag] of shownPositions) {
      const d = Math.hypot(sx - px, sy - py);
      if (d < bd) { bd = d; best = i; }
    }
    if (best == null) { S.picked = null; $("#card").classList.remove("on"); return; }
    const s = CAT.stars[best];
    const ra = s[0] / 1000, dec = s[1] / 1000;
    let name = null;
    for (const n of CAT.named)
      if (Math.abs(n.ra - ra) < 0.02 && Math.abs(n.dec - dec) < 0.02) { name = n.n; break; }
    if (name) showCard(name);
    else {
      S.picked = null;
      const card = $("#card");
      $("#cardZh").textContent = `HIP 星表第 ${best} 号`;
      $("#cardEn").textContent = `RA ${ra.toFixed(2)}° · Dec ${dec.toFixed(2)}°`;
      $("#cardCon").textContent = "";
      $("#cardMag").textContent = (s[2] / 100).toFixed(2);
      $("#cardLy").textContent = "未命名星";
      $("#cardSp").textContent = `B−V ${(s[3] / 100).toFixed(2)}`;
      $("#cardNote").textContent = "该星在 HYG v4.1 中无专名注记；读数来自星表原值。";
      card.classList.add("on");
      chime();
    }
  });
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = cv.getBoundingClientRect();
    C.zoom(Math.pow(1.0016, e.deltaY), e.clientX - r.left, e.clientY - r.top, W, H);
    $("#fov").value = C.V.fovTarget.toFixed(1);
    $("#fovVal").textContent = C.V.fovTarget.toFixed(0) + "°";
  }, { passive: false });
  cv.addEventListener("dblclick", (e) => {
    const r = cv.getBoundingClientRect();
    const u = C.unproject(e.clientX - r.left, e.clientY - r.top, W, H);
    if (u) C.panTo(u.az, u.alt);
  });

  window.addEventListener("keydown", (e) => {
    if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) return;
    const step = C.V.fov * 0.06;
    if (e.key === "ArrowLeft") C.panTo(C.V.azTarget - step, C.V.altTarget);
    else if (e.key === "ArrowRight") C.panTo(C.V.azTarget + step, C.V.altTarget);
    else if (e.key === "ArrowUp") C.panTo(C.V.azTarget, C.V.altTarget + step);
    else if (e.key === "ArrowDown") C.panTo(C.V.azTarget, C.V.altTarget - step);
    else if (e.key === "+" || e.key === "=") C.zoom(0.8, W / 2, H / 2, W, H);
    else if (e.key === "-") C.zoom(1.25, W / 2, H / 2, W, H);
    else if (e.key === " ") { S.running = !S.running; e.preventDefault(); }
    else if (e.key === "m") setMuted(!S.muted);
    else if (e.key === "e") exportPng();
    else if (e.key === "r") resetAll();
  });

  /* ---------------- 控制坞绑定 ---------------- */
  function bind(id, fn) { const el = $("#" + id); el.addEventListener("input", () => fn(el)); return el; }
  bind("fov", (el) => { C.V.fovTarget = +el.value; $("#fovVal").textContent = (+el.value).toFixed(0) + "°"; });
  bind("bortle", (el) => { C.V.bortle = +el.value; $("#bortleVal").textContent = el.value; });
  bind("glow", (el) => { S.glow = +el.value; $("#glowVal").textContent = (+el.value).toFixed(2); });
  bind("lat", (el) => { S.site.lat = +el.value; S.site.name = "自定义"; $("#latVal").textContent = (+el.value).toFixed(1) + "°"; });
  bind("lon", (el) => { S.site.lon = +el.value; S.site.name = "自定义"; $("#lonVal").textContent = (+el.value).toFixed(1) + "°"; });
  for (const [id, key] of [["twinkle", "twinkle"], ["lines", "lines"], ["labels", "labels"], ["dso", "dso"], ["atmosphere", "atmosphere"]])
    bind(id, (el) => { S[key] = el.checked; });
  bind("theme", (el) => { S.theme = el.value; document.body.dataset.theme = el.value; });
  bind("city", (el) => {
    const [la, lo, nm] = el.value.split("|");
    S.site = { lat: +la, lon: +lo, name: nm };
    $("#lat").value = la; $("#lon").value = lo;
    $("#latVal").textContent = (+la).toFixed(1) + "°"; $("#lonVal").textContent = (+lo).toFixed(1) + "°";
  });
  bind("rate", (el) => { S.rate = +el.value; });
  $("#play").addEventListener("click", () => { S.running = !S.running; $("#play").textContent = S.running ? "⏸ 暂停" : "▶ 继续"; });
  $("#now").addEventListener("click", () => { C.TIME.baseUnix = Date.now() / 1000; S.time.minutes = 0; S.rate = 1; S.nightSeed = false; $("#rate").value = "1"; S.running = true; $("#play").textContent = "⏸ 暂停"; });
  $("#mute").addEventListener("click", () => { audio(); setMuted(!S.muted); });
  $("#reset").addEventListener("click", resetAll);
  $("#rand").addEventListener("click", () => {
    const n = CAT.named[Math.floor(Math.random() * CAT.named.length)];
    C.TIME.baseUnix = Date.now() / 1000 - Math.random() * 6 * 3600;
    S.time.minutes = 0; S.rate = 1; $("#rate").value = "1";
    S.nightSeed = C.sunAltAz(state()).alt <= -6;
    flyTo(n.n); showCard(n.n);
  });
  $("#export").addEventListener("click", exportPng);
  $("#cardClose").addEventListener("click", () => { S.picked = null; $("#card").classList.remove("on"); });
  $("#search").addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase();
    const box = $("#searchHits");
    if (!q) { box.classList.remove("on"); return; }
    const hits = CAT.named.filter((s) => (s.zh || "").includes(q) || s.n.toLowerCase().includes(q)).slice(0, 7);
    box.innerHTML = hits.map((s) => `<button data-n="${s.n}">${s.zh || s.n} <i>${s.n}</i></button>`).join("") || "<span>无匹配</span>";
    box.classList.add("on");
  });
  $("#searchHits").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    flyTo(b.dataset.n); showCard(b.dataset.n);
    $("#searchHits").classList.remove("on"); $("#search").value = "";
  });
  $("#sdrWhy").addEventListener("click", () => $("#sdrBody").classList.toggle("on"));

  function flyTo(name) {
    const v = C.namedVector(name, state());
    if (!v) return;
    const d = C.dirAltAz(v);
    C.panTo(d.az, clamp(d.alt, -20, 88));
    C.V.fovTarget = Math.min(C.V.fovTarget, 55);
    $("#fov").value = C.V.fovTarget.toFixed(1); $("#fovVal").textContent = C.V.fovTarget.toFixed(0) + "°";
  }
  function resetAll() {
    C.V.fovTarget = 100; C.V.azTarget = 0; C.V.altTarget = 22; C.V.bortle = 3;
    S.site = { lat: 40.0, lon: 116.4, name: "北京" };
    S.glow = 1; S.twinkle = S.lines = S.labels = S.dso = S.atmosphere = true;
    S.rate = 1; S.running = true; S.theme = "midnight"; S.picked = null;
    C.TIME.baseUnix = Date.now() / 1000; S.time.minutes = 0; seedNight();
    $("#fov").value = 100; $("#fovVal").textContent = "100°";
    $("#bortle").value = 3; $("#bortleVal").textContent = "3";
    $("#glow").value = 1; $("#glowVal").textContent = "1.00";
    $("#lat").value = 40; $("#lon").value = 116.4;
    $("#latVal").textContent = "40.0°"; $("#lonVal").textContent = "116.4°";
    $("#rate").value = "1"; $("#theme").value = "midnight"; $("#city").value = "40|116.4|北京";
    for (const id of ["twinkle", "lines", "labels", "dso", "atmosphere"]) $("#" + id).checked = true;
    document.body.dataset.theme = "midnight";
    $("#card").classList.remove("on"); $("#play").textContent = "⏸ 暂停";
  }
  function exportPng() {
    cv.toBlob((b) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(b);
      a.download = `星穹_${new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "")}.png`;
      a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    });
  }

  /* ---------------- 主循环 ---------------- */
  let last = performance.now();
  function loop(t) {
    const dt = clamp((t - last) / 1000, 0, 0.1); last = t;
    if (S.running) S.time.minutes += dt * S.rate / 60;
    const info = draw(dt);
    updateHud(info);
    requestAnimationFrame(loop);
  }
  resize();
  document.body.dataset.theme = "midnight";
  requestAnimationFrame(loop);
  setTimeout(() => document.body.classList.add("ready"), 60);
})();