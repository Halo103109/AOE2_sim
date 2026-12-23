/**
 * Procedural, deterministic pixel-art battlefield terrain and resource nodes.
 *
 * Everything is composed in a small palette-indexed raster and emitted as merged,
 * pixel-aligned `fillRect` calls: no images, paths, anti-aliasing, clocks or shared
 * state. The same arguments always issue the same drawing commands.
 *
 * Map characters (sim/map.py): '.' land, '~' water, '#' rock (impassable),
 * '=' shallow ford (open to both land units and ships).
 */

/** Edge of one tile in native art pixels. */
const NATIVE = 32;
/** Above this many art pixels the map is composed at half (then quarter...) detail. */
const MAX_TEXELS = 4_500_000;
/** Raster value for "nothing painted". */
const CLEAR = 255;

const COLORS: readonly string[] = [
  // 0-4 grass, dark to light
  "#5d6845", "#66714b", "#6e7950", "#768156", "#808a5e",
  // 5-7 earth
  "#6b6148", "#786c50", "#857959",
  // 8-10 beach sand, wet to dry
  "#84795c", "#988b69", "#aa9d7a",
  // 11-13 bank face
  "#40412f", "#544f39", "#665d43",
  // 14-18 water, deep to shallow
  "#215460", "#275f69", "#306d74", "#407f80", "#57938d",
  // 19-20 ford bed seen through water
  "#749f8f", "#8cab93",
  // 21-22 foam
  "#a5c9ba", "#d6e4d3",
  // 23-28 field rock, crevice to lit edge
  "#3a3d38", "#50534b", "#66685d", "#7d7e70", "#959584", "#acab98",
  // 29-31 meadow flowers
  "#cbc5a2", "#a98c98", "#bda25d",
  // 32-36 foliage
  "#283828", "#354932", "#465d3b", "#5a7145", "#748853",
  // 37-39 bark
  "#3a2e23", "#594532", "#785f43",
  // 40-44 conifer
  "#22342f", "#2d443a", "#3b5745", "#4d6b50", "#64805d",
  // 45-46 berries
  "#9c3b3c", "#d4775f",
  // 47-51 gold ore
  "#5c4520", "#8a6825", "#b98e31", "#dab64c", "#f2dd8d",
  // 52-56 quarry stone
  "#474e55", "#687077", "#8b9396", "#adb3b1", "#ced1c9",
  // 57 translucent cast shadow, resource sprites only
  "rgba(30,36,26,0.32)",
];

const GRASS = 0;
const EARTH = 5;
const SAND = 8;
const BANK = 11;
const WATER = 14;
const FORD = 19;
const FOAM = 21;
const ROCK = 23;
const FLOWER = 29;
const LEAF = 32;
const BARK = 37;
const PINE = 40;
const BERRY = 45;
const GOLD = 47;
const STONE = 52;
const SHADOW = 57;

interface Raster {
  readonly w: number;
  readonly h: number;
  readonly data: Uint8Array;
}

/* ------------------------------------------------------------- randomness */

function hash(x: number, y: number, seed: number): number {
  let h = Math.imul(x, 0x27d4eb2d) ^ Math.imul(y, 0x165667b1) ^ Math.imul(seed, 0x9e3779b1);
  h = Math.imul(h ^ (h >>> 15), 0x85ebca6b);
  h = Math.imul(h ^ (h >>> 13), 0xc2b2ae35);
  return (h ^ (h >>> 16)) >>> 0;
}

/** Uniform in [0, 1). */
function rand(x: number, y: number, seed: number): number {
  return hash(x, y, seed) / 4294967296;
}

/** Smooth value noise in [0, 1). */
function noise(x: number, y: number, seed: number): number {
  const ix = Math.floor(x);
  const iy = Math.floor(y);
  const fx = x - ix;
  const fy = y - iy;
  const sx = fx * fx * (3 - 2 * fx);
  const sy = fy * fy * (3 - 2 * fy);
  const a = rand(ix, iy, seed);
  const b = rand(ix + 1, iy, seed);
  const c = rand(ix, iy + 1, seed);
  const d = rand(ix + 1, iy + 1, seed);
  const top = a + (b - a) * sx;
  return top + (c + (d - c) * sx - top) * sy;
}

function cleanSeed(seed: number): number {
  return Number.isFinite(seed) ? Math.floor(seed) | 0 : 0;
}

function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v;
}

/* ----------------------------------------------------------------- raster */

function makeRaster(w: number, h: number): Raster {
  return { w, h, data: new Uint8Array(w * h).fill(CLEAR) };
}

function put(r: Raster, x: number, y: number, c: number): void {
  if (x >= 0 && y >= 0 && x < r.w && y < r.h) r.data[y * r.w + x] = c;
}

