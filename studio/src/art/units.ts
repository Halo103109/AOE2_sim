/**
 * Original hand-pixelled RTS sprites for AOE2_sim Studio.
 *
 * Every sprite is composed once on a small logical pixel grid (string art plus a
 * few pixel primitives), outlined in warm brown, and flattened to rectangles.
 * Drawing replays those rectangles with `fillRect`, snapped to device pixels, so
 * there are no images, no DOM access and no seams at fractional zoom levels.
 *
 * Team colours are palette slots resolved at draw time: one cached sprite serves
 * every player.
 */

// ---------------------------------------------------------------------------
// Palette. One character per colour so that sprites can be typed as strings.
// ---------------------------------------------------------------------------

const PALETTE: Readonly<Record<string, string>> = {
  '#': 'rgba(43,24,12,0.34)', // ground shadow
  o: '#2e1a12', // warm outline
  k: '#1d1210', // openings
  // skin, hair
  s: '#f2c08d', S: '#c98a5c', h: '#6b3f22', H: '#472716',
  // steel
  m: '#eef0e6', M: '#b3b9b6', N: '#737c82',
  // timber
  w: '#c98f50', W: '#96602f', V: '#64391d',
  // leather
  l: '#a5683a', L: '#6f4224',
  // cloth and plaster
  c: '#f6e9c8', C: '#d9bf90', D: '#a98a60',
  // gold
  g: '#ffd766', G: '#c98a2a',
  // stone
  r: '#d9cdb2', R: '#b0a388', Q: '#7f7362',
  // clay roof tiles
  t: '#dd8450', T: '#b45a35', U: '#7e3a26',
  // thatch and straw
  f: '#efcf7c', F: '#cb9d4b', E: '#91692f',
  // chestnut and pale horses
  a: '#b97643', A: '#8d5230', B: '#57301f',
  j: '#ece2cf', J: '#c3b298', K: '#85735f',
  // monk's habit
  b: '#93694a', d: '#6a4731',
  // water foam, foliage, soil
  u: '#d8f1ee', v: '#8fb84f', e: '#587f35', p: '#8a5a35', P: '#6b4327',
  // fire, smoke
  y: '#fff0a0', i: '#ffa833', x: '#dd4b22', z: '#cbbfae',
};

/** Team slots, light to dark. */
const TEAM = '1234';

type RGB = readonly [number, number, number];

const WARM_LIGHT: RGB = [255, 240, 200];
const WARM_DARK: RGB = [44, 16, 26];

function mix(from: RGB, to: RGB, amount: number): string {
  const channel = (i: 0 | 1 | 2): number => Math.round(from[i] + (to[i] - from[i]) * amount);
  return `rgb(${channel(0)},${channel(1)},${channel(2)})`;
}

/** Parses the canonical forms a canvas reports for `fillStyle`. */
function parseColor(value: string): RGB {
  const hex = /^#([0-9a-f]{6})$/i.exec(value)?.[1];
  if (hex !== undefined) {
    const n = parseInt(hex, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  const parts = value.match(/[\d.]+/g)?.map(Number) ?? [];
  return [parts[0] ?? 128, parts[1] ?? 128, parts[2] ?? 128];
}

const CACHE_LIMIT = 256;
const teamCache = new Map<string, readonly string[]>();

/** Lets the canvas itself normalise any CSS colour, then derives four tones. */
function teamTones(ctx: CanvasRenderingContext2D, color: string): readonly string[] {
  const cached = teamCache.get(color);
  if (cached) return cached;
  ctx.fillStyle = '#808080'; // kept when `color` is not a valid colour
  ctx.fillStyle = color;
  const base = parseColor(String(ctx.fillStyle));
  const tones = [
    mix(base, WARM_LIGHT, 0.38), mix(base, WARM_LIGHT, 0.04),
    mix(base, WARM_DARK, 0.3), mix(base, WARM_DARK, 0.55),
  ];
  if (teamCache.size >= CACHE_LIMIT) teamCache.clear();
  teamCache.set(color, tones);
  return tones;
}

// ---------------------------------------------------------------------------
// Pixel grid
// ---------------------------------------------------------------------------

type Point = readonly [number, number];
/** Picks a colour from a position in pixels along and down a surface; '' skips. */
type Texture = (along: number, down: number) => string;
type Paint = string | Texture;

const EMPTY = 0;
const SHADOW = '#'.charCodeAt(0);

function textureOf(paint: Paint): Texture {
  return typeof paint === 'string' ? () => paint : paint;
}

/** Hidden border so that plumes, smoke and weapon tips may overhang the grid. */
const MARGIN = 12;

class Pixels {
  readonly data: Uint8Array;
  private readonly stride: number;

  constructor(readonly width: number, readonly height: number) {
    this.stride = width + MARGIN * 2;
    this.data = new Uint8Array(this.stride * (height + MARGIN * 2));
  }

  /** Array position of a pixel, or -1 outside the margin. */
  index(x: number, y: number): number {
    if (x < -MARGIN || y < -MARGIN || x >= this.width + MARGIN || y >= this.height + MARGIN) return -1;
    return (y + MARGIN) * this.stride + x + MARGIN;
  }

  at(x: number, y: number): number {
    return this.data[this.index(x, y)] ?? EMPTY;
  }

  set(x: number, y: number, color: string): void {
    const index = this.index(Math.floor(x + 1e-6), Math.floor(y + 1e-6));
    if (color !== '' && index >= 0) this.data[index] = color.charCodeAt(0);
  }

  rect(x: number, y: number, w: number, h: number, color: string): void {
    for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) this.set(x + i, y + j, color);
  }

  /** Stamps string art; '.' is transparent and `swap` recolours characters. */
  art(x: number, y: number, rows: readonly string[], swap: Readonly<Record<string, string>> = {}): void {
    rows.forEach((row, j) => {
      for (let i = 0; i < row.length; i++) {
        const c = row.charAt(i);
        if (c !== '.') this.set(x + i, y + j, swap[c] ?? c);
      }
    });
  }

  line(x0: number, y0: number, x1: number, y1: number, color: string, thick = 1): void {
    const steps = Math.max(1, Math.ceil(Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0))));
    for (let n = 0; n <= steps; n++) {
      const x = Math.round(x0 + ((x1 - x0) * n) / steps);
      const y = Math.round(y0 + ((y1 - y0) * n) / steps);
      this.rect(x, y, thick, thick, color);
    }
  }

  oval(cx: number, cy: number, rx: number, ry: number, paint: Paint): void {
    const texture = textureOf(paint);
    for (let y = Math.floor(cy - ry); y <= cy + ry; y++) {
      for (let x = Math.floor(cx - rx); x <= cx + rx; x++) {
        const dx = (x + 0.5 - cx) / rx;
        const dy = (y + 0.5 - cy) / ry;
        if (dx * dx + dy * dy <= 1) this.set(x, y, texture(x - cx, y - cy));
      }
    }
  }

  /** Fills a quad a-b-c-d; the texture runs along a→b and down a→d. */
  quad(a: Point, b: Point, c: Point, d: Point, paint: Paint): void {
    const texture = textureOf(paint);
    const span = (p: Point, q: Point): number => Math.max(Math.abs(p[0] - q[0]), Math.abs(p[1] - q[1]));
    const along = Math.max(span(a, b), span(d, c));
    const down = Math.max(span(a, d), span(b, c));
    const nS = Math.max(1, Math.ceil(along * 2));
    const nT = Math.max(1, Math.ceil(down * 2));
    for (let j = 0; j < nT; j++) {
      const t = (j + 0.5) / nT;
      for (let i = 0; i < nS; i++) {
        const s = (i + 0.5) / nS;
        const x = (a[0] * (1 - s) + b[0] * s) * (1 - t) + (d[0] * (1 - s) + c[0] * s) * t;
        const y = (a[1] * (1 - s) + b[1] * s) * (1 - t) + (d[1] * (1 - s) + c[1] * s) * t;
        this.set(x, y, texture(Math.floor(s * along), Math.floor(t * down)));
      }
    }
  }

  /** Surrounds everything drawn so far with a one pixel outline. */
  outline(color = 'o'): void {
    const source = new Pixels(this.width, this.height);
    source.data.set(this.data);
    const solid = (x: number, y: number): boolean => {
      const c = source.at(x, y);
      return c !== EMPTY && c !== SHADOW;
    };
    for (let y = -MARGIN; y < this.height + MARGIN; y++) {
      for (let x = -MARGIN; x < this.width + MARGIN; x++) {
        if (solid(x, y)) continue;
        if (solid(x - 1, y) || solid(x + 1, y) || solid(x, y - 1) || solid(x, y + 1)) this.set(x, y, color);
      }
    }
  }

  /** Draws a separately outlined piece on top, keeping overlaps readable. */
  part(draw: (p: Pixels) => void): void {
    const layer = new Pixels(this.width, this.height);
    draw(layer);
    layer.outline();
    layer.data.forEach((c, i) => {
      if (c !== EMPTY) this.data[i] = c;
    });
  }

  /** Lays shadow only where nothing has been drawn. */
  shadow(cx: number, cy: number, rx: number, ry: number): void {
    const layer = new Pixels(this.width, this.height);
    layer.oval(cx, cy, rx, ry, '#');
    this.under(layer);
  }

  under(layer: Pixels): void {
    layer.data.forEach((c, i) => {
      if (c !== EMPTY && this.data[i] === EMPTY) this.data[i] = c;
    });
  }
}

// ---------------------------------------------------------------------------
// Animation: a frame is null when idle, otherwise a normalised cycle position.
// ---------------------------------------------------------------------------

type Frame = number | null;

const wave = (f: Frame, offset = 0): number => (f === null ? 0 : Math.sin((f + offset) * Math.PI * 2));

/** 0 → 1 → 0 strike: slow wind-up, quick release. */
function strike(f: Frame): number {
  if (f === null) return 0;
  return f < 0.6 ? f / 0.6 : 1 - (f - 0.6) / 0.4;
}

// ---------------------------------------------------------------------------
// People. 28x32 grid, feet on row 27, facing right.
// ---------------------------------------------------------------------------

const FOOT = 27;

const HEADS = {
  straw: ['..FffF..', '.FffffF.', 'EFffffFE', '.EEEEEE.', '.hSsssS.', '.hsksks.', '.hSssss.', '..SSSS..'],
  leather: ['..lllL..', '.llllLL.', '.lllLLL.', '.LLLLLL.', '.hSsssS.', '.hsksks.', '.LSssss.', '..SSSS..'],
  steel: ['..mmM...', '.mmMMMN.', '.mMMMMN.', '.NNNNNNN', '.MSsNsS.', '.MsksNks', '.NSssNs.', '..NSSS..'],
  plumed: ['.223....', '.2mmMN..', '2mmMMMN.', '3mMMMMN.', '.GgggggG', '.MskMks.', '.NMsMsN.', '..NNNN..'],
  kettle: ['..mmMM..', '.mmMMMN.', 'mMMMMMMN', '.122223.', '.MSsssS.', '.Msksks.', '.NSssss.', '..NNSS..'],
  hood: ['..122...', '.12222..', '.122223.', '.2233333', '.23SssS.', '.23sksk.', '.33Ssss.', '..33SS..'],
  band: ['..hhhH..', '.hhhhhH.', '.hhhhHH.', '.1222223', '.hSsssS.', '3hsksks.', '.3Sssss.', '..SSSS..'],
  tonsure: ['..sssS..', '.ssssss.', '.hssssH.', '.hhhhhH.', '.hSsssS.', '.hsksks.', '.Shhhhs.', '..hhhH..'],
  helm: ['...12...', '..mmM...', '.mmMMMN.', '.mMMMMN.', '.gGgGgGg', '.mkkMkk.', '.MMMMMN.', '..MNNN..'],
} as const satisfies Record<string, readonly string[]>;

type Head = keyof typeof HEADS;

/** Torsos: sleeves at the edges, a shaded team tabard down the middle. */
const BODIES = {
  tunic: ['.c1222C.', 'cc12223C', 'cc12223C', 'sC1223CS', '.LlgglL.', '.C1223D.', '.C2233D.'],
  mail: ['.M1222N.', 'mM12223N', 'mM12223N', 'lM12233L', '.LLggLL.', '.112233.', '.122334.', '..2.33..'],
  plate: ['.mmMMMN.', 'mm1222MN', 'MM12223N', 'lM12233L', '.GgggGG.', '.112233.', '.122334.', '..2.33..'],
  jerkin: ['.l1222L.', 'll12223L', 'cl12223L', 'sl12233S', '.LLggLL.', '.l1223L.', '.L2233L.'],
} as const satisfies Record<string, readonly string[]>;

