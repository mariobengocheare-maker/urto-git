/*
 * URTO Home — the command deck (build order #257).
 *
 * Full-screen WebGL in the same look as every other page (build orders
 * #253/#254): liquid light in the section colours, a big URTO wordmark in
 * liquid glass in the middle (build order #259 replaced the glass blob that
 * used to sit there), and every section as a rendered glass orb (the same
 * shader as the Lead Tier orbs) on two tilted orbits around it. HTML on top
 * (#spaceOverlay) carries the greeting, today's live numbers, a section index
 * and a label under each orb. Hovering an orb (or its index row) slows the
 * orbits and floods the light and the wordmark with that section's colours;
 * clicking dives into it. Keys 1–9 jump straight to a section.
 *
 * Three.js is vendored under /static/vendor/three (no CDN dependency).
 */

import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

const stage = document.getElementById('spaceStage');
const overlay = document.getElementById('spaceOverlay');
const fadeEl = document.getElementById('spaceFade');

const FALLBACK_PAL = {
  lookup: ['#38d9ff', '#818cf8', '#22d3ee'], crm: ['#a78bfa', '#e879f9', '#60a5fa'], dialer: ['#f472b6', '#fb923c', '#f43f5e'],
  map: ['#2dd4bf', '#a3e635', '#38bdf8'], txn: ['#fbbf24', '#fb7185', '#f97316'], showing: ['#fb923c', '#f43f5e', '#facc15'],
  eos: ['#60a5fa', '#22d3ee', '#a78bfa'], whiteboard: ['#e2e8f0', '#c4b5fd', '#7dd3fc'], commission: ['#4ade80', '#a3e635', '#2dd4bf'],
};
const PAL = (window.UrtoCosmos && window.UrtoCosmos.PALETTES) || FALLBACK_PAL;
// Home's own colours: the logo's iridescent violet/cyan glass with its gold-lit
// door, or the colour theme picked on this browser (urto-themes.js, build order #264).
const THEME0 = window.URTO_THEME ? window.URTO_THEME.current : null;
const HOME_BG = THEME0 ? THEME0.homeBg.slice() : ['#a78bfa', '#38d9ff', '#f472b6', '#f5c451'];
const HOME_CORE = THEME0 ? THEME0.homeCore.slice() : ['#a78bfa', '#38d9ff', '#f5c451'];
const HOME_SPARKS = THEME0 ? THEME0.homeSparks.slice() : ['#e9d5ff', '#9be7ff'];
const BG_BASE0 = [0.011, 0.010, 0.017];   // the light's own near-black
const bgBaseFor = (tint) => BG_BASE0.map((v, i) => v * ((tint && tint[i]) || 1));

// Same order (and numbers) as the section headers and the rail: 01 Skip Trace … 09 Commissions.
const ALL_SECTIONS = [
  { key: 'lookup', name: 'Skip Trace', kicker: 'Owner search', desc: 'Find the owner and their number behind any property.', ring: 0 },
  { key: 'crm', name: 'CRM', kicker: 'Relationships', desc: 'Clients, follow-ups, contact lists and lead tiers.', ring: 1 },
  { key: 'dialer', name: 'Dialer', kicker: 'Power dialer', desc: 'Load a list and call straight through it.', ring: 0 },
  { key: 'map', name: 'Market Map', kicker: 'Your market', desc: 'Every client, closing and community on the map.', ring: 1 },
  { key: 'txn', name: 'Transactions', kicker: 'Deals', desc: 'Every document from listing to closing.', ring: 0 },
  { key: 'showing', name: 'ShowingDay', kicker: 'Route planner', desc: 'The fastest route through a day of showings.', ring: 1 },
  { key: 'eos', name: 'EOS & Rocks', kicker: 'Accountability', desc: 'Year goals, daily calls, the scorecard and your streak.', ring: 0 },
  { key: 'whiteboard', name: 'Whiteboard', kicker: 'Notes to self', desc: 'Everything you need to remember, in marker.', ring: 1 },
  { key: 'commission', name: 'Commissions', kicker: 'Earnings', desc: 'Every closing and what it paid you.', ring: 0 },
];
// The website (URTO Cloud) has no Skip Trace: it needs the desktop app's own
// browser window to log into FOREWARN, so its orb only shows on the PC app.
const SLOGAN = '“Made By A Real Estate Agent, For Real Estate Agents.”';
const SECTIONS = window.URTO_HOSTED ? ALL_SECTIONS.filter((s) => s.key !== 'lookup') : ALL_SECTIONS;

const FOV = 36;
const CAM_Z = 40;
const VIS_H = 2 * CAM_Z * Math.tan(THREE.MathUtils.degToRad(FOV / 2));   // world units visible at z = 0

/* ------------------------------------------------------------------ */
/* Shaders                                                             */
/* ------------------------------------------------------------------ */
const NOISE = `
float hash(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float noise(vec2 p){
  vec2 i = floor(p); vec2 f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}`;

// The liquid light behind everything: drawn small into its own target and
// stretched (it has no fine detail), so it costs almost nothing.
const BG_VERT = 'void main(){ gl_Position = vec4(position.xy, 0.0, 1.0); }';
const BG_FRAG = `
uniform vec2 uRes; uniform float uTime; uniform vec2 uMouse; uniform vec2 uCore; uniform float uCoreR;
uniform vec3 uA; uniform vec3 uB; uniform vec3 uC; uniform vec3 uD; uniform float uGlow; uniform float uIntro; uniform vec3 uBase;
${NOISE}
float fbm(vec2 p){ float v = 0.0, a = 0.5; mat2 m = mat2(1.6, 1.2, -1.2, 1.6);
  for (int i = 0; i < 4; i++) { v += a * noise(p); p = m * p; a *= 0.5; } return v; }
void main(){
  vec2 uv = gl_FragCoord.xy / uRes;
  float asp = uRes.x / uRes.y;
  vec2 p = vec2((uv.x - 0.5) * asp, uv.y - 0.5);
  float t = uTime * 0.034;
  vec2 q = vec2(fbm(p * 0.9 + vec2(0.0, t)), fbm(p * 0.9 + vec2(4.1, 2.3 - t * 0.8)));
  vec2 r = vec2(fbm(p * 1.2 + 1.9 * q + vec2(1.7 - t * 0.6, 9.2)), fbm(p * 1.2 + 1.9 * q + vec2(8.3, 2.8 + t * 0.5)));
  float f = fbm(p * 0.8 + 1.5 * r + vec2(t * 0.4, -t * 0.3));
  vec3 hue = mix(uA, uB, smoothstep(0.28, 0.74, q.x));
  hue = mix(hue, uC, smoothstep(0.4, 0.8, r.y) * 0.7);
  hue = mix(hue, uD, smoothstep(0.58, 0.9, r.x) * 0.45);
  float lum = smoothstep(0.26, 0.86, f); lum *= lum;
  vec3 col = uBase + hue * lum * 0.6;
  // silky light bands
  float band = smoothstep(0.03, 0.0, abs(fract(f * 4.0 - t * 1.4) - 0.5) - 0.44) * smoothstep(0.45, 0.8, f);
  col += hue * band * 0.08;
  // the middle (the wordmark) lights the room around it
  vec2 c = vec2((uCore.x - 0.5) * asp, uCore.y - 0.5);
  vec2 dc = (p - c) / max(uCoreR, 0.05);
  float rc = dot(dc, dc);
  col += mix(uA, uB, 0.5 + 0.5 * sin(t * 2.0)) * 0.2 * exp(-rc * 0.22) * uGlow;
  col += mix(uC, uD, 0.5) * 0.07 * exp(-pow((p.y - c.y + uCoreR * 1.35) * 9.0, 2.0)) * exp(-dc.x * dc.x * 0.08) * uGlow;
  vec2 m = vec2((uMouse.x - 0.5) * asp, uMouse.y - 0.5); vec2 dm = p - m;
  col += hue * 0.06 * exp(-dot(dm, dm) * 6.0);
  vec2 vv = uv - 0.5; col *= 1.0 - dot(vv, vv) * 1.15;
  col *= uIntro;
  gl_FragColor = vec4(pow(max(col, 0.0), vec3(2.2)), 1.0);
}`;