function peek(r: Raster, x: number, y: number): number {
  return x >= 0 && y >= 0 && x < r.w && y < r.h ? r.data[y * r.w + x] ?? CLEAR : CLEAR;
}

/** The next darker neighbour of a ground color, for shadows baked into terrain. */
function shaded(c: number): number {
  if (c === GRASS) return BANK + 2;
  if (c < EARTH) return Math.max(GRASS, c - 2);
  if (c < SAND) return Math.max(EARTH, c - 1);
  if (c < BANK) return c === SAND ? EARTH : c - 1;
  if (c < WATER) return BANK;
  if (c < FORD) return Math.max(WATER, c - 1);
  if (c < ROCK) return c - 2;
  if (c < FLOWER) return Math.max(ROCK, c - 1);
  return c;
}

/**
 * Merge equal texels into rectangles and paint them color by color. Edges are
 * shared and rounded, so neighbours neither overlap nor leave gaps.
 */
function emit(ctx: CanvasRenderingContext2D, r: Raster, left: number, top: number,
              width: number, height: number): void {
  const { w, h, data } = r;
  const counts = new Float64Array(COLORS.length);
  let painted = 0;
  for (let i = 0; i < data.length; i++) {
    const c = data[i] ?? CLEAR;
    if (c !== CLEAR) {
      counts[c] = (counts[c] ?? 0) + 1;
      painted++;
    }
  }
  if (!painted) return;
  let base = CLEAR;
  if (painted === data.length) {
    // Opaque map: one fill covers the commonest color.
    base = 0;
    for (let c = 1; c < counts.length; c++) {
      if ((counts[c] ?? 0) > (counts[base] ?? 0)) base = c;
    }
    ctx.fillStyle = COLORS[base] ?? "#000";
    ctx.fillRect(left, top, width, height);
  }
  const ex = (i: number): number => i === w ? left + width : left + Math.round(i * width / w);
  const ey = (i: number): number => i === h ? top + height : top + Math.round(i * height / h);
  const runs: number[][] = COLORS.map(() => []);
  const seen = new Uint8Array(data.length);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w;) {
      const at = y * w + x;
      const c = data[at] ?? CLEAR;
      if (seen[at] || c === CLEAR || c === base) {
        x++;
        continue;
      }
      let x2 = x + 1;
      while (x2 < w && data[y * w + x2] === c && !seen[y * w + x2]) x2++;
      let y2 = y + 1;
      for (; y2 < h; y2++) {
        const row = y2 * w;
        let same = true;
        for (let i = x; i < x2 && same; i++) same = data[row + i] === c && !seen[row + i];
        if (!same) break;
        seen.fill(1, row + x, row + x2);
      }
      runs[c]?.push(x, y, x2, y2);
      x = x2;
    }
  }
  runs.forEach((list, c) => {
    if (!list.length) return;
    ctx.fillStyle = COLORS[c] ?? "#000";
    for (let i = 0; i < list.length; i += 4) {
      const x0 = ex(list[i] ?? 0);
      const y0 = ey(list[i + 1] ?? 0);
      const dx = ex(list[i + 2] ?? 0) - x0;
      const dy = ey(list[i + 3] ?? 0) - y0;
      if (dx > 0 && dy > 0) ctx.fillRect(x0, y0, dx, dy);
    }
  });
}

/* ----------------------------------------------------------- shared shapes */

/** A faceted 3/4-view boulder lit from the upper left; `base` starts a color ramp. */
function boulder(r: Raster, cx: number, cy: number, rx: number, ry: number,
                 base: number, tones: number, seed: number): void {
  const corners = 7;
  const spin = rand(1, 7, seed) * Math.PI * 2;
  for (let y = Math.floor(cy - ry); y <= Math.ceil(cy + ry); y++) {
    for (let x = Math.floor(cx - rx); x <= Math.ceil(cx + rx); x++) {
      const u = (x + 0.5 - cx) / rx;
      const v = (y + 0.5 - cy) / ry;
      // Straight chords between jittered corners give a chipped silhouette.
      const turn = (Math.atan2(v, u) + spin + Math.PI * 4) / (Math.PI * 2) * corners;
      const k = Math.floor(turn);
      const f = turn - k;
      const a = 0.82 + 0.18 * rand(k % corners, 3, seed);
      const b = 0.82 + 0.18 * rand((k + 1) % corners, 3, seed);
      const d = Math.sqrt(u * u + v * v) / (a + (b - a) * f);
      if (d >= 1) continue;
      // Nearest of six plane seeds decides the facet and its tilt.
      let best = 9;
      let second = 9;
      let tilt = 0;
      for (let i = 0; i < 6; i++) {
        const px = rand(i, 11, seed) * 1.7 - 0.85;
        const py = rand(i, 12, seed) * 1.7 - 0.85;
        const q = (u - px) * (u - px) + (v - py) * (v - py);
        if (q < best) {
          second = best;
          best = q;
          tilt = -px * 0.42 - py * 0.72 + (rand(i, 13, seed) - 0.5) * 0.35;
        } else if (q < second) {
          second = q;
        }
      }
      let light = 0.54 + tilt * 0.55 - v * 0.14 + (rand(x, y, seed) - 0.5) * 0.09;
      if (second - best < 0.07) light -= 0.17;
      if (d > 0.84) light += v < -0.1 && u < 0.45 ? 0.15 : v > 0.25 ? -0.38 : -0.08;
      put(r, x, y, base + clamp(Math.floor(light * tones), 0, tones - 1));
    }
  }
}