type Body = keyof typeof BODIES;

interface Outfit {
  readonly head: Head;
  readonly body: Body;
  readonly legs?: string;
  /** Drawn behind the figure, `lift` is the walking bob. */
  readonly back?: (p: Pixels, lift: number) => void;
  /** Drawn over the figure. */
  readonly front?: (p: Pixels, lift: number) => void;
}

function drawLegs(p: Pixels, x: number, f: Frame, color: string): void {
  const leg = (hip: number, offset: number, shade: string): void => {
    const swing = wave(f, offset) * 2.4;
    const raise = f !== null && Math.cos((f + offset) * Math.PI * 2) > 0.35 ? 1 : 0;
    for (let n = 0; n < 4; n++) p.rect(hip + Math.round((swing * n) / 4), FOOT - 6 + n, 2, 1, shade);
    const foot = hip + Math.round(swing);
    p.rect(foot, FOOT - 2 - raise, 3, 2, 'L');
    p.set(foot, FOOT - 2 - raise, 'l');
  };
  leg(x + 4, 0.5, 'V');
  leg(x + 1, 0, color);
}

function person(f: Frame, outfit: Outfit): Pixels {
  const p = new Pixels(28, 32);
  const lift = f === null ? 0 : -Math.round(Math.abs(wave(f)));
  const x = 9;
  if (outfit.back) outfit.back(p, lift);
  p.part((q) => {
    drawLegs(q, x + 1, f, outfit.legs ?? 'W');
    q.art(x, 14 + lift, BODIES[outfit.body]);
  });
  p.part((q) => q.art(x, 6 + lift, HEADS[outfit.head]));
  if (outfit.front) outfit.front(p, lift);
  p.shadow(14, FOOT, 9, 3);
  return p;
}

/** Short team pennant marking an engine from afar. */
function pennant(p: Pixels, x: number, y: number, pole: number, f: Frame): void {
  p.part((q) => {
    q.rect(x, y, 1, pole, 'w');
    banner(q, x + 1, y, 8, 5, f);
  });
}

/** A small fist holding something at x, y. */
function hand(p: Pixels, x: number, y: number): void {
  p.rect(x, y, 2, 2, 's');
  p.set(x + 1, y + 1, 'S');
}

function polar(x: number, y: number, degrees: number, length: number): Point {
  const a = (degrees * Math.PI) / 180;
  return [x + Math.cos(a) * length, y + Math.sin(a) * length];
}

function villager(f: Frame): Pixels {
  return person(f, {
    head: 'straw', body: 'tunic', legs: 'D',
    front: (p, lift) => p.part((q) => {
      const angle = f === null ? -72 : -92 + strike(f) * 82;
      const [hx, hy] = [18, 18 + lift];
      const [tx, ty] = polar(hx, hy, angle, 7);
      q.line(hx, hy, tx, ty, 'w');
      // Axe head sits square to the haft.
      const [bx, by] = polar(tx, ty, angle + 90, 2);
      const [cx, cy] = polar(tx, ty, angle + 180, 2);
      q.line(tx, ty, bx, by, 'M', 2);
      q.line(cx, cy, bx, by, 'm');
      hand(q, hx - 1, hy);
    }),
  });
}

const ROUND_SHIELD = ['..VVV..', '.V121V.', 'V12223V', 'V12m23V', 'V22233V', '.V333V.', '..VVV..'];
const KITE_SHIELD = ['MmmmmN', 'm1gg3N', 'm1gg3N', 'mgggGN', 'm1gg3N', 'm2gG4N', '.m23N.', '..NN..'];

function swordsman(f: Frame, tier: 0 | 1 | 2): Pixels {
  const head = (['leather', 'steel', 'plumed'] as const)[tier];
  const body = (['jerkin', 'mail', 'plate'] as const)[tier];
  return person(f, {
    head, body, legs: tier ? 'N' : 'W',
    front: (p, lift) => {
      p.part((q) => (tier ? q.art(5, 15 + lift, KITE_SHIELD) : q.art(4, 15 + lift, ROUND_SHIELD)));
      p.part((q) => {
        const angle = f === null ? -68 : -88 + strike(f) * 66;
        const [hx, hy] = [18, 18 + lift];
        const [tx, ty] = polar(hx, hy, angle, tier ? 9 : 8);
        const [ex, ey] = polar(hx, hy, angle, 3);
        q.line(hx, hy, tx, ty, 'M', 2);
        q.line(ex, ey, tx, ty, 'm');
        const [ax, ay] = polar(ex, ey, angle - 90, 2);
        const [bx, by] = polar(ex, ey, angle + 90, 2);
        q.line(ax, ay, bx, by, tier ? 'g' : 'W');
        hand(q, hx - 1, hy);
      });
    },
  });
}

function spearman(f: Frame, pike: boolean): Pixels {
  return person(f, {
    head: pike ? 'kettle' : 'leather', body: pike ? 'mail' : 'jerkin',
    front: (p, lift) => {
      if (!pike) p.part((q) => q.art(4, 15 + lift, ROUND_SHIELD));
      p.part((q) => {
        // Upright at rest, levelled and thrust while active.
        const angle = f === null ? -84 : -60;
        const reach = (pike ? 14 : 11) + strike(f) * 2.5;
        const [hx, hy] = [18, 18 + lift];
        const [tx, ty] = polar(hx, hy, angle, reach);
        const [bx, by] = polar(hx, hy, angle + 180, 20 - reach);
        q.line(bx, by, tx, ty, 'w');
        const [nx, ny] = polar(tx, ty, angle, 2);
        const [mx, my] = polar(tx, ty, angle + 180, 1);
        q.line(mx, my, nx, ny, 'm', 2);
        if (pike) {
          const [px, py] = polar(tx, ty, angle + 180, 4);
          q.art(Math.round(px) - 4, Math.round(py), ['1222', '.123', '...2']);
        }
        hand(q, hx - 1, hy);
      });
    },
  });
}

function archer(f: Frame): Pixels {
  return person(f, {
    head: 'hood', body: 'jerkin', legs: 'E',
    back: (p, lift) => p.part((q) => {
      q.art(5, 11 + lift, ['m.c.m', '.c.c.', 'LllL.', '.LllL', '.LlLL', '..LLL']);
    }),
    front: (p, lift) => p.part((q) => {
      const pull = f === null ? 0 : Math.round(Math.min(1, f / 0.6) * 4) * (f < 0.75 ? 1 : 0);
      const y = 18 + lift;
      const nock = 19 - pull;
      q.line(19, y - 7, nock, y, 'c');
      q.line(nock, y, 19, y + 7, 'c');
      q.art(19, y - 8, [
        'Ww..', '.Ww.', '..w.', '..Ww', '...w', '...w', '...w', '..LL', '..LL', '...w', '...w', '..Ww', '..w.', '.Ww.', 'Ww..',
      ]);
      if (f !== null && f < 0.75) {
        q.line(nock, y, nock + 6, y, 'w');
        q.rect(nock + 6, y, 2, 1, 'm');
      }
      hand(q, nock - 1, y);
    }),
  });
}

function crossbowman(f: Frame): Pixels {
  return person(f, {
    head: 'kettle', body: 'mail', legs: 'E',
    back: (p, lift) => p.part((q) => q.art(6, 13 + lift, ['c.c.', 'LlL.', 'LlL.', 'LlL.', 'LLL.'])),
    front: (p, lift) => p.part((q) => {
      const y = 18 + lift - (f !== null && f > 0.6 && f < 0.8 ? 1 : 0);
      const loaded = f === null || f < 0.65;
      q.rect(12, y, 11, 2, 'W');
      q.rect(12, y, 11, 1, 'w');
      q.art(20, y - 5, ['NM..', '.NM.', '..NM', '..NM', '..NM', '..NM', '..NM', '..NM', '..NM', '.NM.', 'NM..']);
      const string = loaded ? 17 : 21;
      q.line(20, y - 4, string, y, 'c');
      q.line(string, y, 20, y + 4, 'c');
      if (loaded) q.rect(18, y, 7, 1, 'm');
      hand(q, 14, y + 1);
    }),
  });
}

function skirmisher(f: Frame, elite: boolean): Pixels {
  return person(f, {
    head: elite ? 'steel' : 'band', body: elite ? 'mail' : 'jerkin',
    back: (p, lift) => p.part((q) => {
      q.line(4, 8 + lift, 11, 20 + lift, 'w');
      q.line(7, 6 + lift, 13, 19 + lift, 'W');
      q.rect(3, 6 + lift, 2, 3, 'm');
      q.rect(6, 4 + lift, 2, 3, 'M');
    }),
    front: (p, lift) => {
      // Tall hide shield, the skirmisher's signature silhouette.
      p.part((q) => q.art(4, 14 + lift, [
        '..11..', '.1222.', '122223', '12cc23', '1cgGc3', '1cGGc3', '12cc23', '122233', '.2233.', '..33..',
      ], elite ? { c: 'm' } : {}));
      p.part((q) => {
        const thrown = f !== null && f > 0.7;
        const draw = f === null ? 0 : Math.min(1, f / 0.6);
        const hx = f === null ? 19 : Math.round(17 + draw * 3);
        const hy = (f === null ? 17 : 11) + lift;
        if (!thrown) {
          const angle = f === null ? -74 : -14;
          const [tx, ty] = polar(hx, hy, angle, f === null ? 11 : 5);
          const [bx, by] = polar(hx, hy, angle + 180, 8);
          q.line(bx, by, tx, ty, 'w');
          const [nx, ny] = polar(tx, ty, angle + 180, 2);
          q.line(nx, ny, tx, ty, 'm', 2);
        }
        if (f !== null) q.line(17, 15 + lift, hx, hy + 1, 'l', 2);
        hand(q, hx - 1, hy);
      });
    },
  });
}

function monk(f: Frame): Pixels {
  const p = new Pixels(28, 32);
  const sway = Math.round(wave(f));
  const lift = f === null ? 0 : -Math.round(Math.abs(wave(f)));
  p.part((q) => {
    q.rect(11 + sway, FOOT - 2, 3, 2, 'L');
    q.rect(15 - sway, FOOT - 2, 3, 2, 'L');
    q.art(8, 14 + lift, [
      '..bb12bd..', '.bbb12bdd.', 'bbbb123bdd', 'bbbb123bdd', '.bbb123dd.', '.ccccccC..',
      '.bbb123dd.', 'bbbb123ddd', 'bbbb123ddd', 'bbbb223ddd', 'bbddggdddd',
    ]);
  });
  p.part((q) => q.art(9, 6 + lift, HEADS.tonsure));
  p.part((q) => {
    // Staff rises and shines through the chant.
    const raise = Math.round(strike(f) * 3) - lift;
    q.line(20, 8 - raise, 20, 26 - raise, 'w');
    q.art(18, 3 - raise + 1, ['.ggg.', 'gG.Gg', 'g.1.g', 'gG.Gg', '.gGg.']);
    q.line(17, 17 + lift, 19, 17 - raise, 'b', 2);
    hand(q, 19, 17 - raise);
  });
  if (f !== null && strike(f) > 0.5) {
    const y = 6 - Math.round(strike(f) * 3) + lift + 1;
    for (const [dx, dy] of [[-5, 0], [5, 0], [-4, -3], [4, -3], [-4, 4], [4, 4]] as const) p.set(20 + dx, y + dy, 'y');
  }
  p.shadow(14, FOOT, 9, 3);
  return p;
}

/** Unknown units: a cloaked soldier carrying a team banner. */
function standardBearer(f: Frame): Pixels {
  return person(f, {
    head: 'leather', body: 'jerkin',
    front: (p, lift) => p.part((q) => {
      q.line(19, 2 + lift, 19, 25 + lift, 'w');
      q.set(19, 1 + lift, 'g');
      banner(q, 20, 3 + lift, 7, 6, f);
      hand(q, 18, 18 + lift);
    }),
  });
}

