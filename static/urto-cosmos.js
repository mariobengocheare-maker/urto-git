/*
 * URTO Lux — the motion and look of every working page (build order #253,
 * replacing the starfield/planet layer from #252).
 *
 *   - A live WebGL "liquid light" background: domain-warped silk in the
 *     section's own three colours, flowing all the time, bending toward the
 *     pointer, with film grain. Each section also gets a real 3D liquid-chrome
 *     blob (raymarched in the same shader) sitting in its header.
 *   - Every section opens with a full-width editorial header: a giant title
 *     whose words rise in one by one, live numbers that count up, and a
 *     moving marquee band of the section's words.
 *   - An icon rail (desktop) / dock (phone) with a glowing pill that glides to
 *     the active section, a live Miami clock in the top bar, a colour wash
 *     across the screen on every section switch, cards that rise in out of a
 *     blur, a pointer spotlight on every panel.
 *   - UrtoCosmos.float(container): floating client orbs (Lead Tiers, CRM
 *     constellations, Contact List cards), unchanged API.
 *
 * Plain script (no module, no dependencies), loaded in <head> so the page's
 * own script can call UrtoCosmos at any time. Respects prefers-reduced-motion,
 * pauses when the tab is hidden or the Home WebGL scene is showing, and falls
 * back to CSS when WebGL isn't available.
 */