/** One leafy crown lobe with clumped highlights. */
function lobe(r: Raster, cx: number, cy: number, radius: number, base: number, seed: number): void {
  const reach = Math.ceil(radius * 1.15);
  for (let y = Math.floor(cy) - reach; y <= cy + reach; y++) {
    for (let x = Math.floor(cx) - reach; x <= cx + reach; x++) {
      const u = (x + 0.5 - cx) / radius;
      const v = (y + 0.5 - cy) / (radius * 0.9);
      const d = u * u + v * v;
      if (d > 0.82 + noise(x / 2, y / 2, seed) * 0.36) continue;
      const clump = noise(x / 2.3, y / 1.9, seed + 5) - 0.5;
      let light = 0.47 - u * 0.2 - v * 0.33 + clump * 0.62;
      if (d > 0.74 && v > 0) light -= 0.26;
      put(r, x, y, base + clamp(Math.floor(light * 5), 0, 4));
    }
  }
}

/* ---------------------------------------------------------------- terrain */

/** Scatter helpers address native pixels; `s` maps them onto a reduced raster. */
interface Ground {
  readonly raster: Raster;
  readonly s: number;
  /** 1 where water (including fords) is drawn. */
  readonly wet: Uint8Array;
  /** Chamfer distance to the coastline, three units per texel, saturating. */
  readonly coast: Uint8Array;
}

function groundIndex(g: Ground, x: number, y: number): number {
  const tx = Math.floor(x / g.s);
  const ty = Math.floor(y / g.s);
  return tx >= 0 && ty >= 0 && tx < g.raster.w && ty < g.raster.h ? ty * g.raster.w + tx : -1;
}

function dot(g: Ground, x: number, y: number, c: number): void {
  const i = groundIndex(g, x, y);
  if (i >= 0) g.raster.data[i] = c;
}

function colorAt(g: Ground, x: number, y: number): number {
  const i = groundIndex(g, x, y);
  return i < 0 ? CLEAR : g.raster.data[i] ?? CLEAR;
}

/** Distance to the coast in native pixels, negative in water; NaN off the map. */
function shoreAt(g: Ground, x: number, y: number): number {
  const i = groundIndex(g, x, y);
  if (i < 0) return NaN;
  const d = (g.coast[i] ?? 0) * g.s / 3;
  return g.wet[i] ? -d : d;
}

/** Bilinear tile occupancy at tile coordinates, sampled between tile centers. */
function occupancy(cells: Uint8Array, cols: number, lines: number, x: number, y: number): number {
  const gx = clamp(x - 0.5, 0, cols - 1);
  const gy = clamp(y - 0.5, 0, lines - 1);
  const x0 = Math.floor(gx);
  const y0 = Math.floor(gy);
  const x1 = Math.min(cols - 1, x0 + 1);
  const y1 = Math.min(lines - 1, y0 + 1);
  const a = cells[y0 * cols + x0] ?? 0;
  const b = cells[y0 * cols + x1] ?? 0;
  const c = cells[y1 * cols + x0] ?? 0;
  const d = cells[y1 * cols + x1] ?? 0;
  if (a === b && b === c && c === d) return a;
  const top = a + (b - a) * (gx - x0);
  return top + (c + (d - c) * (gx - x0) - top) * (gy - y0);
}

/** Two-pass chamfer distance from every texel to the nearest texel of the other medium. */
function coastDistance(wet: Uint8Array, w: number, h: number): Uint8Array {
  const out = new Uint8Array(wet.length).fill(255);
  const relax = (i: number, x: number, y: number, dx: number, dy: number, cost: number): void => {
    const nx = x + dx;
    const ny = y + dy;
    if (nx < 0 || ny < 0 || nx >= w || ny >= h) return;
    const j = ny * w + nx;
    const next = wet[j] === wet[i] ? (out[j] ?? 255) + cost : cost;
    if (next < (out[i] ?? 255)) out[i] = next;
  };
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = y * w + x;
      relax(i, x, y, -1, 0, 3);
      relax(i, x, y, 0, -1, 3);
      relax(i, x, y, -1, -1, 4);
      relax(i, x, y, 1, -1, 4);
    }
  }
  for (let y = h - 1; y >= 0; y--) {
    for (let x = w - 1; x >= 0; x--) {
      const i = y * w + x;
      relax(i, x, y, 1, 0, 3);
      relax(i, x, y, 0, 1, 3);
      relax(i, x, y, 1, 1, 4);
      relax(i, x, y, -1, 1, 4);
    }
  }
  return out;
}