// The URTO wordmark: dark glass letters whose very edges glow in the old core
// blob's colours (the hovered section's). uMask is the sharp letters; uHeight
// is a blurred copy: its value says how close a point is to the outline, its
// slope is the bevel that catches the light.
const WORD_VERT = `
varying vec2 vUv; varying vec3 vWorld;
void main(){
  vUv = uv;
  vec4 w = modelMatrix * vec4(position, 1.0);
  vWorld = w.xyz;
  gl_Position = projectionMatrix * viewMatrix * w;
}`;
const WORD_FRAG = `
uniform sampler2D uMask; uniform sampler2D uHeight; uniform vec2 uTexel;
uniform float uTime; uniform vec3 uC1; uniform vec3 uC2; uniform vec3 uC3; uniform float uFade; uniform float uFocus;
varying vec2 vUv; varying vec3 vWorld;
${NOISE}
void main(){
  float m = texture2D(uMask, vUv).a;
  if (m < 0.004) discard;
  float hL = texture2D(uHeight, vUv - vec2(uTexel.x, 0.0)).r, hR = texture2D(uHeight, vUv + vec2(uTexel.x, 0.0)).r;
  float hD = texture2D(uHeight, vUv - vec2(0.0, uTexel.y)).r, hU = texture2D(uHeight, vUv + vec2(0.0, uTexel.y)).r;
  vec2 g = vec2(hR - hL, hU - hD);
  vec3 n = normalize(vec3(-g * 4.0, 1.0));
  float edge = clamp(length(g) * 5.0, 0.0, 1.0);
  // How close to the letter's outline: the blurred copy is about 0.5 right at
  // the edge and climbs to 1 inside the stroke.
  float h = texture2D(uHeight, vUv).r;
  float rim = 1.0 - smoothstep(0.5, 0.68, h);
  float glow = 1.0 - smoothstep(0.5, 0.92, h);
  // the colour flowing round the edges (the hovered section's colours)
  float t = uTime * 0.11;
  vec2 p = vUv * vec2(3.4, 1.0);
  float f = 0.6 * noise(p * 1.5 + vec2(t, -t * 0.7)) + 0.4 * noise(p * 3.2 - vec2(t * 1.3, t * 0.4));
  vec3 liquid = mix(uC1, uC2, smoothstep(0.28, 0.72, f));
  liquid = mix(liquid, uC3, smoothstep(0.55, 0.88, noise(p * 2.2 + vec2(-t * 0.8, t))) * 0.75);
  // dark glass inside, lit only at the edges
  vec3 rd = normalize(vWorld - cameraPosition);
  vec3 rf = reflect(rd, n);
  float lamb = max(dot(n, normalize(vec3(-0.4, 0.7, 0.6))), 0.0);
  vec3 col = vec3(0.010, 0.010, 0.016) + vec3(0.022, 0.022, 0.034) * lamb;
  col += liquid * (rim * 1.3 + glow * glow * 0.22);
  float sp = pow(max(dot(rf, normalize(vec3(-0.45, 0.65, 0.6))), 0.0), 26.0);
  col += mix(liquid, vec3(1.0), 0.45) * sp * edge * 0.55;
  // a slow sheen running along the edges
  float sx = vUv.x - (fract(uTime * 0.045) * 1.8 - 0.4) - (vUv.y - 0.5) * 0.25;
  col += mix(uC3, vec3(1.0), 0.5) * exp(-sx * sx * 90.0) * 0.45 * rim;
  col *= 0.9 + 0.25 * uFocus;
  gl_FragColor = vec4(pow(max(col, 0.0), vec3(2.2)), m * uFade);
}`;