/** Waving cloth, hung from its left edge. */
function banner(p: Pixels, x: number, y: number, w: number, h: number, f: Frame): void {
  for (let i = 0; i < w; i++) {
    const bend = Math.sin(i * 0.9 - (f ?? 0.1) * Math.PI * 2);
    const drop = Math.round(bend * 0.8 * Math.min(1, i / 2));
    const shade = bend > 0.35 ? '1' : bend < -0.45 ? '3' : '2';
    for (let j = 0; j < h; j++) {
      if (i > w - 3 && Math.abs(j - (h - 1) / 2) < i - w + 3) continue; // swallowtail
      p.set(x + i, y + j + drop, j === h - 1 && shade === '2' ? '3' : shade);
    }
  }
}

// ---------------------------------------------------------------------------
// Riders. 38x38 grid, hooves on row 33, facing right.
// ---------------------------------------------------------------------------

const HOOF = 33;

const HORSE = [
  '..................B.B...',
  '.................BBaA...',
  '................BBaaaA..',
  '...............BBAaakaA.',
  '...............BBaaaaaaa',
  '..............BBAaaAAaaS',
  '..............BBaaaA.AA.',
  '..BaaaaaaaaaaaaaaaA.....',
  '.BaaaaaaaaaaaaaaaaA.....',
  'BBaaaaaaaaaaaaaaaaA.....',
  'B.AaaaaaaaaaaaaaaAA.....',
  'B.AAaaaaaaaaaaaaAAA.....',
  'B.AAAAAAAAAAAAAAAA......',
  '...AAABBBBBBBAAAA.......',
];

/** Caparison laid over the barrel of a war horse. */
const BARDING = [
  '..............12........', '..............1223......', '..1111........1223......', '.12222222222222223......',
  '.12222222222222233......', '.12232222322223233......', '.12232222322223233......', '.122322223222232333.....',
  '.g3g3g3g3g3g3g3g3g......',
];

const PALE_COAT = { a: 'j', A: 'J', B: 'K' } as const;

function horseLegs(p: Pixels, x: number, y: number, f: Frame, colors: readonly [string, string, string]): void {
  const leg = (hip: number, offset: number, color: string): void => {
    const swing = wave(f, offset) * 4;
    const raise = f === null ? 0 : Math.max(0, Math.round(Math.cos((f + offset) * Math.PI * 2) * 2));
    const length = HOOF - y - raise;
    for (let n = 0; n < length; n++) {
      p.rect(hip + Math.round((swing * n) / length), y + n, n < 2 ? 3 : 2, 1, n >= length - 2 ? colors[2] : color);
    }
  };
  leg(x + 5, 0.55, colors[1]);
  leg(x + 15, 0.05, colors[1]);
  leg(x + 2, 0.45, colors[0]);
  leg(x + 13, 0.95, colors[0]);
}

interface Mount {
  readonly head: Head;
  readonly torso: readonly string[];
  readonly pale?: boolean;
  readonly barded?: boolean;
  readonly front: (p: Pixels, x: number, y: number) => void;
}

const RIDER_MAIL = ['.M1222N.', 'mM12223N', 'mM12223N', 'lM12233N', '.LlggLL.', '.N1223N.', '..MMN...', '..MNN...', '..LLL...'];
const RIDER_LIGHT = ['.c1222C.', 'cc12223C', 'cl12223C', 'sl1223LS', '.LlggLL.', '.D1223D.', '..DDL...', '..DLL...', '..LLL...'];

function mounted(f: Frame, mount: Mount): Pixels {
  const p = new Pixels(38, 38);
  const lift = Math.round(wave(f, 0.2) * 1.2);
  const [x, y] = [6, 14 + lift];
  const coat = mount.pale ? PALE_COAT : {};
  p.part((q) => {
    horseLegs(q, x, y + 13, f, mount.pale ? ['j', 'K', 'N'] : ['a', 'B', 'o']);
    q.art(x, y, HORSE, coat);
    if (mount.barded) q.art(x, y + 5, BARDING);
    else {
      q.art(x + 5, y + 6, ['.1222222.', '12222223.', '122222233', '.g3g3g3g.']);
    }
    q.line(x + 15, y + 7, x + 21, y + 5, 'L'); // reins
  });
  p.part((q) => q.art(x + 5, y - 4, mount.torso));
  p.part((q) => q.art(x + 5, y - 12, HEADS[mount.head]));
  mount.front(p, x + 13, y);
  p.shadow(17, HOOF, 15, 3.5);
  return p;
}

function scout(f: Frame): Pixels {
  return mounted(f, {
    head: 'band', torso: RIDER_LIGHT,
    front: (p, x, y) => p.part((q) => {
      q.line(x + 1, y - 13, x - 1, y + 5, 'w');
      q.rect(x + 1, y - 14, 1, 2, 'm');
      banner(q, x + 2, y - 12, 8, 5, f);
      hand(q, x - 1, y);
    }),
  });
}

function knight(f: Frame, elite: boolean): Pixels {
  return mounted(f, {
    head: elite ? 'helm' : 'steel', torso: RIDER_MAIL, pale: elite, barded: true,
    front: (p, x, y) => {
      p.part((q) => {
        // Couched lance, driven forward on the strike.
        const reach = Math.round(strike(f) * 3);
        const rise = f === null ? 11 : 4;
        const run = f === null ? 6 : 12;
        q.line(x - 5 + reach, y + 2 + rise / 3, x + run + reach, y - rise, 'w');
        q.line(x + run - 1 + reach, y - rise, x + run + 1 + reach, y - rise - 1, 'm', 2);
        q.rect(x - 1 + reach, y - 1, 2, 3, 'g');
      });
      p.part((q) => q.art(x - 10, y - 2, KITE_SHIELD));
    },
  });
}

function horseArcher(f: Frame): Pixels {
  return mounted(f, {
    head: 'hood', torso: RIDER_LIGHT,
    front: (p, x, y) => p.part((q) => {
      const pull = f !== null && f < 0.7 ? Math.round(f * 5) : 0;
      q.line(x + 1, y - 7, x - pull, y - 1, 'c');
      q.line(x - pull, y - 1, x + 1, y + 5, 'c');
      q.art(x + 1, y - 7, ['Ww.', '.w.', '.Ww', '..w', '..w', '..L', '..L', '..w', '..w', '.Ww', '.w.', 'Ww.']);
      if (f !== null && f < 0.7) q.line(x - pull, y - 1, x + 6 - pull, y - 1, 'm');
      hand(q, x - 1 - pull, y - 1);
    }),
  });
}

// ---------------------------------------------------------------------------
// Ships. 46x44 grid, waterline on row 36, bow to the right.
// ---------------------------------------------------------------------------

const WATERLINE = 36;

interface Hull {
  readonly from: number;
  readonly to: number;
  readonly deck: number;
  readonly stern: number;
  readonly bow: number;
}

/** Height of the near gunwale at column x. */
function gunwale(hull: Hull, x: number): number {
  const t = (x - hull.from) / (hull.to - hull.from);
  return Math.round(hull.deck - hull.stern * Math.pow(1 - t, 4) - hull.bow * Math.pow(t, 4));
}

function drawHull(p: Pixels, hull: Hull): void {
  const span = hull.to - hull.from;
  for (let x = hull.from; x <= hull.to; x++) {
    const t = (x - hull.from) / span;
    const top = gunwale(hull, x);
    const belly = Math.pow(Math.abs(t * 2 - 1), 3);
    const keel = Math.round(WATERLINE + 2 - belly * (t > 0.5 ? 8 : 5));
    const depth = Math.round(6 * Math.sqrt(Math.max(0, 1 - Math.pow(t * 2 - 1, 2))));
    for (let y = top - depth; y < top; y++) p.set(x, y, y === top - depth ? 'V' : (x + y) % 5 === 0 ? 'W' : 'w');
    for (let y = top; y <= Math.max(top + 1, keel); y++) {
      const row = y - top;
      const plank = row % 3 === 0 ? 'V' : t > 0.72 ? 'W' : row > 4 ? 'V' : 'W';
      p.set(x, y, row === 0 ? 'w' : row === 1 ? '1' : row === 2 ? (t > 0.7 ? '3' : '2') : plank);
    }
  }
}

function drawFoam(p: Pixels, hull: Hull, f: Frame): void {
  const drift = f === null ? 0 : Math.floor(f * 8);
  const layer = new Pixels(p.width, p.height);
  layer.oval((hull.from + hull.to) / 2, WATERLINE + 1, (hull.to - hull.from) / 2 + 2, 4, '#');
  for (let x = hull.from - 1; x <= hull.to; x++) {
    const phase = (x + drift) % 8;
    if (phase < 5) layer.set(x, WATERLINE + (phase < 2 ? 3 : 2), 'u');
  }
  if (f !== null) {
    layer.rect(hull.to - 3, WATERLINE, 5, 1, 'u');
    layer.rect(hull.to - 1, WATERLINE - 1, 2, 1, 'u');
    layer.rect(hull.from - 3, WATERLINE + 1, 4, 1, 'u');
  }
  p.under(layer);
}

interface Rig {
  readonly x: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
  readonly cloth?: 'team' | 'striped' | 'plain';
}

/** Mast with a billowing square sail. */
function drawSail(p: Pixels, rig: Rig, f: Frame): void {
  p.part((q) => {
    q.rect(rig.x, rig.top - 3, 2, rig.height + 11, 'W');
    q.rect(rig.x, rig.top - 3, 1, rig.height + 11, 'w');
  });
  p.part((q) => {
    const left = rig.x - Math.floor(rig.width / 2) + 1;
    for (let j = 0; j < rig.height; j++) {
      const v = j / (rig.height - 1);
      const belly = Math.round(Math.sin(v * Math.PI) * (3 + wave(f) * 0.6));
      for (let i = 0; i < rig.width; i++) {
        const u = i / rig.width;
        const tone = u + v * 0.25 < 0.3 ? 0 : u + v * 0.3 < 0.8 ? 1 : 2;
        const band = rig.cloth === 'striped' ? Math.floor(i / 3) % 2 === 0 : j > rig.height * 0.35 && j < rig.height * 0.68;
        const team = rig.cloth === 'team' || rig.cloth === undefined ? !(j === 1 || j === rig.height - 2) : band;
        q.set(left + i + belly, rig.top + j + Math.round(u * 2), (team ? '123' : 'cCD').charAt(tone));
      }
    }
    q.line(left - 1, rig.top - 1, left + rig.width, rig.top + 1, 'V');
  });
  p.part((q) => banner(q, rig.x + 1, rig.top - 6, 6, 3, f));
}

function drawOars(p: Pixels, hull: Hull, f: Frame): void {
  const reach = Math.round(wave(f) * 2);
  p.part((q) => {
    for (let x = hull.from + 8; x < hull.to - 8; x += 5) {
      const y = gunwale(hull, x) + 4;
      q.line(x, y, x - 3 + reach, WATERLINE + 3, 'w');
      q.rect(x - 4 + reach, WATERLINE + 3, 2, 2, 'c');
    }
  });
}

function flames(p: Pixels, x: number, y: number, f: Frame, big: boolean): void {
  const flick = f === null ? 0 : Math.floor(f * 4) % 2;
  p.art(x, y - (big ? 8 : 5), big
    ? [
      ['...x....', '..xi..x.', '..xix.ix', '.xiiixix', '.xiyiiix', 'xiyyyiix', 'xiyyyyix', '.xiyyix.'],
      ['....x...', '.x..ix..', '.ixxiix.', 'xiiiyix.', 'xiyyyiix', 'xiyyyyix', 'xiyyyyix', '.xiyyix.'],
    ][flick] ?? []
    : [['..x.', '.xix', 'xiyi', 'xyyx', '.ii.'], ['.x..', 'xix.', 'iyix', 'xyyi', '.ii.']][flick] ?? []);
}

function ship(f: Frame, hull: Hull, fittings: (p: Pixels) => void, after?: (p: Pixels) => void): Pixels {
  const p = new Pixels(46, 44);
  p.part((q) => drawHull(q, hull));
  fittings(p);
  if (after) after(p);
  drawFoam(p, hull, f);
  return p;
}

const crate = (p: Pixels, x: number, y: number): void => p.art(x, y, ['wwwwV', 'wWWWV', 'wWwWV', 'VVVVV']);
const barrel = (p: Pixels, x: number, y: number): void => p.art(x, y, ['.ww.', 'NMMN', 'wwWV', 'NMNN', '.WV.']);