function waterColor(x: number, y: number, d: number, ford: number, seed: number): number {
  const swell = noise(x / 38, y / 19, seed + 21);
  const wash = noise(x / 11, y / 5, seed + 22);
  // The crossing shelves away irregularly instead of ending at its tiles.
  const shelf = ford > 0 ? ford + (swell - 0.5) * 0.34 + (wash - 0.5) * 0.3 : 0;
  if (shelf > 0.5) {
    if (d < 2 && wash > 0.45) return FOAM;
    const bed = noise(x / 9, y / 6, seed + 24) * 0.6 + swell * 0.4;
    return shelf > 0.62 && bed > 0.54 ? FORD + 1 : bed > 0.3 ? FORD : WATER + 4;
  }
  if (d < 1.7 && wash > 0.24) return FOAM + 1;
  if (d < 3.4 && wash > 0.42) return FOAM;
  // A second, broken wash line rolls in behind the first.
  const crest = 8.5 + (swell - 0.5) * 7;
  if (Math.abs(d - crest) < 0.9 && wash > 0.55) return FOAM;
  const reach = ford > 0 ? Math.min(d, 8 + 110 * Math.max(0, 0.5 - shelf)) : d;
  const depth = reach + (swell - 0.5) * 26 + (wash - 0.5) * 7;
  return depth < 11 ? WATER + 4 : depth < 24 ? WATER + 3 : depth < 42 ? WATER + 2
    : depth < 66 ? WATER + 1 : WATER;
}

function landColor(x: number, y: number, d: number, rock: number, seed: number): number {
  const grain = rand(x, y, seed + 30);
  const fine = noise(x / 6.5, y / 3.6, seed + 31);
  if (rock + (fine - 0.5) * 0.36 > 0.46) {
    return grain > 0.93 ? ROCK + 3 : fine > 0.62 ? EARTH + 1 : fine > 0.3 ? EARTH : ROCK + 1;
  }
  const broad = noise(x / 58, y / 46, seed + 32);
  const middle = noise(x / 19, y / 13, seed + 33);
  const beach = 4 + middle * 11;
  if (d < beach) {
    if (d < 3) return SAND;
    return d < beach - 2.5 ? (fine > 0.6 ? SAND + 2 : SAND + 1) : fine > 0.5 ? SAND + 1 : EARTH + 2;
  }
  const worn = noise(x / 74, y / 52, seed + 34) * 0.62 + middle * 0.26 + fine * 0.12;
  if (worn > 0.7) return fine > 0.66 ? EARTH + 2 : fine > 0.3 ? EARTH + 1 : EARTH;
  if (worn > 0.675 && grain > 0.4) return EARTH + 1;
  if (grain > 0.9985) return EARTH + 1;
  const tone = broad * 0.44 + middle * 0.32 + fine * 0.24 + (grain - 0.5) * 0.035;
  return tone < 0.3 ? GRASS : tone < 0.43 ? GRASS + 1 : tone < 0.58 ? GRASS + 2
    : tone < 0.71 ? GRASS + 3 : GRASS + 4;
}

/** Where land ends above water, the angled view exposes a short earthen bank. */
function raiseBanks(g: Ground, seed: number): void {
  const { raster: { w, h, data }, wet, s } = g;
  for (let x = 0; x < w; x++) {
    for (let y = 1; y < h; y++) {
      const i = y * w + x;
      if (!wet[i] || wet[i - w]) continue;
      const tall = 4 + Math.floor(noise(x * s / 13, y * s / 40, seed + 41) * 4);
      const face = Math.max(1, Math.round(tall / s));
      for (let k = 1; k <= face + 1 && y - k >= 0; k++) {
        const j = i - k * w;
        if (wet[j]) break;
        if (k > face) data[j] = rand(x >> 1, y, seed + 42) > 0.3 ? GRASS + 4 : SAND + 2;
        else data[j] = k * 3 <= face ? BANK : k * 3 <= face * 2 ? BANK + 1 : BANK + 2;
      }
      // Shade on the water below it.
      for (let k = 0; k < Math.ceil(3 / s) && y + k < h; k++) {
        const j = i + k * w;
        if (!wet[j]) break;
        if ((data[j] ?? 0) < FOAM) data[j] = shaded(data[j] ?? 0);
      }
    }
  }
}