// Camera-facing quads (the orbs).
const BILL_VERT = `
uniform float uSize; uniform float uExt;
varying vec2 vUv;
void main(){
  vec4 mv = modelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0);
  mv.xy += position.xy * uSize * uExt;
  vUv = position.xy * uExt;
  gl_Position = projectionMatrix * mv;
}`;
// The glass orbs: the Lead Tier orb shader (urto-cosmos.js OS_FRAG), one per section.
const ORB_FRAG = `
uniform float uTime; uniform vec3 uC1; uniform vec3 uC2; uniform vec3 uC3; uniform vec2 uLight; uniform float uFocus;
uniform float uSeed; uniform float uHover; uniform float uRad; uniform float uFade;
varying vec2 vUv;
float ohash(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float onoise1(vec2 p){ vec2 i = floor(p); vec2 f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(ohash(i), ohash(i + vec2(1.0, 0.0)), u.x), mix(ohash(i + vec2(0.0, 1.0)), ohash(i + vec2(1.0, 1.0)), u.x), u.y); }
float onoise(vec2 p){ return 0.55 * onoise1(p) + 0.3 * onoise1(p * 2.1 + 3.7) + 0.15 * onoise1(p * 4.3 - 1.3); }
void main(){
  vec2 uvS = vec2(vUv.x, -vUv.y);
  float vSeed = uSeed, vHover = uHover, vRad = max(uRad, 4.0);
  float r = length(uvS);
  float aa = 1.6 / vRad;
  float dim = mix(1.0, 0.5, uFocus * (1.0 - vHover));
  vec3 col = vec3(0.0); float alpha = 0.0;
  float breathe = 0.82 + 0.18 * sin(uTime * 1.3 + vSeed * 17.0);
  if (r > 0.96) {
    vec3 gc = mix(uC1, uC2, 0.5 + 0.5 * sin(vSeed * 9.0 + uTime * 0.5));
    float g = exp(-(r - 1.0) * (3.0 - vHover * 1.2)) * smoothstep(1.75, 1.02, r);
    float ga = g * (0.34 + 0.6 * vHover) * breathe * dim;
    col = gc * ga; alpha = ga * 0.8;
  }
  float inside = 1.0 - smoothstep(1.0 - aa, 1.0 + aa * 0.5, r);
  if (inside > 0.0) {
    vec2 p = uvS / max(r, 1.0);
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
  vec4 o = vec4(col, alpha) * uFade;
  vec3 lin = o.a > 0.0001 ? pow(max(o.rgb / o.a, 0.0), vec3(2.2)) * o.a : vec3(0.0);
  gl_FragColor = vec4(lin, o.a);
}`;
// Hairline orbits: brighter in front, a light travelling round each one.
const RING_VERT = `
uniform float uR; varying float vF; varying float vA;
void main(){ vF = position.z / uR; vA = atan(position.z, position.x); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;
const RING_FRAG = `
uniform vec3 uC1; uniform vec3 uC2; uniform float uTime; uniform float uAlpha; uniform float uDir;
varying float vF; varying float vA;
void main(){
  float a = mix(0.05, 0.42, smoothstep(-1.0, 1.0, vF));
  float sweep = pow(0.5 + 0.5 * cos(vA - uTime * 0.32 * uDir), 26.0);
  vec3 c = mix(uC1, uC2, 0.5 + 0.5 * sin(vA * 2.0 + uTime * 0.2)) * (a + sweep * 1.1) * uAlpha;
  gl_FragColor = vec4(pow(max(c, 0.0), vec3(2.2)), 1.0);
}`;
const SPARK_VERT = `
attribute float aA; attribute float aS; attribute float aSz;
uniform float uTime; uniform float uR; uniform float uPx;
varying float vT;
void main(){
  float a = aA + uTime * aS;
  vec3 p = vec3(cos(a) * uR, 0.0, sin(a) * uR);
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_PointSize = aSz * uPx / max(-mv.z, 1.0);
  vT = 0.5 + 0.5 * sin(a);
  gl_Position = projectionMatrix * mv;
}`;
const SPARK_FRAG = `
uniform vec3 uC; uniform float uAlpha; varying float vT;
void main(){ vec2 d = gl_PointCoord - 0.5; float g = smoothstep(0.5, 0.0, length(d)); g *= g;
  vec3 c = uC * g * (0.35 + 0.9 * vT) * uAlpha; gl_FragColor = vec4(pow(max(c, 0.0), vec3(2.2)), 1.0); }`;
const DUST_VERT = `
attribute float aSeed;
uniform float uTime; uniform float uPx;
varying float vA;
void main(){
  vec3 p = position;
  p.y += sin(uTime * 0.05 + aSeed * 6.28) * 0.9;
  p.x += cos(uTime * 0.04 + aSeed * 12.0) * 0.9;
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_PointSize = (0.05 + aSeed * 0.11) * uPx / max(-mv.z, 1.0);
  vA = 0.25 + 0.75 * (0.5 + 0.5 * sin(uTime * (0.5 + aSeed) + aSeed * 40.0));
  gl_Position = projectionMatrix * mv;
}`;
const DUST_FRAG = `
uniform vec3 uTint; uniform float uAlpha; varying float vA;
void main(){ vec2 d = gl_PointCoord - 0.5; float g = smoothstep(0.5, 0.0, length(d)); g *= g;
  vec3 c = mix(vec3(1.0), uTint, 0.45) * g * vA * uAlpha; gl_FragColor = vec4(pow(max(c, 0.0), vec3(2.2)), 1.0); }`;

/* ------------------------------------------------------------------ */
/* State                                                               */
/* ------------------------------------------------------------------ */
let renderer, scene, camera, composer, bloom;
let bgRT, bgScene, bgCam, bgMat;
let wordMesh, wordMat, dustMat;
let wordBaseW = 10;
const rings = [];
const orbs = [];
// coreR is the size of the open middle the orbits go around (the wordmark sits in it).
let W = 0, H = 0, PR = 1, pxPerU = 1, coreR = 4, orbR = 1.1;
let sceneCx = 0.5, sceneCy = 0.54, labelFloor = 9999;
let active = false, rafId = null;
const clock = new THREE.Clock();
let time = 0;
let introT = 0;
let leaving = null;
const mouse = { x: 0.5, y: 0.5, px: -1, py: -1 };
let smx = 0.5, smy = 0.5;
let uiHover = null, ptrHover = null, hovered = null;
let speedK = 1;
const reduceMQ = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };

const hexVec = (hex) => {
  const h = String(hex).replace('#', '');
  const n = parseInt(h, 16);
  return new THREE.Vector3(((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255);
};
const palette = (key) => PAL[key] || FALLBACK_PAL[key] || HOME_CORE;
const bgNow = HOME_BG.map(hexVec), bgTarget = HOME_BG.map(hexVec);
const coreNow = HOME_CORE.map(hexVec), coreTarget = HOME_CORE.map(hexVec);
const clamp01 = (v) => Math.min(1, Math.max(0, v));
const easeOutCubic = (t) => 1 - Math.pow(1 - t, 3);
const easeInOutCubic = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
// Diving into an orb: how long the fly-in lasts, then how long the cover takes to lift off the section.
const DIVE_MS = 950, LIFT_MS = 620;
const easeOutBack = (t) => { const c1 = 1.5, c3 = c1 + 1; return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2); };

/* ------------------------------------------------------------------ */
/* Scene                                                               */
/* ------------------------------------------------------------------ */
function billboard(frag, uniforms, ext) {
  const mat = new THREE.ShaderMaterial({
    vertexShader: BILL_VERT, fragmentShader: frag,
    uniforms: { uSize: { value: 1 }, uExt: { value: ext }, ...uniforms },
    transparent: true, depthWrite: false,
  });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), mat);
  mesh.frustumCulled = false;
  return { mesh, mat };
}

function buildBackground() {
  bgRT = new THREE.WebGLRenderTarget(320, 200, { type: THREE.HalfFloatType, depthBuffer: false });
  bgScene = new THREE.Scene();
  bgCam = new THREE.Camera();
  bgMat = new THREE.ShaderMaterial({
    vertexShader: BG_VERT, fragmentShader: BG_FRAG, depthTest: false, depthWrite: false,
    uniforms: {
      uRes: { value: new THREE.Vector2(320, 200) }, uTime: { value: 0 }, uMouse: { value: new THREE.Vector2(0.5, 0.5) },
      uCore: { value: new THREE.Vector2(0.5, 0.5) }, uCoreR: { value: 0.18 }, uGlow: { value: 1 }, uIntro: { value: 0 },
      uA: { value: bgNow[0].clone() }, uB: { value: bgNow[1].clone() }, uC: { value: bgNow[2].clone() }, uD: { value: bgNow[3].clone() },
      uBase: { value: new THREE.Vector3(...bgBaseFor(THEME0 && THEME0.glTint)) },
    },
  });
  const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), bgMat);
  quad.frustumCulled = false;
  bgScene.add(quad);
  scene.background = bgRT.texture;
}

function buildRings() {
  const defs = [
    { tilt: 0.3, roll: -0.14, dir: 1, speed: 0.065 },
    { tilt: 0.36, roll: 0.16, dir: -1, speed: -0.095 },
  ];
  defs.forEach((d, i) => {
    const group = new THREE.Group();
    group.rotation.set(d.tilt, 0, d.roll);
    scene.add(group);
    const mat = new THREE.ShaderMaterial({
      vertexShader: RING_VERT, fragmentShader: RING_FRAG, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      uniforms: { uR: { value: 10 }, uC1: { value: hexVec(i ? HOME_BG[1] : HOME_BG[0]) }, uC2: { value: hexVec(i ? HOME_BG[2] : HOME_BG[3]) },
        uTime: { value: 0 }, uAlpha: { value: 0 }, uDir: { value: d.dir } },
    });
    const mesh = new THREE.Mesh(new THREE.BufferGeometry(), mat);
    mesh.frustumCulled = false;
    group.add(mesh);
    const n = 26;
    const geo = new THREE.BufferGeometry();
    const aA = new Float32Array(n), aS = new Float32Array(n), aSz = new Float32Array(n);
    for (let k = 0; k < n; k++) {
      aA[k] = Math.random() * Math.PI * 2;
      aS[k] = (0.04 + Math.random() * 0.1) * d.dir;
      aSz[k] = 0.06 + Math.random() * 0.16;
    }
    geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
    geo.setAttribute('aA', new THREE.BufferAttribute(aA, 1));
    geo.setAttribute('aS', new THREE.BufferAttribute(aS, 1));
    geo.setAttribute('aSz', new THREE.BufferAttribute(aSz, 1));
    const smat = new THREE.ShaderMaterial({
      vertexShader: SPARK_VERT, fragmentShader: SPARK_FRAG, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      uniforms: { uTime: { value: 0 }, uR: { value: 10 }, uPx: { value: 800 }, uC: { value: hexVec(HOME_SPARKS[i ? 1 : 0]) }, uAlpha: { value: 0 } },
    });
    const sparks = new THREE.Points(geo, smat);
    sparks.frustumCulled = false;
    group.add(sparks);
    rings.push({ group, mesh, mat, smat, R: 10, speed: d.speed, angle: Math.random() * 6.28, roll: d.roll, tilt: d.tilt });
  });
}

function buildOrbs() {
  const perRing = [0, 0];
  SECTIONS.forEach((s) => perRing[s.ring]++);
  const seen = [0, 0];
  SECTIONS.forEach((s, i) => {
    const pal = palette(s.key);
    const b = billboard(ORB_FRAG, {
      uTime: { value: 0 }, uC1: { value: hexVec(pal[0]) }, uC2: { value: hexVec(pal[1]) }, uC3: { value: hexVec(pal[2]) },
      uLight: { value: new THREE.Vector2(-0.55, 0.62) }, uFocus: { value: 0 }, uSeed: { value: 0.13 + i * 0.37 },
      uHover: { value: 0 }, uRad: { value: 40 }, uFade: { value: 0 },
    }, 1.75);
    b.mat.premultipliedAlpha = true;
    b.mat.blending = THREE.NormalBlending;
    scene.add(b.mesh);
    const k = seen[s.ring]++;
    orbs.push({
      def: s, i, mesh: b.mesh, mat: b.mat, ring: rings[s.ring],
      phase: (k / perRing[s.ring]) * Math.PI * 2 + (s.ring ? 0.4 : 0),
      hover: 0, fade: 0, world: new THREE.Vector3(), sx: -999, sy: -999, rpx: 0, depth: 0,
      bob: Math.random() * 6.28,
    });
  });
}

function buildDust() {
  const n = 900;
  const pos = new Float32Array(n * 3), seed = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    pos[i * 3] = (Math.random() - 0.5) * 90;
    pos[i * 3 + 1] = (Math.random() - 0.5) * 52;
    pos[i * 3 + 2] = -40 + Math.random() * 52;
    seed[i] = Math.random();
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geo.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1));
  dustMat = new THREE.ShaderMaterial({
    vertexShader: DUST_VERT, fragmentShader: DUST_FRAG, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    uniforms: { uTime: { value: 0 }, uPx: { value: 800 }, uTint: { value: hexVec('#c4b5fd') }, uAlpha: { value: 0 } },
  });
  const pts = new THREE.Points(geo, dustMat);
  pts.frustumCulled = false;
  pts.renderOrder = -2;
  scene.add(pts);
}

// The URTO wordmark behind the orbits, in the old core's liquid-glass colours.
const WORD_TEX_W = 2048, WORD_TEX_H = 640, HEIGHT_W = 512, HEIGHT_H = 160;

function drawWordMask() {
  const c = document.createElement('canvas');
  c.width = WORD_TEX_W; c.height = WORD_TEX_H;
  const g = c.getContext('2d');
  let size = 560;
  const setFont = () => { g.font = `800 ${size}px "Inter Tight", "Inter", "Segoe UI", sans-serif`; };
  setFont();
  g.textAlign = 'center'; g.textBaseline = 'middle';
  try { g.letterSpacing = '-26px'; } catch (e) { /* older engines */ }
  while (size > 200 && g.measureText('URTO').width > WORD_TEX_W * 0.9) { size -= 20; setFont(); }
  g.fillStyle = '#fff';
  g.fillText('URTO', WORD_TEX_W / 2, WORD_TEX_H * 0.53);
  return c;
}

// A blurred copy of the letters (three box-blur passes, done here so it works
// in every browser): its slope is the bevel the shader lights.
function heightFrom(mask) {
  const c = document.createElement('canvas');
  c.width = HEIGHT_W; c.height = HEIGHT_H;
  const g = c.getContext('2d');
  g.drawImage(mask, 0, 0, HEIGHT_W, HEIGHT_H);
  const src = g.getImageData(0, 0, HEIGHT_W, HEIGHT_H).data;
  let a = new Float32Array(HEIGHT_W * HEIGHT_H);
  for (let i = 0; i < a.length; i++) a[i] = src[i * 4 + 3] / 255;
  let b = new Float32Array(a.length);
  const R = 3, span = 2 * R + 1;
  for (let pass = 0; pass < 3; pass++) {
    for (let y = 0; y < HEIGHT_H; y++) {
      const row = y * HEIGHT_W;
      for (let x = 0; x < HEIGHT_W; x++) {
        let sum = 0;
        for (let k = -R; k <= R; k++) sum += a[row + Math.min(HEIGHT_W - 1, Math.max(0, x + k))];
        b[row + x] = sum / span;
      }
    }
    for (let y = 0; y < HEIGHT_H; y++) {
      for (let x = 0; x < HEIGHT_W; x++) {
        let sum = 0;
        for (let k = -R; k <= R; k++) sum += b[Math.min(HEIGHT_H - 1, Math.max(0, y + k)) * HEIGHT_W + x];
        a[y * HEIGHT_W + x] = sum / span;
      }
    }
  }
  const out = new Uint8Array(a.length * 4);
  for (let i = 0; i < a.length; i++) { const v = Math.round(a[i] * 255); out[i * 4] = v; out[i * 4 + 1] = v; out[i * 4 + 2] = v; out[i * 4 + 3] = 255; }
  const tex = new THREE.DataTexture(out, HEIGHT_W, HEIGHT_H, THREE.RGBAFormat);
  tex.flipY = true;
  tex.minFilter = THREE.LinearFilter; tex.magFilter = THREE.LinearFilter;
  tex.needsUpdate = true;
  return tex;
}

function wordTextures() {
  const mask = drawWordMask();
  const maskTex = new THREE.CanvasTexture(mask);
  maskTex.anisotropy = 4;
  maskTex.minFilter = THREE.LinearMipmapLinearFilter;
  return { maskTex, heightTex: heightFrom(mask) };
}

function buildWord() {
  const { maskTex, heightTex } = wordTextures();
  wordMat = new THREE.ShaderMaterial({
    vertexShader: WORD_VERT, fragmentShader: WORD_FRAG, transparent: true, depthWrite: true,
    uniforms: {
      uMask: { value: maskTex }, uHeight: { value: heightTex }, uTexel: { value: new THREE.Vector2(1 / HEIGHT_W, 1 / HEIGHT_H) },
      uTime: { value: 0 }, uFade: { value: 0 }, uFocus: { value: 0 },
      uC1: { value: coreNow[0].clone() }, uC2: { value: coreNow[1].clone() }, uC3: { value: coreNow[2].clone() },
    },
  });
  wordMesh = new THREE.Mesh(new THREE.PlaneGeometry(1, WORD_TEX_H / WORD_TEX_W), wordMat);
  wordMesh.position.z = -16;
  wordMesh.renderOrder = -3;
  scene.add(wordMesh);
  // Redraw once the real font has arrived (canvas text can't wait for it on its own).
  if (document.fonts && document.fonts.load) {
    document.fonts.load('800 100px "Inter Tight"').then(() => {
      const u = wordMat.uniforms;
      const old = [u.uMask.value, u.uHeight.value];
      const fresh = wordTextures();
      u.uMask.value = fresh.maskTex; u.uHeight.value = fresh.heightTex;
      old.forEach((t) => t.dispose());
    }).catch(() => {});
  }
}

function init() {
  renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'high-performance' });
  PR = Math.min(window.devicePixelRatio || 1, 1.5);
  renderer.setPixelRatio(PR);
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.toneMapping = THREE.NoToneMapping;
  stage.appendChild(renderer.domElement);

  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(FOV, window.innerWidth / window.innerHeight, 0.1, 400);
  camera.position.set(0, 0, CAM_Z * 2.2);

  buildBackground();
  buildDust();
  buildWord();
  buildRings();
  buildOrbs();

  // Smooth edges on the thin orbit lines (multisampling), where the graphics chip can do it.
  const msaa = renderer.capabilities.isWebGL2 && renderer.extensions.has('EXT_color_buffer_float') ? 4 : 0;
  const rt = new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, samples: msaa });
  composer = new EffectComposer(renderer, rt);
  composer.addPass(new RenderPass(scene, camera));
  bloom = new UnrealBloomPass(new THREE.Vector2(256, 256), 0.55, 0.55, 0.6);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());

  buildDom();
  layout();

  window.addEventListener('resize', () => { if (renderer) layout(); });
  window.addEventListener('pointermove', onPointerMove, { passive: true });
  stage.addEventListener('click', onStageClick);
  document.addEventListener('keydown', onKey);
}

function layout() {
  W = window.innerWidth; H = window.innerHeight;
  renderer.setPixelRatio(PR);
  renderer.setSize(W, H);
  composer.setPixelRatio(PR);
  composer.setSize(W, H);
  // Wide: the greeting and today's numbers on the left, the orbits on the right
  // (and the section index at the far right on a big screen). Narrow: the
  // greeting on top, the orbits under it.
  const wide = W >= 1000;
  const withIndex = W >= 1680 && H >= 820;
  sceneCx = !wide ? 0.5 : (withIndex ? 0.565 : 0.6);
  sceneCy = wide ? 0.52 : 0.64;
  camera.aspect = W / H;
  camera.setViewOffset(W, H, -(sceneCx - 0.5) * W, -(sceneCy - 0.5) * H, W, H);
  camera.updateProjectionMatrix();
  pxPerU = H / VIS_H;
  coreR = (wide ? Math.min(0.14 * H, 0.105 * W) : Math.min(0.11 * H, 0.15 * W)) / pxPerU;
  orbR = Math.max(24, Math.min(38, 0.04 * H)) / pxPerU;
  const outerPx = wide ? Math.min(0.25 * W, (withIndex ? 0.46 : 0.5) * H) : Math.min(0.42 * W, 0.5 * H);
  rings[0].R = outerPx / pxPerU;
  rings[1].R = Math.max(rings[0].R * 0.64, coreR * 1.6);
  rings.forEach((r) => {
    r.mesh.geometry.dispose();
    const geo = new THREE.TorusGeometry(r.R, 0.024, 6, 360);
    geo.rotateX(Math.PI / 2);
    r.mesh.geometry = geo;
    r.mat.uniforms.uR.value = r.R;
    r.smat.uniforms.uR.value = r.R;
  });
  const pxScale = (H * PR) / (2 * Math.tan(THREE.MathUtils.degToRad(FOV / 2)));
  rings.forEach((r) => { r.smat.uniforms.uPx.value = pxScale; });
  dustMat.uniforms.uPx.value = pxScale;
  // Wordmark: spans the orbits, at its depth behind them.
  const depth = CAM_Z - wordMesh.position.z;
  const visW = 2 * depth * Math.tan(THREE.MathUtils.degToRad(FOV / 2)) * (W / H);
  wordBaseW = visW * (wide ? 0.56 : 1.05);
  const mq = overlay && overlay.querySelector('.hx-marquee');
  const mqVisible = mq && getComputedStyle(mq).display !== 'none';
  labelFloor = (mqVisible ? mq.getBoundingClientRect().top : H - 34) - 8;
  // Background target: small (the light is soft), same shape as the screen.
  const bw = Math.max(160, Math.min(560, Math.round(W / 3)));
  const bh = Math.max(100, Math.round(bw * H / W));
  bgRT.setSize(bw, bh);
  bgMat.uniforms.uRes.value.set(bw, bh);
}

/* ------------------------------------------------------------------ */
/* HTML overlay                                                        */
/* ------------------------------------------------------------------ */
const $ = (id) => document.getElementById(id);
const pad2 = (n) => String(n).padStart(2, '0');
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const STATS = [
  { id: 'calls', go: 'dialer', label: 'Calls today' },
  { id: 'due', go: 'crm', label: 'Follow-ups today' },
  { id: 'deals', go: 'txn', label: 'Active deals' },
  { id: 'earned', go: 'commission', label: 'Earned this year' },
];

function setHoverFromUi(key, on) {
  const o = orbs.find((x) => x.def.key === key);
  if (on) uiHover = o || null;
  else if (uiHover && uiHover.def.key === key) uiHover = null;
}

function buildDom() {
  const ix = $('hxIndex');
  const labels = $('hxLabels');
  const ixCount = ix && ix.querySelector('.hx-index-head span:last-child');
  if (ixCount) ixCount.textContent = pad2(SECTIONS.length);
  const hint = $('spaceHint');
  if (hint) hint.textContent = `Click an orb — or press 1–${SECTIONS.length}`;
  SECTIONS.forEach((s, i) => {
    const pal = palette(s.key);
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'hx-ix';
    row.dataset.key = s.key;
    row.style.setProperty('--c', pal[0]);
    row.style.setProperty('--c2', pal[1]);
    row.style.setProperty('--i', i);
    row.innerHTML = `<span class="n">${pad2(i + 1)}</span><span class="t">${esc(s.name)}</span><span class="s" data-chip="${s.key}">${esc(s.kicker)}</span>`;
    row.addEventListener('mouseenter', () => setHoverFromUi(s.key, true));
    row.addEventListener('mouseleave', () => setHoverFromUi(s.key, false));
    row.addEventListener('focus', () => setHoverFromUi(s.key, true));
    row.addEventListener('blur', () => setHoverFromUi(s.key, false));
    row.addEventListener('click', () => enter(s.key));
    if (ix) ix.appendChild(row);

    const lab = document.createElement('button');
    lab.type = 'button';
    lab.className = 'hx-ol';
    lab.dataset.key = s.key;
    lab.tabIndex = -1;   // the index rows are the keyboard path
    lab.style.setProperty('--c', pal[0]);
    lab.style.setProperty('--c2', pal[1]);
    lab.innerHTML = `<span class="row"><span class="n">${pad2(i + 1)}</span><span class="t">${esc(s.name)}</span></span>` +
      `<span class="s" data-chip="${s.key}">${esc(s.kicker)}</span><span class="d">${esc(s.desc)}<em>Enter ↗</em></span>`;
    lab.addEventListener('mouseenter', () => setHoverFromUi(s.key, true));
    lab.addEventListener('mouseleave', () => setHoverFromUi(s.key, false));
    lab.addEventListener('click', () => enter(s.key));
    if (labels) labels.appendChild(lab);
    const o = orbs[i];
    if (o) { o.label = lab; o.row = row; }
  });

  const st = $('hxStats');
  if (st) {
    STATS.forEach((s, i) => {
      const pal = palette(s.go);
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'hx-stat';
      b.style.setProperty('--c', pal[0]);
      b.style.setProperty('--i', i);
      b.dataset.stat = s.id;
      b.innerHTML = `<b><span class="v">—</span><em></em></b><span class="l">${esc(s.label)}</span>`;
      b.addEventListener('mouseenter', () => setHoverFromUi(s.go, true));
      b.addEventListener('mouseleave', () => setHoverFromUi(s.go, false));
      b.addEventListener('click', () => enter(s.go));
      st.appendChild(b);
    });
  }

  buildMarquee();

  const snd = $('hxSound');
  if (snd) snd.addEventListener('click', () => { const t = $('themeToggleBtn'); if (t) t.click(); });
  // the colour-theme picker sits next to the music button (build order #264)
  if (snd && window.URTO_THEME) snd.parentNode.insertBefore(window.URTO_THEME.makeButton('hx-look'), snd);
}

function buildMarquee() {
  const mq = $('hxMarquee');
  if (!mq) return;
  // Mario's slogan leads every pass of the band, in thin gold (build order #261).
  // The spacer in front keeps it clear of the band's faded left edge, so it
  // is fully readable while the band holds still on opening.
  let html = `<span class="hx-mq-lead"></span><span class="mw slogan">${esc(SLOGAN)}</span><span class="mx" style="--c:#d4af37">✦</span>`;
  SECTIONS.forEach((s, i) => {
    const pal = palette(s.key);
    const cls = i % 3 === 0 ? 'mw fill' : (i % 3 === 1 ? 'mw' : 'mw serif');
    html += `<span class="${cls}" style="--c:${pal[0]};--c2:${pal[1]}">${esc(i % 3 === 2 ? s.kicker : s.name)}</span><span class="mx" style="--c:${pal[0]}">✦</span>`;
  });
  mq.innerHTML = html + html;
}

// A new colour theme: recolour the orbs, orbits, sparks, labels, index, stats
// and band; the light and the wordmark ease over on their own (build order #264).
function applyHomeTheme(t) {
  if (!t || !t.homeBg) return;
  HOME_BG.splice(0, HOME_BG.length, ...t.homeBg);
  HOME_CORE.splice(0, HOME_CORE.length, ...t.homeCore);
  HOME_SPARKS.splice(0, HOME_SPARKS.length, ...t.homeSparks);
  if (bgMat) bgMat.uniforms.uBase.value.set(...bgBaseFor(t.glTint));
  rings.forEach((r, i) => {
    r.mat.uniforms.uC1.value.copy(hexVec(i ? HOME_BG[1] : HOME_BG[0]));
    r.mat.uniforms.uC2.value.copy(hexVec(i ? HOME_BG[2] : HOME_BG[3]));
    r.smat.uniforms.uC.value.copy(hexVec(HOME_SPARKS[i ? 1 : 0]));
  });
  for (const o of orbs) {
    const pal = palette(o.def.key), u = o.mat.uniforms;
    u.uC1.value.copy(hexVec(pal[0])); u.uC2.value.copy(hexVec(pal[1])); u.uC3.value.copy(hexVec(pal[2]));
    for (const el of [o.label, o.row]) {
      if (!el) continue;
      el.style.setProperty('--c', pal[0]);
      el.style.setProperty('--c2', pal[1]);
    }
  }
  document.querySelectorAll('#hxStats .hx-stat').forEach((b) => {
    const s = STATS.find((x) => x.id === b.dataset.stat);
    if (s) b.style.setProperty('--c', palette(s.go)[0]);
  });
  buildMarquee();
}
window.addEventListener('urto-theme', (e) => applyHomeTheme(e.detail));

function miamiParts() {
  const now = new Date();
  try {
    const f = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', hour12: false, weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });
    const parts = Object.fromEntries(f.formatToParts(now).map((p) => [p.type, p.value]));
    return { hour: parseInt(parts.hour, 10) % 24, date: `${parts.weekday}, ${parts.month} ${parts.day}`, year: parts.year };
  } catch (e) {
    return { hour: now.getHours(), date: now.toDateString(), year: String(now.getFullYear()) };
  }
}

function tickClock() {
  const c = $('hxClock');
  try {
    if (c) c.textContent = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit' }).format(new Date());
  } catch (e) { if (c) c.textContent = new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
  const mp = miamiParts();
  const d = $('hxDate'); if (d) d.textContent = mp.date;
  const g = $('hxGreet');
  if (g) g.textContent = mp.hour < 5 ? 'Up late,' : mp.hour < 12 ? 'Good morning,' : mp.hour < 17 ? 'Good afternoon,' : 'Good evening,';
  const lab = document.querySelector('.hx-stat[data-stat="earned"] .l');
  if (lab) lab.textContent = `Earned in ${mp.year}`;
}

let statsAt = 0;
let clockTimer = null;
async function getJson(url) {
  const ctl = 'AbortController' in window ? new AbortController() : null;
  const t = setTimeout(() => ctl && ctl.abort(), 9000);
  try {
    const r = await fetch(url, ctl ? { signal: ctl.signal } : {});
    if (!r.ok) return null;
    return await r.json();
  } catch (e) {
    return null;
  } finally {
    clearTimeout(t);
  }
}
function countTo(el, n, fmt) {
  if (!el) return;
  if (reduceMQ.matches || !isFinite(n)) { el.textContent = fmt(n); return; }
  const t0 = performance.now();
  const step = (now) => {
    const k = easeOutCubic(clamp01((now - t0) / 1100));
    el.textContent = fmt(n * k);
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}
const fmtInt = (v) => Math.round(v).toLocaleString('en-US');
const fmtMoney = (v) => '$' + Math.round(v).toLocaleString('en-US');
const fmtMoneyShort = (v) => (v >= 1000 ? '$' + (v / 1000).toFixed(v >= 100000 ? 0 : 1).replace(/\.0$/, '') + 'k' : '$' + Math.round(v));

function setChip(key, text) {
  document.querySelectorAll(`#spaceOverlay [data-chip="${key}"]`).forEach((el) => { el.textContent = text; });
}
function setStat(id, value, fmt, sub) {
  const b = document.querySelector(`.hx-stat[data-stat="${id}"]`);
  if (!b) return;
  const v = b.querySelector('.v'), em = b.querySelector('em');
  if (value == null) { v.textContent = '—'; em.textContent = ''; return; }
  countTo(v, value, fmt);
  em.textContent = sub || '';
}

