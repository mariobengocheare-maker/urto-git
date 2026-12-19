/*
 * URTO Cosmos — the shared motion layer that brings the Home screen's orbs
 * and starfield into every working page (build order #252).
 *
 *   - A living starfield + nebula canvas behind every page, tinted to the
 *     colour of the section you're in (each section = one Home orb colour).
 *   - Orb emblems on the nav and on every page title.
 *   - A pointer spotlight on glass cards, staggered card entrances, and a
 *     soft ring that ripples out of a tab's orb when you switch sections.
 *   - UrtoCosmos.float(container): lays out ".cosmo-orb" elements (a sphere
 *     + a name label) and lets them drift slowly in place, like the Home
 *     orbs but calm enough to read every name. Used by Lead Tiers, Contact
 *     List cards and the Dialer.
 *
 * Plain script (no module, no dependencies), loaded in <head> so the page's
 * own script can call UrtoCosmos at any time. Everything respects
 * prefers-reduced-motion (layout still happens, nothing drifts) and pauses
 * when the tab is hidden or the Home WebGL scene is showing.
 */
(function () {
  'use strict';

  const SECTION_COLORS = {
    home: '#d4af37',
    lookup: '#38d9ff',
    crm: '#a78bfa',
    dialer: '#f472b6',
    map: '#2dd4bf',
    txn: '#f5c451',
    showing: '#fb923c',
    eos: '#60a5fa',
    whiteboard: '#e2e8f0',
    commission: '#4ade80',
  };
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

  const reduceMQ = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
  const reduced = () => reduceMQ.matches;
  const isSmall = () => window.innerWidth < 700;

  function hexToRgb(hex) {
    const h = String(hex || '#ffffff').replace('#', '');
    const n = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  function rand(a, b) { return a + Math.random() * (b - a); }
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

  /* ------------------------------------------------------------------ */
  /* Background starfield + nebulae                                      */
  /* ------------------------------------------------------------------ */
  const bg = {
    canvas: null, ctx: null, w: 0, h: 0, dpr: 1, stars: [], blobs: [], shooting: null,
    nextShootAt: 0, tint: hexToRgb(SECTION_COLORS.crm), tintTarget: hexToRgb(SECTION_COLORS.crm),
    px: 0, py: 0, tx: 0, ty: 0, raf: null, last: 0, running: false,
  };

  function bgSetup() {
    const host = document.querySelector('.space-bg');
    if (!host) return;
    const c = document.createElement('canvas');
    c.className = 'cosmos-canvas';
    c.setAttribute('aria-hidden', 'true');
    host.appendChild(c);
    host.classList.add('has-canvas');
    bg.canvas = c;
    bg.ctx = c.getContext('2d');
    bgResize();
    window.addEventListener('resize', bgResize);
    window.addEventListener('pointermove', (e) => {
      bg.tx = (e.clientX / window.innerWidth) * 2 - 1;
      bg.ty = (e.clientY / window.innerHeight) * 2 - 1;
      bg.havePointer = true;
    }, { passive: true });
    document.addEventListener('visibilitychange', bgSync);
    new MutationObserver(bgSync).observe(document.body, { attributes: true, attributeFilter: ['class'] });
    bgSync();
  }

  function bgResize() {
    if (!bg.canvas) return;
    bg.dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    bg.w = window.innerWidth;
    bg.h = window.innerHeight;
    bg.canvas.width = Math.round(bg.w * bg.dpr);
    bg.canvas.height = Math.round(bg.h * bg.dpr);
    bg.canvas.style.width = bg.w + 'px';
    bg.canvas.style.height = bg.h + 'px';
    const count = Math.min(isSmall() ? 90 : 230, Math.round(bg.w * bg.h / 7000));
    bg.stars = [];
    for (let i = 0; i < count; i++) {
      const z = Math.random();             // 0 = far, 1 = near
      bg.stars.push({
        x: Math.random() * bg.w, y: Math.random() * bg.h, z,
        r: 0.35 + z * 1.15, a: 0.25 + z * 0.6,
        tw: rand(0.4, 1.4), ph: rand(0, 6.28),
        hue: Math.random() < 0.18 ? (Math.random() < 0.5 ? [157, 180, 255] : [255, 217, 236]) : [255, 255, 255],
      });
    }
    // A few slow distant "orbs" (soft coloured light) that drift across.
    bg.blobs = [];
    const n = isSmall() ? 3 : 5;
    for (let i = 0; i < n; i++) {
      bg.blobs.push({
        x: Math.random() * bg.w, y: Math.random() * bg.h,
        r: rand(160, 340) * (isSmall() ? 0.7 : 1), vx: rand(-4, 4), vy: rand(-3, 3),
        tinted: i < 2, alpha: rand(0.08, 0.13),
        col: [[56, 146, 255], [167, 139, 250], [47, 212, 255], [201, 162, 39], [217, 70, 139]][i % 5],
      });
    }
    // two small distant planets in other section colours
    bg.minis = [
      { fx: 0.12, fy: 0.22, r: isSmall() ? 9 : 16, col: [56, 217, 255], ph: 0 },
      { fx: 0.62, fy: 0.12, r: isSmall() ? 6 : 10, col: [244, 114, 182], ph: 2.1 },
    ];
    bgDraw(0, 0);
  }

  function shadedSphere(ctx, x, y, r, col, alpha) {
    const glow = ctx.createRadialGradient(x, y, r * 0.8, x, y, r * 2.4);
    glow.addColorStop(0, `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},${0.28 * alpha})`);
    glow.addColorStop(1, `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},0)`);
    ctx.fillStyle = glow;
    ctx.beginPath(); ctx.arc(x, y, r * 2.4, 0, 6.2832); ctx.fill();
    const g = ctx.createRadialGradient(x - r * 0.38, y - r * 0.42, r * 0.05, x, y, r);
    g.addColorStop(0, `rgba(255,255,255,${0.85 * alpha})`);
    g.addColorStop(0.18, `rgba(${Math.min(255, col[0] + 60) | 0},${Math.min(255, col[1] + 60) | 0},${Math.min(255, col[2] + 60) | 0},${0.9 * alpha})`);
    g.addColorStop(0.6, `rgba(${col[0] * 0.55 | 0},${col[1] * 0.55 | 0},${col[2] * 0.55 | 0},${0.95 * alpha})`);
    g.addColorStop(1, `rgba(6,9,22,${alpha})`);
    ctx.fillStyle = g;
    ctx.beginPath(); ctx.arc(x, y, r, 0, 6.2832); ctx.fill();
  }

  // The big section planet that sits low on the right of every page: a lit
  // sphere with an atmosphere, drifting cloud bands and a tilted ring whose
  // front half passes in front of it. Its colour is the section you're in.
  function drawPlanet(ctx, t) {
    const small = isSmall();
    const R = small ? bg.w * 0.62 : Math.min(bg.w, bg.h) * 0.46;
    const cx = (small ? bg.w * 0.98 : bg.w * 0.9) - bg.px * 22;
    const cy = (small ? bg.h * 1.04 : bg.h * 0.98) - Math.min(window.scrollY || 0, 2000) * 0.04 - bg.py * 14;
    const [r, g, b] = bg.tint;
    const A = small ? 0.75 : 1;
    const tilt = -0.32, rx = R * 1.75, ry = R * 0.34;

    // atmosphere
    const atm = ctx.createRadialGradient(cx, cy, R * 0.85, cx, cy, R * 1.45);
    atm.addColorStop(0, `rgba(${r | 0},${g | 0},${b | 0},${0.34 * A})`);
    atm.addColorStop(1, `rgba(${r | 0},${g | 0},${b | 0},0)`);
    ctx.fillStyle = atm;
    ctx.beginPath(); ctx.arc(cx, cy, R * 1.45, 0, 6.2832); ctx.fill();

    // ring, back half (behind the planet)
    const ringPass = (front) => {
      ctx.save();
      ctx.translate(cx, cy); ctx.rotate(tilt);
      ctx.beginPath();
      ctx.ellipse(0, 0, rx, ry, 0, front ? 0 : Math.PI, front ? Math.PI : Math.PI * 2);
      ctx.lineWidth = R * 0.05;
      ctx.strokeStyle = `rgba(${r | 0},${g | 0},${b | 0},${(front ? 0.26 : 0.14) * A})`;
      ctx.stroke();
      ctx.beginPath();
      ctx.ellipse(0, 0, rx * 0.9, ry * 0.9, 0, front ? 0 : Math.PI, front ? Math.PI : Math.PI * 2);
      ctx.lineWidth = 1.2;
      ctx.strokeStyle = `rgba(255,255,255,${(front ? 0.22 : 0.1) * A})`;
      ctx.stroke();
      // sparkles travelling round the ring
      for (let i = 0; i < 14; i++) {
        const a = t * 0.045 + i * (Math.PI * 2 / 14);
        const sy = Math.sin(a);
        if ((sy > 0) !== front) continue;
        const px = Math.cos(a) * rx * (0.88 + (i % 3) * 0.05), py = sy * ry * (0.88 + (i % 3) * 0.05);
        ctx.fillStyle = `rgba(255,255,255,${(0.25 + 0.5 * Math.abs(sy)) * A})`;
        ctx.beginPath(); ctx.arc(px, py, 1.1 + (i % 4) * 0.5, 0, 6.2832); ctx.fill();
      }
      ctx.restore();
    };
    ringPass(false);

    // body
    ctx.save();
    ctx.beginPath(); ctx.arc(cx, cy, R, 0, 6.2832); ctx.clip();
    const body = ctx.createRadialGradient(cx - R * 0.42, cy - R * 0.5, R * 0.05, cx, cy, R * 1.05);
    body.addColorStop(0, `rgba(${Math.min(255, r + 70) | 0},${Math.min(255, g + 70) | 0},${Math.min(255, b + 70) | 0},${0.92 * A})`);
    body.addColorStop(0.35, `rgba(${r * 0.6 | 0},${g * 0.6 | 0},${b * 0.6 | 0},${0.9 * A})`);
    body.addColorStop(0.8, `rgba(${r * 0.16 + 6 | 0},${g * 0.16 + 9 | 0},${b * 0.16 + 22 | 0},${0.96 * A})`);
    body.addColorStop(1, `rgba(4,6,16,${0.98 * A})`);
    ctx.fillStyle = body;
    ctx.fillRect(cx - R, cy - R, R * 2, R * 2);
    // slow cloud bands (the planet turning)
    ctx.globalCompositeOperation = 'lighter';
    for (let i = 0; i < 7; i++) {
      const by = cy - R * 0.8 + i * R * 0.27;
      const off = ((t * (6 + i * 1.7)) % (R * 2)) - R;
      const bg2 = ctx.createLinearGradient(cx - R + off, 0, cx + R + off, 0);
      bg2.addColorStop(0, 'rgba(255,255,255,0)');
      bg2.addColorStop(0.5, `rgba(255,255,255,${(0.035 + (i % 2) * 0.025) * A})`);
      bg2.addColorStop(1, 'rgba(255,255,255,0)');
      ctx.fillStyle = bg2;
      ctx.beginPath(); ctx.ellipse(cx, by, R * 1.1, R * (0.04 + (i % 3) * 0.02), -0.12, 0, 6.2832); ctx.fill();
    }
    ctx.globalCompositeOperation = 'source-over';
    ctx.restore();
    // rim light
    const rim = ctx.createLinearGradient(cx - R, cy - R, cx + R * 0.2, cy + R * 0.2);
    rim.addColorStop(0, `rgba(255,255,255,${0.55 * A})`);
    rim.addColorStop(0.4, `rgba(${r | 0},${g | 0},${b | 0},${0.45 * A})`);
    rim.addColorStop(1, `rgba(${r | 0},${g | 0},${b | 0},0)`);
    ctx.strokeStyle = rim; ctx.lineWidth = 2.2;
    ctx.beginPath(); ctx.arc(cx, cy, R - 1, 0, 6.2832); ctx.stroke();

    ringPass(true);
  }

  function bgSync() {
    const want = !!bg.canvas && !document.hidden && !document.body.classList.contains('space-mode');
    if (want && !bg.running) {
      bg.running = true;
      bg.last = performance.now();
      if (reduced()) { bgDraw(0, bg.last / 1000); bg.running = false; return; }
      bg.raf = requestAnimationFrame(bgTick);
    } else if (!want && bg.running) {
      bg.running = false;
      if (bg.raf) cancelAnimationFrame(bg.raf);
      bg.raf = null;
    }
  }

  function bgTick(now) {
    if (!bg.running) return;
    bg.raf = requestAnimationFrame(bgTick);
    const dtMs = now - bg.last;
    if (dtMs < 32) return;                 // ~30 fps is plenty for a backdrop
    bg.last = now;
    bgDraw(Math.min(dtMs / 1000, 0.1), now / 1000);
  }

  function bgDraw(dt, t) {
    const ctx = bg.ctx;
    if (!ctx) return;
    ctx.setTransform(bg.dpr, 0, 0, bg.dpr, 0, 0);
    ctx.clearRect(0, 0, bg.w, bg.h);
    // ease the section tint and the pointer parallax
    for (let i = 0; i < 3; i++) bg.tint[i] += (bg.tintTarget[i] - bg.tint[i]) * Math.min(1, dt * 1.6);
    bg.px += (bg.tx - bg.px) * Math.min(1, dt * 2);
    bg.py += (bg.ty - bg.py) * Math.min(1, dt * 2);
    const scrollY = window.scrollY || 0;

    // nebula light
    ctx.globalCompositeOperation = 'lighter';
    for (const b of bg.blobs) {
      b.x += b.vx * dt; b.y += b.vy * dt;
      if (b.x < -b.r) b.x = bg.w + b.r; if (b.x > bg.w + b.r) b.x = -b.r;
      if (b.y < -b.r) b.y = bg.h + b.r; if (b.y > bg.h + b.r) b.y = -b.r;
      const col = b.tinted ? bg.tint : b.col;
      const x = b.x - bg.px * 18, y = b.y - bg.py * 12;
      const g = ctx.createRadialGradient(x, y, 0, x, y, b.r);
      g.addColorStop(0, `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},${b.alpha * (b.tinted ? 1.35 : 1)})`);
      g.addColorStop(1, `rgba(${col[0] | 0},${col[1] | 0},${col[2] | 0},0)`);
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(x, y, b.r, 0, 6.2832); ctx.fill();
    }

    // stars, with depth parallax (near stars move more with pointer/scroll)
    for (const s of bg.stars) {
      s.x -= (2 + s.z * 6) * dt;           // slow drift, like the Home starfield
      if (s.x < -4) s.x = bg.w + 4;
      let x = s.x - bg.px * s.z * 14;
      let y = (s.y - scrollY * s.z * 0.06 - bg.py * s.z * 9) % bg.h;
      if (y < 0) y += bg.h;
      const a = s.a * (0.72 + 0.28 * Math.sin(t * s.tw + s.ph));
      ctx.fillStyle = `rgba(${s.hue[0]},${s.hue[1]},${s.hue[2]},${a})`;
      ctx.beginPath(); ctx.arc(x, y, s.r, 0, 6.2832); ctx.fill();
    }

    // distant mini planets
    if (bg.minis) for (const m of bg.minis) {
      const x = m.fx * bg.w - bg.px * 8 + Math.sin(t * 0.05 + m.ph) * 20;
      const y = m.fy * bg.h - bg.py * 6 + Math.cos(t * 0.04 + m.ph) * 12;
      shadedSphere(ctx, x, y, m.r, m.col, 0.8);
    }
    ctx.globalCompositeOperation = 'source-over';
    drawPlanet(ctx, t);
    // soft light that follows the pointer
    if (!isSmall() && bg.havePointer) {
      const lx = (bg.tx + 1) / 2 * bg.w, ly = (bg.ty + 1) / 2 * bg.h;
      const lg = ctx.createRadialGradient(lx, ly, 0, lx, ly, 320);
      lg.addColorStop(0, `rgba(${bg.tint[0] | 0},${bg.tint[1] | 0},${bg.tint[2] | 0},0.10)`);
      lg.addColorStop(1, `rgba(${bg.tint[0] | 0},${bg.tint[1] | 0},${bg.tint[2] | 0},0)`);
      ctx.globalCompositeOperation = 'lighter';
      ctx.fillStyle = lg;
      ctx.beginPath(); ctx.arc(lx, ly, 320, 0, 6.2832); ctx.fill();
    }
    ctx.globalCompositeOperation = 'lighter';

    // a rare, quiet shooting star
    if (!bg.shooting && t > bg.nextShootAt && dt > 0) {
      if (bg.nextShootAt === 0) bg.nextShootAt = t + rand(8, 20);
      else {
        bg.shooting = { x: rand(bg.w * 0.2, bg.w), y: rand(0, bg.h * 0.45), vx: -rand(420, 620), vy: rand(120, 220), life: 0 };
        bg.nextShootAt = t + rand(18, 40);
      }
    }
    if (bg.shooting) {
      const m = bg.shooting;
      m.life += dt; m.x += m.vx * dt; m.y += m.vy * dt;
      const fade = Math.max(0, 1 - m.life / 1.1);
      const g = ctx.createLinearGradient(m.x, m.y, m.x - m.vx * 0.16, m.y - m.vy * 0.16);
      g.addColorStop(0, `rgba(255,255,255,${0.75 * fade})`);
      g.addColorStop(1, 'rgba(255,255,255,0)');
      ctx.strokeStyle = g; ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.moveTo(m.x, m.y); ctx.lineTo(m.x - m.vx * 0.16, m.y - m.vy * 0.16); ctx.stroke();
      if (fade <= 0) bg.shooting = null;
    }
    ctx.globalCompositeOperation = 'source-over';
  }

  /* ------------------------------------------------------------------ */
  /* Section identity: nav orbs, title emblems, warp ring                */
  /* ------------------------------------------------------------------ */
  function orbEmblemHtml(cls) {
    return `<span class="${cls}" aria-hidden="true"><span class="co-sphere"></span>` +
      `<span class="co-ring"></span><span class="co-orbit"><span class="co-ox"><span class="co-oy"><span class="co-sat"></span></span></span></span></span>`;
  }

  const TAB_LABELS = {
    home: 'Home', lookup: 'Skip Trace', crm: 'CRM', dialer: 'Dialer', map: 'Map', txn: 'Deals',
    showing: 'Showings', eos: 'EOS', whiteboard: 'Board', commission: 'Money',
  };
  const HERO_KICKERS = {
    lookup: 'Owner search', crm: 'Relationships', dialer: 'Power dialer', map: 'Your market', txn: 'Transactions',
    showing: 'Route planner', eos: 'Accountability', whiteboard: 'Notes to self', commission: 'Earnings',
  };

  function decorateNav() {
    let n = 0;
    for (const [key, id] of Object.entries(TAB_IDS)) {
      const btn = document.getElementById(id);
      if (!btn || btn.querySelector('.tab-orb')) continue;
      btn.style.setProperty('--orb', SECTION_COLORS[key]);
      const full = btn.textContent.trim();
      btn.title = full;
      btn.setAttribute('aria-label', full);
      btn.textContent = '';
      btn.insertAdjacentHTML('afterbegin', orbEmblemHtml('tab-orb') +
        `<span class="tab-label">${TAB_LABELS[key] || full}</span>`);
      btn.dataset.cosmoKey = key;
    }
    for (const [key, id] of Object.entries(SECTION_IDS)) {
      const sec = document.getElementById(id);
      if (!sec) continue;
      n++;
      sec.style.setProperty('--sec', SECTION_COLORS[key]);
      sec.dataset.cosmoKey = key;
      const h1 = sec.querySelector(':scope > h1');
      if (h1 && !sec.querySelector(':scope > .sec-hero')) {
        // Each page opens with a hero: its Home orb, large, with two orbits.
        const hero = document.createElement('div');
        hero.className = 'sec-hero';
        hero.innerHTML = `<span class="hero-orb" aria-hidden="true"><span class="hero-halo"></span>` +
          `<span class="co-ring"></span><span class="co-ring r2"></span><span class="co-sphere"></span>` +
          `<span class="co-orbit"><span class="co-ox"><span class="co-oy"><span class="co-sat"></span></span></span></span>` +
          `<span class="co-orbit r2"><span class="co-ox"><span class="co-oy"><span class="co-sat"></span></span></span></span></span>` +
          `<div class="hero-text"><div class="hero-kicker"><span>URTO</span> · ${HERO_KICKERS[key] || ''}</div></div>`;
        h1.before(hero);
        const text = hero.querySelector('.hero-text');
        text.appendChild(h1);
        const sub = hero.nextElementSibling && hero.nextElementSibling.classList.contains('sub') ? hero.nextElementSibling : null;
        if (sub) text.appendChild(sub);
      }
    }
  }

  let lastTabClick = null;
  document.addEventListener('pointerdown', (e) => {
    const btn = e.target.closest && e.target.closest('.tab-btn');
    if (btn) lastTabClick = { btn, at: performance.now() };
  }, true);

  function warpFrom(btn, color) {
    if (reduced() || !btn) return;
    const orb = btn.querySelector('.tab-orb') || btn;
    const r = orb.getBoundingClientRect();
    const ring = document.createElement('div');
    ring.className = 'cosmo-warp';
    ring.style.left = (r.left + r.width / 2) + 'px';
    ring.style.top = (r.top + r.height / 2) + 'px';
    ring.style.setProperty('--wc', color);
    document.body.appendChild(ring);
    setTimeout(() => ring.remove(), 1100);
  }

  function setSection(key, opts) {
    const color = SECTION_COLORS[key] || SECTION_COLORS.crm;
    bg.tintTarget = hexToRgb(color);
    document.documentElement.style.setProperty('--sec-now', color);
    document.body.dataset.section = key;
    const sec = document.getElementById(SECTION_IDS[key] || '');
    if (sec) staggerCards(sec);
    const fromClick = lastTabClick && performance.now() - lastTabClick.at < 800;
    if (fromClick && !(opts && opts.silent)) warpFrom(lastTabClick.btn, color);
    lastTabClick = null;
  }

  // Cards inside a freshly shown section rise in one after another.
  function staggerCards(sec) {
    if (reduced()) return;
    const cards = sec.querySelectorAll(':scope > .card, :scope > div > .card, :scope > .card-row > .card');
    let i = 0;
    cards.forEach((c) => {
      if (c.offsetParent === null || i > 9) return;
      c.style.setProperty('--ci', i++);
      c.classList.remove('cosmo-rise');
      void c.offsetWidth;
      c.classList.add('cosmo-rise');
    });
  }

  /* Pointer spotlight on glass cards (one listener for the whole page). */
  let spotEl = null, spotQueued = false, spotEv = null;
  function spotUpdate() {
    spotQueued = false;
    const e = spotEv;
    if (!e) return;
    const card = e.target && e.target.closest ? e.target.closest('.client-card, .txn-card, .contact-list-card, .card, .dialer-card, .sec-hero') : null;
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
    // small tiles lean toward the pointer (3D); big panels just light up
    if (!reduced() && card.matches('.client-card, .txn-card, .contact-list-card, .sec-hero')) {
      const k = card.classList.contains('sec-hero') ? 2.2 : 4;
      card.style.setProperty('--rx', ((0.5 - fy) * k).toFixed(2) + 'deg');
      card.style.setProperty('--ry', ((fx - 0.5) * k * 1.3).toFixed(2) + 'deg');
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
    const dt = Math.min((now - fieldLast) / 1000, 0.1);
    fieldLast = now;
    let any = false;
    for (const f of fields) {
      if (!f.el.isConnected) { destroyField(f); continue; }
      if (!f.visible) continue;
      any = true;
      stepField(f, dt, now / 1000);
    }
    if (any && !document.hidden) fieldRaf = requestAnimationFrame(fieldTick);
  }

  function layoutField(f) {
    const el = f.el;
    const W = el.clientWidth;
    if (!W) return;
    const small = W < 520;
    const gapX = small ? 9 : 34, gapY = small ? 24 : 34;
    const items = f.items.filter(it => it.el.isConnected && it.el.style.display !== 'none');
    // measure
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
      // entrance: released from the middle of the field into its own orbit
      // (or, after a re-render, glides from where it was before)
      const k = 1 - Math.pow(1 - Math.min(1, Math.max(0, (intro * 1.4 - it.delay))), 3);
      const sx = it.fromX != null ? it.fromX : f.cx - it.w / 2;
      const sy = it.fromY != null ? it.fromY : f.cy - it.h / 2;
      const x = sx + (it.hx + dx - sx) * k;
      const y = sy + (it.hy + dy - sy) * k;
      it.el.style.opacity = String(it.fromX != null ? 1 : Math.min(1, k * 1.3));
      place(it, x, y, 1 + it.hover * 0.06);
      if (it.el.dataset.id) lastPos.set(it.el.dataset.id, [x, y]);
    }
    drawLinks(f);
  }

  // Faint "constellation" lines from each orb to its nearest neighbours.
  function drawLinks(f) {
    if (!f.canvas) return;
    const ctx = f.canvas.getContext('2d');
    ctx.setTransform(f.dpr || 1, 0, 0, f.dpr || 1, 0, 0);
    ctx.clearRect(0, 0, f.canvas.width, f.canvas.height);
    const pts = f.items.filter(it => it.el.isConnected && it.el.style.display !== 'none' && it.x != null)
      .map(it => ({ x: it.x + it.w / 2, y: it.y + it.sy }));
    if (pts.length < 2) return;
    const [r, g, b] = f.rgb;
    const maxD = f.linkDist;
    ctx.lineWidth = 1;
    for (let i = 0; i < pts.length; i++) {
      // two nearest neighbours to the right/below, so each pair is drawn once
      let best = [], bd = [Infinity, Infinity];
      for (let j = i + 1; j < pts.length; j++) {
        const d = Math.hypot(pts[j].x - pts[i].x, pts[j].y - pts[i].y);
        if (d > maxD) continue;
        if (d < bd[0]) { bd = [d, bd[0]]; best = [j, best[0]]; } else if (d < bd[1]) { bd[1] = d; best[1] = j; }
      }
      for (let k = 0; k < 2; k++) {
        const j = best[k];
        if (j == null) continue;
        const a = 0.16 * (1 - bd[k] / maxD);
        ctx.strokeStyle = `rgba(${r},${g},${b},${a.toFixed(3)})`;
        ctx.beginPath(); ctx.moveTo(pts[i].x, pts[i].y); ctx.lineTo(pts[j].x, pts[j].y); ctx.stroke();
      }
    }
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
   *   opts.color: link/glow colour (hex). opts.links: draw constellation lines.
   *   opts.drift: multiplier for how far orbs wander (1 = default, ~10px).
   * Returns { freeze(bool), relayout(), destroy() }.
   */
  function float(container, opts = {}) {
    if (!container) return null;
    // remember where the previous render's orbs were, so a re-render (a
    // search, a tier move) glides them instead of replaying the entrance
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
      const it = {
        el, hover: 0, hovered: false,
        ax: (small ? 3 + rnd() * 3 : 7 + rnd() * 7) * drift,
        ay: (small ? 4 + rnd() * 4 : 6 + rnd() * 6) * drift,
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
      const e = 1 - Math.pow(1 - k, 3);
      el.textContent = fmt(from + (to - from) * e);
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  /* A small burst of light from an element (a saved call, a moved tier). */
  function pulse(el, color) {
    if (!el || reduced()) return;
    const r = el.getBoundingClientRect();
    const p = document.createElement('div');
    p.className = 'cosmo-pulse';
    p.style.left = (r.left + r.width / 2) + 'px';
    p.style.top = (r.top + r.height / 2) + 'px';
    p.style.setProperty('--wc', color || 'var(--sec-now, #d4af37)');
    document.body.appendChild(p);
    setTimeout(() => p.remove(), 900);
  }

  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(w => /[A-Za-z0-9]/.test(w));
    if (!parts.length) return '?';
    return (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
  }

  function decorateBrand() {
    const svg = document.querySelector('.brand > svg');
    if (!svg || svg.parentElement.classList.contains('brand-orbit')) return;
    const wrap = document.createElement('span');
    wrap.className = 'brand-orbit';
    svg.replaceWith(wrap);
    wrap.appendChild(svg);
    wrap.insertAdjacentHTML('beforeend', '<span class="co-ring" aria-hidden="true"></span><span class="co-orbit" aria-hidden="true"><span class="co-ox"><span class="co-oy"><span class="co-sat"></span></span></span></span>');
  }

  function init() {
    decorateNav();
    decorateBrand();
    bgSetup();
    const active = document.querySelector('.tab-btn.active');
    setSection((active && active.dataset.cosmoKey) || 'crm', { silent: true });
  }

  window.UrtoCosmos = {
    COLORS: SECTION_COLORS, float, setSection, countUp, pulse, initials, reduced,
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