function castShadow(g: Ground, cx: number, cy: number, rx: number, ry: number): void {
  const { raster: { w, h, data }, s } = g;
  for (let y = Math.max(0, Math.floor((cy - ry) / s)); y < Math.min(h, (cy + ry) / s); y++) {
    for (let x = Math.max(0, Math.floor((cx - rx) / s)); x < Math.min(w, (cx + rx) / s); x++) {
      const u = ((x + 0.5) * s - cx) / rx;
      const v = ((y + 0.5) * s - cy) / ry;
      if (u * u + v * v < 1) data[y * w + x] = shaded(data[y * w + x] ?? 0);
    }
  }
}

/** `east` and `south` tell whether the rock continues, so that no false gap shows. */
function rockTile(g: Ground, left: number, top: number, east: boolean, south: boolean,
                  seed: number): void {
  const s = g.s;
  const place = (x: number, y: number, rx: number, ry: number, id: number): void => {
    castShadow(g, x + 3, y + ry * 0.5, rx * 1.12, ry * 0.8);
    boulder(g.raster, x / s, y / s, rx / s, ry / s, ROCK, 6, hash(id, 51, seed));
  };
  const j = (id: number, span: number): number => (rand(id, 52, seed) - 0.5) * span;
  const flip = rand(0, 53, seed) < 0.5 ? 1 : -1;
  const x = left + 16;
  place(x - flip * (8 + j(1, 3)), top + 8 + j(2, 3), 8 + j(3, 2), 7 + j(4, 2), 1);
  place(x + flip * (5 + j(5, 4)), top + 13 + j(6, 3), 11.5 + j(7, 3), 11 + j(8, 3), 2);
  place(x - flip * (7 + j(9, 4)), top + 22 + j(10, 3), 8.5 + j(11, 3), 7.5 + j(12, 2), 3);
  place(x + flip * (8 + j(13, 5)), top + 26 + j(14, 2), 5 + j(15, 2), 4 + j(16, 1), 4);
  if (east) place(left + 32 + j(17, 4), top + 15 + j(18, 7), 8 + j(19, 2), 7.5 + j(20, 2), 5);
  if (south) {
    place(left + 9 + j(21, 5), top + 31 + j(22, 3), 8.5 + j(23, 2), 7 + j(24, 2), 6);
    place(left + 23 + j(25, 5), top + 32 + j(26, 3), 8.5 + j(27, 2), 7.5 + j(28, 2), 7);
  }
  // A little moss softens the lit shoulders.
  for (let i = 0; i < 26; i++) {
    const mx = left + 3 + Math.floor(rand(i, 54, seed) * 26);
    const my = top + 2 + Math.floor(rand(i, 55, seed) * 18);
    if (noise(mx / 7, my / 7, seed + 56) < 0.56) continue;
    const c = colorAt(g, mx, my);
    if (c === ROCK + 3 || c === ROCK + 4) dot(g, mx, my, i & 1 ? GRASS : GRASS + 2);
  }
}

function isGrass(c: number): boolean {
  return c >= GRASS && c < EARTH;
}

function tuft(g: Ground, x: number, y: number, seed: number): void {
  if (!isGrass(colorAt(g, x, y))) return;
  const blades = 3 + Math.floor(rand(1, 61, seed) * 3);
  for (let b = 0; b < blades; b++) {
    const tall = 2 + Math.floor(rand(b, 62, seed) * 3);
    const lean = b * 2 < blades - 1 ? -1 : 1;
    const bx = x + b * 2 - blades;
    dot(g, bx, y, GRASS);
    for (let k = 1; k <= tall; k++) {
      dot(g, bx + (k === tall ? lean : 0), y - k, k === tall ? GRASS + 4 : k > 1 ? GRASS + 3 : GRASS);
    }
  }
}

function pebble(g: Ground, x: number, y: number, wide: number): void {
  for (let k = 0; k < wide; k++) {
    dot(g, x + k, y + 1, ROCK + 2);
    dot(g, x + k, y, k === wide - 1 ? ROCK + 3 : ROCK + 4);
  }
}

function reeds(g: Ground, x: number, y: number, seed: number): void {
  const count = 4 + Math.floor(rand(1, 71, seed) * 4);
  for (let i = 0; i < count; i++) {
    const rx = x + i * 2 - count + Math.floor(rand(i, 72, seed) * 2);
    const ry = y + Math.floor(rand(i, 73, seed) * 4);
    const tall = 5 + Math.floor(rand(i, 74, seed) * 5);
    for (let k = 0; k < tall; k++) dot(g, rx, ry - k, k < 2 ? BANK : k < tall - 2 ? GRASS : GRASS + 4);
    if (rand(i, 75, seed) < 0.4) {
      dot(g, rx, ry - tall, BARK + 2);
      dot(g, rx, ry - tall - 1, BARK + 2);
    }
  }
}