async function loadStats() {
  if (Date.now() - statsAt < 45000) return;
  statsAt = Date.now();
  const year = miamiParts().year;
  const [goal, today, txns, comm, wb, wk] = await Promise.all([
    getJson('/api/crm/call_goal'),
    getJson('/api/crm/followups/today'),
    getJson('/api/txn/transactions?folder=active'),
    getJson(`/api/crm/commission_entries?limit=1&year=${encodeURIComponent(year)}`),
    getJson('/api/crm/whiteboard'),
    window.URTO_HOSTED ? null : getJson('/api/lookup/weekly_count'),
  ]);
  const sub = $('hxSub');
  if (goal && typeof goal.made_today === 'number') {
    const made = goal.made_today, req = goal.required_today || 0;
    setStat('calls', made, fmtInt, req ? `/ ${fmtInt(req)}` : '');
    setChip('dialer', req ? `${made} / ${req} today` : `${made} today`);
    const streak = goal.streak && goal.streak.current ? goal.streak.current : 0;
    setChip('eos', streak ? `${streak}-day streak` : (goal.today_off ? 'Day off today' : 'Start a streak'));
    if (sub) {
      if (goal.today_off) sub.textContent = `${goal.today_off} — nothing owed today. Pick a world to dive in.`;
      else if (req && made >= req) sub.textContent = `Call goal hit today${streak ? ` — ${streak}-day streak` : ''}. Pick a world to dive in.`;
      else if (req) sub.textContent = `${made} of ${req} calls made today — ${req - made} to go. Pick a world to dive in.`;
    }
  } else setStat('calls', null);
  if (Array.isArray(today)) {
    setStat('due', today.length, fmtInt);
    setChip('crm', today.length ? `${today.length} due today` : 'All caught up');
  } else setStat('due', null);
  if (Array.isArray(txns)) {
    setStat('deals', txns.length, fmtInt);
    setChip('txn', `${txns.length} active`);
  } else setStat('deals', null);
  if (comm && typeof comm.lifetime_total === 'number') {
    setStat('earned', comm.lifetime_total, fmtMoney);
    setChip('commission', `${fmtMoneyShort(comm.lifetime_total)} in ${year}`);
  } else setStat('earned', null);
  if (Array.isArray(wb)) {
    const open = wb.filter((n) => !n.done_at).length;
    setChip('whiteboard', open ? `${open} note${open === 1 ? '' : 's'}` : 'Board is clear');
  }
  if (wk && typeof wk.count === 'number') setChip('lookup', `${wk.count} lookup${wk.count === 1 ? '' : 's'} this week`);
}

