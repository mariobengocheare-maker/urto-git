/*
 * URTO colour themes (build order #264).
 *
 * Six looks for the whole app: URTO's own ("Original") plus five more. A theme
 * only changes colours: every section's three accent colours, Home's light,
 * orbits and sparks, and a tint on the near-black background and panels.
 * Nothing else changes, so everything works exactly the same in every theme.
 *
 * Loaded first in <head> (plain script, no dependencies) so the saved theme is
 * on the page before anything paints. urto-cosmos.js and urto-space.js read
 * the colours from window.URTO_THEME and listen for the "urto-theme" event to
 * switch live. The choice is remembered per browser (localStorage).
 */
(function () {
  'use strict';

  const THEMES = [
    {
      id: 'original', name: 'Original', desc: 'URTO’s own — a colour for every section',
      bg: null, panel: null,
      sections: {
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
      },
      homeBg: ['#a78bfa', '#38d9ff', '#f472b6', '#f5c451'],
      homeCore: ['#a78bfa', '#38d9ff', '#f5c451'],
      homeSparks: ['#e9d5ff', '#9be7ff'],
    },
    {
      id: 'gold', name: 'Gold Coast', desc: 'Black and gold',
      bg: [6, 5, 3], panel: [19, 15, 9],
      sections: {
        home: ['#d4af37', '#f5d27a', '#b98a1c'],
        lookup: ['#f2c14e', '#ffe08a', '#c98b1a'],
        crm: ['#e6b85c', '#f7dfa0', '#b07a2a'],
        dialer: ['#f0a85a', '#ffd29a', '#c46f2a'],
        map: ['#d9c27a', '#f3e6b0', '#a88a3a'],
        txn: ['#f5c451', '#fff0b8', '#d4962a'],
        showing: ['#e8a45c', '#fcd59b', '#b9682e'],
        eos: ['#e9cf8a', '#fff4cf', '#b99a52'],
        whiteboard: ['#f3ead2', '#e6d3a3', '#c9b27a'],
        commission: ['#ffd76a', '#ffefb0', '#d6a62e'],
      },
      homeBg: ['#d4af37', '#f5d27a', '#b07a2a', '#fff0b8'],
      homeCore: ['#d4af37', '#f7dfa0', '#b98a1c'],
      homeSparks: ['#fff1c2', '#f5d27a'],
    },
    {
      id: 'biscayne', name: 'Biscayne', desc: 'Deep ocean blues and sea green',
      bg: [3, 6, 11], panel: [8, 17, 29],
      sections: {
        home: ['#38bdf8', '#5eead4', '#1e6fd9'],
        lookup: ['#22d3ee', '#7dd3fc', '#0ea5e9'],
        crm: ['#60a5fa', '#93c5fd', '#2563eb'],
        dialer: ['#2dd4bf', '#99f6e4', '#0d9488'],
        map: ['#34d399', '#a7f3d0', '#0ea5a4'],
        txn: ['#7dd3fc', '#e0f2fe', '#38bdf8'],
        showing: ['#5eead4', '#ccfbf1', '#14b8a6'],
        eos: ['#818cf8', '#a5b4fc', '#4f46e5'],
        whiteboard: ['#e0f2fe', '#bae6fd', '#7dd3fc'],
        commission: ['#4ade80', '#bbf7d0', '#22c55e'],
      },
      homeBg: ['#38bdf8', '#2dd4bf', '#6366f1', '#7dd3fc'],
      homeCore: ['#38bdf8', '#5eead4', '#818cf8'],
      homeSparks: ['#bae6fd', '#99f6e4'],
    },
    {
      id: 'southbeach', name: 'South Beach', desc: 'Neon pink and electric cyan',
      bg: [7, 3, 10], panel: [21, 9, 28],
      sections: {
        home: ['#ff4fd8', '#22e1ff', '#a855f7'],
        lookup: ['#22e1ff', '#ff4fd8', '#7c3aed'],
        crm: ['#c084fc', '#ff6ad5', '#38bdf8'],
        dialer: ['#ff3d8b', '#ffb86b', '#ff2e63'],
        map: ['#00f5d4', '#ff4fd8', '#22d3ee'],
        txn: ['#ffb627', '#ff4fd8', '#ff6b35'],
        showing: ['#ff7a59', '#ff2e93', '#ffd23f'],
        eos: ['#7b61ff', '#22e1ff', '#ff4fd8'],
        whiteboard: ['#fdf2ff', '#f5b7ff', '#9be7ff'],
        commission: ['#39ff9e', '#22e1ff', '#b4ff39'],
      },
      homeBg: ['#ff4fd8', '#22e1ff', '#7b61ff', '#ffb627'],
      homeCore: ['#ff4fd8', '#22e1ff', '#a855f7'],
      homeSparks: ['#ffc2f0', '#a5f3ff'],
    },
    {
      id: 'everglades', name: 'Everglades', desc: 'Emerald and jade',
      bg: [3, 8, 5], panel: [9, 22, 15],
      sections: {
        home: ['#34d399', '#a3e635', '#10b981'],
        lookup: ['#5eead4', '#86efac', '#14b8a6'],
        crm: ['#4ade80', '#bef264', '#16a34a'],
        dialer: ['#a3e635', '#fde047', '#65a30d'],
        map: ['#2dd4bf', '#6ee7b7', '#0f766e'],
        txn: ['#facc15', '#bef264', '#ca8a04'],
        showing: ['#86efac', '#fef08a', '#22c55e'],
        eos: ['#6ee7b7', '#a5f3fc', '#059669'],
        whiteboard: ['#ecfdf5', '#bbf7d0', '#99f6e4'],
        commission: ['#d9f99d', '#fef9c3', '#84cc16'],
      },
      homeBg: ['#34d399', '#a3e635', '#2dd4bf', '#facc15'],
      homeCore: ['#34d399', '#bef264', '#14b8a6'],
      homeSparks: ['#bbf7d0', '#d9f99d'],
    },
    {
      id: 'platinum', name: 'Platinum', desc: 'Silver and white, no colour',
      bg: [5, 5, 6], panel: [16, 16, 18],
      sections: {
        home: ['#e5e7eb', '#f8fafc', '#9ca3af'],
        lookup: ['#cbd5e1', '#f1f5f9', '#94a3b8'],
        crm: ['#e2e8f0', '#ffffff', '#a1a1aa'],
        dialer: ['#d4d4d8', '#fafafa', '#a3a3a3'],
        map: ['#cbd5e1', '#e2e8f0', '#94a3b8'],
        txn: ['#e7e5e4', '#fafaf9', '#a8a29e'],
        showing: ['#d6d3d1', '#f5f5f4', '#a8a29e'],
        eos: ['#c7d2fe', '#e0e7ff', '#94a3b8'],
        whiteboard: ['#f4f4f5', '#e4e4e7', '#d4d4d8'],
        commission: ['#e5e7eb', '#f9fafb', '#9ca3af'],
      },
      homeBg: ['#e5e7eb', '#94a3b8', '#cbd5e1', '#f8fafc'],
      homeCore: ['#f1f5f9', '#cbd5e1', '#9ca3af'],
      homeSparks: ['#f8fafc', '#e2e8f0'],
    },
  ];
  const BY_ID = {};
  THEMES.forEach((t) => { BY_ID[t.id] = t; });
  const KEY = 'urtoTheme';

  // The near-black levels the page's CSS uses (--k5 … --k23, "r g b"). The
  // Original theme leaves them at the CSS defaults; the others tint them,
  // from the darkest (the page background) up to the lightest panel.
  const LEVELS = [5, 6, 8, 10, 11, 12, 14, 16, 23];
  function levels(t) {
    const out = {};
    for (const L of LEVELS) {
      const k = (L - 5) / 9;
      out['--k' + L] = t.bg.map((b, i) => Math.max(0, Math.round(b + (t.panel[i] - b) * k))).join(' ');
    }
    return out;
  }
  // A multiplier for the WebGL backgrounds' own near-black (1,1,1 = Original).
  function glTint(t) {
    if (!t.panel) return [1, 1, 1];
    return [t.panel[0] / 14, t.panel[1] / 14, t.panel[2] / 20];
  }

  let current = THEMES[0];
  try {
    const saved = window.localStorage.getItem(KEY);
    if (saved && BY_ID[saved]) current = BY_ID[saved];
  } catch (e) { /* private window or blocked storage: Original */ }

  function applyBase(t) {
    const root = document.documentElement;
    root.dataset.theme = t.id;
    const st = root.style;
    if (t.bg) {
      const v = levels(t);
      for (const name of Object.keys(v)) st.setProperty(name, v[name]);
      // Home's greeting, clock dot, "Live" pill and the line by the kicker
      const [a, b, c, d] = t.homeBg;
      const ar = rgb(a);
      st.setProperty('--hx-a', a); st.setProperty('--hx-b', b); st.setProperty('--hx-c', c); st.setProperty('--hx-d', d);
      st.setProperty('--hx-a-rgb', ar.join(' '));
      st.setProperty('--hx-l', '#' + ar.map((x) => Math.round(x * 0.6 + 255 * 0.4).toString(16).padStart(2, '0')).join(''));
    } else {
      for (const L of LEVELS) st.removeProperty('--k' + L);
      for (const n of ['--hx-a', '--hx-b', '--hx-c', '--hx-d', '--hx-a-rgb', '--hx-l']) st.removeProperty(n);
    }
  }
  function rgb(hex) {
    const n = parseInt(String(hex).replace('#', ''), 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  applyBase(current);

  function copyTheme(t) {
    const sections = {};
    for (const k of Object.keys(t.sections)) sections[k] = t.sections[k].slice();
    return {
      id: t.id, name: t.name, sections,
      homeBg: t.homeBg.slice(), homeCore: t.homeCore.slice(), homeSparks: t.homeSparks.slice(), glTint: glTint(t),
    };
  }

  function set(id) {
    const t = BY_ID[id];
    if (!t || t === current) return;
    const go = () => {
      current = t;
      try { window.localStorage.setItem(KEY, id); } catch (e) { /* not remembered, still applied */ }
      applyBase(t);
      window.dispatchEvent(new CustomEvent('urto-theme', { detail: copyTheme(t) }));
      syncPicker();
    };
    const calm = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (document.startViewTransition && !calm) {
      try { document.startViewTransition(go); return; } catch (e) { /* fall through */ }
    }
    go();
  }

  /* ---------------- the picker (a small palette button + panel) ---------------- */
  const ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5a8.5 8.5 0 1 0 0 17c1.1 0 1.7-.7 1.7-1.5 0-.9-.7-1.3-.7-2.2 0-1 .8-1.7 1.8-1.7h2.1A3.6 3.6 0 0 0 20.5 11 8.1 8.1 0 0 0 12 3.5Z"/><circle cx="7.6" cy="11.2" r="1.15"/><circle cx="10.4" cy="7.6" r="1.15"/><circle cx="14.8" cy="7.8" r="1.15"/></svg>';
  let panel = null, openBtn = null;

  function swatch(t) {
    const s = t.sections;
    const base = t.bg ? `rgb(${t.panel.join(',')})` : '#0e0e14';
    return `<span class="urto-theme-sw" style="--b:${base};--a:${s.crm[0]};--c:${s.dialer[0]};--d:${s.map[0]};--e:${s.commission[0]}"><i></i><i></i><i></i><i></i></span>`;
  }

  function buildPanel() {
    if (panel) return panel;
    panel = document.createElement('div');
    panel.id = 'urtoThemePanel';
    panel.className = 'urto-theme-panel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', 'Colour theme');
    panel.innerHTML = '<div class="urto-theme-head">Colour theme<span>Only the colours change</span></div>' +
      '<div class="urto-theme-list">' + THEMES.map((t) =>
        `<button type="button" class="urto-theme-opt" data-theme-id="${t.id}">${swatch(t)}` +
        `<span class="urto-theme-txt"><b>${t.name}</b><small>${t.desc}</small></span><span class="urto-theme-check" aria-hidden="true">✓</span></button>`
      ).join('') + '</div>';
    panel.addEventListener('click', (e) => {
      const opt = e.target.closest('.urto-theme-opt');
      if (opt) set(opt.dataset.themeId);
    });
    document.body.appendChild(panel);
    document.addEventListener('pointerdown', (e) => {
      if (!panel.classList.contains('show')) return;
      if (panel.contains(e.target) || (e.target.closest && e.target.closest('.urto-theme-btn'))) return;
      close();
    }, true);
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && panel.classList.contains('show')) { close(); if (openBtn) openBtn.focus(); } });
    window.addEventListener('resize', () => { if (panel.classList.contains('show')) place(); });
    syncPicker();
    return panel;
  }

  function syncPicker() {
    if (!panel) return;
    panel.querySelectorAll('.urto-theme-opt').forEach((b) => {
      const on = b.dataset.themeId === current.id;
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }

  function place() {
    if (!openBtn) return;
    const r = openBtn.getBoundingClientRect();
    const w = Math.min(300, window.innerWidth - 24);
    panel.style.width = w + 'px';
    let left = r.right - w;
    left = Math.max(12, Math.min(left, window.innerWidth - w - 12));
    panel.style.left = left + 'px';
    panel.style.top = Math.round(r.bottom + 10) + 'px';
  }

  function open(btn) {
    buildPanel();
    openBtn = btn;
    syncPicker();
    place();
    panel.classList.add('show');
    document.querySelectorAll('.urto-theme-btn').forEach((b) => b.setAttribute('aria-expanded', b === btn ? 'true' : 'false'));
    const on = panel.querySelector('.urto-theme-opt.on');
    if (on) on.focus({ preventScroll: true });
  }
  function close() {
    if (!panel) return;
    panel.classList.remove('show');
    document.querySelectorAll('.urto-theme-btn').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }

  function makeButton(extraClass) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'urto-theme-btn' + (extraClass ? ' ' + extraClass : '');
    b.title = 'Colour theme';
    b.setAttribute('aria-label', 'Colour theme');
    b.setAttribute('aria-haspopup', 'dialog');
    b.setAttribute('aria-expanded', 'false');
    b.innerHTML = ICON;
    b.addEventListener('click', (e) => {
      e.stopPropagation();
      if (panel && panel.classList.contains('show') && openBtn === b) close();
      else open(b);
    });
    return b;
  }

  window.URTO_THEME = {
    list: THEMES.map((t) => ({ id: t.id, name: t.name, desc: t.desc })),
    get current() { return copyTheme(current); },
    get id() { return current.id; },
    set,
    open, close,
    makeButton,
  };
})();