function landOrnaments(g: Ground, left: number, top: number, seed: number): void {
  const spot = (id: number, salt: number): number => 3 + Math.floor(rand(id, salt, seed) * 26);
  const tufts = Math.floor(rand(0, 80, seed) * 3.4);
  for (let i = 0; i < tufts; i++) {
    const x = left + spot(i, 81);
    const y = top + spot(i, 82);
    if (shoreAt(g, x, y) > 14) tuft(g, x, y, hash(i, 83, seed));
  }
  if (rand(0, 84, seed) < 0.16) {
    const color = FLOWER + hash(0, 85, seed) % 3;
    const cx = left + spot(0, 86);
    const cy = top + spot(0, 87);
    for (let i = 0; i < 6; i++) {
      const x = cx + Math.floor((rand(i, 88, seed) - 0.5) * 17);
      const y = cy + Math.floor((rand(i, 89, seed) - 0.5) * 11);
      if (!isGrass(colorAt(g, x, y))) continue;
      dot(g, x, y, color);
      dot(g, x, y + 1, GRASS);
    }
  }
  if (rand(0, 90, seed) < 0.2) {
    for (let i = 0; i < 3; i++) {
      const x = left + spot(i, 91);
      const y = top + spot(i, 92);
      if (shoreAt(g, x, y) > 5) pebble(g, x, y, 2 + hash(i, 93, seed) % 2);
    }
  }
}

function waterOrnaments(g: Ground, left: number, top: number, ford: boolean, seed: number): void {
  // Short bowed ripples, brighter in the middle, one tone above the water below.
  const ripples = ford ? 4 : 5;
  for (let i = 0; i < ripples; i++) {
    if (rand(i, 100, seed) < 0.35) continue;
    const x = left + Math.floor(rand(i, 101, seed) * NATIVE);
    const y = top + Math.floor((i + rand(i, 102, seed)) * NATIVE / ripples);
    const span = 5 + Math.floor(rand(i, 103, seed) * 9);
    for (let k = 0; k < span; k++) {
      const py = y + (k === 0 || k === span - 1 ? 1 : 0);
      const c = colorAt(g, x + k, py);
      if (c >= WATER && c < FORD) dot(g, x + k, py, c + 1);
      else if (c === FORD || c === FORD + 1) dot(g, x + k, py, k * 2 > span ? FOAM : FORD + 1);
    }
  }
  if (ford) {
    for (let i = 0; i < 4; i++) {
      const x = left + 3 + Math.floor(rand(i, 110, seed) * 24);
      const y = top + 3 + Math.floor(rand(i, 111, seed) * 25);
      if (!(shoreAt(g, x, y) < -4)) continue;
      const wide = 3 + hash(i, 112, seed) % 3;
      for (let k = -1; k <= wide; k++) dot(g, x + k, y + 2, k < wide - 1 ? FOAM : WATER + 3);
      pebble(g, x, y, wide);
    }
  } else if (rand(0, 113, seed) < 0.4) {
    const x = left + Math.floor(rand(1, 114, seed) * NATIVE);
    const y = top + Math.floor(rand(1, 115, seed) * NATIVE);
    const d = shoreAt(g, x, y);
    if (d < -3 && d > -12) reeds(g, x, y, hash(1, 116, seed));
  }
}

/**
 * Paint a whole map with its top-left corner at (0, 0), covering
 * `rows[0].length * tile` by `rows.length * tile`. Native detail is 32 art pixels
 * per tile. Intended for an offscreen cache at an integral scale; the cost grows
 * with map area. Unknown characters and missing cells are drawn as land.
 */