function fishingShip(f: Frame): Pixels {
  return ship(f, { from: 9, to: 37, deck: 28, stern: 3, bow: 5 }, (p) => {
    drawSail(p, { x: 26, top: 11, width: 10, height: 11, cloth: 'striped' }, f);
    p.part((q) => {
      // Fisher with a net over the side.
      q.art(12, 13, HEADS.straw);
      q.art(12, 21, BODIES.tunic.slice(0, 5));
    });
    p.part((q) => {
      const dip = Math.round(strike(f) * 3);
      q.line(13, 24, 6, 20 + dip, 'w');
      for (let j = 0; j < 9; j++) for (let i = 0; i < 6; i++) if ((i + j) % 2 === 0) q.set(3 + i, 22 + dip + j, 'C');
    });
  });
}

function transportShip(f: Frame): Pixels {
  return ship(f, { from: 3, to: 42, deck: 27, stern: 6, bow: 6 }, (p) => {
    p.part((q) => {
      for (const x of [9, 13, 30, 34]) q.art(x, 19, ['.mM.', 'mMMN', '.sS.', '1223', '1223', '2233']);
    });
    drawSail(p, { x: 22, top: 8, width: 14, height: 11, cloth: 'plain' }, f);
  });
}

function tradeShip(f: Frame): Pixels {
  return ship(f, { from: 4, to: 41, deck: 27, stern: 7, bow: 6 }, (p) => {
    drawSail(p, { x: 23, top: 8, width: 15, height: 13, cloth: 'striped' }, f);
    p.part((q) => { crate(q, 9, 21); crate(q, 13, 23); });
    p.part((q) => { barrel(q, 32, 21); q.art(28, 23, ['.gg.', 'gGgG', 'GgGG']); });
  });
}

function galley(f: Frame, war: boolean): Pixels {
  const hull: Hull = { from: 2, to: 42, deck: 28, stern: war ? 9 : 7, bow: war ? 5 : 8 };
  return ship(f, hull, (p) => {
    drawSail(p, { x: war ? 26 : 22, top: 8, width: war ? 16 : 15, height: 14 }, f);
    if (war) {
      // Fighting castle at the stern and a bronze ram.
      p.part((q) => {
        q.rect(5, 17, 9, 7, 'W');
        q.rect(5, 17, 9, 1, 'w');
        q.rect(5, 20, 9, 2, '2');
        for (let x = 5; x < 14; x += 3) q.rect(x, 15, 2, 2, 'w');
      });
      p.part((q) => q.art(39, 30, ['gG...', 'ggggG', 'GGG..']));
    }
  }, (p) => {
    drawOars(p, hull, f);
    if (war) p.part((q) => { for (let x = 13; x < 36; x += 6) q.art(x, 28, ['.mm.', 'm12M', 'm23N', '.NN.']); });
  });
}

function fireShip(f: Frame, heavy: boolean): Pixels {
  const hull: Hull = { from: 3, to: 38, deck: 28, stern: 7, bow: 3 };
  return ship(f, hull, (p) => {
    if (heavy) drawSail(p, { x: 15, top: 10, width: 13, height: 12 }, f);
    p.part((q) => {
      // Bronze siphon over a glowing brazier.
      q.rect(24, 20, 7, 6, 'N');
      q.rect(24, 20, 7, 1, 'M');
      q.rect(25, 23, 2, 2, 'i');
      q.rect(28, 23, 2, 2, 'x');
      q.line(30, 21, 37, 19, 'G', 3);
      q.line(30, 21, 37, 19, 'g');
    });
    if (!heavy) p.part((q) => {
      q.rect(9, 13, 1, 12, 'w');
      banner(q, 10, 13, 9, 6, f);
      barrel(q, 16, 22);
    });
    if (f !== null) flames(p, 38, 24, f, true);
    else flames(p, 39, 21, f, false);
    flames(p, 26, 19, f, false);
  }, (p) => drawOars(p, hull, f));
}

function cannonGalleon(f: Frame): Pixels {
  return ship(f, { from: 2, to: 42, deck: 27, stern: 11, bow: 7 }, (p) => {
    drawSail(p, { x: 13, top: 9, width: 11, height: 11 }, f);
    drawSail(p, { x: 28, top: 7, width: 13, height: 13 }, f);
  }, (p) => {
    p.part((q) => {
      for (const x of [12, 19, 26, 33]) { q.rect(x, 30, 3, 3, 'N'); q.rect(x + 1, 31, 1, 1, 'k'); }
    });
    if (f !== null && f > 0.55 && f < 0.85) p.part((q) => { q.oval(35, 32, 4, 3, 'z'); q.oval(34, 32, 2, 2, 'y'); });
  });
}

function demolitionShip(f: Frame): Pixels {
  return ship(f, { from: 6, to: 40, deck: 28, stern: 4, bow: 4 }, (p) => {
    p.part((q) => { q.rect(11, 12, 1, 14, 'w'); banner(q, 12, 12, 9, 6, f); });
    p.part((q) => { for (const x of [17, 22, 27]) barrel(q, x, 22); barrel(q, 20, 18); barrel(q, 25, 18); });
    flames(p, 24, 18, f, false);
  });
}

// ---------------------------------------------------------------------------
// Siege engines and carts. 42x36 grid, wheels on row 31.
// ---------------------------------------------------------------------------

const AXLE = 31;

function wheel(p: Pixels, x: number, f: Frame, r = 4): void {
  p.part((q) => {
    const cy = AXLE - r;
    q.oval(x, cy, r, r, 'W');
    q.oval(x, cy, r - 1, r - 1, 'V');
    for (let n = 0; n < 4; n++) {
      const [dx, dy] = polar(0, 0, (f ?? 0) * 90 + n * 90, r - 1.4);
      q.line(x - 0.5, cy - 0.5, x - 0.5 + dx, cy - 0.5 + dy, 'w');
    }
    q.rect(x - 1, cy - 1, 2, 2, 'M');
  });
}

function engine(draw: (p: Pixels) => void, reach = 18): Pixels {
  const p = new Pixels(42, 38);
  draw(p);
  p.shadow(20, AXLE, reach, 4);
  return p;
}

function ram(f: Frame): Pixels {
  return engine((p) => {
    p.part((q) => {
      const push = Math.round(strike(f) * 5) - 2;
      q.rect(24 + push, 21, 12, 4, 'W');
      q.rect(24 + push, 21, 12, 1, 'w');
      q.art(34 + push, 20, ['NMM.', 'NMmM', 'NMMM', 'NMMM', 'NNM.', 'NNN.']);
    });
    p.part((q) => {
      q.quad([5, 17], [30, 17], [30, 27], [5, 27], (s) => (s % 4 === 0 ? 'V' : 'W'));
      // Hide-covered pitched roof with a team cloth down the ridge.
      q.quad([10, 6], [30, 6], [34, 19], [3, 19], (s, t) => (t > 11 ? 'L' : (s + (t >> 2) * 3) % 7 === 0 ? 'L' : t < 4 ? 'w' : 'l'));
      q.quad([16, 6], [23, 6], [25, 19], [14, 19], (s, t) => (t > 11 ? 'g' : s < 3 ? '1' : s < 8 ? '2' : '3'));
      q.rect(9, 5, 22, 2, 'V');
    });
    for (const x of [9, 19, 29]) wheel(p, x, f);
  });
}

function mangonel(f: Frame, heavy: boolean): Pixels {
  return engine((p) => {
    p.part((q) => {
      q.quad([8, 19], [32, 19], [36, 25], [4, 25], (s) => (s % 6 === 0 ? 'V' : 'w'));
      q.rect(4, 25, 33, 3, 'W');
      q.rect(4, 27, 33, 1, 'V');
    });
    const swing = f === null ? -150 : f < 0.6 ? -165 : f < 0.75 ? -80 : -80 - (f - 0.75) * 340;
    p.part((q) => {
      q.line(15, 23, 25, 9, 'W', 3);
      q.line(33, 23, 26, 9, 'V', 2);
      q.rect(22, 8, 7, 3, 'l');
    });
    p.part((q) => {
      const [x, y] = polar(20, 22, swing, 17);
      q.line(20, 22, x, y, 'w', 2);
      q.oval(x + 1, y, 3.4, 2.6, 'V');
      if (f === null || f < 0.65) q.oval(x + 1, y - 1.5, 2.6, 2.4, (s) => (s < 0 ? 'r' : 'Q'));
      q.rect(18, 20, 5, 4, heavy ? 'M' : 'l');
    });
    p.part((q) => q.art(23, 19, ['1111111', '1222223', '.12223.', '..123..']));
    pennant(p, 28, 1, 8, f);
    for (const x of [9, 31]) wheel(p, x, f, heavy ? 5 : 4);
  });
}

function scorpion(f: Frame): Pixels {
  return engine((p) => {
    p.part((q) => { q.line(18, 21, 11, 28, 'W', 2); q.line(20, 21, 29, 28, 'V', 2); });
    p.part((q) => {
      const loose = f !== null && f > 0.65;
      q.line(8, 21, 30, 15, 'W', 3);
      q.line(8, 21, 30, 15, 'w');
      q.art(25, 7, ['.NM..', '..NM.', '..wW.', '...wW', '...wW', '...wW', '...wW', '...wW', '...wW', '..wW.', '..wW.', '..NM.', '.NM..']);
      q.line(26, 8, loose ? 28 : 17, loose ? 14 : 18, 'c');
      q.line(26, 19, loose ? 28 : 17, loose ? 16 : 18, 'c');
      if (!loose) { q.line(17, 17, 35, 12, 'm'); q.rect(34, 11, 3, 2, 'm'); }
    });
    p.part((q) => q.art(12, 19, ['11111', '12223', '12223', '.123.', '..2..']));
    pennant(p, 9, 6, 15, f);
    for (const x of [10, 29]) wheel(p, x, f);
  });
}

function trebuchet(f: Frame): Pixels {
  const p = new Pixels(42, 48);
  p.part((q) => { q.rect(5, 38, 32, 3, 'W'); q.rect(5, 38, 32, 1, 'w'); q.rect(9, 41, 28, 2, 'V'); });
  p.part((q) => {
    q.line(9, 38, 20, 14, 'w', 3);
    q.line(32, 38, 22, 14, 'W', 3);
    q.line(14, 30, 28, 30, 'V', 2);
  });
  p.part((q) => {
    const angle = f === null ? 140 : f < 0.55 ? 140 : f < 0.75 ? 140 + ((f - 0.55) / 0.2) * 120 : 260 - ((f - 0.75) / 0.25) * 120;
    const [x, y] = polar(21, 15, angle, 21);
    const [bx, by] = polar(21, 15, angle + 180, 8);
    q.line(bx, by, x, y, 'w', 2);
    q.rect(bx - 4, by, 9, 7, 'Q');
    q.rect(bx - 4, by, 9, 2, 'R');
    q.rect(bx - 4, by + 3, 9, 2, '2');
    q.oval(x + 1, y + 2, 2.5, 2.5, 'r');
  });
  p.part((q) => { q.rect(20, 5, 1, 10, 'w'); banner(q, 21, 4, 9, 5, f); });
  p.shadow(21, 42, 19, 4);
  return p;
}

function bombard(f: Frame): Pixels {
  return engine((p) => {
    const kick = f !== null && f > 0.6 && f < 0.85 ? -2 : 0;
    p.part((q) => { q.line(4, 28, 20, 22, 'W', 3); q.line(4, 28, 20, 22, 'w'); });
    p.part((q) => {
      q.line(12 + kick, 21, 32 + kick, 13, 'N', 6);
      q.line(12 + kick, 21, 32 + kick, 13, 'M', 2);
      q.rect(18 + kick, 17, 2, 8, 'g');
      q.rect(26 + kick, 14, 2, 8, 'g');
      q.rect(35 + kick, 13, 2, 6, 'k');
    });
    if (kick) p.part((q) => { q.oval(37, 14, 3.5, 3.5, 'z'); q.oval(36, 15, 2, 2, 'y'); });
    pennant(p, 7, 10, 17, f);
    wheel(p, 20, f, 5);
  });
}