/* ------------------------------------------------------------------ */
/* Interaction                                                         */
/* ------------------------------------------------------------------ */
function onPointerMove(e) {
  mouse.px = e.clientX; mouse.py = e.clientY;
  mouse.x = e.clientX / Math.max(1, window.innerWidth);
  mouse.y = e.clientY / Math.max(1, window.innerHeight);
}

function onStageClick(e) {
  if (!active || leaving) return;
  mouse.px = e.clientX; mouse.py = e.clientY;
  const o = pickOrb();
  if (o) enter(o.def.key, o.sx, o.sy);
}

function onKey(e) {
  if (!active || leaving || e.ctrlKey || e.metaKey || e.altKey) return;
  const tag = (e.target && e.target.tagName) || '';
  if (/INPUT|TEXTAREA|SELECT/.test(tag) || (e.target && e.target.isContentEditable)) return;
  if (document.querySelector('.modal-overlay.show')) return;
  const n = parseInt(e.key, 10);
  if (n >= 1 && n <= SECTIONS.length) { e.preventDefault(); enter(SECTIONS[n - 1].key); }
}

// The orb under the pointer (front-most if two overlap).
function pickOrb() {
  if (mouse.px < 0) return null;
  let best = null;
  for (const o of orbs) {
    if (o.fade < 0.5) continue;
    const dx = mouse.px - o.sx, dy = mouse.py - o.sy;
    // the orb already under the pointer keeps it a little further out, so the
    // edge of the hit circle can't flicker on and off
    const reach = o.rpx * 1.25 + 6 + (o === ptrHover ? 14 : 0);
    if (dx * dx + dy * dy < reach * reach && (!best || o.depth < best.depth)) best = o;
  }
  return best;
}

