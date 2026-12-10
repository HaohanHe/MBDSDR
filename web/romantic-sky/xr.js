/* WebXR 全屏沉浸：整个视野即天球，头转哪看哪；设备世界锁定在右舷；扳机选星出信息卡。
 * 无外部依赖：原生 WebGL + WebXR。不支持时诚实提示，2D 体验不受影响。 */
(function () {
  "use strict";
  const btn = document.getElementById("xrBtn");
  const note = document.getElementById("xrNote");
  if (!btn) return;
  const CAT = window.MBDSDR && window.MBDSDR.SKYCAT;
  const D2R = Math.PI / 180;

  function say(t) { if (note) { note.textContent = t; note.classList.add("on"); } }

  if (!navigator.xr) {
    btn.addEventListener("click", () => say("此浏览器无 WebXR。全屏沉浸需 PICO 浏览器或真机；2D 天球仍可用。"));
    return;
  }
  navigator.xr.isSessionSupported("immersive-vr").then((ok) => {
    if (!ok) btn.addEventListener("click", () => say("此设备不支持 immersive-vr 会话；2D 天球仍可用。"));
    else btn.addEventListener("click", start);
  }).catch(() => btn.addEventListener("click", () => say("WebXR 查询失败；2D 天球仍可用。")));

  /* ---------- 小矩阵工具 ---------- */
  function mul4(a, b) {
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) {
      o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    }
    return o;
  }
  function rotY(a) { const c = Math.cos(a), s = Math.sin(a); return new Float32Array([c,0,-s,0, 0,1,0,0, s,0,c,0, 0,0,0,1]); }
  function rotX(a) { const c = Math.cos(a), s = Math.sin(a); return new Float32Array([1,0,0,0, 0,c,s,0, 0,-s,c,0, 0,0,0,1]); }
  function rotZ(a) { const c = Math.cos(a), s = Math.sin(a); return new Float32Array([c,s,0,0, -s,c,0,0, 0,0,1,0, 0,0,0,1]); }
  function ident() { return new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]); }

  /* 赤道→世界：与 Kotlin SkyOrientation 同口径（时角法，矩阵列=赤道基的世界方向） */
  function altAz(ra, dec, lat, lon, unix) {
    const jd = unix / 86400 + 2440587.5, d = jd - 2451545.0;
    let gmst = (280.46061837 + 360.98564736629 * d) % 360; if (gmst < 0) gmst += 360;
    const h = (gmst + lon - ra) * D2R, la = lat * D2R, de = dec * D2R;
    const sinAlt = Math.sin(de) * Math.sin(la) + Math.cos(de) * Math.cos(la) * Math.cos(h);
    const alt = Math.asin(Math.max(-1, Math.min(1, sinAlt)));
    const azS = Math.atan2(Math.sin(h), Math.cos(h) * Math.sin(la) - Math.tan(de) * Math.cos(la));
    const az = ((azS / D2R + 180) % 360 + 360) % 360;
    return [alt / D2R, az];
  }
  function skyModel(lat, lon, unix) {
    const col = (ra, dec) => {
      const [alt, az] = altAz(ra, dec, lat, lon, unix);
      const a = alt * D2R, z = az * D2R;
      return [Math.sin(z) * Math.cos(a), Math.sin(a), -Math.cos(z) * Math.cos(a)];
    };
    const c0 = col(0, 0), c1 = col(90, 0), c2 = col(0, 90);
    return new Float32Array([
      c0[0], c0[1], c0[2], 0,
      c1[0], c1[1], c1[2], 0,
      c2[0], c2[1], c2[2], 0,
      0, 0, 0, 1,
    ]);
  }

  /* ---------- 几何 ---------- */
  function sphere(seg, rings) {
    const pos = [], uv = [], idx = [];
    for (let r = 0; r <= rings; r++) {
      const dec = 90 - 180 * r / rings;
      for (let s = 0; s <= seg; s++) {
        const ra = 360 * s / seg;
        const a = dec * D2R, z = ra * D2R;
        pos.push(Math.cos(a) * Math.cos(z), Math.sin(a), Math.cos(a) * Math.sin(z));
        uv.push(s / seg, r / rings);
      }
    }
    for (let r = 0; r < rings; r++) for (let s = 0; s < seg; s++) {
      const a = r * (seg + 1) + s, b = a + seg + 1;
      idx.push(a, b, a + 1, b, b + 1, a + 1);
    }
    return { pos: new Float32Array(pos), uv: new Float32Array(uv), idx: new Uint16Array(idx) };
  }
  function quad() {
    return {
      pos: new Float32Array([-1,-1,0, 1,-1,0, 1,1,0, -1,1,0]),
      uv: new Float32Array([0,1, 1,1, 1,0, 0,0]),
      idx: new Uint16Array([0,1,2, 0,2,3]),
    };
  }

  const VS = `attribute vec3 aPos; attribute vec2 aUv;
    uniform mat4 uProj, uView, uModel; varying vec2 vUv;
    void main(){ vUv=aUv; gl_Position=uProj*uView*uModel*vec4(aPos,1.0); }`;
  const FS = `precision mediump float; varying vec2 vUv; uniform sampler2D uTex; uniform float uAlpha;
    void main(){ vec4 c=texture2D(uTex,vUv); gl_FragColor=vec4(c.rgb, c.a*uAlpha); }`;

  let gl, prog, loc = {}, meshes = {}, texSky, texDev, texInfo, infoUntil = 0, infoModel = ident();
  function shader(type, src) {
    const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }
  function mesh(g) {
    const m = {};
    m.pb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, m.pb); gl.bufferData(gl.ARRAY_BUFFER, g.pos, gl.STATIC_DRAW);
    m.ub = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, m.ub); gl.bufferData(gl.ARRAY_BUFFER, g.uv, gl.STATIC_DRAW);
    m.ib = gl.createBuffer(); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.ib); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, g.idx, gl.STATIC_DRAW);
    m.n = g.idx.length; return m;
  }
  function texture(url) {
    return new Promise((res, rej) => {
      const img = new Image();
      img.onload = () => {
        const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
        gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        res(t);
      };
      img.onerror = rej; img.src = url;
    });
  }

  /* 星表贴图：仓库里没有预烘的 sky_xr.png，就按内嵌 HYG 星表现画一张
     等距圆柱投影图（u=RA/360，v=(90-Dec)/180，与 sphere() 的 UV 一致）。
     只是把真实星表可视化，不冒充实拍/观测。 */
  function catalogTexture() {
    const W = 2048, H = 1024;
    const cv = document.createElement("canvas");
    cv.width = W; cv.height = H;
    const g = cv.getContext("2d");
    const lg = g.createLinearGradient(0, 0, 0, H);
    lg.addColorStop(0, "#05070f");
    lg.addColorStop(0.5, "#0a1024");
    lg.addColorStop(1, "#05070f");
    g.fillStyle = lg; g.fillRect(0, 0, W, H);
    const stars = (CAT && CAT.stars) || [];
    for (const s of stars) {
      const ra = s[0] / 1000, dec = s[1] / 1000, mag = s[2] / 100;
      const x = (((ra % 360) + 360) % 360) / 360 * W;
      const y = Math.max(0, Math.min(H - 1, (90 - dec) / 180 * H));
      const r = Math.max(0.55, 2.6 - mag * 0.22);
      const a = Math.max(0.22, Math.min(1, 1.15 - mag * 0.09));
      g.fillStyle = `rgba(235,242,255,${a.toFixed(3)})`;
      g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill();
    }
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, cv);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }

  /* 设备层贴图缺失时给全透明图：这一层本来只是可选叠加，不能因为它
     拖垮整个沉浸会话。 */
  function blankTexture() {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA,
      gl.UNSIGNED_BYTE, new Uint8Array([0, 0, 0, 0]));
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    return t;
  }
  function draw(m, model, tex, alpha, proj, view) {
    gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, m.pb); gl.enableVertexAttribArray(loc.aPos); gl.vertexAttribPointer(loc.aPos, 3, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ARRAY_BUFFER, m.ub); gl.enableVertexAttribArray(loc.aUv); gl.vertexAttribPointer(loc.aUv, 2, gl.FLOAT, false, 0, 0);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.ib);
    gl.uniformMatrix4fv(loc.uProj, false, proj); gl.uniformMatrix4fv(loc.uView, false, view); gl.uniformMatrix4fv(loc.uModel, false, model);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(loc.uTex, 0); gl.uniform1f(loc.uAlpha, alpha);
    gl.drawElements(gl.TRIANGLES, m.n, gl.UNSIGNED_SHORT, 0);
  }

  function infoTexture(star) {
    const c = document.createElement("canvas"); c.width = 640; c.height = 320;
    const x = c.getContext("2d");
    x.fillStyle = "rgba(6,9,20,0.92)"; x.fillRect(0, 0, 640, 320);
    x.strokeStyle = "#f5c76a"; x.lineWidth = 3; x.strokeRect(4, 4, 632, 312);
    x.fillStyle = "#f4ead8"; x.font = "600 52px 'Noto Serif SC',serif";
    x.fillText(star.zh || star.n, 30, 78);
    x.fillStyle = "#f5c76a"; x.font = "26px sans-serif";
    x.fillText(star.n + " · " + (star.m != null ? star.m.toFixed(2) + " 等" : "星等缺测") +
      (star.ly ? " · " + star.ly + " 光年" : ""), 30, 126);
    x.fillStyle = "rgba(244,234,216,0.85)"; x.font = "24px sans-serif";
    const note = star.note || "该星在 HYG v4.1 中无专名注记；读数来自星表原值。";
    let line = "", y = 176;
    for (const ch of note) {
      if (x.measureText(line + ch).width > 580) { x.fillText(line, 30, y); y += 34; line = ch; } else line += ch;
    }
    x.fillText(line, 30, y);
    const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, c);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }

  async function start() {
    let session;
    try {
      const canvas = document.createElement("canvas");
      gl = canvas.getContext("webgl", { xrCompatible: true, alpha: false });
      if (!gl) { say("WebGL 不可用"); return; }
      session = await navigator.xr.requestSession("immersive-vr", { optionalFeatures: ["local-floor"] });
    } catch (e) { say("沉浸会话被拒绝：" + (e && e.message ? e.message : e)); return; }
    prog = gl.createProgram();
    gl.attachShader(prog, shader(gl.VERTEX_SHADER, VS));
    gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(prog);
    loc = {
      aPos: gl.getAttribLocation(prog, "aPos"), aUv: gl.getAttribLocation(prog, "aUv"),
      uProj: gl.getUniformLocation(prog, "uProj"), uView: gl.getUniformLocation(prog, "uView"),
      uModel: gl.getUniformLocation(prog, "uModel"), uTex: gl.getUniformLocation(prog, "uTex"),
      uAlpha: gl.getUniformLocation(prog, "uAlpha"),
    };
    meshes.sphere = mesh(sphere(64, 32));
    meshes.quad = mesh(quad());
    texSky = await texture("sky_xr.png").catch(() => catalogTexture());
    texDev = await texture("sky_devices.png").catch(() => blankTexture());
    gl.disable(gl.CULL_FACE);
    gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    await session.updateRenderState({ baseLayer: new XRWebGLLayer(session, gl) });
    const ref = await session.requestReferenceSpace("local-floor").catch(() => session.requestReferenceSpace("local"));
    const lat = 10.0, lon = 20.0;
    let unix = Date.now() / 1000;
    session.addEventListener("select", () => {
      //  gaze pick handled in frame via lastPose
      if (lastFwd) pick(lastFwd, unix, lat, lon);
    });
    session.addEventListener("squeeze", () => session.end());
    session.addEventListener("end", () => { say("已退出沉浸会话。"); });
    let lastFwd = null;
    function pick(fwd, u, la, lo) {
      // world dir → 赤道：skyModel 的转置
      const M = skyModel(la, lo, u);
      const x = M[0] * fwd[0] + M[1] * fwd[1] + M[2] * fwd[2];
      const y = M[4] * fwd[0] + M[5] * fwd[1] + M[6] * fwd[2];
      const z = M[8] * fwd[0] + M[9] * fwd[1] + M[10] * fwd[2];
      const ra = ((Math.atan2(y, x) / D2R) % 360 + 360) % 360;
      const dec = Math.asin(Math.max(-1, Math.min(1, z))) / D2R;
      let best = null, bs = 4;
      for (const s of (CAT ? CAT.named : [])) {
        const d = Math.acos(Math.max(-1, Math.min(1,
          Math.sin(dec * D2R) * Math.sin(s.dec * D2R) +
          Math.cos(dec * D2R) * Math.cos(s.dec * D2R) * Math.cos((ra - s.ra) * D2R)))) / D2R;
        if (d < bs) { bs = d; best = s; }
      }
      if (!best) return;
      if (texInfo) gl.deleteTexture(texInfo);
      texInfo = infoTexture(best);
      infoUntil = performance.now() + 6000;
      const a = altAz(best.ra, best.dec, lat, lon, unix);
      const az = a[1] * D2R, al = a[0] * D2R;
      const dir = [Math.sin(az) * Math.cos(al), Math.sin(al), -Math.cos(az) * Math.cos(al)];
      // billboard：面向观者（用 view 旋转的逆）
      infoModel = new Float32Array([
        lastRight[0], lastRight[1], lastRight[2], 0,
        lastUp[0], lastUp[1], lastUp[2], 0,
        -lastFwd[0], -lastFwd[1], -lastFwd[2], 0,
        dir[0] * 2.5, dir[1] * 2.5 + 0.2, dir[2] * 2.5, 1,
      ]);
      infoModel[0] *= 0.9; infoModel[1] *= 0.9; infoModel[2] *= 0.9;
      infoModel[4] *= 0.45; infoModel[5] *= 0.45; infoModel[6] *= 0.45;
    }
    let lastRight = [1, 0, 0], lastUp = [0, 1, 0];
    session.requestAnimationFrame(function loop(t, frame) {
      session.requestAnimationFrame(loop);
      unix = Date.now() / 1000;
      const pose = frame.getViewerPose(ref);
      if (!pose) return;
      const M = skyModel(lat, lon, unix);
      gl.bindFramebuffer(gl.FRAMEBUFFER, session.renderState.baseLayer.framebuffer);
      gl.clearColor(0.012, 0.02, 0.05, 1);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      for (const view of pose.views) {
        const vp = session.renderState.baseLayer.getViewport(view);
        gl.viewport(vp.x, vp.y, vp.width, vp.height);
        const vm = view.transform.inverse.matrix;
        lastFwd = [-vm[8], -vm[9], -vm[10]];
        lastRight = [vm[0], vm[1], vm[2]];
        lastUp = [vm[4], vm[5], vm[6]];
        draw(meshes.sphere, M, texSky, 1, view.projectionMatrix, vm);
        draw(meshes.sphere, ident(), texDev, 1, view.projectionMatrix, vm);
        if (texInfo && performance.now() < infoUntil) {
          draw(meshes.quad, infoModel, texInfo, 1, view.projectionMatrix, vm);
        }
      }
    });
    say("");
  }
})();