function siegeTower(f: Frame): Pixels {
  const p = new Pixels(42, 58);
  const ground = 51;
  p.part((q) => {
    q.quad([9, 14], [23, 17], [24, 48], [7, 45], (s, t) => (t % 8 === 0 ? 'V' : s % 4 === 0 ? 'W' : 'w'));
    q.quad([23, 17], [33, 13], [35, 44], [24, 48], (s, t) => (t % 8 === 0 || s % 4 === 0 ? 'V' : 'W'));
    q.quad([9, 14], [19, 10], [33, 13], [23, 17], 'w');
    q.quad([11, 20], [21, 22], [21, 37], [11, 35], (s, t) => (t > 12 ? 'g' : s < 3 ? '1' : s < 8 ? '2' : '3'));
    q.rect(26, 23, 5, 6, 'k');
  });
  p.part((q) => { q.rect(20, 2, 1, 10, 'w'); banner(q, 21, 2, 8, 5, f); });
  for (const [x, y] of [[11, 46], [22, 49], [32, 45]] as const) p.part((q) => { q.oval(x, y, 3.5, 3.5, 'W'); q.oval(x, y, 2, 2, 'V'); });
  p.shadow(21, ground - 2, 17, 5);
  return p;
}

function tradeCart(f: Frame): Pixels {
  const p = new Pixels(46, 38);
  const lift = Math.round(wave(f, 0.2) * 0.8);
  p.part((q) => {
    horseLegs(q, 23, 26 + lift, f, ['a', 'B', 'o']);
    // Short-coupled draught pony: barrel trimmed from the war horse.
    q.art(20, 13 + lift, HORSE.map((row) => `..${row.slice(5)}`));
    q.art(26, 19 + lift, ['1222', '1223', '1223', '2233']);
  });
  p.part((q) => { q.line(18, 25, 32, 23 + lift, 'w'); });
  p.part((q) => {
    q.quad([2, 21], [23, 21], [22, 28], [4, 28], (s, t) => (t === 0 ? 'w' : s % 5 === 0 ? 'V' : 'W'));
    // Canvas tilt with team stripes.
    for (let x = 3; x <= 22; x++) {
      const t = (x - 3) / 19;
      const top = Math.round(20 - 11 * Math.pow(Math.sin(Math.PI * (0.12 + t * 0.76)), 0.6));
      const stripe = Math.floor((x - 3) / 4) % 2 === 1;
      for (let y = top; y < 21; y++) q.set(x, y, (stripe ? '123' : 'cCD').charAt(y < top + 3 ? 0 : y < 17 ? 1 : 2));
    }
  });
  p.part((q) => { q.art(17, 17, ['.gg.', 'gGgG', 'GgGG', 'GGGG']); });
  wheel(p, 13, f, 5);
  p.shadow(22, AXLE + 1, 20, 4);
  return p;
}

// ---------------------------------------------------------------------------
// Buildings. 2:1 isometric volumes lit from the left: u runs right-down,
// v runs left-down, z is up. The origin is the centre of the footprint.
// ---------------------------------------------------------------------------

const stone: Texture = (s, t) => ((t % 4 === 3) || (s + (Math.floor(t / 4) % 2) * 4) % 8 === 0 ? 'R' : 'r');
const stoneDark: Texture = (s, t) => ((t % 4 === 3) || (s + (Math.floor(t / 4) % 2) * 4) % 8 === 0 ? 'Q' : 'R');
const plaster: Texture = (s, t) => (s % 8 === 0 || t === 0 || t % 9 === 8 ? 'W' : 'c');
const plasterDark: Texture = (s, t) => (s % 8 === 0 || t === 0 || t % 9 === 8 ? 'V' : 'C');
const planks: Texture = (s) => (s % 4 === 0 ? 'W' : 'w');
const planksDark: Texture = (s) => (s % 4 === 0 ? 'V' : 'W');
const tiles: Texture = (s, t) => (t % 3 === 2 ? 'T' : (s + Math.floor(t / 3) * 2) % 4 === 0 ? 'T' : 't');
const tilesDark: Texture = (s, t) => (t % 3 === 2 ? 'U' : (s + Math.floor(t / 3) * 2) % 4 === 0 ? 'U' : 'T');
const thatch: Texture = (s, t) => (t % 5 === 4 ? 'E' : (s * 3 + t) % 5 === 0 ? 'F' : 'f');
const thatchDark: Texture = (s, t) => (t % 5 === 4 ? 'E' : (s * 3 + t) % 5 === 0 ? 'E' : 'F');
const teamCloth: Texture = (s, t) => (t % 4 === 3 ? '3' : (s + t) % 7 === 0 ? '1' : '2');
const teamClothDark: Texture = (_s, t) => (t % 4 === 3 ? '4' : '3');
const soil: Texture = (s, t) => ((s * 5 + t * 3) % 11 === 0 ? 'P' : 'p');

interface Material {
  readonly left: Paint;
  readonly right: Paint;
}

const STONE: Material = { left: stone, right: stoneDark };
const PLASTER: Material = { left: plaster, right: plasterDark };
const PLANKS: Material = { left: planks, right: planksDark };
const TILES: Material = { left: tiles, right: tilesDark };
const THATCH: Material = { left: thatch, right: thatchDark };
const TEAM_ROOF: Material = { left: teamCloth, right: teamClothDark };

class Site {
  readonly p: Pixels;

  /** Pixels per unit of height; tall forms shrink less than their plan. */
  readonly rise: number;

  constructor(width: number, height: number, readonly cx: number, readonly cy: number, readonly plan = 1) {
    this.p = new Pixels(width, height);
    this.rise = (1 + plan) / 2;
  }

  at(u: number, v: number, z: number): Point {
    return [this.cx + (u - v) * this.plan, this.cy + ((u + v) / 2) * this.plan - z * this.rise];
  }

  /** The same site drawing on to another layer. */
  on(layer: Pixels): Site {
    const site = Object.create(this) as Site;
    Object.defineProperty(site, 'p', { value: layer });
    return site;
  }

  part(draw: (site: Site) => void): void {
    this.p.part((q) => draw(this.on(q)));
  }

  box(u0: number, v0: number, u1: number, v1: number, z0: number, z1: number, m: Material, top: Paint = 'r'): void {
    const { p } = this;
    p.quad(this.at(u0, v0, z1), this.at(u1, v0, z1), this.at(u1, v1, z1), this.at(u0, v1, z1), top);
    p.quad(this.at(u0, v1, z1), this.at(u1, v1, z1), this.at(u1, v1, z0), this.at(u0, v1, z0), m.left);
    p.quad(this.at(u1, v1, z1), this.at(u1, v0, z1), this.at(u1, v0, z0), this.at(u1, v1, z0), m.right);
  }

  /** Gabled roof with its ridge along u; the gable faces right. */
  gable(u0: number, v0: number, u1: number, v1: number, z: number, rise: number, roof: Material, wall: Paint): void {
    const vm = (v0 + v1) / 2;
    const { p } = this;
    p.quad(this.at(u1 - 1, v1 - 1, z), this.at(u1 - 1, v0 + 1, z), this.at(u1 - 1, vm, z + rise - 1), this.at(u1 - 1, vm, z + rise - 1), wall);
    p.quad(this.at(u0, vm, z + rise), this.at(u1, vm, z + rise), this.at(u1, v1, z - 1), this.at(u0, v1, z - 1), roof.left);
    // Bargeboards catch the light along the gable.
    this.beam([u1, vm, z + rise], [u1, v0, z - 1], 'W');
    this.beam([u1, vm, z + rise], [u1, v1, z - 1], 'V');
    this.beam([u0, vm, z + rise], [u1, vm, z + rise], 'W');
  }

  /** Four-sided roof rising to a point. */
  pyramid(u0: number, v0: number, u1: number, v1: number, z: number, rise: number, roof: Material): void {
    const apex = this.at((u0 + u1) / 2, (v0 + v1) / 2, z + rise);
    this.p.quad(apex, apex, this.at(u1, v0, z), this.at(u0, v0, z), roof.right);
    this.p.quad(apex, apex, this.at(u0, v1, z), this.at(u0, v0, z), roof.left);
    this.p.quad(apex, apex, this.at(u1, v0, z), this.at(u1, v1, z), roof.right);
    this.p.quad(apex, apex, this.at(u1, v1, z), this.at(u0, v1, z), roof.left);
  }

  beam(a: readonly [number, number, number], b: readonly [number, number, number], color: string): void {
    const [x0, y0] = this.at(...a);
    const [x1, y1] = this.at(...b);
    this.p.line(Math.floor(x0), Math.floor(y0), Math.floor(x1), Math.floor(y1), color);
  }

  /** Merlons along the two near edges of a flat top. */
  battlements(u0: number, v0: number, u1: number, v1: number, z: number): void {
    const top = z + 3 / this.rise;
    const merlon = (s: number): boolean => s % 5 < 3;
    this.p.quad(this.at(u0, v0, top), this.at(u0, v1, top), this.at(u0, v1, z), this.at(u0, v0, z), (s) => (merlon(s) ? 'R' : ''));
    this.p.quad(this.at(u0, v0, top), this.at(u1, v0, top), this.at(u1, v0, z), this.at(u0, v0, z), (s) => (merlon(s) ? 'Q' : ''));
    this.p.quad(this.at(u0, v1, top), this.at(u1, v1, top), this.at(u1, v1, z), this.at(u0, v1, z), (s, t) => (merlon(s) ? (t ? 'r' : 'c') : ''));
    this.p.quad(this.at(u1, v1, top), this.at(u1, v0, top), this.at(u1, v0, z), this.at(u1, v1, z), (s, t) => (merlon(s) ? (t ? 'R' : 'r') : ''));
  }

  /** Arched opening on the left (v1) face, centred on u. */
  doorLeft(u: number, v1: number, width: number, height: number, fill: Paint = 'k', z = 0): void {
    this.p.quad(this.at(u - width / 2, v1, z + height), this.at(u + width / 2, v1, z + height),
      this.at(u + width / 2, v1, z), this.at(u - width / 2, v1, z), this.arch(width, fill));
  }

  /** Arched opening on the right (u1) face, centred on v. */
  doorRight(u1: number, v: number, width: number, height: number, fill: Paint = 'k', z = 0): void {
    this.p.quad(this.at(u1, v + width / 2, z + height), this.at(u1, v - width / 2, z + height),
      this.at(u1, v - width / 2, z), this.at(u1, v + width / 2, z), this.arch(width, fill));
  }

  private arch(width: number, fill: Paint): Texture {
    const texture = textureOf(fill);
    const last = Math.floor(width * this.plan) - 1;
    return (s, t) => (t === 0 && last > 1 && (s === 0 || s >= last) ? '' : s === 0 && last > 2 ? 'V' : texture(s, t));
  }

  /** Long heraldic cloth on the left face. */
  drapeLeft(u: number, v1: number, z: number, width: number, length: number): void {
    this.p.quad(this.at(u, v1, z), this.at(u + width, v1, z), this.at(u + width, v1, z - length), this.at(u, v1, z - length),
      (s, t) => (t === 0 || t >= length * this.rise - 1 ? 'g' : s === 0 ? '1' : s >= width * this.plan - 1 ? '3' : '2'));
  }

  drapeRight(u1: number, v: number, z: number, width: number, length: number): void {
    this.p.quad(this.at(u1, v, z), this.at(u1, v - width, z), this.at(u1, v - width, z - length), this.at(u1, v, z - length),
      (s, t) => (t === 0 || t >= length * this.rise - 1 ? 'G' : s === 0 ? '2' : s >= width * this.plan - 1 ? '4' : '3'));
  }

  flag(u: number, v: number, z: number, f: Frame, w = 9, h = 6, pole = 10): void {
    const [x, y] = this.at(u, v, z);
    this.p.part((q) => {
      q.rect(x, y - pole, 1, pole, 'w');
      q.set(x, y - pole - 1, 'g');
      banner(q, Math.floor(x) + 1, Math.floor(y) - pole, w, h, f);
    });
  }

  smoke(u: number, v: number, z: number, f: Frame): void {
    if (f === null) return;
    const [x, y] = this.at(u, v, z);
    for (let n = 0; n < 3; n++) {
      const age = (f + n / 3) % 1;
      this.p.oval(x + 1 + age * 4, y - 2 - age * 9, 1 + age * 1.6, 1 + age * 1.4, 'z');
    }
  }

  /** Cast shadow, thrown to the right of a footprint of half-width r. */
  ground(r: number): void {
    const layer = new Pixels(this.p.width, this.p.height);
    layer.quad(this.at(-r, -r - 2, 0), this.at(r + 3, -r - 5, 0), this.at(r + 4, r + 1, 0), this.at(-r, r + 2, 0), '#');
    this.p.under(layer);
  }
}