(function () {
  'use strict';

  /* Three colours per section: [main, second, third]. The main one is what
     the page code uses as "the section colour" (UrtoCosmos.COLORS). */
  const PALETTES = {
    home: ['#d4af37', '#f5d27a', '#b98a1c'],
    lookup: ['#38d9ff', '#818cf8', '#22d3ee'],
    crm: ['#a78bfa', '#e879f9', '#60a5fa'],
    dialer: ['#f472b6', '#fb923c', '#f43f5e'],
    map: ['#2dd4bf', '#a3e635', '#38bdf8'],
    txn: ['#fbbf24', '#fb7185', '#f97316'],
    showing: ['#fb923c', '#f43f5e', '#facc15'],
    eos: ['#60a5fa', '#22d3ee', '#a78bfa'],
    whiteboard: ['#e2e8f0', '#c4b5fd', '#7dd3fc'],
    commission: ['#4ade80', '#a3e635', '#2dd4bf'],
  };
  // The colour theme picked on this browser (static/urto-themes.js, build order #264).
  const THEME = window.URTO_THEME ? window.URTO_THEME.current : null;
  if (THEME) for (const k of Object.keys(THEME.sections)) PALETTES[k] = THEME.sections[k];
  const SECTION_COLORS = {};
  for (const k of Object.keys(PALETTES)) SECTION_COLORS[k] = PALETTES[k][0];
  const BASE0 = [0.012, 0.011, 0.017];   // the background's own near-black
  const baseFor = (tint) => BASE0.map((v, i) => v * ((tint && tint[i]) || 1));

  const SECTION_IDS = {
    lookup: 'lookupSection', crm: 'crmSection', dialer: 'dialerSection', map: 'mapSection',
    txn: 'txnSection', showing: 'showingSection', eos: 'eosSection',
    whiteboard: 'whiteboardSection', commission: 'commissionSection',
  };
  const TAB_IDS = {
    home: 'tabHomeBtn', lookup: 'tabLookupBtn', crm: 'tabCrmBtn', dialer: 'tabDialerBtn', map: 'tabMapBtn',
    txn: 'tabTxnBtn', showing: 'tabShowingBtn', eos: 'tabEosBtn',
    whiteboard: 'tabWhiteboardBtn', commission: 'tabCommissionBtn',
  };
  const TAB_LABELS = {
    home: 'Home', lookup: 'Skip Trace', crm: 'CRM', dialer: 'Dialer', map: 'Map', txn: 'Deals',
    showing: 'Showings', eos: 'EOS', whiteboard: 'Board', commission: 'Money',
  };
  const KICKERS = {
    lookup: 'Owner search', crm: 'Relationships', dialer: 'Power dialer', map: 'Your market', txn: 'Transactions',
    showing: 'Route planner', eos: 'Accountability', whiteboard: 'Notes to self', commission: 'Earnings',
  };
  /* Header titles: plain words, then the last one set in italic serif. */
  const TITLES = {
    lookup: ['Owner', '*Lookup'], crm: ['URTO', '*CRM'], dialer: ['URTO', '*Dialer'], map: ['Market', '*Map'],
    txn: ['Transaction', '*Manager'], showing: ['Showing+', '*Day'], eos: ['EOS', '&', '*Rocks'],
    whiteboard: ['White+', '*board'], commission: ['Commission', '*Tracker'],
  };
  const MARQUEE = {
    lookup: ['Skip trace', 'FOREWARN', 'Sunbiz', 'Owner search', 'Property appraiser', 'Found numbers'],
    crm: ['Clients', 'Follow-ups', 'Calendar', 'Contact lists', 'Lead tiers', 'Relationships'],
    dialer: ['Dial', 'Connect', 'Follow up', 'Set the appointment', 'Stack the calls', 'Close'],
    map: ['Miami-Dade', 'Broward', 'The Keys', 'Communities', 'Closed deals', 'Your market'],
    txn: ['Listings', 'Under contract', 'Documents', 'Closings', 'Chessboard', 'Signed'],
    showing: ['Showings', 'Best route', 'Drive time', 'Lunch break', 'On time', 'Every stop'],
    eos: ['Year goals', 'Daily calls', 'Scorecard', 'Streaks', 'Waterfall', 'Accountability'],
    whiteboard: ['Remember', 'To do', 'Check it off', 'Wipe it clean', 'Write it down'],
    commission: ['Earnings', 'Gross sales', 'Closings', 'The 90% split', 'Represented', 'Paid'],
  };
  const ICONS = {
    home: '<path d="M3 11.5 12 4l9 7.5"/><path d="M5.5 10v9.5h13V10"/><path d="M10 19.5v-5h4v5"/>',
    lookup: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m20 20-4.6-4.6"/><path d="M8 10.5h5M10.5 8v5"/>',
    crm: '<circle cx="9" cy="8.5" r="3.5"/><path d="M2.5 19.5c.8-3.4 3.4-5.5 6.5-5.5s5.7 2.1 6.5 5.5"/><path d="M16 5.2a3.5 3.5 0 0 1 0 6.6"/><path d="M18 14.2c1.9.8 3.1 2.7 3.5 5.3"/>',
    dialer: '<path d="M5 3.5h3.2l1.6 4.2-2 1.3a11 11 0 0 0 5.2 5.2l1.3-2 4.2 1.6V17a2.5 2.5 0 0 1-2.5 2.5A15 15 0 0 1 2.5 6 2.5 2.5 0 0 1 5 3.5Z"/>',
    map: '<path d="M12 21s-6.5-6.2-6.5-11a6.5 6.5 0 0 1 13 0c0 4.8-6.5 11-6.5 11Z"/><circle cx="12" cy="10" r="2.4"/>',
    txn: '<rect x="3" y="7" width="18" height="13" rx="2.5"/><path d="M8.5 7V5.5A1.5 1.5 0 0 1 10 4h4a1.5 1.5 0 0 1 1.5 1.5V7"/><path d="M3 12.5h18"/>',
    showing: '<circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="6" r="2.2"/><path d="M8.2 18h7.3a3.5 3.5 0 0 0 0-7h-7a3.5 3.5 0 0 1 0-7h7.3"/>',
    eos: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/>',
    whiteboard: '<path d="M4 20h4L19.5 8.5a2.1 2.1 0 0 0-3-3L5 17v3Z"/><path d="m14.5 7.5 3 3"/>',
    commission: '<path d="M3.5 19.5h17"/><path d="m5 15 4.5-4.5 3.5 3.5 6-6.5"/><path d="M15 7.5h4v4"/>',
  };

  const reduceMQ = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
  const reduced = () => reduceMQ.matches;
  const modalOpen = () => !!document.querySelector('.modal-overlay.show');
  const isSmall = () => window.innerWidth < 700;
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function hexToRgb(hex) {
    const h = String(hex || '#ffffff').replace('#', '');
    const n = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  // Stable per-string pseudo random (so an orb keeps its drift on re-render).
  function seeded(str) {
    let h = 2166136261;
    const s = String(str);
    for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
    return function () {
      h += 0x6D2B79F5;
      let t = h;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  let currentKey = 'crm';

  /* ------------------------------------------------------------------ */
  /* Palette: CSS variables on <html>                                    */
  /* ------------------------------------------------------------------ */
  function applyPalette(key) {
    const pal = PALETTES[key] || PALETTES.crm;
    const root = document.documentElement.style;
    root.setProperty('--sec-now', pal[0]);
    root.setProperty('--sec-now2', pal[1]);
    root.setProperty('--sec-now3', pal[2]);
    root.setProperty('--acc-rgb', hexToRgb(pal[0]).join(' '));
    gl.target = pal.map(c => hexToRgb(c).map(v => v / 255));
  }

  /* ------------------------------------------------------------------ */
  /* WebGL liquid light + 3D chrome blob                                 */
  /* ------------------------------------------------------------------ */
  const VERT = 'attribute vec2 a;void main(){gl_Position=vec4(a,0.,1.);}';
  /* The background: soft, slow light in the section's colours. It has very
     little fine detail on purpose (calm to work on top of), so it's drawn at
     a small size and stretched, which keeps it cheap (build order #254). */
  const FRAG = `
precision mediump float;
uniform vec2 uRes;
uniform float uTime;
uniform vec2 uMouse;
uniform vec3 uC1;
uniform vec3 uC2;
uniform vec3 uC3;
uniform float uPulse;
uniform float uDim;
uniform vec3 uBase;
float hash(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float noise(vec2 p){
  vec2 i = floor(p); vec2 f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float fbm(vec2 p){
  float v = 0.0, a = 0.5;
  mat2 m = mat2(1.6, 1.2, -1.2, 1.6);
  for (int i = 0; i < 3; i++) { v += a * noise(p); p = m * p; a *= 0.5; }
  return v;
}
void main(){
  vec2 uv = gl_FragCoord.xy / uRes;
  float asp = uRes.x / uRes.y;
  vec2 p = vec2((uv.x - 0.5) * asp, uv.y - 0.5);
  float t = uTime * 0.028;
  vec2 q = vec2(fbm(p * 0.85 + vec2(0.0, t)), fbm(p * 0.85 + vec2(4.1, 2.3 - t * 0.8)));
  float f = fbm(p * 0.75 + 1.7 * q + vec2(t * 0.5, -t * 0.35));
  vec3 hue = mix(uC1, uC2, smoothstep(0.3, 0.72, q.x));
  hue = mix(hue, uC3, smoothstep(0.42, 0.78, q.y) * 0.55);
  float lum = smoothstep(0.3, 0.82, f);
  lum = lum * lum;
  vec3 col = uBase + hue * lum * 0.52;
  col *= mix(0.3, 1.0, smoothstep(0.15, 1.0, uv.y));
  vec2 m = vec2((uMouse.x - 0.5) * asp, uMouse.y - 0.5);
  vec2 dm = p - m;
  col += hue * 0.05 * exp(-dot(dm, dm) * 5.0);
  col *= uDim * (1.0 + uPulse * 0.55);
  vec2 vv = uv - 0.5; col *= 1.0 - dot(vv, vv) * 1.1;
  gl_FragColor = vec4(col, 1.0);
}`;

  /* The 3D liquid-glass blob in each section header, in its own small canvas
     (so it stays sharp while the background is drawn small). */
  const BLOB_FRAG = `
precision highp float;
uniform vec2 uRes;
uniform float uTime;
uniform vec3 uC1;
uniform vec3 uC2;
uniform vec3 uC3;
uniform vec2 uRot;
uniform float uGrow;
uniform float uFade;
mat2 rot(float a){ float c = cos(a), s = sin(a); return mat2(c, -s, s, c); }
float sdBlob(vec3 p){
  float t = uTime * 0.5;
  p.xz = rot(uRot.x + t * 0.22) * p.xz;
  p.yz = rot(uRot.y + 0.25) * p.yz;
  float d = length(p) - 1.0;
  d += 0.14 * sin(2.1 * p.x + t) * sin(2.4 * p.y + t * 1.27) * sin(2.2 * p.z + t * 0.83);
  d += 0.05 * sin(5.3 * p.x - t * 1.6) * sin(4.7 * p.y + t * 1.1) * sin(5.1 * p.z + t * 0.7);
  return d * 0.78;
}
vec3 blobN(vec3 p){
  const vec2 e = vec2(0.0025, -0.0025);
  return normalize(e.xyy * sdBlob(p + e.xyy) + e.yyx * sdBlob(p + e.yyx) + e.yxy * sdBlob(p + e.yxy) + e.xxx * sdBlob(p + e.xxx));
}
void main(){
  float R = 0.5 * min(uRes.x, uRes.y) / 1.6 * max(uGrow, 0.05);
  vec2 bp = (gl_FragCoord.xy - 0.5 * uRes) / R;
  float bl = dot(bp, bp);
  float edge = smoothstep(0.40, 0.27, length(gl_FragCoord.xy / uRes - 0.5));
  float halo = exp(-max(sqrt(bl) - 0.85, 0.0) * 3.2) * 0.26 * edge;
  vec3 col = mix(uC1, uC2, 0.5 + 0.5 * clamp(bp.x, -1.0, 1.0)) * halo;
  float a = halo * 0.85;
  if (bl < 1.9) {
    vec3 ro = vec3(0.0, 0.0, 3.3);
    vec3 rd = normalize(vec3(bp * 0.355, -1.0));
    float b = dot(ro, rd); float disc = b * b - (dot(ro, ro) - 1.5625);
    if (disc > 0.0) {
      float dist = max(0.0, -b - sqrt(disc));
      float hit = 0.0; float minD = 1000.0;
      for (int i = 0; i < 36; i++) {
        float d = sdBlob(ro + rd * dist);
        minD = min(minD, d);
        if (d < 0.0016) { hit = 1.0; break; }
        dist += d;
        if (dist > 5.0) break;
      }
      if (hit > 0.5) {
        vec3 pos = ro + rd * dist; vec3 n = blobN(pos);
        vec3 rf = reflect(rd, n);
        float fr = pow(1.0 - max(dot(n, -rd), 0.0), 2.4);
        vec3 env = mix(uC2 * 0.28, uC1, smoothstep(-0.6, 0.9, rf.y));
        env = mix(env, uC3, smoothstep(0.05, 0.95, rf.x) * 0.85);
        env *= 0.8 + 0.25 * sin(rf.x * 5.0 + rf.y * 3.0 + uTime * 0.2);
        vec3 irid = 0.5 + 0.5 * cos(6.2831 * (vec3(0.0, 0.33, 0.67) + dot(n, vec3(0.6, 0.5, 0.4)) * 1.1 + uTime * 0.04));
        vec3 bc = env * (0.22 + 0.85 * max(dot(n, normalize(vec3(-0.4, 0.7, 0.6))), 0.0));
        bc += irid * fr * 0.6;
        float sp = pow(max(dot(rf, normalize(vec3(-0.45, 0.65, 0.6))), 0.0), 56.0);
        float sp2 = pow(max(dot(rf, normalize(vec3(0.75, -0.25, 0.6))), 0.0), 18.0);
        bc += vec3(1.0) * sp * 1.6 + uC3 * sp2 * 0.6 + mix(uC1, vec3(1.0), 0.55) * fr * 0.7;
        col = bc; a = 1.0;
      } else {
        float aa = 1.7 / R;
        if (minD < aa) {
          float e = 1.0 - minD / aa;
          float ea = e * e * 0.9;
          col = mix(col, mix(uC1, vec3(1.0), 0.55), ea);
          a = max(a, ea);
        }
      }
    }
  }
  gl_FragColor = vec4(col, a) * uFade;
}`;

  const gl = {
    canvas: null, ctx: null, prog: null, u: {}, ok: false, running: false, raf: null, paused: false,
    w: 0, h: 0, scale: 1, last: 0, lastBg: 0, t0: performance.now(), frames: [],
    col: [[.65, .55, .98], [.91, .47, .98], [.38, .65, .98]], target: null,
    mx: 0.62, my: 0.62, tmx: 0.62, tmy: 0.62, rx: 0, ry: 0, pulse: 0,
    stage: null, blobAt: 0, base: baseFor(THEME && THEME.glTint),
    blob: { canvas: null, ctx: null, prog: null, u: {}, ok: false, scale: 1.25 },
  };

  function compile(ctx, fragSrc, uniforms) {
    const sh = (type, src) => {
      const x = ctx.createShader(type);
      ctx.shaderSource(x, src); ctx.compileShader(x);
      if (!ctx.getShaderParameter(x, ctx.COMPILE_STATUS)) { console.warn('URTO shader:', ctx.getShaderInfoLog(x)); return null; }
      return x;
    };
    const vs = sh(ctx.VERTEX_SHADER, VERT), fs = sh(ctx.FRAGMENT_SHADER, fragSrc);
    if (!vs || !fs) return null;
    const p = ctx.createProgram();
    ctx.attachShader(p, vs); ctx.attachShader(p, fs);
    ctx.bindAttribLocation(p, 0, 'a');
    ctx.linkProgram(p);
    if (!ctx.getProgramParameter(p, ctx.LINK_STATUS)) return null;
    ctx.useProgram(p);
    const buf = ctx.createBuffer();
    ctx.bindBuffer(ctx.ARRAY_BUFFER, buf);
    ctx.bufferData(ctx.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), ctx.STATIC_DRAW);
    ctx.enableVertexAttribArray(0);
    ctx.vertexAttribPointer(0, 2, ctx.FLOAT, false, 0, 0);
    const u = {};
    for (const n of uniforms) u[n] = ctx.getUniformLocation(p, n);
    return { prog: p, u };
  }

  function glSetup() {
    const host = document.querySelector('.space-bg');
    if (!host) return;
    const c = document.createElement('canvas');
    c.className = 'lux-gl';
    c.setAttribute('aria-hidden', 'true');
    let ctx = null;
    try {
      ctx = c.getContext('webgl', { antialias: false, alpha: false, depth: false, stencil: false, premultipliedAlpha: false, powerPreference: 'low-power' })
        || c.getContext('experimental-webgl');
    } catch (e) { ctx = null; }
    const built = ctx && compile(ctx, FRAG, ['uRes', 'uTime', 'uMouse', 'uC1', 'uC2', 'uC3', 'uPulse', 'uDim', 'uBase']);
    if (!built) { document.documentElement.classList.add('no-gl'); return; }
    host.appendChild(c);
    host.classList.add('has-gl');
    gl.canvas = c; gl.ctx = ctx; gl.ok = true; gl.prog = built.prog; gl.u = built.u;
    c.addEventListener('webglcontextlost', (e) => { e.preventDefault(); gl.ok = false; glSync(); document.documentElement.classList.add('no-gl'); }, false);
    blobSetup();
    glResize();
    window.addEventListener('resize', glResize);
    window.addEventListener('pointermove', (e) => {
      gl.tmx = e.clientX / window.innerWidth;
      gl.tmy = 1 - e.clientY / window.innerHeight;
    }, { passive: true });
    document.addEventListener('visibilitychange', glSync);
    new MutationObserver(() => {
      if (document.body.classList.contains('space-mode')) applyPalette('home');
      else applyPalette(currentKey);
      glSync();
    }).observe(document.body, { attributes: true, attributeFilter: ['class'] });
    glSync();
  }

  function blobSetup() {
    const B = gl.blob;
    const c = document.createElement('canvas');
    c.className = 'lux-blob';
    c.setAttribute('aria-hidden', 'true');
    let ctx = null;
    try { ctx = c.getContext('webgl', { antialias: false, alpha: true, premultipliedAlpha: true, depth: false, stencil: false, powerPreference: 'low-power' }); } catch (e) { ctx = null; }
    const built = ctx && compile(ctx, BLOB_FRAG, ['uRes', 'uTime', 'uC1', 'uC2', 'uC3', 'uRot', 'uGrow', 'uFade']);
    if (!built) { document.documentElement.classList.add('no-blob'); return; }
    ctx.enable(ctx.BLEND);
    ctx.blendFunc(ctx.ONE, ctx.ONE_MINUS_SRC_ALPHA);
    Object.assign(B, { canvas: c, ctx, prog: built.prog, u: built.u, ok: true });
    c.addEventListener('webglcontextlost', (e) => { e.preventDefault(); B.ok = false; document.documentElement.classList.add('no-blob'); }, false);
  }

  function glResize() {
    if (!gl.canvas) return;
    const w = window.innerWidth, h = window.innerHeight;
    // the light is soft, so a small drawing stretched to the screen looks the same
    const budget = isSmall() ? 110000 : 260000;
    if (!gl.userScale) gl.scale = Math.min(1, Math.sqrt(budget / Math.max(1, w * h)));
    gl.w = Math.max(2, Math.round(w * gl.scale));
    gl.h = Math.max(2, Math.round(h * gl.scale));
    gl.canvas.width = gl.w; gl.canvas.height = gl.h;
    gl.canvas.style.width = w + 'px'; gl.canvas.style.height = h + 'px';
    if (gl.ok) gl.ctx.viewport(0, 0, gl.w, gl.h);
    if (!gl.running) drawBg(0, (performance.now() - gl.t0) / 1000);
  }

  function glSync() {
    const want = gl.ok && !gl.paused && !document.hidden && !document.body.classList.contains('space-mode');
    if (want && !gl.running) {
      gl.running = true;
      gl.last = gl.lastBg = performance.now();
      if (reduced()) { drawBg(0, 4); drawBlob(0, 4); gl.running = false; return; }
      gl.raf = requestAnimationFrame(glTick);
    } else if (!want && gl.running) {
      gl.running = false;
      if (gl.raf) cancelAnimationFrame(gl.raf);
      gl.raf = null;
    }
  }

  function glTick(now) {
    if (!gl.running) return;
    gl.raf = requestAnimationFrame(glTick);
    const dtMs = now - gl.last;
    if (dtMs < 31) return;                       // the blob: ~30 fps
    gl.last = now;
    // nothing moves behind an open window, so typing in it stays smooth
    if (modalOpen()) return;
    const t = (now - gl.t0) / 1000;
    const dt = Math.min(dtMs / 1000, 0.1);
    gl.frames.push(dtMs);
    if (gl.frames.length > 40) gl.frames.shift();
    if (gl.frames.length === 40) {
      const avg = gl.frames.reduce((x, y) => x + y, 0) / 40;
      if (avg > 55) {                            // a slow computer: draw fewer pixels
        gl.frames = [];
        if (gl.blob.scale > 0.75) gl.blob.scale -= 0.25;
        else if (gl.scale > 0.2) { gl.scale *= 0.8; gl.userScale = true; glResize(); }
      }
    }
    ease(dt);
    drawBlob(dt, t);
    if (now - gl.lastBg >= 48) {                 // the background: ~20 fps is plenty for slow light
      drawBg(Math.min((now - gl.lastBg) / 1000, 0.15), t);
      gl.lastBg = now;
    }
  }

  function easeOutBack(x) { const c1 = 1.5, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); }

  function ease(dt) {
    if (gl.target) for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) gl.col[i][j] += (gl.target[i][j] - gl.col[i][j]) * Math.min(1, dt * 2.4 || 1);
    const k = Math.min(1, dt * 2.2);
    gl.mx += (gl.tmx - gl.mx) * k; gl.my += (gl.tmy - gl.my) * k;
    gl.rx += ((gl.tmx - 0.5) * 1.1 - gl.rx) * k; gl.ry += ((0.5 - gl.tmy) * 0.7 - gl.ry) * k;
    gl.pulse *= Math.exp(-(dt || 0) * 1.9);
  }

  function drawBg(dt, t) {
    if (!gl.ok) return;
    if (!gl.running) ease(dt);
    const c = gl.ctx, u = gl.u;
    const scrollY = window.scrollY || 0;
    c.uniform2f(u.uRes, gl.w, gl.h);
    c.uniform1f(u.uTime, t);
    c.uniform2f(u.uMouse, gl.mx, gl.my);
    c.uniform3fv(u.uC1, gl.col[0]); c.uniform3fv(u.uC2, gl.col[1]); c.uniform3fv(u.uC3, gl.col[2]);
    c.uniform1f(u.uPulse, gl.pulse);
    c.uniform1f(u.uDim, 1 - 0.4 * Math.min(1, scrollY / 600));
    c.uniform3fv(u.uBase, gl.base);
    c.drawArrays(c.TRIANGLES, 0, 3);
  }

  function drawBlob(dt, t) {
    const B = gl.blob, st = gl.stage;
    if (!B.ok || !st || !st.isConnected || st.offsetParent === null) return;
    const r = st.getBoundingClientRect();
    if (r.bottom < -r.height * 0.4 || r.top > window.innerHeight + r.height * 0.4 || r.width < 2) return;   // off screen: skip
    if (B.canvas.parentNode !== st) st.appendChild(B.canvas);
    const dpr = Math.min(window.devicePixelRatio || 1, B.scale);
    const size = Math.min(800, Math.round(r.width * 1.6 * dpr));
    if (B.canvas.width !== size) { B.canvas.width = size; B.canvas.height = size; }
    const c = B.ctx, u = B.u;
    const since = (performance.now() - gl.blobAt) / 1000;
    c.viewport(0, 0, size, size);
    c.clearColor(0, 0, 0, 0);
    c.clear(c.COLOR_BUFFER_BIT);
    c.uniform2f(u.uRes, size, size);
    c.uniform1f(u.uTime, t);
    c.uniform3fv(u.uC1, gl.col[0]); c.uniform3fv(u.uC2, gl.col[1]); c.uniform3fv(u.uC3, gl.col[2]);
    c.uniform2f(u.uRot, gl.rx, gl.ry);
    c.uniform1f(u.uGrow, reduced() ? 1 : 0.35 + 0.65 * easeOutBack(Math.min(1, since / 1.25)));
    c.uniform1f(u.uFade, reduced() ? 1 : Math.min(1, since / 0.45));
    c.drawArrays(c.TRIANGLES, 0, 3);
  }

  /* ------------------------------------------------------------------ */
  /* Top bar: brand mark, section crumb, Miami clock                     */
  /* ------------------------------------------------------------------ */
  let crumbEl = null, clockEl = null;
  function decorateTopbar() {
    const brand = document.querySelector('.topbar .brand');
    if (!brand || brand.querySelector('.lux-mark')) return;
    // The app's logo (the glass house) — same picture as the phone and PC icon.
    const old = brand.querySelector(':scope > svg, :scope > .brand-logo');
    const src = (old && old.tagName === 'IMG' && old.getAttribute('src')) || '/static/urto_mark.png';
    const mark = document.createElement('span');
    mark.className = 'lux-mark';
    mark.setAttribute('aria-hidden', 'true');
    const img = document.createElement('img');
    img.src = src; img.alt = '';
    mark.appendChild(img);
    if (old) old.replaceWith(mark); else brand.prepend(mark);
    const crumb = document.createElement('span');
    crumb.className = 'lux-crumb';
    crumb.innerHTML = '<i>/</i><span class="lux-crumb-txt"></span>';
    brand.appendChild(crumb);
    crumbEl = crumb.querySelector('.lux-crumb-txt');
    const clock = document.createElement('span');
    clock.className = 'lux-clock';
    clock.innerHTML = '<i></i><span>Miami</span> <b></b>';
    brand.appendChild(clock);
    clockEl = clock.querySelector('b');
    // The theme-music button used to float over the bottom of every page and
    // cover buttons on a phone; it lives in the top bar now.
    if (window.URTO_THEME) brand.appendChild(window.URTO_THEME.makeButton());
    const tt = document.getElementById('themeToggleBtn');
    if (tt) brand.appendChild(tt);
    tickClock();
    setInterval(tickClock, 15000);
  }
  function tickClock() {
    if (!clockEl) return;
    try {
      clockEl.textContent = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' }).format(new Date());
    } catch (e) { clockEl.textContent = new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
  }

  /* ------------------------------------------------------------------ */
  /* Navigation: icons + a glowing pill that glides to the active tab    */
  /* ------------------------------------------------------------------ */
  let glider = null;
  function decorateNav() {
    for (const [key, id] of Object.entries(TAB_IDS)) {
      const btn = document.getElementById(id);
      if (!btn || btn.querySelector('.tab-ico')) continue;
      const pal = PALETTES[key];
      btn.style.setProperty('--orb', pal[0]);
      btn.style.setProperty('--orb2', pal[1]);
      const full = btn.textContent.trim();
      btn.title = full;
      btn.setAttribute('aria-label', full);
      btn.textContent = '';
      btn.insertAdjacentHTML('afterbegin',
        `<span class="tab-ico" aria-hidden="true"><svg viewBox="0 0 24 24">${ICONS[key] || ''}</svg></span>` +
        `<span class="tab-label">${TAB_LABELS[key] || esc(full)}</span>`);
      btn.dataset.cosmoKey = key;
    }
    const tabs = document.querySelector('.tabs');
    if (tabs && !tabs.querySelector('.lux-glider')) {
      glider = document.createElement('span');
      glider.className = 'lux-glider';
      glider.setAttribute('aria-hidden', 'true');
      tabs.prepend(glider);
      window.addEventListener('resize', () => moveGlider(true));
    }
  }
  function moveGlider(instant) {
    if (!glider) return;
    const btn = document.querySelector('.tabs .tab-btn.active');
    if (!btn || btn.offsetParent === null) { glider.style.opacity = '0'; return; }
    const pal = PALETTES[btn.dataset.cosmoKey] || PALETTES.crm;
    glider.style.setProperty('--g1', pal[0]);
    glider.style.setProperty('--g2', pal[1]);
    if (instant) glider.style.transition = 'none';
    glider.style.width = btn.offsetWidth + 'px';
    glider.style.height = btn.offsetHeight + 'px';
    glider.style.transform = `translate(${btn.offsetLeft}px, ${btn.offsetTop}px)`;
    glider.style.opacity = '1';
    if (instant) { void glider.offsetWidth; glider.style.transition = ''; }
    if (btn.scrollIntoView && isSmall() && !instant) {
      try { btn.scrollIntoView({ behavior: reduced() ? 'auto' : 'smooth', inline: 'center', block: 'nearest' }); } catch (e) { /* old browsers */ }
    }
  }

  /* ------------------------------------------------------------------ */
  /* Section headers                                                      */
  /* ------------------------------------------------------------------ */
  function titleHtml(key, fallback) {
    const parts = TITLES[key];
    if (!parts) {
      const words = String(fallback || '').trim().split(/\s+/);
      return words.map((w, i) => `<span class="lw${i === words.length - 1 && words.length > 1 ? ' acc' : ''}"><span class="li" style="--i:${i}">${esc(w)}</span></span>`).join(' ');
    }
    let html = '';
    parts.forEach((raw, i) => {
      const acc = raw.startsWith('*');
      const glue = raw.endsWith('+');
      const w = raw.replace(/^\*/, '').replace(/\+$/, '');
      html += `<span class="lw${acc ? ' acc' : ''}"><span class="li" style="--i:${i}">${esc(w)}</span></span>`;
      if (!glue && i < parts.length - 1) html += ' ';
    });
    return html;
  }

  function decorateSections() {
    const order = Array.from(document.querySelectorAll('.tabs .tab-btn'))
      .map(b => b.dataset.cosmoKey).filter(k => k && k !== 'home');
    for (const [key, id] of Object.entries(SECTION_IDS)) {
      const sec = document.getElementById(id);
      if (!sec) continue;
      const pal = PALETTES[key];
      sec.style.setProperty('--sec', pal[0]);
      sec.style.setProperty('--sec2', pal[1]);
      sec.style.setProperty('--sec3', pal[2]);
      sec.dataset.cosmoKey = key;
      const h1 = sec.querySelector(':scope > h1');
      if (!h1 || sec.querySelector(':scope > .lux-hero')) continue;
      const idx = Math.max(1, order.indexOf(key) + 1);
      const hero = document.createElement('header');
      hero.className = 'lux-hero';
      hero.innerHTML =
        `<div class="lux-ghost" aria-hidden="true">${String(idx).padStart(2, '0')}</div>` +
        `<div class="lux-stage" aria-hidden="true"><span class="lux-css-orb"></span></div>` +
        `<div class="lux-hero-text">` +
          `<div class="lux-hero-top"><span class="lux-idx">${String(idx).padStart(2, '0')}</span><span class="lux-line"></span>` +
          `<span class="lux-kick">${esc(KICKERS[key] || '')}</span><span class="lux-live"><i></i>Live</span></div>` +
        `</div>` +
        `<div class="lux-stats" hidden></div>`;
      const sub = h1.nextElementSibling && h1.nextElementSibling.classList.contains('sub') ? h1.nextElementSibling : null;
      h1.before(hero);
      const text = hero.querySelector('.lux-hero-text');
      h1.innerHTML = titleHtml(key, h1.textContent);
      text.appendChild(h1);
      if (sub) text.appendChild(sub);
      text.appendChild(hero.querySelector('.lux-stats'));
      // the marquee band under the header
      const words = MARQUEE[key] || [];
      if (words.length) {
        const big = words.map((w, i) => `<span class="mw${i % 3 === 1 ? ' fill' : i % 3 === 2 ? ' serif' : ''}">${esc(w)}</span><span class="mx">✦</span>`).join('');
        const small = words.map(w => `<span class="ms">${esc(w)}</span><span class="mdot"></span>`).join('');
        const mq = document.createElement('div');
        mq.className = 'lux-marquee';
        mq.setAttribute('aria-hidden', 'true');
        mq.innerHTML =
          `<div class="lux-mq-row"><div class="lux-mq-track">${big}${big}</div></div>` +
          `<div class="lux-mq-row rev"><div class="lux-mq-track">${small}${small}${small}${small}</div></div>`;
        hero.after(mq);
      }
      if (statsStore[key]) renderStats(key);
    }
  }

  /* Live numbers in a section's header: UrtoCosmos.stats('crm', [{value, label, tone, format}]) */
  const statsStore = {};
  function stats(key, items) {
    statsStore[key] = (items || []).filter(Boolean);
    renderStats(key);
  }
  function renderStats(key) {
    const sec = document.getElementById(SECTION_IDS[key] || '');
    const box = sec && sec.querySelector('.lux-stats');
    if (!box) return;
    const items = statsStore[key] || [];
    if (!items.length) { box.hidden = true; return; }
    box.hidden = false;
    const sig = items.map(i => i.label).join('|');
    if (box.dataset.sig !== sig) {
      box.dataset.sig = sig;
      box.innerHTML = items.map((it, i) =>
        `<div class="lux-stat${it.tone ? ' tone-' + esc(it.tone) : ''}" style="--i:${i}"><b data-cosmo-val="0">0</b><span>${esc(it.label)}</span></div>`).join('');
    }
    const cells = box.querySelectorAll('.lux-stat');
    items.forEach((it, i) => {
      const cell = cells[i];
      if (!cell) return;
      cell.className = 'lux-stat' + (it.tone ? ' tone-' + it.tone : '');
      const b = cell.querySelector('b');
      const v = Number(it.value);
      if (isFinite(v)) countUp(b, v, { format: it.format || (n => Math.round(n).toLocaleString()), duration: 1200 });
      else { b.textContent = String(it.value == null ? '—' : it.value); b.dataset.cosmoVal = '0'; }
    });
  }

  /* ------------------------------------------------------------------ */
  /* Section switch                                                       */
  /* ------------------------------------------------------------------ */
  let lastTabClick = null;
  document.addEventListener('pointerdown', (e) => {
    const btn = e.target.closest && e.target.closest('.tab-btn');
    if (btn) lastTabClick = { btn, at: performance.now(), x: e.clientX, y: e.clientY };
  }, true);

  function wash(x, y, key) {
    if (reduced()) return;
    const pal = PALETTES[key] || PALETTES.crm;
    const w = document.createElement('div');
    w.className = 'lux-wash';
    w.style.setProperty('--x', x + 'px');
    w.style.setProperty('--y', y + 'px');
    w.style.setProperty('--w1', pal[0]);
    w.style.setProperty('--w2', pal[1]);
    w.style.setProperty('--w3', pal[2]);
    document.body.appendChild(w);
    setTimeout(() => w.remove(), 1300);
  }

  function setSection(key, opts) {
    currentKey = key;
    applyPalette(key);
    document.body.dataset.section = key;
    if (crumbEl) {
      crumbEl.textContent = TAB_LABELS[key] || key;
      crumbEl.classList.remove('swap'); void crumbEl.offsetWidth; crumbEl.classList.add('swap');
    }
    moveGlider(!!(opts && opts.silent));
    const sec = document.getElementById(SECTION_IDS[key] || '');
    const hero = sec && sec.querySelector(':scope > .lux-hero');
    if (hero) {
      hero.classList.remove('play'); void hero.offsetWidth; hero.classList.add('play');
      gl.stage = hero.querySelector('.lux-stage');
      gl.blobAt = performance.now();
    } else gl.stage = null;
    gl.pulse = opts && opts.silent ? 0.25 : 1;
    if (sec) staggerCards(sec);
    const fromClick = lastTabClick && performance.now() - lastTabClick.at < 900;
    if (fromClick && !(opts && opts.silent)) wash(lastTabClick.x, lastTabClick.y, key);
    lastTabClick = null;
    if (!gl.running && gl.ok) { drawBg(0, 4); drawBlob(0, 4); }
  }

  // Cards inside a freshly shown section rise in out of a blur, one after
  // another; ones below the fold wait until they're scrolled into view.
  const waitIO = 'IntersectionObserver' in window ? new IntersectionObserver((entries) => {
    for (const en of entries) {
      if (!en.isIntersecting) continue;
      const c = en.target;
      waitIO.unobserve(c);
      c.classList.remove('lux-wait');
      c.style.setProperty('--ci', 0);
      c.classList.remove('lux-rise'); void c.offsetWidth; c.classList.add('lux-rise');
    }
  }, { rootMargin: '0px 0px -6% 0px' }) : null;

  function staggerCards(sec) {
    if (reduced()) return;
    const cards = sec.querySelectorAll(':scope > .card, :scope > div > .card, :scope > .card-row > .card');
    let i = 0;
    const vh = window.innerHeight;
    cards.forEach((c) => {
      if (c.offsetParent === null) return;
      const top = c.getBoundingClientRect().top;
      if (waitIO && top > vh * 1.02) {
        c.classList.remove('lux-rise');
        c.classList.add('lux-wait');
        waitIO.observe(c);
        return;
      }
      if (i > 9) return;
      c.style.setProperty('--ci', i++);
      c.classList.remove('lux-rise', 'lux-wait');
      void c.offsetWidth;
      c.classList.add('lux-rise');
    });
  }

  /* Pointer spotlight on panels (one listener for the whole page). */
  let spotEl = null, spotQueued = false, spotEv = null;
  const SPOT_SEL = '.client-card, .txn-card, .contact-list-card, .card, .dialer-card, .lux-hero';
  function spotUpdate() {
    spotQueued = false;
    const e = spotEv;
    if (!e) return;
    const card = e.target && e.target.closest ? e.target.closest(SPOT_SEL) : null;
    if (spotEl && spotEl !== card) {
      spotEl.classList.remove('spot-on');
      spotEl.style.removeProperty('--rx'); spotEl.style.removeProperty('--ry');
    }
    spotEl = card;
    if (!card) return;
    const r = card.getBoundingClientRect();
    const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
    card.style.setProperty('--mx', (fx * 100).toFixed(1) + '%');
    card.style.setProperty('--my', (fy * 100).toFixed(1) + '%');
    if (!reduced() && card.matches('.client-card, .txn-card, .contact-list-card')) {
      card.style.setProperty('--rx', ((0.5 - fy) * 5).toFixed(2) + 'deg');
      card.style.setProperty('--ry', ((fx - 0.5) * 6.5).toFixed(2) + 'deg');
    }
    card.classList.add('spot-on');
  }
  document.addEventListener('pointermove', (e) => {
    if (e.pointerType === 'touch') return;
    spotEv = e;
    if (!spotQueued) { spotQueued = true; requestAnimationFrame(spotUpdate); }
  }, { passive: true });

  /* ------------------------------------------------------------------ */
  /* Floating orb fields                                                 */
  /* ------------------------------------------------------------------ */
  const fields = new Set();
  const lastPos = new Map();   // data-id -> [x, y] in its field, across re-renders
  let fieldRaf = null, fieldLast = 0;
  const io = 'IntersectionObserver' in window ? new IntersectionObserver((entries) => {
    for (const en of entries) {
      const f = en.target.__cosmoField;
      if (f) f.visible = en.isIntersecting;
    }
    kickFields();
  }) : null;

  function kickFields() {
    if (fieldRaf || reduced() || document.hidden) return;
    for (const f of fields) {
      if (f.visible && f.el.isConnected) { fieldLast = performance.now(); fieldRaf = requestAnimationFrame(fieldTick); return; }
    }
  }
  document.addEventListener('visibilitychange', kickFields);

  function fieldTick(now) {
    fieldRaf = null;
    let any = false, busy = false;
    for (const f of fields) {
      if (!f.el.isConnected) { destroyField(f); continue; }
      if (!f.visible) continue;
      any = true;
      if (now - f.born < 1600) busy = true;
    }
    if (!any || document.hidden) return;
    fieldRaf = requestAnimationFrame(fieldTick);
    // the slow drift only needs ~30 frames a second (the entrance gets every frame),
    // and nothing moves behind an open window
    if (!busy && (now - fieldLast < 32 || modalOpen())) return;
    const dt = Math.min((now - fieldLast) / 1000, 0.1);
    fieldLast = now;
    for (const f of fields) if (f.visible && f.el.isConnected) stepField(f, dt, now / 1000);
  }

  function layoutField(f) {
    const el = f.el;
    const W = el.clientWidth;
    if (!W) return;
    const small = W < 520;
    const gapX = small ? 9 : 34, gapY = small ? 24 : 34;
    const items = f.items.filter(it => it.el.isConnected && it.el.style.display !== 'none');
    for (const it of items) { it.w = it.el.offsetWidth; it.h = it.el.offsetHeight; }
    const rows = [];
    let row = [], rowW = 0;
    for (const it of items) {
      const need = it.w + (row.length ? gapX + it.extra : 0);
      if (row.length && rowW + need > W - 8) { rows.push({ items: row, w: rowW }); row = []; rowW = 0; }
      rowW += row.length ? it.w + gapX + it.extra : it.w;
      row.push(it);
    }
    if (row.length) rows.push({ items: row, w: rowW });
    let y = 14;
    rows.forEach((r, ri) => {
      const rowH = Math.max(...r.items.map(it => it.h));
      // stagger alternate rows a little so it reads as a cluster, not a grid
      let x = Math.max(4, (W - r.w) / 2) + (rows.length > 1 && r.w < W - 60 ? (ri % 2 ? 14 : -14) : 0);
      x = Math.max(4, Math.min(x, W - r.w - 4));
      r.items.forEach((it, i) => {
        if (i) x += gapX + it.extra;
        it.hx = x;
        it.hy = y + (rowH - it.h) / 2 + it.jy;
        x += it.w;
      });
      y += rowH + gapY;
    });
    f.height = Math.max(y - gapY + 18, f.minHeight || 0);
    el.style.height = f.height + 'px';
    if (f.canvas) {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      f.canvas.width = Math.round(W * dpr); f.canvas.height = Math.round(f.height * dpr);
      f.canvas.style.width = W + 'px'; f.canvas.style.height = f.height + 'px';
      f.dpr = dpr;
    }
    f.cx = W / 2; f.cy = f.height / 2;
    f.laidOut = true;
    if (reduced()) { for (const it of items) place(it, it.hx, it.hy, 1); drawLinks(f); }
  }

  function place(it, x, y, s) {
    it.x = x; it.y = y;
    it.el.style.transform = `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0)` + (s !== 1 ? ` scale(${s.toFixed(3)})` : '');
  }

  function stepField(f, dt, t) {
    if (!f.laidOut) layoutField(f);
    if (!f.laidOut) return;
    f.calm += ((f.frozen ? 0 : 1) - f.calm) * Math.min(1, dt * 3);
    const intro = Math.min(1, (performance.now() - f.born) / 1100);
    for (const it of f.items) {
      if (!it.el.isConnected || it.el.style.display === 'none') continue;
      it.hover += ((it.hovered ? 1 : 0) - it.hover) * Math.min(1, dt * 7);
      const amp = f.calm * (1 - it.hover);
      const dx = Math.sin(t * it.wx + it.px) * it.ax * amp + Math.sin(t * it.wx * 0.37 + it.py) * it.ax * 0.35 * amp;
      const dy = Math.sin(t * it.wy + it.py) * it.ay * amp;
      // entrance: released from the middle of the field into its own place
      // (or, after a re-render, glides from where it was before)
      const k = 1 - Math.pow(1 - Math.min(1, Math.max(0, (intro * 1.4 - it.delay))), 3);
      const sx = it.fromX != null ? it.fromX : f.cx - it.w / 2;
      const sy = it.fromY != null ? it.fromY : f.cy - it.h / 2;
      const x = sx + (it.hx + dx - sx) * k;
      const y = sy + (it.hy + dy - sy) * k;
      const op = it.fromX != null ? 1 : Math.min(1, k * 1.3);
      if (op !== it.op) { it.op = op; it.el.style.opacity = String(op); }
      place(it, x, y, 1 + it.hover * 0.07);
      if (it.el.dataset.id) lastPos.set(it.el.dataset.id, [x, y]);
    }
    drawLinks(f, t);
  }

  // Thin light lines from each orb to its nearest neighbours.
  function drawLinks(f, t) {
    if (!f.canvas) return;
    const ctx = f.canvas.getContext('2d');
    ctx.setTransform(f.dpr || 1, 0, 0, f.dpr || 1, 0, 0);
    ctx.clearRect(0, 0, f.canvas.width, f.canvas.height);
    const pts = f.items.filter(it => it.el.isConnected && it.el.style.display !== 'none' && it.x != null)
      .map(it => ({ x: it.x + it.w / 2, y: it.y + it.sy }));
    if (pts.length < 2) return;
    const [r, g, b] = f.rgb;
    const maxD = f.linkDist, maxD2 = maxD * maxD;
    // lines are sorted into 3 brightness levels and drawn as 3 strokes (not one per line)
    const lv = [new Path2D(), new Path2D(), new Path2D()];
    for (let i = 0; i < pts.length; i++) {
      let b0 = -1, b1 = -1, d0 = Infinity, d1 = Infinity;
      const pi = pts[i];
      for (let j = i + 1; j < pts.length; j++) {
        const dx = pts[j].x - pi.x, dy = pts[j].y - pi.y, d = dx * dx + dy * dy;
        if (d > maxD2) continue;
        if (d < d0) { d1 = d0; b1 = b0; d0 = d; b0 = j; } else if (d < d1) { d1 = d; b1 = j; }
      }
      for (const [j, d] of [[b0, d0], [b1, d1]]) {
        if (j < 0) continue;
        const near = 1 - Math.sqrt(d) / maxD;
        const path = lv[near > 0.66 ? 2 : near > 0.33 ? 1 : 0];
        path.moveTo(pi.x, pi.y); path.lineTo(pts[j].x, pts[j].y);
      }
    }
    ctx.lineWidth = 1;
    [0.05, 0.11, 0.18].forEach((a, k) => { ctx.strokeStyle = `rgba(${r},${g},${b},${a})`; ctx.stroke(lv[k]); });
  }

  function destroyField(f) {
    fields.delete(f);
    if (io) io.unobserve(f.el);
    if (f.ro) f.ro.disconnect();
  }

  /**
   * UrtoCosmos.float(container, opts)
   *   container: element holding ".cosmo-orb" children (each has an optional
   *              ".cosmo-sphere" — its centre is where link lines attach).
   *   opts.color: link/glow colour (hex). opts.links: draw link lines.
   *   opts.drift: multiplier for how far orbs wander (1 = default, ~10px).
   * Returns { freeze(bool), relayout(), destroy() }.
   */
  function float(container, opts = {}) {
    if (!container) return null;
    const prev = new Map();
    if (container.__cosmoField) {
      for (const it of container.__cosmoField.items) if (it.x != null && it.el.dataset.id) prev.set(it.el.dataset.id, [it.x, it.y]);
      destroyField(container.__cosmoField);
    }
    container.classList.add('cosmo-field');
    let canvas = null;
    if (opts.links !== false) {
      canvas = container.querySelector(':scope > canvas.cosmo-links');
      if (!canvas) {
        canvas = document.createElement('canvas');
        canvas.className = 'cosmo-links';
        canvas.setAttribute('aria-hidden', 'true');
        container.prepend(canvas);
      }
    }
    const drift = opts.drift == null ? 1 : opts.drift;
    const small = container.clientWidth < 520;
    const orbs = Array.from(container.querySelectorAll(':scope > .cosmo-orb'));
    const items = orbs.map((el, i) => {
      const rnd = seeded(el.dataset.id || el.textContent || i);
      const sphere = el.querySelector('.cosmo-sphere');
      if (sphere && !sphere.style.getPropertyValue('--sa')) sphere.style.setProperty('--sa', Math.round(rnd() * 360) + 'deg');
      const it = {
        el, hover: 0, hovered: false,
        ax: (small ? 2.5 + rnd() * 2.5 : 5 + rnd() * 5) * drift,
        ay: (small ? 3 + rnd() * 3 : 4.5 + rnd() * 4.5) * drift,
        wx: (2 * Math.PI) / (16 + rnd() * 14), wy: (2 * Math.PI) / (19 + rnd() * 15),
        px: rnd() * 6.28, py: rnd() * 6.28,
        jy: (rnd() - 0.5) * (small ? 6 : 10), extra: small ? 0 : Math.round(rnd() * 12),
        delay: (prev.size || lastPos.has(el.dataset.id)) ? 0 : Math.min(0.4, i * 0.012),
        fromX: (prev.get(el.dataset.id) || lastPos.get(el.dataset.id) || [null])[0],
        fromY: (prev.get(el.dataset.id) || lastPos.get(el.dataset.id) || [null, null])[1],
        sy: sphere ? sphere.offsetTop + sphere.offsetHeight / 2 : 0,
      };
      el.addEventListener('pointerenter', () => { it.hovered = true; });
      el.addEventListener('pointerleave', () => { it.hovered = false; });
      el.addEventListener('focus', () => { it.hovered = true; });
      el.addEventListener('blur', () => { it.hovered = false; });
      el.addEventListener('dragstart', () => { it.hovered = true; });
      el.addEventListener('dragend', () => { it.hovered = false; });
      return it;
    });
    const f = {
      el: container, canvas, items, visible: true, frozen: false, calm: 1, born: performance.now(),
      rgb: hexToRgb(opts.color || '#a78bfa'), linkDist: small ? 130 : 190, minHeight: opts.minHeight || 0,
      laidOut: false,
    };
    container.__cosmoField = f;
    layoutField(f);
    for (const it of items) it.sy = it.sy || it.h * 0.35;
    if (reduced()) {
      for (const it of items) { it.el.style.opacity = '1'; place(it, it.hx, it.hy, 1); }
      drawLinks(f);
    } else {
      for (const it of items) { if (it.fromX == null) it.el.style.opacity = '0'; else place(it, it.fromX, it.fromY, 1); }
    }
    fields.add(f);
    if (io) io.observe(container);
    if ('ResizeObserver' in window) {
      let lastW = container.clientWidth;
      f.ro = new ResizeObserver(() => {
        if (Math.abs(container.clientWidth - lastW) < 2) return;
        lastW = container.clientWidth;
        layoutField(f);
      });
      f.ro.observe(container);
    }
    kickFields();
    return {
      freeze(on) { f.frozen = !!on; },
      relayout() { layoutField(f); if (reduced()) drawLinks(f); },
      destroy() { destroyField(f); },
    };
  }

  /* Count a number up from what's shown to a new value. */
  function countUp(el, to, opts = {}) {
    if (!el) return;
    const fmt = opts.format || (n => Math.round(n).toLocaleString());
    const from = Number(el.dataset.cosmoVal || 0);
    el.dataset.cosmoVal = String(to);
    if (reduced() || !isFinite(from) || from === to || document.hidden) { el.textContent = fmt(to); return; }
    const dur = opts.duration || 900;
    const start = performance.now();
    const tok = (el.__cosmoTok = (el.__cosmoTok || 0) + 1);
    const step = (now) => {
      if (el.__cosmoTok !== tok) return;
      const k = Math.min(1, (now - start) / dur);
      const e = 1 - Math.pow(1 - k, 4);
      el.textContent = fmt(k >= 1 ? to : from + (to - from) * e);
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  /* A burst of light from an element (a saved call, a moved tier). */
  function pulse(el, color) {
    if (!el || reduced()) return;
    const r = el.getBoundingClientRect();
    for (let i = 0; i < 2; i++) {
      const p = document.createElement('div');
      p.className = 'cosmo-pulse';
      p.style.left = (r.left + r.width / 2) + 'px';
      p.style.top = (r.top + r.height / 2) + 'px';
      p.style.animationDelay = (i * 140) + 'ms';
      p.style.setProperty('--wc', color || 'var(--sec-now, #d4af37)');
      document.body.appendChild(p);
      setTimeout(() => p.remove(), 1100);
    }
    gl.pulse = Math.max(gl.pulse, 0.45);
  }


  /* ------------------------------------------------------------------ */
  /* Orb stage: every person in a group as a rendered glass orb           */
  /* (WebGL impostor spheres: thin-film colour, studio reflections, a key */
  /* light that follows the pointer, glow halos), with HTML labels and    */
  /* click / drag targets on top. Used by Lead Tiers (build order #253).  */
  /* ------------------------------------------------------------------ */
  const OS_VERT = `
attribute vec2 aCorner; attribute vec2 aCenter; attribute float aRadius; attribute float aSeed; attribute float aHover; attribute float aFade;
uniform vec2 uRes;
varying vec2 vUv; varying float vSeed; varying float vHover; varying float vRad; varying float vFade;
void main(){
  float ext = 1.75;
  vec2 pos = aCenter + aCorner * aRadius * ext;
  vUv = aCorner * ext; vSeed = aSeed; vHover = aHover; vRad = aRadius; vFade = aFade;
  vec2 clip = pos / uRes * 2.0 - 1.0; clip.y = -clip.y;
  gl_Position = vec4(clip, 0.0, 1.0);
}`;
  const OS_FRAG = `
precision highp float;
varying vec2 vUv; varying float vSeed; varying float vHover; varying float vRad; varying float vFade;
uniform float uTime; uniform vec3 uC1; uniform vec3 uC2; uniform vec3 uC3; uniform vec2 uLight; uniform float uFocus;
float ohash(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float onoise1(vec2 p){ vec2 i = floor(p); vec2 f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(ohash(i), ohash(i + vec2(1.0, 0.0)), u.x), mix(ohash(i + vec2(0.0, 1.0)), ohash(i + vec2(1.0, 1.0)), u.x), u.y); }
float onoise(vec2 p){ return 0.55 * onoise1(p) + 0.3 * onoise1(p * 2.1 + 3.7) + 0.15 * onoise1(p * 4.3 - 1.3); }
void main(){
  float r = length(vUv);
  float aa = 1.6 / vRad;
  float dim = mix(1.0, 0.62, uFocus * (1.0 - vHover));
  vec3 col = vec3(0.0); float alpha = 0.0;
  float breathe = 0.82 + 0.18 * sin(uTime * 1.3 + vSeed * 17.0);
  if (r > 0.96) {
    vec3 gc = mix(uC1, uC2, 0.5 + 0.5 * sin(vSeed * 9.0 + uTime * 0.5));
    float g = exp(-(r - 1.0) * (3.4 - vHover * 1.4)) * smoothstep(1.75, 1.02, r);
    float ga = g * (0.30 + 0.55 * vHover) * breathe * dim;
    col = gc * ga; alpha = ga * 0.8;
  }
  float inside = 1.0 - smoothstep(1.0 - aa, 1.0 + aa * 0.5, r);
  if (inside > 0.0) {
    vec2 p = vUv / max(r, 1.0);
    float z = sqrt(max(0.0, 1.0 - dot(p, p)));
    vec3 n = normalize(vec3(p.x, -p.y, z));
    float t = uTime * 0.22 + vSeed * 31.0;
    float ndv = max(n.z, 0.0);
    float fres = pow(1.0 - ndv, 2.3);
    float ca = cos(t * 0.5), sa = sin(t * 0.5);
    vec3 q = vec3(n.x * ca - n.z * sa, n.y, n.x * sa + n.z * ca);
    float sw = sin(3.1 * q.x + 2.2 * sin(2.4 * q.y + t) + t * 0.6) * cos(2.7 * q.y - 1.9 * q.z + t * 0.45);
    float sw2 = sin(5.6 * q.y + 2.0 * cos(3.3 * q.x - t * 0.7) + q.z * 3.0);
    float m = 0.5 + 0.42 * sw + 0.18 * sw2;
    float hs = fract(vSeed * 7.31);
    vec3 a1 = mix(uC1, uC2, hs * 0.85);
    vec3 a2 = mix(uC2, uC1, 0.25 + 0.5 * fract(vSeed * 3.7));
    // looking into the glass: a slowly turning nebula with stars, with a
    // little parallax (refraction) as the surface curves away
    vec2 rp = p * 0.78 - n.xy * 0.22 + vec2(sin(t * 0.31), cos(t * 0.27)) * 0.07 + (uLight - vec2(-0.55, 0.62)) * 0.05;
    float cs = cos(t * 0.18), sn = sin(t * 0.18);
    vec2 rr = mat2(cs, -sn, sn, cs) * rp;
    float big = smoothstep(26.0, 70.0, vRad);
    float fq = mix(0.62, 1.0, big);
    float neb = onoise(rr * 2.3 * fq + vec2(vSeed * 13.0, t * 0.12));
    float neb2 = onoise(rr * 4.4 * fq - vec2(t * 0.17, vSeed * 7.0));
    float core = exp(-dot(rp, rp) * 3.2);
    vec3 inner = mix(a2 * mix(0.42, 0.24, big), a1, smoothstep(0.3, 0.78, neb)) * (mix(0.62, 0.42, big) + core * 0.95);
    inner += uC3 * pow(smoothstep(0.52, 0.88, neb2), 2.0) * (0.35 + core * 0.6);
    inner = mix(inner, a1 * 1.3, smoothstep(0.46, 0.5, abs(fract(m * 2.0 + t * 0.05) - 0.5)) * 0.18);
    vec2 sg = rr * 8.0 + vSeed * 31.0;
    vec2 sc = floor(sg); vec2 sf = fract(sg) - 0.5;
    float sh = ohash(sc);
    float star = step(0.82, sh) * smoothstep(0.11, 0.0, length(sf - (vec2(ohash(sc + 3.1), ohash(sc + 7.7)) - 0.5) * 0.6)) * (0.45 + 0.55 * sin(uTime * 2.6 + sh * 40.0));
    inner += vec3(1.0) * star * 1.1 * (0.4 + core) * mix(0.4, 1.0, big);
    vec3 c = inner * (mix(0.3, 0.16, big) + mix(0.7, 0.84, big) * pow(ndv, 0.62));
    float crescent = smoothstep(0.35, 0.95, -n.y) * smoothstep(0.0, 0.6, ndv) * (1.0 - smoothstep(0.86, 0.99, r));
    c += mix(uC3, vec3(1.0), 0.3) * crescent * 0.36;
    float film = (1.0 - ndv) * 2.6 + m * 0.8 + uTime * 0.05 + vSeed * 3.0;
    vec3 irid = 0.5 + 0.5 * cos(6.2831 * (film + vec3(0.0, 0.33, 0.67)));
    c += irid * fres * 0.9;
    c += mix(uC1, vec3(1.0), 0.5) * fres * 0.28;
    vec3 rf = reflect(vec3(0.0, 0.0, -1.0), n);
    vec3 L1 = normalize(vec3(uLight, 0.95));
    float d1 = max(dot(rf, L1), 0.0);
    c += vec3(1.0) * pow(d1, 140.0) * 2.4 + vec3(1.0) * pow(d1, 14.0) * 0.18;
    vec2 hp = p - vec2(-0.36, 0.42) + (uLight - vec2(-0.55, 0.62)) * 0.12;
    c += vec3(1.0) * smoothstep(0.2, 0.0, length(hp * vec2(1.0, 1.7))) * 0.55;
    vec3 L2 = normalize(vec3(0.75, -0.55, 0.45));
    c += uC3 * pow(max(dot(rf, L2), 0.0), 22.0) * 0.9;
    float strip = smoothstep(0.035, 0.0, abs(rf.y - 0.55 + 0.1 * rf.x)) * smoothstep(-0.2, 0.6, rf.z);
    c += vec3(1.0) * strip * 0.35;
    c -= smoothstep(0.05, -0.15, rf.y) * 0.12;
    c += mix(uC1, vec3(1.0), 0.45) * smoothstep(0.84, 0.99, r) * 0.32;
    c *= (1.0 + vHover * 0.22) * dim;
    col = mix(col, c, inside); alpha = mix(alpha, 1.0, inside);
  }
  gl_FragColor = vec4(col, alpha) * vFade;
}`;

  const OSG = { ready: false, failed: false, canvas: null, ctx: null, prog: null, u: {}, a: {}, buf: null };
  function ensureOrbGL() {
    if (OSG.failed) return null;
    if (OSG.ready) return OSG;
    const c = document.createElement('canvas');
    c.className = 'os-gl';
    c.setAttribute('aria-hidden', 'true');
    let ctx = null;
    try { ctx = c.getContext('webgl', { antialias: false, alpha: true, premultipliedAlpha: true, depth: false, stencil: false }); } catch (e) { ctx = null; }
    if (!ctx) { OSG.failed = true; return null; }
    const sh = (type, src) => {
      const x = ctx.createShader(type); ctx.shaderSource(x, src); ctx.compileShader(x);
      if (!ctx.getShaderParameter(x, ctx.COMPILE_STATUS)) { console.warn('URTO orb shader:', ctx.getShaderInfoLog(x)); return null; }
      return x;
    };
    const vs = sh(ctx.VERTEX_SHADER, OS_VERT), fs = sh(ctx.FRAGMENT_SHADER, OS_FRAG);
    if (!vs || !fs) { OSG.failed = true; return null; }
    const p = ctx.createProgram();
    ctx.attachShader(p, vs); ctx.attachShader(p, fs); ctx.linkProgram(p);
    if (!ctx.getProgramParameter(p, ctx.LINK_STATUS)) { OSG.failed = true; return null; }
    ctx.useProgram(p);
    for (const n of ['uRes', 'uTime', 'uC1', 'uC2', 'uC3', 'uLight', 'uFocus']) OSG.u[n] = ctx.getUniformLocation(p, n);
    for (const n of ['aCorner', 'aCenter', 'aRadius', 'aSeed', 'aHover', 'aFade']) OSG.a[n] = ctx.getAttribLocation(p, n);
    OSG.buf = ctx.createBuffer();
    ctx.bindBuffer(ctx.ARRAY_BUFFER, OSG.buf);
    const st = 8 * 4;
    const at = (name, size, off) => { const l = OSG.a[name]; if (l < 0) return; ctx.enableVertexAttribArray(l); ctx.vertexAttribPointer(l, size, ctx.FLOAT, false, st, off * 4); };
    at('aCorner', 2, 0); at('aCenter', 2, 2); at('aRadius', 1, 4); at('aSeed', 1, 5); at('aHover', 1, 6); at('aFade', 1, 7);
    ctx.enable(ctx.BLEND);
    ctx.blendFunc(ctx.ONE, ctx.ONE_MINUS_SRC_ALPHA);
    c.addEventListener('webglcontextlost', (e) => { e.preventDefault(); OSG.failed = true; OSG.ready = false; }, false);
    Object.assign(OSG, { ready: true, canvas: c, ctx, prog: p });
    return OSG;
  }

  const CORNERS = [-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1];
  let activeStage = null;

  /**
   * UrtoCosmos.orbStage(host, opts)
   *   host: an element with a real size (position: relative). Everything is
   *         built inside it; it scrolls vertically when there are too many.
   *   opts.items: [{ id, label, initials, title }]
   *   opts.colors: [c1, c2, c3] hex. opts.onOpen(id, el), opts.onDragStart(id, el, ev),
   *   opts.onDragEnd(id, el). opts.flashId.
   * Returns { freeze(bool), relayout(), destroy(), count }.
   */
  function orbStage(host, opts = {}) {
    if (!host) return null;
    const prevPos = new Map();
    if (host.__orbStage) {
      for (const it of host.__orbStage.items) if (it.x != null) prevPos.set(String(it.id), [it.x, it.y]);
      host.__orbStage.destroy(true);
    }
    const G = ensureOrbGL();
    host.classList.add('os-host');
    host.classList.toggle('os-nogl', !G);
    host.innerHTML = '';
    const links = document.createElement('canvas');
    links.className = 'os-links';
    links.setAttribute('aria-hidden', 'true');
    host.appendChild(links);
    if (G) host.appendChild(G.canvas);
    const scroll = document.createElement('div');
    scroll.className = 'os-scroll';
    const field = document.createElement('div');
    field.className = 'os-field';
    scroll.appendChild(field);
    host.appendChild(scroll);
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'os-more hide';
    more.addEventListener('click', (e) => { e.stopPropagation(); scroll.scrollBy({ top: host.clientHeight * 0.8, behavior: 'smooth' }); });
    host.appendChild(more);

    const cols = (opts.colors || ['#a78bfa', '#e879f9', '#ffffff']).map(c => hexToRgb(c).map(v => v / 255));
    const S = {
      host, scroll, field, links, G, items: [], frozen: false, calm: 1, born: performance.now(), raf: null, dead: false,
      mx: 0.3, my: 0.25, tmx: 0.3, tmy: 0.25, focus: 0, lw: 0, lh: 0, data: null, flashId: opts.flashId != null ? String(opts.flashId) : null,
    };
    S.items = (opts.items || []).map((src, i) => {
      const rnd = seeded('os' + src.id);
      const el = document.createElement('div');
      el.className = 'os-orb';
      el.setAttribute('role', 'button');
      el.tabIndex = 0;
      el.draggable = !!opts.onDragStart;
      el.dataset.id = src.id;
      if (src.title) el.title = src.title;
      el.innerHTML = `<span class="os-ball"><b>${esc(src.initials || initials(src.label))}</b></span><span class="os-label">${esc(src.label)}</span>`;
      field.appendChild(el);
      const it = {
        id: String(src.id), el, ball: el.firstChild, seed: rnd(), hover: 0, hovered: false, flash: 0,
        wx: (2 * Math.PI) / (14 + rnd() * 12), wy: (2 * Math.PI) / (17 + rnd() * 13), px: rnd() * 6.28, py: rnd() * 6.28,
        jx: rnd() - 0.5, jy: rnd() - 0.5, rs: 0.95 + rnd() * 0.1, from: prevPos.get(String(src.id)) || null,
      };
      if (S.flashId === it.id) it.flash = 1;
      el.addEventListener('pointerenter', () => { it.hovered = true; });
      el.addEventListener('pointerleave', () => { it.hovered = false; });
      el.addEventListener('focus', () => { it.hovered = true; });
      el.addEventListener('blur', () => { it.hovered = false; });
      el.addEventListener('click', (e) => { e.stopPropagation(); if (opts.onOpen) opts.onOpen(src.id, el); });
      el.addEventListener('keydown', (e) => { if ((e.key === 'Enter' || e.key === ' ') && opts.onOpen) { e.preventDefault(); e.stopPropagation(); opts.onOpen(src.id, el); } });
      if (opts.onDragStart) {
        el.addEventListener('dragstart', (e) => { it.hovered = true; el.classList.add('dragging'); opts.onDragStart(src.id, el, e); });
        el.addEventListener('dragend', () => { it.hovered = false; el.classList.remove('dragging'); if (opts.onDragEnd) opts.onDragEnd(src.id, el); });
      }
      return it;
    });

    function layout() {
      const W = host.clientWidth, H = host.clientHeight;
      if (!W || !H) return false;
      for (const it of S.items) it.settled = false;   // new places: write every orb again once
      const N = Math.max(1, S.items.length);
      const small = W < 640;
      const padX = small ? 8 : 24, padY = small ? 14 : 20;
      const usable = W - padX * 2, availH = H - padY * 2;
      const minCell = small ? 86 : 78, maxCell = small ? 160 : 300;
      // a name label under each orb takes two lines; the row height follows
      const fontFor = (c) => (c < 92 ? 11.5 : c < 120 ? 12.8 : 14);
      const rowFor = (c) => 2 * Math.min(c * 0.3, 92) + 10 + fontFor(c) * 2.5 + 8 + (small ? 10 : 12);
      // the biggest orbs that still fit everyone on screen (or the smallest
      // allowed, and the stage scrolls)
      let cell = minCell;
      for (let c = maxCell; c >= minCell; c -= 2) {
        const colsN = Math.max(1, Math.floor(usable / c));
        if (Math.ceil(N / colsN) * rowFor(c) <= availH) { cell = c; break; }
      }
      let colsN = Math.max(1, Math.min(N, Math.floor(usable / cell)));
      cell = Math.min(maxCell, usable / colsN);
      if (Math.ceil(N / colsN) * rowFor(cell) > availH && cell > minCell) {
        cell = Math.max(minCell, cell);
      }
      const rowH = rowFor(cell);
      const rows = Math.ceil(N / colsN);
      const r = Math.min(cell * 0.3, 92);
      const total = rows * rowH;
      const top = Math.max(padY, (H - total) / 2);
      S.cell = cell; S.r = r;
      field.style.setProperty('--os-font', fontFor(cell) + 'px');
      S.items.forEach((it, i) => {
        const row = Math.floor(i / colsN), col = i % colsN;
        const inRow = row === rows - 1 ? N - row * colsN : colsN;
        const x0 = (W - inRow * cell) / 2;
        const shift = rows > 1 && inRow === colsN && !small ? (row % 2 ? cell * 0.18 : -cell * 0.18) : 0;
        it.hx = Math.max(cell / 2, Math.min(W - cell / 2, x0 + col * cell + cell / 2 + shift + it.jx * cell * 0.1));
        it.hy = top + row * rowH + r + 6 + it.jy * 6;
        it.r = r * it.rs;
        it.w = Math.round(cell - 6);
        it.el.style.width = it.w + 'px';
        it.ball.style.width = it.ball.style.height = Math.round(it.r * 2) + 'px';
        it.ball.style.fontSize = Math.max(11, Math.round(it.r * 0.5)) + 'px';
      });
      field.style.height = Math.ceil(Math.max(H, top + total + padY)) + 'px';
      // two nearest neighbours each, for the light threads between orbs
      const pts = S.items;
      for (const a of pts) a.nb = [];
      for (let i = 0; i < pts.length; i++) {
        let best = [-1, -1], bd = [Infinity, Infinity];
        for (let j = 0; j < pts.length; j++) {
          if (i === j) continue;
          const d = Math.hypot(pts[j].hx - pts[i].hx, pts[j].hy - pts[i].hy);
          if (d < bd[0]) { bd = [d, bd[0]]; best = [j, best[0]]; } else if (d < bd[1]) { bd[1] = d; best[1] = j; }
        }
        pts[i].nb = best.filter(j => j > i);
      }
      sizeCanvases();
      S.laid = true;
      return true;
    }

    function sizeCanvases() {
      const W = host.clientWidth, H = host.clientHeight;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      S.dpr = Math.min(dpr, Math.sqrt(3200000 / Math.max(1, W * H)));
      S.lw = W; S.lh = H;
      for (const c of [links, G && G.canvas]) {
        if (!c) continue;
        c.width = Math.round(W * S.dpr); c.height = Math.round(H * S.dpr);
        c.style.width = W + 'px'; c.style.height = H + 'px';
      }
    }

    function frame(now) {
      if (S.dead) return;
      S.raf = requestAnimationFrame(frame);
      if (document.hidden || !host.isConnected || host.offsetParent === null) return;
      if (!S.laid || host.clientWidth !== S.lw || host.clientHeight !== S.lh) { if (!layout()) return; }
      // after the entrance the drift only needs ~30 frames a second; nothing moves under an open window
      if (now - S.born > 1400 && S.last && (now - S.last < 32 || modalOpen())) return;
      const t = now / 1000;
      const dt = Math.min(0.05, (now - (S.last || now)) / 1000);
      S.last = now;
      S.calm += ((S.frozen ? 0 : 1) - S.calm) * Math.min(1, dt * 3);
      S.mx += (S.tmx - S.mx) * Math.min(1, dt * 4); S.my += (S.tmy - S.my) * Math.min(1, dt * 4);
      const st = scroll.scrollTop;
      const H = host.clientHeight;
      const since = (now - S.born) / 1000;
      let anyHover = 0;
      const cx = host.clientWidth / 2, cy = H / 2 + st;
      const amp = (S.cell || 100) * 0.07;
      for (const it of S.items) {
        it.hover += ((it.hovered ? 1 : 0) - it.hover) * Math.min(1, dt * 9);
        if (it.hover > anyHover) anyHover = it.hover;
        if (it.flash > 0) it.flash = Math.max(0, it.flash - dt * 0.6);
        const a = S.calm * (1 - it.hover) * (reduced() ? 0 : 1);
        const dx = (Math.sin(t * it.wx + it.px) + 0.35 * Math.sin(t * it.wx * 0.41 + it.py)) * amp * a;
        const dy = Math.sin(t * it.wy + it.py) * amp * a;
        // entrance: thrown out from the centre (or glide from the last place)
        const dist = Math.hypot(it.hx - cx, it.hy - cy);
        const k = reduced() ? 1 : easeOutBack(Math.min(1, Math.max(0, (since - (it.from ? 0 : 0.08 + Math.min(0.9, dist * 0.0009))) / (it.from ? 0.6 : 0.95))));
        const sx = it.from ? it.from[0] : cx, sy = it.from ? it.from[1] : cy;
        it.x = sx + (it.hx + dx - sx) * Math.min(1, k);
        it.y = sy + (it.hy + dy - sy) * Math.min(1, k);
        it.scale = it.from ? 1 : Math.max(0.01, k);
        // names scrolled out of view aren't moved once they've landed in their place
        // (an orb never placed must still be written, or it would sit invisible but clickable at the top-left)
        if (it.settled && (it.y - st < -it.r * 3 - 60 || it.y - st > H + it.r * 3 + 60)) continue;
        if (k >= 1) it.settled = true;
        it.el.style.transform = `translate3d(${(it.x - (it.w || 100) / 2).toFixed(1)}px, ${(it.y - it.r - 4).toFixed(1)}px, 0) scale(${(it.scale * (1 + it.hover * 0.14)).toFixed(3)})`;
        const op = Math.min(1, it.scale * 1.4);
        if (op !== it.op) { it.op = op; it.el.style.opacity = String(op); }
      }
      S.focus += ((anyHover > 0.5 ? 1 : 0) - S.focus) * Math.min(1, dt * 6);
      if (!S.nextMore || now > S.nextMore) {
        S.nextMore = now + 250;
        let below = 0;
        for (const it of S.items) if (it.hy + it.r + 40 > st + H) below++;
        const scrollable = scroll.scrollHeight > H + 4;
        host.classList.toggle('os-scrollable', scrollable && below > 0);
        more.classList.toggle('hide', !below || !scrollable);
        if (below) more.textContent = `↓ ${below} more — scroll`;
      }
      drawLinks(st, H);
      if (G && G.ready) drawOrbs(t, st, H);
    }

    function drawLinks(st, H) {
      const ctx = links.getContext('2d');
      const d = S.dpr || 1;
      ctx.setTransform(d, 0, 0, d, 0, 0);
      ctx.clearRect(0, 0, S.lw, S.lh);
      const [r, g, b] = cols[0].map(v => Math.round(v * 255));
      // every line in one stroke (one colour), not one gradient per line
      const path = new Path2D();
      let sc = 1;
      for (const a of S.items) {
        if (a.y - st < -80 || a.y - st > H + 80) continue;
        for (const j of a.nb || []) {
          const o = S.items[j];
          if (!o) continue;
          sc = Math.min(sc, a.scale, o.scale);
          path.moveTo(a.x, a.y - st); path.lineTo(o.x, o.y - st);
        }
      }
      ctx.lineWidth = 1;
      ctx.strokeStyle = `rgba(${r},${g},${b},${(0.2 * Math.max(0.3, sc) * (1 - S.focus * 0.6)).toFixed(3)})`;
      ctx.stroke(path);
    }

    function drawOrbs(t, st, H) {
      const c = G.ctx, d = S.dpr || 1;
      if (G.canvas.parentNode !== host) host.insertBefore(G.canvas, scroll);
      if (G.canvas.width !== Math.round(S.lw * d)) sizeCanvases();
      c.viewport(0, 0, G.canvas.width, G.canvas.height);
      c.clearColor(0, 0, 0, 0);
      c.clear(c.COLOR_BUFFER_BIT);
      const list = S.items.filter(it => it.y - st > -it.r * 2 && it.y - st < H + it.r * 2).sort((a, b) => a.hover - b.hover);
      const need = list.length * 6 * 8;
      if (!S.data || S.data.length < need) S.data = new Float32Array(Math.max(need, 480));
      const D = S.data;
      let o = 0;
      for (const it of list) {
        const rad = it.r * it.scale * (1 + it.hover * 0.14) * d;
        const fade = (it.el.classList.contains('dragging') ? 0.3 : 1) * Math.min(1, it.scale * 1.4);
        const hov = Math.max(it.hover, it.flash);
        for (let k = 0; k < 6; k++) {
          D[o++] = CORNERS[k * 2]; D[o++] = CORNERS[k * 2 + 1];
          D[o++] = it.x * d; D[o++] = (it.y - st) * d;
          D[o++] = rad; D[o++] = it.seed; D[o++] = hov; D[o++] = fade;
        }
      }
      c.useProgram(G.prog);
      c.bindBuffer(c.ARRAY_BUFFER, G.buf);
      c.bufferData(c.ARRAY_BUFFER, D.subarray(0, o), c.DYNAMIC_DRAW);
      c.uniform2f(G.u.uRes, G.canvas.width, G.canvas.height);
      c.uniform1f(G.u.uTime, t);
      c.uniform3fv(G.u.uC1, cols[0]); c.uniform3fv(G.u.uC2, cols[1] || cols[0]); c.uniform3fv(G.u.uC3, cols[2] || cols[0]);
      c.uniform2f(G.u.uLight, -0.55 + (S.mx - 0.5) * 1.3, 0.62 + (0.5 - S.my) * 1.0);
      c.uniform1f(G.u.uFocus, S.focus);
      if (o) c.drawArrays(c.TRIANGLES, 0, o / 8);
    }

    const onMove = (e) => {
      const r = host.getBoundingClientRect();
      S.tmx = (e.clientX - r.left) / Math.max(1, r.width);
      S.tmy = (e.clientY - r.top) / Math.max(1, r.height);
    };
    window.addEventListener('pointermove', onMove, { passive: true });

    S.destroy = (keepHost) => {
      S.dead = true;
      if (S.raf) cancelAnimationFrame(S.raf);
      window.removeEventListener('pointermove', onMove);
      if (activeStage === S) activeStage = null;
      if (!keepHost) {
        if (G && G.canvas.parentNode === host) host.removeChild(G.canvas);
        host.classList.remove('os-host', 'os-nogl');
      }
      host.__orbStage = null;
    };
    host.__orbStage = S;
    activeStage = S;
    layout();
    S.raf = requestAnimationFrame(frame);
    return {
      items: S.items, count: S.items.length,
      freeze(on) { S.frozen = !!on; },
      relayout() { S.laid = false; },
      destroy() { S.destroy(false); },
      el(id) { const it = S.items.find(x => x.id === String(id)); return it ? it.el : null; },
    };
  }

  function pauseBackground(on) {
    gl.paused = !!on;
    glSync();
  }

  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(w => /[A-Za-z0-9]/.test(w));
    if (!parts.length) return '?';
    return (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
  }

  // A new colour theme (static/urto-themes.js): swap every section's colours in
  // place (page code reads UrtoCosmos.COLORS / PALETTES), recolour the rail
  // and the headers, and let the background ease over to the new light.
  function applyTheme(t) {
    if (!t || !t.sections) return;
    for (const k of Object.keys(t.sections)) {
      if (PALETTES[k]) PALETTES[k].splice(0, PALETTES[k].length, ...t.sections[k]);
      else PALETTES[k] = t.sections[k].slice();
      SECTION_COLORS[k] = PALETTES[k][0];
    }
    for (const [key, id] of Object.entries(TAB_IDS)) {
      const btn = document.getElementById(id);
      if (!btn || !PALETTES[key]) continue;
      btn.style.setProperty('--orb', PALETTES[key][0]);
      btn.style.setProperty('--orb2', PALETTES[key][1]);
    }
    for (const [key, id] of Object.entries(SECTION_IDS)) {
      const sec = document.getElementById(id);
      if (!sec || !PALETTES[key]) continue;
      sec.style.setProperty('--sec', PALETTES[key][0]);
      sec.style.setProperty('--sec2', PALETTES[key][1]);
      sec.style.setProperty('--sec3', PALETTES[key][2]);
    }
    gl.base = baseFor(t.glTint);
    const onHome = document.body.classList.contains('space-mode');
    applyPalette(onHome ? 'home' : currentKey);
    moveGlider(true);
    gl.pulse = Math.max(gl.pulse, 0.35);
    if (!gl.running && gl.ok) { drawBg(0, 4); drawBlob(0, 4); }
  }
  window.addEventListener('urto-theme', (e) => applyTheme(e.detail));

  function init() {
    decorateTopbar();
    decorateNav();
    decorateSections();
    glSetup();
    const active = document.querySelector('.tab-btn.active');
    const key = (active && active.dataset.cosmoKey) || 'crm';
    if (key === 'home') { currentKey = 'crm'; applyPalette('home'); moveGlider(true); }
    else setSection(key, { silent: true });
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => moveGlider(true));
  }

  applyPalette('crm');
  window.UrtoCosmos = {
    COLORS: SECTION_COLORS, PALETTES, float, orbStage, pauseBackground, setSection, countUp, pulse, initials, reduced, stats,
    wash,   // the ring of light out of a point (Home calls it when diving into an orb)
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