// The cover that carries the dive over to the section: an iris in the orb's
// colours opens from the orb until it fills the screen, the section switches
// underneath it, and then it fades off. It lives on <body> (outside the Home
// section) so the switch never shows as a cut.
const diveCover = document.createElement('div');
diveCover.id = 'spaceDive';
document.body.appendChild(diveCover);
let coverTimer = null;

function enter(key, x, y) {
  if (!active || leaving) return;
  const o = orbs.find((q) => q.def.key === key);
  if (!o) return;
  const sx = x != null ? x : o.sx, sy = y != null ? y : o.sy;
  const pal = palette(key);
  leaving = { orb: o, t0: performance.now(), x: sx, y: sy, fired: false };
  uiHover = o;
  overlay.classList.add('hx-leave');
  if (coverTimer) { clearTimeout(coverTimer); coverTimer = null; }
  diveCover.classList.remove('lift');
  diveCover.style.background = `radial-gradient(circle at var(--dx) var(--dy), ${pal[0]} 0%, ${pal[1]}cc 9%, ${pal[2]}55 22%, rgb(var(--k11)) 46%, rgb(var(--k5)) 78%)`;
  diveCover.style.opacity = '0';
  diveCover.style.visibility = 'visible';
  if (reduceMQ.matches) finishEnter();
}