type Building = (f: Frame) => Site;

function site(draw: (s: Site) => void, radius: number, height = 60): Site {
  // Large plans are drawn at a reduced scale so that every sprite fills its grid.
  const wide = radius > 17;
  const s = new Site(wide ? 72 : 68, height, wide ? 34 : 31, height - 20, Math.min(1, 33 / (radius * 2 + 1)));
  draw(s);
  s.ground(radius);
  return s;
}

const house: Building = (f) => site((s) => {
  s.part((q) => {
    q.box(-10, -9, 11, 10, 0, 11, PLASTER);
    q.doorLeft(-3, 10, 5, 8, 'V');
    q.doorLeft(5, 10, 4, 4, 'k', 4);
    q.doorRight(11, 1, 5, 4, 'k', 4);
    q.gable(-13, -12, 14, 12, 11, 15, THATCH, plasterDark);
  });
  s.part((q) => q.box(-7, -7, -3, -3, 16, 28, STONE));
  s.part((q) => q.drapeLeft(-12, 12.5, 10, 6, 7));
  s.smoke(-5, -5, 28, f);
}, 14, 56);

const townCenter: Building = (f) => site((s) => {
  // Rear hall first, then the open timber wings around a paved court.
  s.p.quad(s.at(-25, -25, 0), s.at(25, -25, 0), s.at(25, 25, 0), s.at(-25, 25, 0), (a, b) => ((a + b) % 6 === 0 || b % 5 === 0 ? 'D' : 'C'));
  s.p.outline();
  s.part((q) => {
    q.box(-20, -20, 8, 6, 0, 20, PLASTER);
    q.box(-20, -20, 8, 6, 0, 5, STONE);
    q.doorLeft(-6, 6, 9, 12);
    q.doorRight(8, -7, 8, 12);
    q.doorLeft(-15, 6, 4, 5, 'k', 11);
    q.doorLeft(3, 6, 4, 5, 'k', 11);
    q.gable(-23, -23, 11, 9, 20, 19, TILES, plasterDark);
  });
  s.part((q) => {
    // Bell cote on the ridge.
    q.box(-10, -10, -3, -3, 34, 42, PLANKS);
    q.doorLeft(-6.5, -3, 4, 5, 'g', 35);
    q.pyramid(-12, -12, -1, -1, 42, 9, TEAM_ROOF);
  });
  const wing = (u0: number, v0: number, u1: number, v1: number): void => {
    s.part((q) => {
      for (const [u, v] of [[u0 + 1, v1 - 1], [u1 - 1, v1 - 1], [u1 - 1, v0 + 1]] as const) {
        const [x, y] = q.at(u, v, 11);
        q.p.rect(x, y, 2, 11, 'w');
      }
    });
    s.part((q) => q.pyramid(u0, v0, u1, v1, 10, 10, TEAM_ROOF));
  };
  wing(9, -22, 26, -2);
  wing(-22, 9, -2, 26);
  s.part((q) => { const [x, y] = q.at(16, 16, 0); crate(q.p, x - 5, y - 5); barrel(q.p, x + 1, y - 7); });
  s.flag(-6.5, -6.5, 50, f, 10, 6, 9);
}, 26, 78);

const castle: Building = (f) => site((s) => {
  const turret = (u: number, v: number, z: number): void => s.part((q) => {
    q.box(u - 6, v - 6, u + 6, v + 6, 0, z, STONE, 'Q');
    q.box(u - 7, v - 7, u + 7, v + 7, z - 4, z, STONE, 'Q');
    q.battlements(u - 7, v - 7, u + 7, v + 7, z);
    q.doorLeft(u, v + 6, 2, 6, 'k', z - 14);
    q.doorRight(u + 6, v, 2, 6, 'k', z - 14);
  });
  turret(-19, -19, 34);
  s.part((q) => {
    q.box(-20, -20, 20, 20, 0, 23, STONE, 'Q');
    q.battlements(-20, -20, 20, 20, 23);
  });
  // The great keep towers over the curtain wall.
  s.part((q) => {
    q.box(-12, -12, 9, 9, 20, 46, STONE, 'Q');
    q.box(-13, -13, 10, 10, 42, 46, STONE, 'Q');
    q.battlements(-13, -13, 10, 10, 46);
    q.drapeLeft(-5, 9, 41, 8, 15);
    q.drapeRight(9, 2, 41, 7, 13);
  });
  turret(19, -19, 32);
  turret(-19, 19, 32);
  s.part((q) => {
    q.doorLeft(3, 20, 11, 16, (a, b) => (a % 3 === 0 || b % 4 === 0 ? 'V' : 'k'));
    q.doorRight(20, 6, 3, 7, 'k', 9);
    q.doorRight(20, -5, 3, 7, 'k', 9);
  });
  turret(19, 19, 31);
  s.flag(-1, -1, 48, f, 12, 7, 12);
  s.flag(19, -19, 33, f, 7, 5, 8);
  s.flag(-19, 19, 33, f, 7, 5, 8);
}, 26, 92);

const watchTower: Building = (f) => {
  const s = new Site(50, 74, 24, 60);
  s.part((q) => {
    q.box(-9, -9, 9, 9, 0, 5, STONE);
    q.box(-7, -7, 7, 7, 5, 30, STONE);
    q.doorLeft(0, 9, 5, 9, 'V');
    q.drapeLeft(-3, 7, 28, 6, 13);
    q.doorRight(7, 0, 2, 6, 'k', 16);
  });
  s.part((q) => {
    q.box(-10, -10, 10, 10, 29, 33, STONE, 'Q');
    q.battlements(-10, -10, 10, 10, 33);
  });
  s.part((q) => {
    for (const [u, v] of [[-7, 7], [7, 7], [7, -7]] as const) {
      const [x, y] = q.at(u, v, 39);
      q.p.rect(x, y, 2, 7, 'W');
    }
  });
  s.part((q) => q.pyramid(-11, -11, 11, 11, 38, 11, TEAM_ROOF));
  s.flag(0, 0, 47, f, 8, 4, 5);
  s.ground(10);
  return s;
};

const wallSegment: Building = () => {
  const s = new Site(36, 40, 17, 28);
  s.part((q) => {
    q.box(-8, -8, 8, 8, 0, 14, STONE, 'Q');
    q.battlements(-8, -8, 8, 8, 14);
    q.drapeLeft(-3, 8, 12, 6, 8);
  });
  s.ground(9);
  return s;
};

const gate: Building = (f) => site((s) => {
  const pier = (u: number): void => s.part((q) => {
    q.box(u - 6, -7, u + 6, 7, 0, 29, STONE, 'Q');
    q.battlements(u - 6, -7, u + 6, 7, 29);
    q.drapeLeft(u - 3, 7, 25, 6, 13);
  });
  pier(-15);
  s.part((q) => {
    q.box(-9, -5, 9, 5, 0, 22, STONE, 'Q');
    q.battlements(-9, -5, 9, 5, 22);
    q.doorLeft(0, 5, 14, 17, (a, b) => (a % 3 === 0 || b % 4 === 0 ? 'W' : 'k'));
  });
  pier(15);
  s.flag(-15, 0, 30, f, 7, 5, 8);
  s.flag(15, 0, 30, f, 7, 5, 8);
}, 16, 76);

/** Shared military hall: the yard props tell the production buildings apart. */
function hall(wall: Material, roof: Material, props: (s: Site, f: Frame) => void): Building {
  return (f) => site((s) => {
    s.p.quad(s.at(-22, -22, 0), s.at(22, -22, 0), s.at(22, 22, 0), s.at(-22, 22, 0), soil);
    s.p.outline();
    s.part((q) => {
      q.box(-19, -18, 15, 3, 0, 13, wall);
      q.doorLeft(-2, 3, 8, 10);
      q.doorRight(15, -7, 5, 5, 'k', 4);
      q.gable(-22, -21, 18, 6, 13, 16, roof, wall.right);
    });
    s.part((q) => q.drapeLeft(-15, 6.5, 12, 6, 9));
    s.flag(16, -7, 28, f, 9, 6, 8);
    props(s, f);
  }, 23, 66);
}

const barracks = hall(PLASTER, TILES, (s) => {
  s.part((q) => {
    // Weapon rack: crossed blades and a shield.
    const [x, y] = q.at(-2, 16, 0);
    q.p.rect(x - 7, y - 6, 14, 2, 'W');
    for (const i of [-6, -2, 4]) { q.p.rect(x + i, y - 11, 1, 11, 'm'); q.p.rect(x + i - 1, y - 4, 3, 1, 'g'); }
  });
  s.part((q) => { const [x, y] = q.at(17, 14, 6); q.p.art(x - 3, y - 2, ROUND_SHIELD); });
});

const archeryRange = hall(PLANKS, THATCH, (s) => {
  for (const [u, v] of [[-8, 17], [15, 15]] as const) s.part((q) => {
    const [x, y] = q.at(u, v, 0);
    q.p.rect(x - 4, y - 4, 1, 6, 'W');
    q.p.rect(x + 4, y - 4, 1, 6, 'W');
    q.p.oval(x + 0.5, y - 7, 6, 6, 'c');
    q.p.oval(x + 0.5, y - 7, 4.5, 4.5, '2');
    q.p.oval(x + 0.5, y - 7, 2.6, 2.6, 'c');
    q.p.oval(x + 0.5, y - 7, 1.2, 1.2, 'x');
    q.p.line(x + 1, y - 7, x + 5, y - 10, 'V');
  });
});

const stable = hall(PLANKS, TILES, (s, f) => {
  s.part((q) => {
    const [x, y] = q.at(-4, 17, 0);
    q.p.art(x - 14, y - 15 + Math.round(Math.max(0, wave(f))), HORSE.map((row) => row.slice(8)).slice(0, 11));
  });
  s.part((q) => {
    q.beam([-20, 20, 6], [20, 20, 6], 'w');
    q.beam([-20, 20, 3], [20, 20, 3], 'W');
    for (const u of [-20, -10, 0, 10, 20]) { const [x, y] = q.at(u, 20, 8); q.p.rect(x, y, 2, 8, 'w'); }
  });
  s.part((q) => { const [x, y] = q.at(17, 9, 0); q.p.oval(x, y - 3, 5, 3.5, (a, b) => ((a + b) % 3 < 1 ? 'F' : 'f')); });
});

const siegeWorkshop = hall(PLANKS, THATCH, (s) => {
  s.part((q) => {
    const [x, y] = q.at(-5, 16, 0);
    q.p.oval(x, y - 5, 6, 6, 'W');
    q.p.oval(x, y - 5, 4.5, 4.5, 'V');
    q.p.line(x - 5, y - 6, x + 4, y - 6, 'w');
    q.p.line(x - 1, y - 10, x - 1, y - 1, 'w');
  });
  s.part((q) => { const [x, y] = q.at(17, 12, 0); q.p.line(x - 7, y, x + 4, y - 9, 'w', 2); q.p.oval(x + 5, y - 9, 3, 2.5, 'V'); q.p.oval(x + 4, y, 2.5, 2.5, 'R'); });
});

const blacksmith: Building = (f) => site((s) => {
  s.part((q) => {
    q.box(-17, -16, 12, 6, 0, 13, STONE);
    q.doorLeft(1, 6, 13, 10, (_a, b) => (b > 5 ? 'i' : 'x'));
    q.gable(-20, -19, 15, 9, 13, 16, TILES, stoneDark);
  });
  s.part((q) => q.box(-15, -13, -7, -5, 16, 38, STONE, 'k'));
  s.part((q) => { const [x, y] = q.at(8, 18, 0); q.p.art(x - 5, y - 9, ['MmmmmmmM', 'NMMMMMM.', '..NMMN..', '..NNNN..', '.wwwwWV.', '.wWWWWV.', '.WWWWVV.']); });
  s.part((q) => q.drapeLeft(-17, 9.5, 12, 7, 9));
  s.smoke(-11, -9, 38, f);
  s.flag(14, -5, 27, f, 8, 5, 7);
}, 19, 66);