export function drawTerrain(ctx: CanvasRenderingContext2D, rows: readonly string[],
                            tile: number, seed: number): void {
  const cols = rows[0]?.length ?? 0;
  const lines = rows.length;
  if (!cols || !Number.isFinite(tile) || tile <= 0) return;
  const salt = cleanSeed(seed);

  // Coarsen for tiny tiles and very large maps; ornaments keep their positions.
  let s = 1;
  while (s < 16 && (NATIVE / s > tile * 1.5 || cols * lines * (NATIVE / s) ** 2 > MAX_TEXELS)) s *= 2;
  const n = NATIVE / s;
  const w = cols * n;
  const h = lines * n;

  const water = new Uint8Array(cols * lines);
  const fords = new Uint8Array(cols * lines);
  const rocks = new Uint8Array(cols * lines);
  for (let y = 0; y < lines; y++) {
    for (let x = 0; x < cols; x++) {
      const c = rows[y]?.charAt(x);
      const i = y * cols + x;
      if (c === "~" || c === "=") water[i] = 1;
      if (c === "=") fords[i] = 1;
      if (c === "#") rocks[i] = 1;
    }
  }

  // Coastlines follow the tiles but wander by a few pixels.
  const wet = new Uint8Array(w * h);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const at = occupancy(water, cols, lines, (x + 0.5) / n, (y + 0.5) / n);
      if (at === 0) continue;
      const wander = at === 1 ? 0
        : (noise(x * s / 21, y * s / 21, salt + 11) - 0.5) * 0.2
          + (noise(x * s / 6, y * s / 6, salt + 12) - 0.5) * 0.09;
      if (at + wander > 0.5) wet[y * w + x] = 1;
    }
  }
  const raster = makeRaster(w, h);
  const ground: Ground = { raster, s, wet, coast: coastDistance(wet, w, h) };

  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = y * w + x;
      const d = (ground.coast[i] ?? 0) * s / 3;
      const tx = (x + 0.5) / n;
      const ty = (y + 0.5) / n;
      raster.data[i] = wet[i]
        ? waterColor(x * s, y * s, d, occupancy(fords, cols, lines, tx, ty), salt)
        : landColor(x * s, y * s, d, occupancy(rocks, cols, lines, tx, ty), salt);
    }
  }
  raiseBanks(ground, salt);

  // Flat decoration first, then rocks from back to front.
  for (let y = 0; y < lines; y++) {
    for (let x = 0; x < cols; x++) {
      const i = y * cols + x;
      const own = hash(x, y, salt + 200);
      if (water[i]) waterOrnaments(ground, x * NATIVE, y * NATIVE, fords[i] === 1, own);
      else if (!rocks[i]) landOrnaments(ground, x * NATIVE, y * NATIVE, own);
    }
  }
  for (let y = 0; y < lines; y++) {
    for (let x = 0; x < cols; x++) {
      const i = y * cols + x;
      if (!rocks[i]) continue;
      const east = x + 1 < cols && rocks[i + 1] === 1;
      const south = y + 1 < lines && rocks[i + cols] === 1;
      rockTile(ground, x * NATIVE, y * NATIVE, east, south, hash(x, y, salt + 300));
    }
  }

  ctx.save();
  emit(ctx, raster, 0, 0, cols * tile, lines * tile);
  ctx.restore();
}

/* -------------------------------------------------------------- resources */

function softShadow(r: Raster, cx: number, cy: number, rx: number, ry: number): void {
  for (let y = Math.floor(cy - ry); y <= cy + ry; y++) {
    for (let x = Math.floor(cx - rx); x <= cx + rx; x++) {
      const u = (x + 0.5 - cx) / rx;
      const v = (y + 0.5 - cy) / ry;
      if (u * u + v * v < 1 && peek(r, x, y) === CLEAR) put(r, x, y, SHADOW);
    }
  }
}

function trunk(r: Raster, x: number, top: number, bottom: number): void {
  for (let y = top; y <= bottom; y++) {
    put(r, x - 1, y, BARK + 2);
    put(r, x, y, BARK + 1);
    put(r, x + 1, y, BARK);
  }
  put(r, x - 2, bottom, BARK + 1);
  put(r, x + 2, bottom, BARK);
}

function broadleaf(r: Raster, cx: number, foot: number, scale: number, seed: number): void {
  const j = (i: number): number => (rand(i, 121, seed) - 0.5) * 2 * scale;
  trunk(r, Math.round(cx), Math.round(foot - 9 * scale), foot);
  lobe(r, cx + 1 * scale, foot - 19 * scale, 7.2 * scale, LEAF, hash(1, 122, seed));
  lobe(r, cx - 5.5 * scale + j(1), foot - 14.5 * scale, 6.6 * scale, LEAF, hash(2, 122, seed));
  lobe(r, cx + 6 * scale + j(2), foot - 13.5 * scale, 6.4 * scale, LEAF, hash(3, 122, seed));
  lobe(r, cx + j(3), foot - 11 * scale, 6.2 * scale, LEAF, hash(4, 122, seed));
}

function conifer(r: Raster, cx: number, foot: number, scale: number, seed: number): void {
  const x0 = Math.round(cx);
  const tall = Math.round(26 * scale);
  const skirt = Math.round(4 * scale);
  const tier = Math.max(4, Math.round(6 * scale));
  trunk(r, x0, foot - skirt, foot);
  for (let k = 0; k <= tall - skirt; k++) {
    const y = foot - tall + k;
    const step = k % tier;
    const half = 0.6 + (k - step) * 0.27 + step * 0.62 + (rand(k, 131, seed) - 0.5) * 1.3;
    for (let x = Math.floor(-half); x <= half; x++) {
      const across = x / (half + 1);
      const light = 0.58 - across * 0.42 - (step / tier) * 0.3 + (rand(x, k, seed) - 0.5) * 0.4;
      put(r, x0 + x, y, PINE + clamp(Math.floor(light * 5), 0, 4));
    }
  }
}