function driveCover(p) {
  const o = leaving.orb;
  const q = easeInOutCubic(clamp01((p - 0.22) / 0.78));
  const diag = Math.hypot(W, H);
  const r = o.rpx * 0.8 + (diag * 1.1 - o.rpx * 0.8) * q;
  const feather = o.rpx * 0.8 + diag * 0.45 * q;
  const st = diveCover.style;
  st.setProperty('--dx', o.sx.toFixed(1) + 'px');
  st.setProperty('--dy', o.sy.toFixed(1) + 'px');
  st.setProperty('--dr', r.toFixed(1) + 'px');
  st.setProperty('--df', feather.toFixed(1) + 'px');
  st.opacity = Math.min(1, q * 1.5).toFixed(3);
  leaving.x = o.sx; leaving.y = o.sy;
}

function finishEnter() {
  if (!leaving || leaving.fired) return;
  leaving.fired = true;
  const { orb, x, y } = leaving;
  const key = orb.def.key;
  if (reduceMQ.matches) {
    diveCover.style.visibility = 'hidden';
    if (window.__urtoEnterSection) window.__urtoEnterSection(key);
    return;
  }
  // Cover the whole screen, switch the section underneath, let it draw for a
  // couple of frames, then lift the cover.
  diveCover.style.setProperty('--dr', '300vmax');
  diveCover.style.opacity = '1';
  if (window.__urtoEnterSection) window.__urtoEnterSection(key);
  requestAnimationFrame(() => requestAnimationFrame(() => {
    diveCover.classList.add('lift');
    diveCover.style.opacity = '0';
    try { if (window.UrtoCosmos && window.UrtoCosmos.wash) window.UrtoCosmos.wash(x, y, key); } catch (e) { /* decorative */ }
    coverTimer = setTimeout(() => {
      diveCover.classList.remove('lift');
      diveCover.style.visibility = 'hidden';
      coverTimer = null;
    }, LIFT_MS + 80);
  }));
}

/* ------------------------------------------------------------------ */
/* Frame                                                               */
/* ------------------------------------------------------------------ */
const tmpV = new THREE.Vector3();
const tmpLook = new THREE.Vector3();
const lerpVecs = (now, target, k) => { for (let i = 0; i < now.length; i++) now[i].lerp(target[i], k); };

function tick() {
  rafId = null;
  if (!active) return;
  schedule();
  const dt = Math.min(clock.getDelta(), 0.05);
  const slow = reduceMQ.matches;
  time += slow ? dt * 0.2 : dt;
  introT += dt;
  const t = time;

  smx += (mouse.x - smx) * Math.min(1, dt * 3);
  smy += (mouse.y - smy) * Math.min(1, dt * 3);

  // Hover: the UI (index row, label, stat) wins over the pointer on the canvas.
  ptrHover = pickOrb();
  hovered = leaving ? leaving.orb : (uiHover || ptrHover);
  document.body.style.cursor = (!leaving && ptrHover) ? 'pointer' : '';
  const focus = hovered ? 1 : 0;

  // Colours ease toward the hovered section (or Home's own).
  if (hovered) {
    const pal = palette(hovered.def.key).map(hexVec);
    bgTarget[0].copy(pal[0]); bgTarget[1].copy(pal[1]); bgTarget[2].copy(pal[2]); bgTarget[3].copy(pal[0]);
    coreTarget[0].copy(pal[0]); coreTarget[1].copy(pal[1]); coreTarget[2].copy(pal[2]);
  } else {
    HOME_BG.forEach((h, i) => bgTarget[i].copy(hexVec(h)));
    HOME_CORE.forEach((h, i) => coreTarget[i].copy(hexVec(h)));
  }
  const ck = 1 - Math.exp(-dt * 3.2);
  lerpVecs(bgNow, bgTarget, ck);
  lerpVecs(coreNow, coreTarget, ck);

  // Orbits slow almost to a stop while something is hovered (easy to click).
  speedK += ((hovered ? 0.05 : 1) - speedK) * Math.min(1, dt * 4);

  // Intro: camera glides in, the wordmark grows in, the orbs fly out of the middle.
  const intro = slow ? 1 : easeOutCubic(clamp01(introT / 2.4));
  // Diving in (build order #259): one smooth ease-in-out curve drives everything.
  // lk = the dive itself; away = how gone everything but the clicked orb is.
  let lk = 0, away = 0, dp = 0;
  if (leaving) {
    dp = clamp01((performance.now() - leaving.t0) / DIVE_MS);
    lk = easeInOutCubic(dp);
    away = easeOutCubic(clamp01(dp * 1.7));
  }
  const camZ = CAM_Z * (1 + 1.2 * (1 - intro));
  camera.position.set((smx - 0.5) * 2.4, -(smy - 0.5) * 1.6, camZ);
  if (leaving) {
    // The camera flies toward the orb and turns to face it.
    camera.position.lerp(leaving.orb.world, 0.58 * lk);
    tmpLook.set(0, 0, 0).lerp(leaving.orb.world, Math.min(1, lk * 1.15));
    camera.lookAt(tmpLook);
  } else {
    camera.lookAt(0, 0, 0);
  }
  camera.updateMatrixWorld();

  // Wordmark: grows in, follows the pointer a little, takes the hovered section's colours.
  const wIn = slow ? 1 : easeOutCubic(clamp01((introT - 0.1) / 1.6));
  const ws = wordBaseW * (0.9 + 0.1 * wIn) * (1 - 0.08 * away);
  wordMesh.scale.set(ws, ws, 1);
  wordMesh.rotation.y += ((smx - 0.5) * 0.18 - wordMesh.rotation.y) * Math.min(1, dt * 2);
  wordMesh.rotation.x += ((smy - 0.5) * 0.12 - wordMesh.rotation.x) * Math.min(1, dt * 2);
  const wu = wordMat.uniforms;
  wu.uTime.value = t;
  wu.uFade.value = wIn * (1 - away);
  wu.uFocus.value += (focus - wu.uFocus.value) * Math.min(1, dt * 4);
  wu.uC1.value.copy(coreNow[0]); wu.uC2.value.copy(coreNow[1]); wu.uC3.value.copy(coreNow[2]);

  // Where the middle is on screen (the background light glows around the word).
  tmpV.set(0, 0, wordMesh.position.z).project(camera);
  const coreSx = (tmpV.x + 1) / 2 * W, coreSy = (1 - tmpV.y) / 2 * H;
  const wordPx = ws * 0.5 * (H / 2) / (Math.tan(THREE.MathUtils.degToRad(FOV / 2)) * (camera.position.z - wordMesh.position.z));

  // Rings + sparks
  rings.forEach((r, i) => {
    r.angle += r.speed * dt * speedK * (slow ? 0.15 : 1);
    r.group.rotation.z = r.roll + Math.sin(t * 0.07 + i * 2) * 0.03;
    r.group.rotation.x = r.tilt + Math.sin(t * 0.05 + i) * 0.02;
    r.group.updateMatrixWorld();
    r.mat.uniforms.uTime.value = t;
    r.mat.uniforms.uAlpha.value = intro * (1 - away) * (hovered ? 0.75 : 1);
    r.mat.uniforms.uC1.value.copy(i ? bgNow[1] : coreNow[0]);
    r.mat.uniforms.uC2.value.copy(i ? bgNow[2] : coreNow[2]);
    r.smat.uniforms.uTime.value = t;
    r.smat.uniforms.uAlpha.value = intro * (1 - away);
  });

  // Orbs
  const light = new THREE.Vector2(-0.55 + (smx - 0.5) * 0.7, 0.62 - (smy - 0.5) * 0.6);
  const tanHalf = Math.tan(THREE.MathUtils.degToRad(FOV / 2));
  for (const o of orbs) {
    const r = o.ring;
    const oi = slow ? 1 : easeOutCubic(clamp01((introT - 0.45 - o.i * 0.075) / 1.2));
    const a = r.angle + o.phase;
    const rr = r.R * oi;
    tmpV.set(Math.cos(a) * rr, Math.sin(t * 0.7 + o.bob) * 0.22, Math.sin(a) * rr);
    r.group.localToWorld(tmpV);
    o.world.copy(tmpV);
    o.mesh.position.copy(tmpV);
    const target = o === hovered ? 1 : 0;
    o.hover += (target - o.hover) * Math.min(1, dt * 7);
    let size = orbR * (1 + 0.34 * o.hover) * (0.3 + 0.7 * oi);
    let fade = clamp01(oi * 1.6);
    if (leaving) {
      if (o === leaving.orb) size *= 1 + 1.7 * lk;
      else fade *= 1 - away;
    }
    o.fade = fade;
    const u = o.mat.uniforms;
    u.uSize.value = size;
    u.uTime.value = t;
    u.uHover.value = o.hover;
    u.uFocus.value = focus;
    u.uFade.value = fade;
    u.uLight.value.copy(light);
    // screen position / size / depth
    const camSpace = tmpV.clone().applyMatrix4(camera.matrixWorldInverse);
    o.depth = -camSpace.z;
    tmpV.project(camera);
    o.sx = (tmpV.x + 1) / 2 * W;
    o.sy = (1 - tmpV.y) / 2 * H;
    o.rpx = size * (H / 2) / (tanHalf * Math.max(o.depth, 0.1));
    u.uRad.value = o.rpx * PR;
  }

  // Dust
  dustMat.uniforms.uTime.value = t;
  dustMat.uniforms.uAlpha.value = intro * (1 - away) * 0.85;
  dustMat.uniforms.uTint.value.copy(bgNow[0]);

  // Background light
  const bu = bgMat.uniforms;
  bu.uTime.value = t;
  bu.uMouse.value.set(smx, 1 - smy);
  bu.uCore.value.set(coreSx / W, 1 - coreSy / H);
  bu.uCoreR.value = wordPx * 0.62 / H;
  bu.uGlow.value = (0.85 + focus * 0.35) * (1 + lk * 1.2);
  bu.uIntro.value = slow ? 1 : clamp01(introT / 1.2);
  bu.uA.value.copy(bgNow[0]); bu.uB.value.copy(bgNow[1]); bu.uC.value.copy(bgNow[2]); bu.uD.value.copy(bgNow[3]);
  renderer.setRenderTarget(bgRT);
  renderer.render(bgScene, bgCam);
  renderer.setRenderTarget(null);

  updateLabels();
  composer.render();
  if (leaving) {
    driveCover(dp);
    if (dp >= 1) finishEnter();
  }
}