const market: Building = (f) => site((s) => {
  s.p.quad(s.at(-23, -23, 0), s.at(23, -23, 0), s.at(23, 23, 0), s.at(-23, 23, 0), (a, b) => ((a + b) % 7 === 0 || b % 6 === 0 ? 'D' : 'C'));
  s.p.outline();
  const stall = (u: number, v: number, cloth: Paint, goods: string): void => {
    s.part((q) => {
      q.box(u - 8, v - 6, u + 8, v + 6, 0, 6, PLANKS, (a, b) => ((a + b) % 3 === 0 ? 'V' : goods.charAt((a + b) % goods.length)));
    });
    s.part((q) => { for (const [du, dv] of [[-9, 8], [9, 8], [9, -8]] as const) { const [x, y] = q.at(u + du, v + dv, 15); q.p.rect(x, y, 1, 15, 'w'); } });
    s.part((q) => q.pyramid(u - 11, v - 10, u + 11, v + 10, 14, 11, { left: cloth, right: cloth }));
  };
  const stripes = (light: string, dark: string): Texture => (a, b) => (b % 6 < 3 ? light : a % 9 === 0 ? light : dark);
  stall(-11, -12, stripes('c', 'T'), 'gG');
  stall(12, -11, stripes('1', '2'), 'vex');
  stall(-10, 12, stripes('c', '2'), 'fFt');
  s.part((q) => { const [x, y] = q.at(14, 14, 0); crate(q.p, x - 6, y - 5); barrel(q.p, x, y - 7); q.p.art(x + 5, y - 3, ['.gg.', 'gGgG', 'GGGG']); });
  s.flag(-11, -12, 24, f, 9, 5, 8);
}, 24, 64);

const monastery: Building = (f) => site((s) => {
  s.part((q) => {
    q.box(-20, -13, 14, 9, 0, 16, STONE);
    for (const u of [-13, -5, 3]) q.doorLeft(u, 9, 4, 8, (_a, b) => (b < 3 ? 'g' : '2'), 5);
    q.doorRight(14, -2, 7, 11, 'V');
    q.gable(-22, -16, 17, 12, 16, 18, TILES, stoneDark);
    const [x, y] = q.at(16, -2, 22);
    q.p.oval(x, y, 3, 3, '1');
    q.p.oval(x, y, 1.5, 1.5, 'g');
  });
  s.part((q) => {
    q.box(-24, 2, -12, 14, 0, 33, STONE);
    q.doorLeft(-18, 14, 5, 7, 'k', 23);
    q.doorRight(-12, 8, 5, 7, 'k', 23);
    q.drapeLeft(-21, 14, 20, 6, 13);
    q.pyramid(-26, 0, -10, 16, 33, 17, TEAM_ROOF);
  });
  s.part((q) => { const [x, y] = q.at(-18, 8, 50); q.p.rect(x, y - 7, 1, 8, 'g'); q.p.rect(x - 2, y - 5, 5, 1, 'g'); });
  s.flag(16, -2, 33, f, 7, 5, 6);
}, 21, 76);

const university: Building = (f) => site((s) => {
  s.part((q) => {
    q.box(-22, -22, 20, 14, 0, 18, STONE);
    for (const u of [-16, -8, 8, 15]) q.doorLeft(u, 14, 4, 9, 'k', 5);
    q.doorLeft(0, 14, 8, 13, 'V');
    for (const v of [6, -4, -14]) q.doorRight(20, v, 4, 9, 'k', 5);
    q.box(-23, -23, 21, 15, 17, 19, STONE, tiles);
  });
  s.part((q) => {
    q.box(-10, -14, 8, 4, 18, 26, PLASTER);
    const [x, y] = q.at(-1, -5, 28);
    // Copper-green would read as foliage, so the dome wears the team colour.
    q.p.oval(x, y, 11, 11, (a, b) => (b > 4 ? '' : a + b * 0.4 < -5 ? '1' : a < 4 ? '2' : '3'));
    q.p.rect(x - 11, y + 4, 22, 2, 'g');
    q.p.rect(x - 1, y - 14, 2, 4, 'g');
  });
  s.flag(-1, -5, 45, f, 8, 5, 8);
}, 24, 78);

const wonder: Building = (f) => site((s) => {
  s.part((q) => { q.box(-27, -27, 27, 27, 0, 4, STONE, 'R'); });
  s.part((q) => { q.box(-23, -23, 23, 23, 4, 8, STONE, 'r'); });
  const spire = (u: number, v: number): void => s.part((q) => {
    q.box(u - 4, v - 4, u + 4, v + 4, 6, 40, STONE);
    q.doorLeft(u, v + 4, 2, 7, 'k', 26);
    q.pyramid(u - 5, v - 5, u + 5, v + 5, 40, 17, TEAM_ROOF);
    const [x, y] = q.at(u, v, 57);
    q.p.rect(x, y - 2, 1, 3, 'g');
  });
  spire(-18, -18);
  s.part((q) => {
    q.box(-17, -17, 17, 17, 8, 30, STONE);
    for (const n of [-11, 11]) { q.doorLeft(n, 17, 5, 13, (_a, b) => (b < 4 ? 'g' : '2'), 12); q.doorRight(17, n, 5, 13, (_a, b) => (b < 4 ? 'G' : '3'), 12); }
    q.doorLeft(0, 17, 10, 16, 'V', 8);
    q.doorRight(17, 0, 10, 16, 'V', 8);
    q.box(-18, -18, 18, 18, 29, 32, { left: 'g', right: 'G' }, 'R');
    const [x, y] = q.at(0, 0, 36);
    q.p.oval(x, y - 2, 14, 15, (a, b) => (b > 6 ? '' : Math.round(a) % 5 === 0 ? 'G' : a + b * 0.4 < -5 ? 'y' : a < 5 ? 'g' : 'G'));
    q.p.rect(x - 1, y - 21, 2, 5, 'g');
  });
  spire(18, -18);
  spire(-18, 18);
  spire(18, 18);
  s.flag(0, 0, 60, f, 10, 6, 8);
}, 27, 88);

const mill: Building = (f) => site((s) => {
  s.part((q) => {
    q.box(-13, -13, 11, 11, 0, 8, STONE);
    q.box(-10, -10, 8, 8, 8, 25, PLASTER);
    q.doorLeft(-5, 11, 6, 9, 'V');
    q.pyramid(-13, -13, 11, 11, 25, 15, THATCH);
  });
  const [x, y] = s.at(9, 9, 27);
  s.part((q) => {
    for (let n = 0; n < 4; n++) {
      const angle = 20 + n * 90 + (f ?? 0) * 90;
      const [tx, ty] = polar(x, y, angle, 19);
      const [sx, sy] = polar(x, y, angle, 4);
      const [ox, oy] = polar(0, 0, angle + 90, 5);
      q.p.quad([sx, sy], [tx, ty], [tx + ox, ty + oy], [sx + ox, sy + oy], (a) => (a % 4 === 0 ? 'D' : n % 2 ? 'c' : '2'));
      q.p.line(x, y, tx, ty, 'W');
    }
    q.p.rect(x - 1, y - 1, 3, 3, 'V');
  });
  s.part((q) => { const [a, b] = q.at(17, 5, 0); q.p.art(a - 4, b - 6, ['..CC..', '.cCCD.', 'ccCCDD', 'cCCCDD', '.CCDD.']); });
}, 16, 66);

/** Drop-off sheds share a lean open frame and differ in their stockpile. */
function camp(pile: (s: Site) => void): Building {
  return (f) => site((s) => {
    s.p.quad(s.at(-19, -19, 0), s.at(19, -19, 0), s.at(19, 19, 0), s.at(-19, 19, 0), soil);
    s.p.outline();
    s.part((q) => {
      q.box(-17, -17, 10, 1, 0, 11, PLANKS);
      q.doorLeft(-3, 1, 12, 9);
      q.gable(-20, -20, 13, 5, 11, 14, THATCH, planksDark);
    });
    s.part((q) => q.drapeLeft(-18, 5.5, 11, 6, 7));
    pile(s);
    s.flag(12, -8, 23, f, 8, 5, 8);
  }, 20, 58);
}

const lumberCamp = camp((s) => {
  s.part((q) => {
    const [x, y] = q.at(3, 13, 0);
    for (const [dx, dy] of [[0, 0], [6, 3], [3, -2]] as const) {
      q.p.line(x - 10 + dx, y - 6 + dy, x + dx, y - 1 + dy, 'W', 4);
      q.p.line(x - 10 + dx, y - 6 + dy, x + dx, y - 1 + dy, 'w');
      q.p.oval(x + 2 + dx, y + 1 + dy, 2.4, 2.4, 'c');
      q.p.set(x + 1 + dx, y + dy, 'W');
    }
  });
});

const miningCamp = camp((s) => {
  s.part((q) => {
    const [x, y] = q.at(3, 13, 0);
    q.p.art(x - 9, y - 7, [
      '....rrR.........', '...rrRRQ..gg....', '..rrRRRQQggGG...', '.rrRRQQQgggGGG..', 'rrRRRQQQggGGgGG.', 'rRRRQQQgGGgggGGG', '.QQQQQQGGGGGGGG.',
    ]);
  });
});

const farm: Building = () => {
  const s = new Site(72, 48, 36, 25, 0.6);
  const edge = 29;
  s.p.quad(s.at(-edge, -edge, 0), s.at(edge, -edge, 0), s.at(edge, edge, 0), s.at(-edge, edge, 0), soil);
  s.p.outline();
  for (let v = -edge + 5; v < edge - 1; v += 9) {
    for (let u = -edge + 3; u < edge - 2; u += 5) {
      const [x, y] = s.at(u, v, 0);
      const ripe = (Math.floor(u / 5) + v) % 3 !== 0;
      s.p.rect(x, y - 1, 2, 2, 'e');
      s.p.rect(x, y - 4, 1, 3, ripe ? 'F' : 'v');
      s.p.rect(x + 1, y - 5, 1, 3, ripe ? 'f' : 'v');
    }
  }
  s.part((q) => { const [x, y] = q.at(-edge + 2, edge - 2, 0); q.p.rect(x, y - 9, 1, 10, 'w'); q.p.art(x + 1, y - 9, ['1222', '1223', '.23.']); });
  return s;
};

const dock: Building = (f) => site((s) => {
  // Pier on piles over a ring of foam.
  const foam = new Pixels(s.p.width, s.p.height);
  foam.quad(s.at(-26, -26, 0), s.at(26, -26, 0), s.at(26, 26, 0), s.at(-26, 26, 0), (a, b) => ((a + b * 3) % 9 < 5 ? 'u' : ''));
  s.part((q) => {
    for (const [u, v] of [[-22, 22], [-8, 22], [6, 22], [22, 22], [22, 8], [22, -8], [22, -22]] as const) { const [x, y] = q.at(u, v, 5); q.p.rect(x - 1, y, 3, 7, 'V'); }
    q.box(-23, -23, 23, 23, 3, 6, PLANKS, (a, b) => (b % 4 === 0 ? 'W' : a % 13 === 0 ? 'W' : 'w'));
  });
  s.part((q) => {
    q.box(-20, -19, 5, 1, 6, 18, PLASTER);
    q.doorLeft(-7, 1, 8, 10, 'k', 6);
    q.gable(-22, -22, 8, 4, 18, 16, TILES, plasterDark);
  });
  s.part((q) => {
    // Loading crane and cargo.
    const [x, y] = q.at(14, 4, 6);
    q.p.rect(x, y - 20, 2, 20, 'w');
    q.p.line(x, y - 20, x + 10, y - 23, 'w', 2);
    q.p.line(x + 1, y - 10, x + 7, y - 21, 'W');
    q.p.rect(x + 10, y - 22, 1, 9 + Math.round(wave(f) * 2), 'c');
    crate(q.p, Math.floor(x) + 8, Math.floor(y) - 13 + Math.round(wave(f) * 2));
  });
  s.part((q) => { const [x, y] = q.at(4, 15, 6); crate(q.p, x - 5, y - 4); barrel(q.p, x + 1, y - 4); });
  s.part((q) => q.drapeLeft(-19, 4.5, 17, 6, 8));
  s.flag(-7, -9, 33, f, 9, 5, 8);
  s.p.under(foam);
}, 24, 70);

// ---------------------------------------------------------------------------
// Name resolution
// ---------------------------------------------------------------------------

interface Model {
  readonly structure: boolean;
  readonly draw: (f: Frame) => Sprite;
}

interface Sprite {
  readonly width: number;
  readonly anchorX: number;
  readonly anchorY: number;
  /** Rectangles x, y, w, h per colour, which never overlap. */
  readonly layers: readonly { readonly color: string; readonly rects: readonly number[] }[];
}