function tree(r: Raster, cx: number, foot: number, scale: number, seed: number): void {
  if (rand(0, 141, seed) < 0.38) conifer(r, cx, foot, scale, seed);
  else broadleaf(r, cx, foot, scale, seed);
}

function berries(r: Raster, seed: number): void {
  softShadow(r, 17.5, 25, 14, 5);
  lobe(r, 10, 17, 7, LEAF, hash(1, 151, seed));
  lobe(r, 21.5, 16, 7.4, LEAF, hash(2, 151, seed));
  lobe(r, 15.5, 21, 7.4, LEAF, hash(3, 151, seed));
  for (let i = 0; i < 15; i++) {
    // An even angular spread keeps fruit legible at small sizes.
    const a = (i + rand(i, 152, seed) * 0.7) * 2.39996;
    const q = Math.sqrt((i + 0.6) / 15);
    const x = Math.round(15.5 + Math.cos(a) * q * 11.5);
    const y = Math.round(18.5 + Math.sin(a) * q * 7.5);
    const c = peek(r, x, y);
    if (c < LEAF || c >= BARK) continue;
    put(r, x, y, BERRY + 1);
    put(r, x + 1, y, BERRY);
    put(r, x, y + 1, BERRY);
    put(r, x + 1, y + 1, BERRY);
  }
}

function ore(r: Raster, gold: boolean, seed: number): void {
  const flip = rand(0, 161, seed) < 0.5 ? 1 : -1;
  const j = (i: number): number => (rand(i, 162, seed) - 0.5) * 2;
  const base = gold ? ROCK : STONE;
  softShadow(r, 17.5, 23.5, 14.3, 6.5);
  const stones: ReadonlyArray<readonly [number, number, number, number]> = [
    [-6, 12, 7.5, 7], [4, 12.5, 9.5, 9.5], [-6.5, 21, 7.5, 6.5], [6.5, 22, 7.5, 6], [-0.5, 25.5, 4.5, 3.5],
  ];
  stones.forEach(([x, y, rx, ry], i) => {
    boulder(r, 16 + flip * x + j(i), y + j(i + 9) * 0.6, rx, ry, base, 5, hash(i, 163, seed));
  });
  if (!gold) return;
  // Bright veins: angular nuggets with a lit crown and a dark seat.
  for (let i = 0; i < 9; i++) {
    const a = (i + rand(i, 164, seed) * 0.6) * 2.39996;
    const q = Math.sqrt((i + 0.4) / 9);
    const x = Math.round(16 + Math.cos(a) * q * 10.5);
    const y = Math.round(17 + Math.sin(a) * q * 8.5);
    const c = peek(r, x, y);
    if (c === CLEAR || c === SHADOW) continue;
    const wide = 2 + hash(i, 165, seed) % 3;
    for (let k = 0; k < wide; k++) {
      put(r, x + k, y - 1, k < wide - 1 ? GOLD + 4 : GOLD + 3);
      put(r, x + k, y, k === 0 ? GOLD + 3 : GOLD + 2);
      put(r, x + k, y + 1, k === wide - 1 ? GOLD : GOLD + 1);
    }
  }
}

/**
 * Paint one resource node inside the `size` by `size` square centered on (x, y).
 * Kinds: "wood" (one tree), "forest" (a dense clump that tiles into woodland),
 * "food" (berry bush), "gold" and "stone". Other kinds paint nothing. `seed`
 * alone picks the variant, so a node keeps its look wherever it is drawn.
 */
export function drawResource(ctx: CanvasRenderingContext2D, kind: string, x: number, y: number,
                             size: number, seed: number): void {
  if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(size) || size <= 0) return;
  const own = hash(cleanSeed(seed), 170, 0);
  const r = makeRaster(NATIVE, NATIVE);
  switch (kind) {
    case "wood":
      softShadow(r, 18, 27.5, 12, 4);
      tree(r, 15.5, 29, 1.05, own);
      break;
    case "forest":
      softShadow(r, 16.5, 26, 15.5, 5.5);
      tree(r, 8.5, 23, 0.8, hash(1, 171, own));
      tree(r, 23, 24, 0.84, hash(2, 171, own));
      tree(r, 15 + rand(3, 172, own) * 2, 30, 0.86, hash(3, 171, own));
      break;
    case "food":
      berries(r, own);
      break;
    case "gold":
      ore(r, true, own);
      break;
    case "stone":
      ore(r, false, own);
      break;
    default:
      return;
  }
  ctx.save();
  emit(ctx, r, Math.round(x - size / 2), Math.round(y - size / 2), size, size);
  ctx.restore();
}