let labelMeasureAt = 0;
// Above or below its orb. Decided with the orb at its hovered size and the
// label with its description open, so hovering never changes the answer, and
// never flipped while the orb is hovered: a label that jumped out from under
// the pointer dropped the hover, came back, and jumped again (build order #263).
function labelPlacement(o) {
  if (o === hovered && o.above != null) return o.above;
  const rMax = (o.rpx / (1 + 0.34 * o.hover)) * 1.34;
  const bottom = o.sy + rMax * 1.02 + 10 + (o.lhFull || o.lh || 48);
  if (o.above == null) o.above = bottom > labelFloor;
  else if (o.above) { if (bottom < labelFloor - 24) o.above = false; }
  else if (bottom > labelFloor) o.above = true;
  return o.above;
}

function updateLabels() {
  // Label sizes, read in one go (before any writes) a couple of times a second.
  if (performance.now() - labelMeasureAt > 400) {
    labelMeasureAt = performance.now();
    for (const o of orbs) {
      if (!o.label) continue;
      o.lw = o.label.offsetWidth; o.lh = o.label.offsetHeight;
      const d = o.label.querySelector('.d');
      o.lhFull = d ? o.lh - d.offsetHeight + d.scrollHeight + 4 : o.lh;
    }
  }
  for (const o of orbs) o.ab = labelPlacement(o);
  const labelAbove = (o) => o.ab;
  const ranked = orbs.slice().sort((a, b) => b.depth - a.depth);
  // Front-most (and the hovered one) claim their spot first; a label that
  // would land on one already placed waits until its orb moves clear.
  const placed = [];
  const order = ranked.slice().reverse();
  if (hovered) { order.splice(order.indexOf(hovered), 1); order.unshift(hovered); }
  const blocked = new Set();
  for (const o of order) {
    const w = o.lw || 120, h = o.lh || 40;
    const above = labelAbove(o);
    const ay = above ? o.sy - o.rpx * 1.02 - 10 - h : o.sy + o.rpx * 1.02 + 10;
    const r = { l: o.sx - w / 2 - 4, r: o.sx + w / 2 + 4, t: ay - 2, b: ay + h + 2 };
    if (o.fade < 0.3) continue;
    const hitsLabel = placed.some((q) => r.l < q.r && r.r > q.l && r.t < q.b && r.b > q.t);
    // ...or one that would cover an orb sitting in front of its own
    const hitsOrb = o !== hovered && orbs.some((q) => q !== o && q.fade > 0.3 && q.depth < o.depth &&
      r.l < q.sx + q.rpx && r.r > q.sx - q.rpx && r.t < q.sy + q.rpx && r.b > q.sy - q.rpx);
    if (hitsLabel || hitsOrb) { blocked.add(o); continue; }
    placed.push(r);
  }
  const nearest = ranked.length ? ranked[ranked.length - 1].depth : 1, farthest = ranked.length ? ranked[0].depth : 1;
  ranked.forEach((o, k) => {
    const lab = o.label;
    if (!lab) return;
    const front = farthest > nearest ? 1 - (o.depth - nearest) / (farthest - nearest) : 1;
    let op = o.fade * (0.5 + 0.5 * front);
    const on = o === hovered;
    if (on) op = Math.max(op, o.fade);
    // Below the orb, unless that would run into the band at the bottom.
    const above = labelAbove(o);
    const ay = above ? o.sy - o.rpx * 1.02 - 10 : o.sy + o.rpx * 1.02 + 10;
    if (blocked.has(o)) op = 0;
    if (lab.classList.contains('above') !== above) lab.classList.toggle('above', above);
    lab.style.transform = `translate3d(${o.sx.toFixed(1)}px, ${ay.toFixed(1)}px, 0) translate(-50%, ${above ? '-100%' : '0'})`;
    lab.style.opacity = op.toFixed(3);
    lab.style.zIndex = on ? 50 : 10 + k;
    lab.style.pointerEvents = op > 0.4 && !leaving ? 'auto' : 'none';
    if (lab.classList.contains('on') !== on) lab.classList.toggle('on', on);
    if (o.row && o.row.classList.contains('on') !== on) o.row.classList.toggle('on', on);
  });
  overlay.classList.toggle('hx-focus', !!hovered);
}

function schedule() {
  if (rafId === null) rafId = requestAnimationFrame(tick);
}

function start() {
  if (!renderer) return;
  if (active) return;
  active = true;
  leaving = null;
  uiHover = null;
  introT = 0;
  clock.getDelta();
  layout();
  fadeEl.style.transition = 'none';
  fadeEl.style.opacity = '0';
  if (coverTimer) { clearTimeout(coverTimer); coverTimer = null; }
  diveCover.classList.remove('lift');
  diveCover.style.visibility = 'hidden';
  diveCover.style.opacity = '0';
  overlay.classList.remove('hx-leave', 'hx-in');
  void overlay.offsetWidth;   // replay the entrance animations
  overlay.classList.add('hx-in');
  tickClock();
  if (!clockTimer) clockTimer = setInterval(tickClock, 15000);
  statsAt = 0;
  loadStats();
  schedule();
}

function stop() {
  active = false;
  if (rafId !== null) { cancelAnimationFrame(rafId); rafId = null; }
  if (clockTimer) { clearInterval(clockTimer); clockTimer = null; }
  document.body.style.cursor = '';
}

try {
  init();
  window.URTO_SPACE = { start, stop, enter };
  window.URTO_SPACE_READY = true;
  if (document.body.classList.contains('space-mode')) start();
} catch (err) {
  console.error('URTO space scene failed to start:', err);
  if (window.__urtoSpaceFailed) window.__urtoSpaceFailed();
}