const mobile = (paint: (f: Frame) => Pixels, ground: number): Model => ({
  structure: false,
  draw: (f) => { const p = paint(f); return bake(p, p.width / 2, ground); },
});

const building = (paint: Building): Model => ({
  structure: true,
  draw: (f) => { const s = paint(f); return bake(s.p, s.cx, s.cy); },
});

const foot = (paint: (f: Frame) => Pixels): Model => mobile(paint, FOOT);
const rider = (paint: (f: Frame) => Pixels): Model => mobile(paint, HOOF - 1);
const vessel = (paint: (f: Frame) => Pixels): Model => mobile(paint, WATERLINE - 1);
const siege = (paint: (f: Frame) => Pixels): Model => mobile(paint, AXLE - 1);

const MODELS = {
  villager: foot(villager),
  militia: foot((f) => swordsman(f, 0)),
  swordsman: foot((f) => swordsman(f, 1)),
  champion: foot((f) => swordsman(f, 2)),
  spearman: foot((f) => spearman(f, false)),
  pikeman: foot((f) => spearman(f, true)),
  archer: foot(archer),
  crossbowman: foot(crossbowman),
  skirmisher: foot((f) => skirmisher(f, false)),
  elite_skirmisher: foot((f) => skirmisher(f, true)),
  monk: foot(monk),
  scout: rider(scout),
  knight: rider((f) => knight(f, false)),
  cavalier: rider((f) => knight(f, true)),
  horse_archer: rider(horseArcher),
  fishing_ship: vessel(fishingShip),
  transport: vessel(transportShip),
  trade_ship: vessel(tradeShip),
  galley: vessel((f) => galley(f, false)),
  war_galley: vessel((f) => galley(f, true)),
  fire_ship: vessel((f) => fireShip(f, false)),
  heavy_fire_ship: vessel((f) => fireShip(f, true)),
  cannon_galleon: vessel(cannonGalleon),
  demolition_ship: vessel(demolitionShip),
  ram: siege(ram),
  mangonel: siege((f) => mangonel(f, false)),
  onager: siege((f) => mangonel(f, true)),
  scorpion: siege(scorpion),
  trebuchet: mobile(trebuchet, 41),
  bombard: siege(bombard),
  siege_tower: mobile(siegeTower, 47),
  trade_cart: siege(tradeCart),
  soldier: foot(standardBearer),
  house: building(house),
  town_center: building(townCenter),
  castle: building(castle),
  tower: building(watchTower),
  wall: building(wallSegment),
  gate: building(gate),
  barracks: building(barracks),
  range: building(archeryRange),
  stable: building(stable),
  workshop: building(siegeWorkshop),
  smith: building(blacksmith),
  market: building(market),
  monastery: building(monastery),
  university: building(university),
  wonder: building(wonder),
  mill: building(mill),
  lumber_camp: building(lumberCamp),
  mining_camp: building(miningCamp),
  farm: building(farm),
  dock: building(dock),
} as const satisfies Record<string, Model>;

type ModelName = keyof typeof MODELS;

/** Ordered: specific names come before the words they contain. */
const NAME_RULES: readonly (readonly [RegExp, ModelName])[] = [
  [/town_?cent/, 'town_center'],
  [/siege_tower/, 'siege_tower'],
  [/workshop/, 'workshop'],
  [/castle|krepost|fortress/, 'castle'],
  [/tower|outpost|donjon|^keep$/, 'tower'],
  [/gate/, 'gate'],
  [/wall|palisade/, 'wall'],
  [/lumber/, 'lumber_camp'],
  [/mining/, 'mining_camp'],
  [/smith/, 'smith'],
  [/^(archery_)?range$/, 'range'],
  [/dock|harbou?r|^port$/, 'dock'],
  [/farm|field/, 'farm'],
  [/heavy_fire/, 'heavy_fire_ship'],
  [/fire_?(ship|galley)/, 'fire_ship'],
  [/demo(lition)?_/, 'demolition_ship'],
  [/fishing/, 'fishing_ship'],
  [/transport/, 'transport'],
  [/trade_(ship|cog)|cog/, 'trade_ship'],
  [/cannon_gall/, 'cannon_galleon'],
  [/war_galley|galleon/, 'war_galley'],
  [/galley|longboat|ship|boat/, 'galley'],
  [/trade|cart|caravan/, 'trade_cart'],
  [/trebuchet/, 'trebuchet'],
  [/onager/, 'onager'],
  [/mangonel|catapult/, 'mangonel'],
  [/scorpion|ballista/, 'scorpion'],
  [/bombard|cannon/, 'bombard'],
  [/\bram\b|_ram$|^ram_/, 'ram'],
  [/elite_skirm|imperial_skirm/, 'elite_skirmisher'],
  [/skirm|javelin/, 'skirmisher'],
  [/(cavalry|horse|elephant|camel)_archer|mangudai/, 'horse_archer'],
  [/crossbow|arbalest/, 'crossbowman'],
  [/archer|bowman/, 'archer'],
  [/eagle/, 'spearman'],
  [/pike|halberd/, 'pikeman'],
  [/spear/, 'spearman'],
  [/cavalier|paladin/, 'cavalier'],
  [/knight|camel|elephant|cataphract/, 'knight'],
  [/scout|hussar|light_cav/, 'scout'],
  [/monk|priest|missionary/, 'monk'],
  [/villager|worker|peasant/, 'villager'],
  [/champion|two_handed/, 'champion'],
  [/sword|man_at_arms|longsword/, 'swordsman'],
  [/militia/, 'militia'],
];

const GROUP_MODELS: Readonly<Record<string, ModelName>> = {
  worker: 'villager', infantry: 'swordsman', archer: 'archer', skirmisher: 'skirmisher', cavalry: 'knight', scout: 'scout',
  support: 'monk', monk: 'monk', merchant: 'trade_cart', ship: 'galley', siege: 'mangonel',
  building: 'house', structure: 'house', structures: 'house',
};

const isModelName = (name: string): name is ModelName => Object.prototype.hasOwnProperty.call(MODELS, name);

const resolved = new Map<string, ModelName>();

function resolveModel(kind: string, group: string): ModelName {
  const key = `${kind}|${group}`;
  const known = resolved.get(key);
  if (known) return known;
  const name = kind.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_');
  const byGroup = Object.prototype.hasOwnProperty.call(GROUP_MODELS, group) ? GROUP_MODELS[group] : undefined;
  const model = isModelName(name) ? name : NAME_RULES.find(([rule]) => rule.test(name))?.[1] ?? byGroup ?? 'soldier';
  if (resolved.size >= CACHE_LIMIT) resolved.clear();
  resolved.set(key, model);
  return model;
}

// ---------------------------------------------------------------------------
// Baking and drawing
// ---------------------------------------------------------------------------

/** Merges equal pixels into maximal runs, then stacks identical runs. */
function bake(p: Pixels, anchorX: number, anchorY: number): Sprite {
  const layers = new Map<number, number[]>();
  const used = new Uint8Array(p.data.length);
  for (let y = -MARGIN; y < p.height + MARGIN; y++) {
    for (let x = -MARGIN; x < p.width + MARGIN; x++) {
      const color = p.at(x, y);
      if (color === EMPTY || used[p.index(x, y)]) continue;
      const free = (i: number, j: number): boolean => p.at(i, j) === color && !used[p.index(i, j)];
      let w = 1;
      while (free(x + w, y)) w++;
      let h = 1;
      const rowFree = (j: number): boolean => {
        for (let i = 0; i < w; i++) if (!free(x + i, j)) return false;
        return true;
      };
      while (rowFree(y + h)) h++;
      for (let j = 0; j < h; j++) used.fill(1, p.index(x, y + j), p.index(x, y + j) + w);
      const rects = layers.get(color);
      if (rects) rects.push(x, y, w, h);
      else layers.set(color, [x, y, w, h]);
    }
  }
  return {
    width: p.width, anchorX, anchorY,
    layers: Array.from(layers, ([code, rects]) => ({ color: String.fromCharCode(code), rects })),
  };
}

const MOBILE_FRAMES = 8;
const STRUCTURE_FRAMES = 6;

/** Bounded by construction: one idle and a few active frames per model. */
const sprites = new Map<string, Sprite>();

function spriteFor(name: ModelName, phase: number, active: boolean): Sprite {
  const model: Model = MODELS[name];
  const count = model.structure ? STRUCTURE_FRAMES : MOBILE_FRAMES;
  const cycle = Number.isFinite(phase) ? phase - Math.floor(phase) : 0;
  const frame = active ? Math.min(count - 1, Math.floor(cycle * count)) : -1;
  const key = `${name}:${frame}`;
  let sprite = sprites.get(key);
  if (!sprite) {
    sprite = model.draw(active ? frame / count : null);
    sprites.set(key, sprite);
  }
  return sprite;
}

/** Bounds relative to the ground anchor in units of requested sprite width. */
const bounds = new Map<ModelName, {left:number; right:number; top:number; bottom:number}>();
export function inkBounds(kind:string, group:string) {
  const name=resolveModel(kind,group);
  const old=bounds.get(name);
  if(old)return old;
  const s=spriteFor(name,0,false);
  let a=Infinity,b=Infinity,c=-Infinity,d=-Infinity;
  for(const layer of s.layers) {
    for(let i=0;i<layer.rects.length;i+=4){
      const x=layer.rects[i]-s.anchorX, y=layer.rects[i+1]-s.anchorY;
      a=Math.min(a,x); b=Math.min(b,y);
      c=Math.max(c,x+layer.rects[i+2]); d=Math.max(d,y+layer.rects[i+3]);
    }
  }
  const rect={left:a/s.width,right:c/s.width,top:b/s.width,bottom:d/s.width};
  bounds.set(name,rect);
  return rect;
}

/** Prefers whole device pixels per art pixel when that is within a tenth of `scale`. */
function evenScale(scale: number): number {
  const whole = Math.round(scale);
  return whole > 0 && Math.abs(scale - whole) <= scale * 0.1 ? whole : scale;
}

/**
 * Draws one unit or building.
 *
 * @param x,y    centre of the footprint in CSS pixels
 * @param size   total sprite width in CSS pixels (within 10%, see `evenScale`);
 *               height follows the artwork
 * @param color  any CSS colour, used for tabards, sails, roofs and banners
 * @param facing negative faces left; buildings keep one orientation
 * @param phase  position 0..1 in the movement or attack cycle
 * @param active false draws the idle pose
 */
export function drawUnit(
  ctx: CanvasRenderingContext2D, kind: string, group: string, x: number, y: number,
  size: number, color: string, facing: number, phase: number, active: boolean,
): void {
  if (!(size > 0) || !Number.isFinite(size + x + y)) return;
  const name = resolveModel(kind, group);
  const sprite = spriteFor(name, phase, active);
  const mirrored = facing < 0 && !MODELS[name].structure;

  ctx.save();
  const tones = teamTones(ctx, color);
  // Work in device pixels when the view is only scaled and panned, so that
  // every art pixel has crisp edges and neighbours never leave a seam.
  const view = ctx.getTransform();
  const upright = view.b === 0 && view.c === 0 && view.a > 0 && view.d > 0;
  let [originX, originY] = [x, y];
  let scaleX = size / sprite.width;
  let scaleY = scaleX;
  if (upright) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    originX = Math.round(x * view.a + view.e);
    originY = Math.round(y * view.d + view.f);
    scaleX = evenScale(scaleX * view.a);
    scaleY = evenScale(scaleY * view.d);
  }
  const snap = upright ? Math.round : (value: number): number => value;
  const direction = mirrored ? -1 : 1;

  for (const { color: slot, rects } of sprite.layers) {
    const team = TEAM.indexOf(slot);
    ctx.fillStyle = (team >= 0 ? tones[team] : PALETTE[slot]) ?? '#000';
    for (let i = 0; i < rects.length; i += 4) {
      const left = (rects[i] ?? 0) - sprite.anchorX;
      const top = (rects[i + 1] ?? 0) - sprite.anchorY;
      const near = originX + snap(left * scaleX * direction);
      const far = originX + snap((left + (rects[i + 2] ?? 0)) * scaleX * direction);
      const y0 = originY + snap(top * scaleY);
      const y1 = originY + snap((top + (rects[i + 3] ?? 0)) * scaleY);
      if (far !== near && y1 !== y0) ctx.fillRect(Math.min(near, far), y0, Math.abs(far - near), y1 - y0);
    }
  }
  ctx.restore();
}
