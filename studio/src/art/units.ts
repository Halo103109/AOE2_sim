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

  over(layer: Pixels): void {
    layer.data.forEach((c, i) => {
      if (c !== EMPTY) this.data[i] = c;
    });
  }

  /** Draws a held piece in the plane of the side view, then turns it to the heading. */
  held(view: View, draw: (p: Pixels) => void): void {
    const flat = new Pixels(this.width, this.height);
    draw(flat);
    this.part((q) => {
      const { x: gx, y: gy } = TURN[view];
      for (let y = -MARGIN; y < this.height + MARGIN; y++) {
        for (let x = -MARGIN; x < this.width + MARGIN; x++) {
          const c = flat.at(x, y);
          if (c === EMPTY) continue;
          const [across, down] = [Math.round((x - 14) * gx), Math.round((x - 14) * gy)];
          q.set(14 + across + GRIP[view], y + down, String.fromCharCode(c));
        }
      }
    });
  }

  /** The whole side view seen at an angle: narrower, with the front nearer or farther. */
  turned(view: View, pivot: number): Pixels {
    if (view === 'e') return this;
    const out = new Pixels(this.width, this.height);
    const { x: gx, y: gy } = TURN[view];
    for (let x = -MARGIN; x < this.width + MARGIN; x++) {
      const from = Math.round(pivot + (x - pivot) / gx);
      if (from < -MARGIN || from >= this.width + MARGIN) continue;
      const down = Math.round((from - pivot) * gy);
      for (let y = -MARGIN; y < this.height + MARGIN; y++) {
        const c = this.at(from, y);
        if (c !== EMPTY) out.set(x, y + down, String.fromCharCode(c));
      }
    }
    return out;
  }

  /** Breathing out: everything above `cut` sinks by one pixel. Feet, legs and keel stay. */
  sink(cut: number): void {
    for (let y = cut - 1; y > -MARGIN; y--) {
      const [to, from] = [this.index(-MARGIN, y), this.index(-MARGIN, y - 1)];
      this.data.copyWithin(to, from, from + this.stride);
    }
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

/** Five drawn headings. The other three are mirror images, so nothing depends on the owner. */
type View = 'e' | 'se' | 's' | 'n' | 'ne';
/** Where forward points on the picture: across, and down towards the viewer. */
const TURN: Readonly<Record<View, { readonly x: number; readonly y: number }>> = {
  e: { x: 1, y: 0 }, se: { x: 0.8, y: 0.32 }, s: { x: 0.3, y: 0.6 }, n: { x: 0.3, y: -0.6 }, ne: { x: 0.8, y: -0.32 },
};
/** The weapon hand moves to the other side when somebody faces the viewer. */
const GRIP: Readonly<Record<View, number>> = { e: 0, se: 0, s: -6, n: 5, ne: 1 };
/** Headings 0..7, clockwise from east. */
const HEADINGS: readonly (readonly [View, boolean])[] = [
  ['e', false], ['se', false], ['s', false], ['se', true], ['e', true], ['ne', true], ['n', false], ['ne', false],
];

export type Motion = 'idle' | 'walk' | 'chop' | 'mine' | 'farm' | 'forage' | 'hunt' | 'fish' | 'gather'
  | 'build' | 'repair' | 'heal' | 'aim' | 'strike' | 'produce'
  // Moments of handing something over: goods, passengers, a relic.
  | 'load' | 'unload' | 'board' | 'land' | 'take' | 'store';

interface Pose {
  readonly view: View;
  readonly act: Motion;
  /** Position in the stride, or null when standing. */
  readonly go: Frame;
  /** Position in a blow or a piece of work: before 0.5 it is prepared, then carried out. */
  readonly hit: Frame;
  /** Position in a breath while standing, or null on a still picture. */
  readonly rest: Frame;
  readonly load: string;
}

/** Cloth, foam and flames keep moving on a unit that stands. */
const air = (o: Pose): Frame => o.go ?? o.rest;
/** How far a handed over piece is on its way in, 0..1. Unloading runs backwards. */
const inward = (o: Pose): number => {
  const t = Math.min(1, (o.hit ?? 0) / 0.8);
  return o.act === 'unload' || o.act === 'land' || o.act === 'store' ? 1 - t : t;
};
const HANDOVER: readonly Motion[] = ['load', 'unload', 'board', 'land', 'take', 'store'];

const away = (view: View): boolean => view === 'n' || view === 'ne';
const endOn = (view: View): boolean => view === 'n' || view === 's';

/** Angle of a swung tool: drawn back, brought down fast, returned. */
function swing(f: Frame, rest: number, back: number, down: number): number {
  if (f === null) return rest;
  if (f < 0.5) return rest + (back - rest) * (f / 0.5);
  if (f < 0.65) return back + (down - back) * ((f - 0.5) / 0.15);
  return down + (rest - down) * ((f - 0.65) / 0.35);
}

/** -1 drawn back, 1 fully extended. */
const thrust = (f: Frame): number => swing(f, 0, -1, 1);

const wave = (f: Frame, offset = 0): number => (f === null ? 0 : Math.sin((f + offset) * Math.PI * 2));

/** 0 → 1 → 0 strike: slow wind-up, quick release. */
function strike(f: Frame): number {
  if (f === null) return 0;
  return f < 0.6 ? f / 0.6 : 1 - (f - 0.6) / 0.4;
}

// ---------------------------------------------------------------------------
// People. 28x32 grid, feet on row 27, facing right unless a view says otherwise.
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
  readonly shield?: readonly string[];
  /** Held in front of the figure. */
  readonly front?: (p: Pixels, lift: number) => void;
}

function drawLegs(p: Pixels, x: number, o: Pose, color: string): void {
  const facing = endOn(o.view);
  const leg = (hip: number, offset: number, shade: string): void => {
    const stride = wave(o.go, offset) * 2.4;
    const raise = o.go !== null && Math.cos((o.go + offset) * Math.PI * 2) > 0.35 ? (facing ? 2 : 1) : 0;
    const across = facing ? 0 : stride * TURN[o.view].x;
    const down = Math.round(stride * TURN[o.view].y);
    const foot = FOOT - 2 - raise + down;
    const top = FOOT - 6;
    for (let y = top; y < foot; y++) p.rect(hip + Math.round((across * (y - top)) / 4), y, 2, 1, shade);
    const at = hip + Math.round(across);
    p.rect(at, foot, facing ? 2 : 3, 2, 'L');
    p.set(at, foot, 'l');
  };
  const narrow = o.view === 'e' ? 1 : 0;
  leg(x + 4 - narrow, 0.5, 'V');
  leg(x + 1 + narrow, 0, color);
}

/** Hair, coif or helmet beside and behind the face: light and shaded. */
const SIDES: Readonly<Record<Head, string>> = {
  straw: 'hH', leather: 'hH', steel: 'MN', plumed: 'MN', kettle: 'MN', hood: '23', band: 'hH', tonsure: 'hH', helm: 'MN',
};

/** HEADS look half right. The other headings keep the hat and get their own face, or none. */
function headArt(head: Head, view: View): readonly string[] {
  const rows = HEADS[head];
  if (view === 'se') return rows;
  const [h, d] = [SIDES[head].charAt(0), SIDES[head].charAt(1)];
  const hat = rows.slice(0, 4).map((row) => (endOn(view) ? `${row.slice(0, 7)}.` : row));
  const neck = head === 'hood' ? '..2233..' : '..SSSS..';
  const back = `.${h.repeat(5)}${d}.`;
  if (view === 'n') return [...hat, back, back, back, neck];
  if (head === 'helm') {
    if (view === 'ne') return [...hat, back, '.MMMMMk.', back, '..NNNN..'];
    return [...hat, ...(view === 's' ? ['.MggggN.', '.MkkkkN.', '.MMMMMN.'] : ['.MMMgGg.', '.MMMkkk.', '.MMMMMN.']), '..NNNN..'];
  }
  const beard = head === 'tonsure' ? 'h' : 's';
  if (view === 'ne') return [...hat, `.${h.repeat(5)}s.`, `.${h.repeat(5)}s.`, `.${h.repeat(4)}${d}S.`, neck];
  if (view === 's') return [...hat, `.${h}ssss${d}.`, `.${h}kssk${d}.`, `.S${beard.repeat(4)}S.`, neck];
  return [...hat, `.${h}${h}${d}sss.`, `.${h}${h}${d}sksS`, `.${h}${d}s${beard}${beard}s.`, '...SSS..'];
}

function bodyArt(body: Body, view: View): readonly string[] {
  const rows = BODIES[body];
  if (view === 'e') return rows.map((row) => [0, 2, 3, 4, 5, 7].map((i) => row.charAt(i)).join(''));
  return away(view) ? rows.map((row) => row.replace(/g/g, 'L')) : rows;
}

/** What a worker brings home, as large as the head so that it reads from afar. */
const LOADS: Readonly<Record<string, readonly string[]>> = {
  wood: ['.wwwwwwf', 'fWWWWWWf', '.wwwwwwf', 'fVVVVVVf', '.WWWWWW.'],
  food: ['..x.v.x.', '.xvxxvxx', 'FfFfFfFE', 'EFfFfFFE', '.EEEEEE.'],
  gold: ['...gg...', '.gyggGg.', 'gGggyGGG', 'LlLllLLL', '.LLLLLL.'],
  stone: ['...rr...', '.rrRrRR.', 'rRrrRRQQ', 'LlLllLLL', '.LLLLLL.'],
  relic: ['...gg...', '..gGGg..', '.gyyyyG.', '.gGggGG.', '.GGGGGG.'],
};
const LOAD_AT: Readonly<Record<View, Point>> = { e: [3, 13], se: [3, 13], s: [10, 17], n: [10, 14], ne: [6, 14] };

function person(o: Pose, outfit: Outfit): Pixels {
  const p = new Pixels(28, 32);
  const lift = o.go === null ? 0 : -Math.round(Math.abs(wave(o.go)));
  const x = 9;
  const behind = away(o.view);
  const front = (): void => {
    const shield = outfit.shield;
    if (shield) p.part((q) => q.art({ e: 6, se: 4, s: 16, n: 5, ne: 3 }[o.view], 15 + lift, shield));
    if (outfit.front) outfit.front(p, lift);
  };
  const back = (): void => {
    if (!outfit.back) return;
    const layer = new Pixels(p.width, p.height);
    outfit.back(layer, lift);
    const shift = { e: 1, se: 0, s: 1, n: 5, ne: 2 }[o.view];
    for (let j = -MARGIN; j < p.height + MARGIN; j++) for (let i = -MARGIN; i < p.width + MARGIN; i++) {
      const c = layer.at(i, j);
      if (c !== EMPTY) p.set(i + shift, j, String.fromCharCode(c));
    }
  };
  // Whatever is in the hands is hidden by the body of somebody who walks away.
  if (behind) front(); else back();
  p.part((q) => {
    drawLegs(q, x + 1, o, outfit.legs ?? 'W');
    q.art(o.view === 'e' ? x + 1 : x, 14 + lift, bodyArt(outfit.body, o.view));
  });
  p.part((q) => q.art(x, 6 + lift, headArt(outfit.head, o.view)));
  if (behind) back(); else front();
  const load = LOADS[o.load];
  if (load) p.part((q) => q.art(LOAD_AT[o.view][0], LOAD_AT[o.view][1] + lift, load));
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

/** One tool per kind of work. Without work the hands are empty: an axe means wood is being cut. */
function villager(o: Pose): Pixels {
  const f = o.hit;
  return person(o, {
    head: 'straw', body: 'tunic', legs: 'D',
    front: (p, lift) => {
      if (f === null) return;
      const [hx, hy] = [18, 18 + lift];
      p.held(o.view, (q) => {
        const haft = (angle: number, length: number): Point => {
          const tip = polar(hx, hy, angle, length);
          q.line(hx, hy, tip[0], tip[1], 'w');
          return tip;
        };
        switch (o.act) {
          case 'chop': {
            const angle = swing(f, -60, -130, 8);
            const [tx, ty] = haft(angle, 8);
            const [bx, by] = polar(tx, ty, angle + 90, 2);
            const [cx, cy] = polar(tx, ty, angle + 180, 2);
            q.line(tx, ty, bx, by, 'M', 2);
            q.line(cx, cy, bx, by, 'm');
            break;
          }
          case 'mine': {
            const angle = swing(f, -50, -120, 32);
            const [tx, ty] = haft(angle, 8);
            const [ax, ay] = polar(tx, ty, angle + 105, 4);
            const [bx, by] = polar(tx, ty, angle - 105, 4);
            q.line(tx, ty, ax, ay, 'N');
            q.line(tx, ty, bx, by, 'M');
            break;
          }
          case 'farm': {
            const angle = swing(f, 30, -15, 48);
            const [tx, ty] = haft(angle, 10);
            const [bx, by] = polar(tx, ty, angle + 90, 3);
            const [ex, ey] = polar(hx, hy, angle + 180, 5);
            q.line(hx, hy, ex, ey, 'w');
            q.line(tx, ty, bx, by, 'M', 2);
            break;
          }
          case 'build':
          case 'repair': {
            const angle = swing(f, -40, -105, 18);
            const [tx, ty] = haft(angle, 6);
            const [ax, ay] = polar(tx, ty, angle + 90, 2);
            const [bx, by] = polar(tx, ty, angle - 90, 1);
            q.line(ax, ay, bx, by, 'N', 2);
            if (o.act === 'repair' && f >= 0.6 && f < 0.85) {
              q.set(tx + 3, ty - 2, 'y'); q.set(tx + 4, ty + 1, 'i'); q.set(tx + 1, ty + 4, 'y');
            }
            break;
          }
          case 'fish': {
            const [tx, ty] = haft(swing(f, -38, -72, -24), 11);
            q.line(tx, ty, tx + 1, 25 + Math.round(wave(f)), 'c');
            break;
          }
          case 'forage':
          case 'take':
          case 'store':
          case 'gather': {
            // Picking by hand: the arm goes out and back.
            const out = Math.round(strike(f) * 4);
            q.line(hx - 2, hy - 1, hx + out, hy + 2 - out, 'C', 2);
            if (o.act === 'forage') {
              q.set(hx + out + 1, hy + 1 - out, 'x');
              q.art(18, 23, ['x.xvx.', 'FfFfFE', '.EEEE.']);
            }
            hand(q, hx + out, hy + 1 - out);
            return;
          }
          case 'unload': {
            const y = hy + 1 + Math.round((1 - inward(o)) * 5);
            q.line(hx - 2, hy - 1, hx + 2, y, 'C', 2);
            q.art(hx - 1, y, ['.lL..', 'lllL.', 'llLLL', '.LLL.']);
            hand(q, hx + 1, y - 1);
            return;
          }
          case 'strike': {
            // Self-defence with a stick, unlike any tool.
            const [tx, ty] = haft(swing(f, -30, -120, 20), 7);
            q.rect(tx - 1, ty - 1, 3, 3, 'W');
            break;
          }
          default: {
            // Knife work on an animal.
            const [tx, ty] = polar(hx, hy, swing(f, 5, -70, 35), 5);
            q.line(hx, hy, tx, ty, 'm');
          }
        }
        hand(q, hx - 1, hy);
      });
    },
  });
}

const ROUND_SHIELD = ['..VVV..', '.V121V.', 'V12223V', 'V12m23V', 'V22233V', '.V333V.', '..VVV..'];
const KITE_SHIELD = ['MmmmmN', 'm1gg3N', 'm1gg3N', 'mgggGN', 'm1gg3N', 'm2gG4N', '.m23N.', '..NN..'];

function swordsman(o: Pose, tier: 0 | 1 | 2): Pixels {
  const head = (['leather', 'steel', 'plumed'] as const)[tier];
  const body = (['jerkin', 'mail', 'plate'] as const)[tier];
  return person(o, {
    head, body, legs: tier ? 'N' : 'W', shield: tier ? KITE_SHIELD : ROUND_SHIELD,
    front: (p, lift) => p.held(o.view, (q) => {
      const angle = swing(o.hit, -68, -140, 12);
      const [hx, hy] = [18, 18 + lift];
      const [tx, ty] = polar(hx, hy, angle, tier ? 9 : 8);
      const [ex, ey] = polar(hx, hy, angle, 3);
      q.line(hx, hy, tx, ty, 'M', 2);
      q.line(ex, ey, tx, ty, 'm');
      const [ax, ay] = polar(ex, ey, angle - 90, 2);
      const [bx, by] = polar(ex, ey, angle + 90, 2);
      q.line(ax, ay, bx, by, tier ? 'g' : 'W');
      hand(q, hx - 1, hy);
    }),
  });
}

function spearman(o: Pose, pike: boolean): Pixels {
  return person(o, {
    head: pike ? 'kettle' : 'leather', body: pike ? 'mail' : 'jerkin',
    ...(pike ? {} : { shield: ROUND_SHIELD }),
    front: (p, lift) => {
      p.held(o.view, (q) => {
        // Upright at rest and on the march, levelled and thrust in a fight.
        const angle = o.hit === null ? -84 : -22;
        const reach = (pike ? 14 : 11) + thrust(o.hit) * 3;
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

function archer(o: Pose): Pixels {
  return person(o, {
    head: 'hood', body: 'jerkin', legs: 'E',
    back: (p, lift) => p.part((q) => {
      q.art(5, 11 + lift, ['m.c.m', '.c.c.', 'LllL.', '.LllL', '.LlLL', '..LLL']);
    }),
    front: (p, lift) => p.held(o.view, (q) => {
      const f = o.hit;
      const pull = f === null ? 0 : Math.round(Math.min(1, f / 0.6) * 4) * (f < 0.65 ? 1 : 0);
      const y = 18 + lift;
      const nock = 19 - pull;
      q.line(19, y - 7, nock, y, 'c');
      q.line(nock, y, 19, y + 7, 'c');
      q.art(19, y - 8, [
        'Ww..', '.Ww.', '..w.', '..Ww', '...w', '...w', '...w', '..LL', '..LL', '...w', '...w', '..Ww', '..w.', '.Ww.', 'Ww..',
      ]);
      if (f !== null && f < 0.65) {
        q.line(nock, y, nock + 6, y, 'w');
        q.rect(nock + 6, y, 2, 1, 'm');
      }
      hand(q, nock - 1, y);
    }),
  });
}

function crossbowman(o: Pose): Pixels {
  return person(o, {
    head: 'kettle', body: 'mail', legs: 'E',
    back: (p, lift) => p.part((q) => q.art(6, 13 + lift, ['c.c.', 'LlL.', 'LlL.', 'LlL.', 'LLL.'])),
    front: (p, lift) => p.held(o.view, (q) => {
      const f = o.hit;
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

function skirmisher(o: Pose, elite: boolean): Pixels {
  return person(o, {
    head: elite ? 'steel' : 'band', body: elite ? 'mail' : 'jerkin',
    back: (p, lift) => p.part((q) => {
      q.line(4, 8 + lift, 11, 20 + lift, 'w');
      q.line(7, 6 + lift, 13, 19 + lift, 'W');
      q.rect(3, 6 + lift, 2, 3, 'm');
      q.rect(6, 4 + lift, 2, 3, 'M');
    }),
    front: (p, lift) => {
      const f = o.hit;
      // Tall hide shield, the skirmisher's signature silhouette.
      p.part((q) => q.art({ e: 6, se: 4, s: 15, n: 4, ne: 3 }[o.view], 14 + lift, [
        '..11..', '.1222.', '122223', '12cc23', '1cgGc3', '1cGGc3', '12cc23', '122233', '.2233.', '..33..',
      ], elite ? { c: 'm' } : {}));
      p.held(o.view, (q) => {
        const thrown = f !== null && f > 0.62;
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

function monk(o: Pose): Pixels {
  const p = new Pixels(28, 32);
  const f = o.hit;
  const sway = endOn(o.view) ? 0 : Math.round(wave(o.go) * 1.8);
  const step = endOn(o.view) ? Math.round(wave(o.go) * 1.8) : 0;
  const lift = o.go === null ? 0 : -Math.round(Math.abs(wave(o.go)));
  const staff = (): void => p.held(o.view, (q) => {
    // Staff rises and shines through the chant.
    const raise = Math.round(strike(f) * 3) - lift;
    q.line(20, 8 - raise, 20, 26 - raise, 'w');
    q.art(18, 3 - raise + 1, ['.ggg.', 'gG.Gg', 'g.1.g', 'gG.Gg', '.gGg.']);
    q.line(17, 17 + lift, 19, 17 - raise, 'b', 2);
    hand(q, 19, 17 - raise);
    if (f !== null && strike(f) > 0.5) {
      for (const [dx, dy] of [[-5, 0], [5, 0], [-4, -3], [4, -3], [-4, 4], [4, 4]] as const) q.set(20 + dx, 7 - raise + dy, 'y');
    }
  });
  // The shrine is carried before the chest, or handed over at arm's length.
  const relic = (): void => {
    const out = o.act === 'take' || o.act === 'store' ? Math.round((1 - inward(o)) * 6) : -1;
    if (out < 0 && o.load !== 'relic') return;
    p.held(o.view, (q) => q.art(14 + Math.max(0, out), 17 + lift + Math.max(0, out), ['..g..', '.gGg.', 'gyyyG', 'gGgGG', 'GGGGG']));
  };
  if (away(o.view)) { staff(); relic(); }
  p.part((q) => {
    q.rect(11 + sway, FOOT - 2 + step, 3, 2, 'L');
    q.rect(15 - sway, FOOT - 2 - step, 3, 2, 'L');
    q.art(8, 14 + lift, [
      '..bb12bd..', '.bbb12bdd.', 'bbbb123bdd', 'bbbb123bdd', '.bbb123dd.', '.ccccccC..',
      '.bbb123dd.', 'bbbb123ddd', 'bbbb123ddd', 'bbbb223ddd', 'bbddggdddd',
    ]);
  });
  p.part((q) => q.art(9, 6 + lift, headArt('tonsure', o.view)));
  if (!away(o.view)) { staff(); relic(); }
  p.shadow(14, FOOT, 9, 3);
  return p;
}

/** Unknown units: a cloaked soldier carrying a team banner. */
function standardBearer(o: Pose): Pixels {
  return person(o, {
    head: 'leather', body: 'jerkin',
    front: (p, lift) => p.held(o.view, (q) => {
      if (o.hit !== null) {
        const reach = Math.round(thrust(o.hit) * 3);
        q.line(9 + reach, 21 + lift, 25 + reach, 13 + lift, 'w');
        q.set(26 + reach, 12 + lift, 'g');
        banner(q, 17 + reach, 14 + lift, 7, 6, o.hit);
        hand(q, 18, 17 + lift);
        return;
      }
      q.line(19, 2 + lift, 19, 25 + lift, 'w');
      q.set(19, 1 + lift, 'g');
      banner(q, 20, 3 + lift, 7, 6, air(o));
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
  readonly shield?: readonly string[];
  readonly front: (p: Pixels, x: number, y: number) => void;
}

/** A horse from the front and from behind. 1, 2 and 3 become coat colours without barding. */
const HORSE_FRONT = [
  '..B....B..', '..BaBBaA..', '..aajjaA..', '..kajjak..', '..aajjaA..', '...ajjA...', '.12kjjk23.', '1222AA2223', '1222222223',
  '1222222233', '.12222233.', '.g3g3g3g..',
];
const HORSE_BACK = [
  '...1222...', '..122223..', '.12222223.', '1222BB2233', '1222BB2223', '.222BB223.', '.a2aBBa3A.', '..aABBAA..', '...ABBA...',
];
const BARE = { 1: 'a', 2: 'a', 3: 'A', g: 'A' } as const;

function horseEnd(p: Pixels, cx: number, y: number, o: Pose, pale: boolean, barded: boolean): void {
  const swap = { ...(barded ? {} : BARE), ...(pale ? { ...PALE_COAT, ...(barded ? {} : { 1: 'j', 2: 'j', 3: 'J', g: 'J' }) } : {}) };
  p.part((q) => {
    for (const [hip, offset] of [[-4, 0], [2, 0.5]] as const) {
      const raise = o.go === null ? 0 : Math.max(0, Math.round(Math.sin((o.go + offset) * Math.PI * 2) * 3));
      q.rect(cx + hip, y + 8, 2, HOOF - y - 8 - raise, pale ? 'J' : 'A');
      q.rect(cx + hip, HOOF - 2 - raise, 2, 2, pale ? 'N' : 'o');
    }
    q.art(cx - 5, y, o.view === 's' ? HORSE_FRONT : HORSE_BACK, swap);
  });
}

const RIDER_MAIL = ['.M1222N.', 'mM12223N', 'mM12223N', 'lM12233N', '.LlggLL.', '.N1223N.', '..MMN...', '..MNN...', '..LLL...'];
const RIDER_LIGHT = ['.c1222C.', 'cc12223C', 'cl12223C', 'sl1223LS', '.LlggLL.', '.D1223D.', '..DDL...', '..DLL...', '..LLL...'];

function mounted(o: Pose, mount: Mount): Pixels {
  const p = new Pixels(38, 38);
  const f = o.go;
  const lift = Math.round(wave(f, 0.2) * 1.2);
  const [x, y] = [6, 14 + lift];
  const { x: gx, y: gy } = TURN[o.view];
  /** The rider's seat, moved together with the turned horse. */
  const seat: Point = endOn(o.view) ? [13, y - 4] : [x + 5 + Math.round((1 - gx) * 2), y - 4 - Math.round(gy * 2)];
  const rider = (): void => {
    p.part((q) => q.art(seat[0], seat[1], away(o.view) ? mount.torso.map((row) => row.replace(/g/g, 'L')) : mount.torso));
    p.part((q) => q.art(seat[0], seat[1] - 8, headArt(mount.head, o.view)));
  };
  const arms = (): void => {
    const flat = new Pixels(p.width, p.height);
    // Arms are drawn around the hand of the side view, 19 pixels in.
    mount.front(flat, 19, y);
    const turned = new Pixels(p.width, p.height);
    const [dx, dy] = [{ e: 0, se: -1, s: -5, n: 4, ne: 0 }[o.view], 0];
    for (let j = -MARGIN; j < p.height + MARGIN; j++) for (let i = -MARGIN; i < p.width + MARGIN; i++) {
      const c = flat.at(i, j);
      if (c !== EMPTY) turned.set(17 + Math.round((i - 17) * gx) + dx, j + Math.round((i - 17) * gy) + dy, String.fromCharCode(c));
    }
    turned.outline();
    p.over(turned);
    const shield = mount.shield;
    if (shield) p.part((q) => q.art({ e: 9, se: 9, s: 20, n: 10, ne: 9 }[o.view], y - 2, shield));
  };
  if (away(o.view)) arms();
  if (endOn(o.view)) {
    if (o.view === 's') rider();
    horseEnd(p, 17, o.view === 's' ? y : y + 3, o, !!mount.pale, !!mount.barded);
    if (o.view === 'n') rider();
  } else {
    const side = new Pixels(p.width, p.height);
    const coat = mount.pale ? PALE_COAT : {};
    side.part((q) => {
      horseLegs(q, x, y + 13, f, mount.pale ? ['j', 'K', 'N'] : ['a', 'B', 'o']);
      q.art(x, y, HORSE, coat);
      if (mount.barded) q.art(x, y + 5, BARDING);
      else {
        q.art(x + 5, y + 6, ['.1222222.', '12222223.', '122222233', '.g3g3g3g.']);
      }
      q.line(x + 15, y + 7, x + 21, y + 5, 'L'); // reins
    });
    p.over(side.turned(o.view, 17));
    rider();
  }
  if (!away(o.view)) arms();
  p.shadow(17, HOOF, endOn(o.view) ? 9 : 15, endOn(o.view) ? 5 : 3.5);
  return p;
}

function scout(o: Pose): Pixels {
  return mounted(o, {
    head: 'band', torso: RIDER_LIGHT,
    front: (q, x, y) => {
      // A light spear with a pennant: raised to ride, lowered to strike.
      if (o.hit !== null) {
        const reach = Math.round(thrust(o.hit) * 3);
        q.line(x - 7 + reach, y + 1, x + 11 + reach, y - 3, 'w');
        q.rect(x + 11 + reach, y - 4, 3, 1, 'm');
        hand(q, x - 1 + reach, y - 1);
        return;
      }
      q.line(x + 1, y - 13, x - 1, y + 5, 'w');
      q.rect(x + 1, y - 14, 1, 2, 'm');
      banner(q, x + 2, y - 12, 8, 5, air(o));
      hand(q, x - 1, y);
    },
  });
}

function knight(o: Pose, elite: boolean): Pixels {
  return mounted(o, {
    head: elite ? 'helm' : 'steel', torso: RIDER_MAIL, pale: elite, barded: true,
    shield: KITE_SHIELD,
    front: (q, x, y) => {
      // Lance upright to ride, couched and driven forward on the strike.
      const reach = Math.round(thrust(o.hit) * 3);
      const rise = o.hit === null ? 11 : 4;
      const run = o.hit === null ? 6 : 12;
      q.line(x - 5 + reach, y + 2 + rise / 3, x + run + reach, y - rise, 'w');
      q.line(x + run - 1 + reach, y - rise, x + run + 1 + reach, y - rise - 1, 'm', 2);
      q.rect(x - 1 + reach, y - 1, 2, 3, 'g');
    },
  });
}

function horseArcher(o: Pose): Pixels {
  return mounted(o, {
    head: 'hood', torso: RIDER_LIGHT,
    front: (q, x, y) => {
      const f = o.hit;
      const pull = f !== null && f < 0.65 ? Math.round(f * 5) : 0;
      q.line(x + 1, y - 7, x - pull, y - 1, 'c');
      q.line(x - pull, y - 1, x + 1, y + 5, 'c');
      q.art(x + 1, y - 7, ['Ww.', '.w.', '.Ww', '..w', '..w', '..L', '..L', '..w', '..w', '.Ww', '.w.', 'Ww.']);
      if (f !== null && f < 0.65) q.line(x - pull, y - 1, x + 6 - pull, y - 1, 'm');
      hand(q, x - 1 - pull, y - 1);
    },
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

function drawFoam(p: Pixels, hull: Hull, f: Frame, rest: Frame): void {
  // Under way the foam streams past. At anchor it only laps to and fro.
  const drift = f === null ? (rest !== null && rest >= 0.5 ? 1 : 0) : Math.floor(f * 8);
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

/** Fittings of a ship seen along its keel. t runs from 0 at the bow to 1 at the stern. */
interface EndOn {
  readonly half: number;
  readonly sails?: readonly { readonly t: number; readonly w: number; readonly h: number; readonly cloth?: Rig['cloth'] }[];
  readonly oars?: boolean;
  readonly guns?: boolean;
  readonly fire?: boolean;
  readonly castle?: boolean;
  readonly deck?: (p: Pixels, row: (t: number) => number) => void;
}

function shipEnd(o: Pose, e: EndOn): Pixels {
  const p = new Pixels(46, 44);
  const toward = o.view === 's';
  const [cx, top, bottom] = [23, 17, 38];
  const span = bottom - top;
  const row = (t: number): number => Math.round(toward ? bottom - t * span : top + t * span);
  const half = (t: number): number => Math.max(1, Math.round(e.half * Math.min(1, Math.sqrt(t * 2.4)) * (t > 0.75 ? 1 - (t - 0.75) : 1)));
  p.part((q) => {
    for (let y = top; y <= bottom; y++) {
      const w = half(toward ? (bottom - y) / span : (y - top) / span);
      // Planking below the near rim, then the deck itself on top of it.
      for (let x = -w; x < w; x++) for (let n = 1; n <= 4; n++) q.set(cx + x, y + n, n === 1 ? '2' : n === 2 ? '3' : 'V');
      for (let x = -w; x < w; x++) {
        const edge = Math.min(x + w, w - 1 - x);
        q.set(cx + x, y, edge === 0 ? 'V' : edge === 1 ? '1' : (x + y * 2) % 5 === 0 ? 'W' : 'w');
      }
    }
  });
  if (e.oars) p.part((q) => {
    const pull = Math.round(wave(o.go) * 2);
    for (const t of [0.35, 0.5, 0.65, 0.8]) for (const side of [-1, 1]) {
      const [x, y] = [cx + side * half(t), row(t) + 1];
      q.line(x, y, x + side * 6, y + 2 + pull, 'w');
      q.rect(x + side * 6, y + 2 + pull, 2, 2, 'c');
    }
  });
  if (e.castle) p.part((q) => { q.rect(cx - 5, row(0.9) - 6, 10, 6, 'W'); q.rect(cx - 5, row(0.9) - 4, 10, 2, '2'); for (let x = -5; x < 5; x += 3) q.rect(cx + x, row(0.9) - 8, 2, 2, 'w'); });
  if (e.guns) p.part((q) => { for (const t of [0.4, 0.6, 0.8]) for (const side of [-1, 1]) q.rect(cx + side * half(t) - (side < 0 ? 2 : 0), row(t) + 1, 3, 2, 'N'); });
  const deck = e.deck;
  if (deck) p.part((q) => deck(q, row));
  if (e.fire) {
    p.part((q) => q.line(cx - 1, row(0.35), cx - 1, row(0.08), 'G', 3));
    flames(p, cx - 4, toward ? bottom + (o.hit === null ? 3 : 8) : top + 2, o.hit ?? air(o), o.hit !== null);
  }
  for (const sail of [...(e.sails ?? [])].sort((a, b) => row(a.t) - row(b.t))) {
    const base = row(sail.t);
    p.part((q) => { q.rect(cx - 1, base - sail.h - 7, 2, sail.h + 7, 'W'); q.rect(cx - 1, base - sail.h - 7, 1, sail.h + 7, 'w'); });
    p.part((q) => {
      const left = cx - Math.floor(sail.w / 2);
      for (let j = 0; j < sail.h; j++) for (let i = 0; i < sail.w; i++) {
        const belly = Math.round(Math.sin(((i + 0.5) / sail.w) * Math.PI) * (1.6 + wave(o.go) * 0.5));
        const tone = i / sail.w < 0.3 ? 0 : i / sail.w < 0.75 ? 1 : 2;
        const team = sail.cloth === 'striped' ? Math.floor(i / 3) % 2 === 0
          : sail.cloth === 'plain' ? j > sail.h * 0.35 && j < sail.h * 0.68 : !(j === 1 || j === sail.h - 2);
        q.set(left + i, base - sail.h - 4 + j + (toward ? belly : 0), (team ? '123' : 'cCD').charAt(tone));
      }
      q.line(left - 1, base - sail.h - 5, left + sail.w, base - sail.h - 5, 'V');
    });
    p.part((q) => banner(q, cx, base - sail.h - 10, 6, 3, air(o)));
  }
  if (e.guns && o.hit !== null && o.hit > 0.5 && o.hit < 0.8) p.part((q) => { q.oval(cx + e.half + 3, row(0.6), 4, 3, 'z'); q.oval(cx + e.half + 2, row(0.6), 2, 2, 'y'); });
  const water = new Pixels(p.width, p.height);
  water.oval(cx, (top + bottom) / 2 + 3, e.half + 4, span / 2 + 3, '#');
  const drift = o.go === null ? (o.rest !== null && o.rest >= 0.5 ? 1 : 0) : Math.floor(o.go * 6);
  for (let y = top + 4; y <= bottom + 3; y++) if ((y + (toward ? drift : 6 - drift)) % 6 < 3) for (const side of [-1, 1]) {
    water.set(cx + side * (half(Math.min(1, Math.max(0.05, toward ? (bottom + 3 - y) / span : (y - top) / span))) + 2), y, 'u');
  }
  p.under(water);
  return p;
}

function ship(o: Pose, hull: Hull, fittings: (p: Pixels) => void, end: EndOn, after?: (p: Pixels) => void): Pixels {
  if (endOn(o.view)) return shipEnd(o, end);
  const p = new Pixels(46, 44);
  p.part((q) => drawHull(q, hull));
  fittings(p);
  if (after) after(p);
  drawFoam(p, hull, o.go, o.rest);
  return p.turned(o.view, 23);
}

/** A crate between the shore or ground and the deck, only while it changes hands. */
function handover(p: Pixels, o: Pose, from: Point, to: Point): void {
  if (o.act !== 'load' && o.act !== 'unload') return;
  const t = inward(o);
  const y = from[1] + (to[1] - from[1]) * t - Math.sin(t * Math.PI) * 4;
  p.part((q) => crate(q, Math.round(from[0] + (to[0] - from[0]) * t), Math.round(y)));
}
/** A soldier on a gangplank, only while somebody really boards or lands. */
function gangplank(p: Pixels, o: Pose, from: Point, to: Point): void {
  if (o.act !== 'board' && o.act !== 'land') return;
  const t = inward(o);
  p.part((q) => q.line(from[0], from[1], to[0], to[1], 'w', 2));
  p.part((q) => q.art(Math.round(from[0] + (to[0] - from[0]) * t) - 2, Math.round(from[1] + (to[1] - from[1]) * t) - 7,
    ['.mM.', 'mMMN', '.sS.', '1223', '1223', '2233', '.LL.']));
}
const GOLD_PILE = ['.gg.', 'gGgG', 'GgGG'];
const FISH_BASKET = ['.M.mM.', 'mMMmMM', 'FfFfFE', '.EEEE.'];
const crate = (p: Pixels, x: number, y: number): void => p.art(x, y, ['wwwwV', 'wWWWV', 'wWwWV', 'VVVVV']);
const barrel = (p: Pixels, x: number, y: number): void => p.art(x, y, ['.ww.', 'NMMN', 'wwWV', 'NMNN', '.WV.']);

function fishingShip(o: Pose): Pixels {
  return ship(o, { from: 9, to: 37, deck: 28, stern: 3, bow: 5 }, (p) => {
    drawSail(p, { x: 26, top: 11, width: 10, height: 11, cloth: 'striped' }, air(o));
    p.part((q) => {
      // Fisher with a net over the side.
      q.art(12, 13, HEADS.straw);
      q.art(12, 21, BODIES.tunic.slice(0, 5));
    });
    p.part((q) => {
      if (o.load === 'food') q.art(19, 22, FISH_BASKET);
      // The net is only over the side while fish are really being caught.
      if (o.act !== 'fish') { q.art(28, 22, ['.CcC.', 'CcCcC', 'cCcCc']); return; }
      const dip = Math.round(strike(o.hit) * 3);
      q.line(13, 24, 6, 20 + dip, 'w');
      for (let j = 0; j < 9; j++) for (let i = 0; i < 6; i++) if ((i + j) % 2 === 0) q.set(3 + i, 22 + dip + j, 'C');
    });
    handover(p, o, [2, 33], [18, 21]);
  }, {
    half: 6, sails: [{ t: 0.4, w: 11, h: 9, cloth: 'striped' }],
    deck: (q, row) => {
      q.art(19, row(0.85) - 9, headArt('straw', o.view));
      if (o.load === 'food') q.art(20, row(o.view === 's' ? 0.2 : 0.6) - 2, FISH_BASKET);
      handover(q, o, [33, row(0.6) + 4], [21, row(0.6) - 2]);
      if (o.act !== 'fish') return;
      const dip = Math.round(strike(o.hit) * 3);
      q.line(27, row(0.75), 33, row(0.75) + dip, 'w');
      for (let y = 0; y < 8; y++) for (let x = 0; x < 6; x++) if ((x + y) % 2 === 0) q.set(31 + x, row(0.75) + 1 + dip + y, 'C');
    },
  });
}

function transportShip(o: Pose): Pixels {
  return ship(o, { from: 3, to: 42, deck: 27, stern: 6, bow: 6 }, (p) => {
    p.part((q) => {
      for (const x of [9, 13, 30, 34]) {
        if (o.load === 'crew') q.art(x, 19, ['.mM.', 'mMMN', '.sS.', '1223', '1223', '2233']);
        else q.art(x, 22, ['wwww', 'V..V']);
      }
    });
    drawSail(p, { x: 22, top: 8, width: 14, height: 11, cloth: 'plain' }, air(o));
    gangplank(p, o, [44, 38], [36, 25]);
  }, {
    half: 9, sails: [{ t: 0.5, w: 16, h: 9, cloth: 'plain' }],
    deck: (q, row) => { for (const t of [0.3, 0.85]) for (const x of [17, 21, 25]) q.art(x, row(t) - (o.load === 'crew' ? 4 : 1), o.load === 'crew' ? ['.mM.', 'mMMN', '.sS.', '1223'] : ['wwww', 'V..V']); gangplank(q, o, [40, row(0.5) + 5], [29, row(0.5)]); },
  });
}

function tradeShip(o: Pose): Pixels {
  return ship(o, { from: 4, to: 41, deck: 27, stern: 7, bow: 6 }, (p) => {
    drawSail(p, { x: 23, top: 8, width: 15, height: 13, cloth: 'striped' }, air(o));
    p.part((q) => { crate(q, 9, 21); crate(q, 13, 23); });
    p.part((q) => { barrel(q, 32, 21); if (o.load === 'gold') q.art(27, 22, GOLD_PILE); });
    handover(p, o, [1, 33], [15, 20]);
  }, {
    half: 8, sails: [{ t: 0.5, w: 16, h: 11, cloth: 'striped' }],
    deck: (q, row) => { crate(q, 18, row(0.85) - 3); barrel(q, 24, row(0.85) - 4); if (o.load === 'gold') q.art(21, row(0.25) - 2, GOLD_PILE); handover(q, o, [36, row(0.6) + 4], [24, row(0.6) - 3]); },
  });
}

/** Stands up on deck to shoot. The arrow leaves with the release and not before. */
function bowman(p: Pixels, o: Pose, x: number, y: number): void {
  const f = o.hit ?? 0;
  const pull = f < 0.65 ? Math.round(Math.min(1, f / 0.6) * 2) : 0;
  p.art(x, y, ['.22..', '2sS..', '1223.', '1223.', '2233.']);
  p.line(x + 6, y - 1, x + 7, y + 2, 'w');
  p.line(x + 7, y + 2, x + 6, y + 5, 'w');
  p.line(x + 6, y - 1, x + 5 - pull, y + 2, 'c');
  p.line(x + 5 - pull, y + 2, x + 6, y + 5, 'c');
  if (f < 0.65) p.line(x + 5 - pull, y + 2, x + 9 - pull, y + 2, 'm');
}

function galley(o: Pose, war: boolean): Pixels {
  const hull: Hull = { from: 2, to: 42, deck: 28, stern: war ? 9 : 7, bow: war ? 5 : 8 };
  return ship(o, hull, (p) => {
    drawSail(p, { x: war ? 26 : 22, top: 8, width: war ? 16 : 15, height: 14 }, air(o));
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
  }, {
    half: war ? 8 : 7, oars: true, castle: war, sails: [{ t: 0.45, w: war ? 18 : 15, h: 12 }],
    deck: (q, row) => { if (o.hit !== null) bowman(q, o, 20, o.view === 's' ? row(0.12) - 9 : row(0.6) - 4); },
  }, (p) => {
    drawOars(p, hull, o.go);
    if (o.hit !== null) p.part((q) => bowman(q, o, 35, 14));
    if (war) p.part((q) => { for (let x = 13; x < 36; x += 6) q.art(x, 28, ['.mm.', 'm12M', 'm23N', '.NN.']); });
  });
}

function fireShip(o: Pose, heavy: boolean): Pixels {
  const hull: Hull = { from: 3, to: 38, deck: 28, stern: 7, bow: 3 };
  return ship(o, hull, (p) => {
    if (heavy) drawSail(p, { x: 15, top: 10, width: 13, height: 12 }, air(o));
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
      banner(q, 10, 13, 9, 6, air(o));
      barrel(q, 16, 22);
    });
    if (o.hit !== null) flames(p, 38, 24, o.hit, true);
    else flames(p, 39, 21, air(o), false);
    flames(p, 26, 19, air(o), false);
  }, {
    half: 7, oars: true, fire: true, sails: heavy ? [{ t: 0.7, w: 14, h: 10 }] : [],
    deck: (q, row) => { if (!heavy) { barrel(q, 21, row(0.7) - 3); q.rect(20, row(0.9) - 13, 1, 12, 'w'); banner(q, 21, row(0.9) - 13, 8, 5, air(o)); } },
  }, (p) => drawOars(p, hull, o.go));
}

function cannonGalleon(o: Pose): Pixels {
  return ship(o, { from: 2, to: 42, deck: 27, stern: 11, bow: 7 }, (p) => {
    drawSail(p, { x: 13, top: 9, width: 11, height: 11 }, air(o));
    drawSail(p, { x: 28, top: 7, width: 13, height: 13 }, air(o));
  }, { half: 8, guns: true, sails: [{ t: 0.35, w: 15, h: 11 }, { t: 0.8, w: 12, h: 9 }] }, (p) => {
    p.part((q) => {
      for (const x of [12, 19, 26, 33]) { q.rect(x, 30, 3, 3, 'N'); q.rect(x + 1, 31, 1, 1, 'k'); }
    });
    if (o.hit !== null && o.hit > 0.5 && o.hit < 0.8) p.part((q) => { q.oval(35, 32, 4, 3, 'z'); q.oval(34, 32, 2, 2, 'y'); });
  });
}

function demolitionShip(o: Pose): Pixels {
  return ship(o, { from: 6, to: 40, deck: 28, stern: 4, bow: 4 }, (p) => {
    p.part((q) => { q.rect(11, 12, 1, 14, 'w'); banner(q, 12, 12, 9, 6, air(o)); });
    p.part((q) => { for (const x of [17, 22, 27]) barrel(q, x, 22); barrel(q, 20, 18); barrel(q, 25, 18); });
    flames(p, 24, 18, o.hit ?? air(o), o.hit !== null);
  }, {
    half: 7,
    deck: (q, row) => { for (const [x, t] of [[18, 0.4], [24, 0.4], [18, 0.65], [24, 0.65], [21, 0.9]] as const) barrel(q, x, row(t) - 3); flames(q, 19, row(0.5) - 3, o.hit ?? air(o), o.hit !== null); },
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

function engine(o: Pose, draw: (p: Pixels) => void, end: (p: Pixels) => void, reach = 18): Pixels {
  const p = new Pixels(42, 38);
  if (endOn(o.view)) {
    end(p);
    pennant(p, 29, 3, 16, air(o));
    p.shadow(20, AXLE, 12, 5);
    return p;
  }
  draw(p);
  p.shadow(20, AXLE, reach, 4);
  return p.turned(o.view, 20);
}

/** Two wheels seen along the axle's road, with treads that move only when rolling. */
function wheelsEnd(p: Pixels, half: number, go: Frame, tall = 8): void {
  p.part((q) => {
    for (const x of [20 - half - 3, 20 + half]) {
      q.rect(x, AXLE - tall, 3, tall, 'W');
      for (let y = 0; y < tall; y++) if ((y + Math.floor((go ?? 0) * 8)) % 4 === 0) q.rect(x, AXLE - tall + y, 3, 1, 'V');
    }
  });
}

/** Near-far position of a throwing arm's tip on the picture. */
function armEnd(view: View, x: number, y: number, degrees: number, length: number): Point {
  const a = (degrees * Math.PI) / 180;
  return [x, y + Math.sin(a) * length + Math.cos(a) * length * TURN[view].y];
}

function ram(o: Pose): Pixels {
  return engine(o, (p) => {
    p.part((q) => {
      const push = Math.round(thrust(o.hit) * 3);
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
    pennant(p, 11, -4, 9, air(o));
    for (const x of [9, 19, 29]) wheel(p, x, o.go);
  }, (p) => {
    wheelsEnd(p, 9, o.go);
    p.part((q) => {
      q.rect(12, 18, 16, 10, 'k');
      for (let y = 0; y < 15; y++) {
        const half = 2 + Math.round(y * 0.7);
        for (let x = -half; x < half; x++) q.set(20 + x, 5 + y, y > 12 ? 'L' : Math.abs(x + 0.5) < 3 ? (x < 0 ? '1' : '2') : (x + y) % 5 === 0 ? 'L' : 'l');
      }
    });
    // The log is only seen from the side that it strikes.
    if (o.view === 's') p.part((q) => {
      const y = 24 + Math.round(thrust(o.hit) * 3);
      q.oval(20, y, 4, 4, 'N'); q.oval(20, y, 2.6, 2.6, 'M'); q.oval(19.5, y - 0.5, 1.4, 1.4, 'm');
    });
    // From behind, its other end swings in the opening.
    else p.part((q) => { const y = 23 - Math.round(thrust(o.hit) * 2); q.rect(18, y, 5, 4, 'W'); q.rect(18, y, 5, 1, 'w'); });
  });
}

/** Angle of the mangonel's arm: cocked, thrown, wound down again. */
function throwing(f: Frame): number {
  return f === null ? -150 : f < 0.5 ? -165 : f < 0.65 ? -165 + ((f - 0.5) / 0.15) * 85 : -80 - ((f - 0.65) / 0.35) * 70;
}

function mangonel(o: Pose, heavy: boolean): Pixels {
  return engine(o, (p) => {
    p.part((q) => {
      q.quad([8, 19], [32, 19], [36, 25], [4, 25], (s) => (s % 6 === 0 ? 'V' : 'w'));
      q.rect(4, 25, 33, 3, 'W');
      q.rect(4, 27, 33, 1, 'V');
    });
    const f = o.hit;
    p.part((q) => {
      q.line(15, 23, 25, 9, 'W', 3);
      q.line(33, 23, 26, 9, 'V', 2);
      q.rect(22, 8, 7, 3, 'l');
    });
    p.part((q) => {
      const [x, y] = polar(20, 22, throwing(f), 17);
      q.line(20, 22, x, y, 'w', 2);
      q.oval(x + 1, y, 3.4, 2.6, 'V');
      if (f === null || f < 0.55) q.oval(x + 1, y - 1.5, 2.6, 2.4, (s) => (s < 0 ? 'r' : 'Q'));
      q.rect(18, 20, 5, 4, heavy ? 'M' : 'l');
    });
    p.part((q) => q.art(23, 19, ['1111111', '1222223', '.12223.', '..123..']));
    pennant(p, 28, 1, 8, air(o));
    for (const x of [9, 31]) wheel(p, x, o.go, heavy ? 5 : 4);
  }, (p) => {
    const f = o.hit;
    wheelsEnd(p, 9, o.go, heavy ? 10 : 8);
    p.part((q) => { q.rect(11, 19, 18, 9, 'W'); q.rect(11, 19, 18, 1, 'w'); q.rect(11, 26, 18, 2, 'V'); q.rect(16, 22, 8, 4, '2'); });
    p.part((q) => { q.line(13, 22, 15, 9, 'W', 2); q.line(26, 22, 24, 9, 'V', 2); q.rect(14, 8, 13, 3, 'l'); });
    p.part((q) => {
      const [x, y] = armEnd(o.view, 20, 21, throwing(f), 17);
      q.line(19, 21, x - 1, y, 'w', 2);
      q.oval(x, y, 3.4, 2.6, 'V');
      if (f === null || f < 0.55) q.oval(x, y - 1.5, 2.6, 2.4, (a) => (a < 0 ? 'r' : 'Q'));
    });
  });
}

function scorpion(o: Pose): Pixels {
  return engine(o, (p) => {
    p.part((q) => { q.line(18, 21, 11, 28, 'W', 2); q.line(20, 21, 29, 28, 'V', 2); });
    p.part((q) => {
      const loose = o.hit !== null && o.hit > 0.55;
      q.line(8, 21, 30, 15, 'W', 3);
      q.line(8, 21, 30, 15, 'w');
      q.art(25, 7, ['.NM..', '..NM.', '..wW.', '...wW', '...wW', '...wW', '...wW', '...wW', '...wW', '..wW.', '..wW.', '..NM.', '.NM..']);
      q.line(26, 8, loose ? 28 : 17, loose ? 14 : 18, 'c');
      q.line(26, 19, loose ? 28 : 17, loose ? 16 : 18, 'c');
      if (!loose) { q.line(17, 17, 35, 12, 'm'); q.rect(34, 11, 3, 2, 'm'); }
    });
    p.part((q) => q.art(12, 19, ['11111', '12223', '12223', '.123.', '..2..']));
    pennant(p, 9, 6, 15, air(o));
    for (const x of [10, 29]) wheel(p, x, o.go);
  }, (p) => {
    const [ahead, loose] = [o.view === 's' ? 1 : -1, o.hit !== null && o.hit > 0.55];
    wheelsEnd(p, 7, o.go);
    p.part((q) => { q.rect(18, 14, 4, 13, 'W'); q.rect(18, 14, 1, 13, 'w'); q.rect(14, 24, 12, 3, 'V'); q.rect(16, 20, 8, 3, '2'); });
    p.part((q) => {
      for (let i = -10; i <= 10; i++) q.rect(20 + i, 17 - ahead * Math.round((i * i) / 18), 1, 2, Math.abs(i) > 7 ? 'N' : 'W');
      const back = loose ? 17 - ahead * 5 : 17 - ahead * 9;
      q.line(10, 17 - ahead * 5, 20, back, 'c');
      q.line(20, back, 30, 17 - ahead * 5, 'c');
      if (!loose) { q.line(20, 17 - ahead * 9, 20, 17 + ahead * 7, 'm'); q.rect(19, 17 + ahead * 7, 3, 2, 'M'); }
    });
  });
}

function trebuchet(o: Pose): Pixels {
  const p = new Pixels(42, 48);
  const f = o.hit;
  const angle = f === null || f < 0.5 ? 140 : f < 0.7 ? 140 + ((f - 0.5) / 0.2) * 120 : 260 - ((f - 0.7) / 0.3) * 120;
  if (endOn(o.view)) {
    p.part((q) => { q.rect(9, 38, 24, 3, 'W'); q.rect(9, 38, 24, 1, 'w'); q.rect(9, 41, 24, 2, 'V'); });
    p.part((q) => { q.line(10, 38, 15, 14, 'w', 3); q.line(30, 38, 25, 14, 'W', 3); q.rect(14, 13, 14, 3, 'V'); });
    p.part((q) => {
      const [x, y] = armEnd(o.view, 21, 15, angle, 21);
      const [, by] = armEnd(o.view, 21, 15, angle + 180, 8);
      q.line(20, by, x - 1, y, 'w', 2);
      q.rect(16, by, 10, 7, 'Q'); q.rect(16, by, 10, 2, 'R'); q.rect(16, by + 3, 10, 2, '2');
      q.oval(x, y + 2, 2.5, 2.5, 'r');
    });
    p.part((q) => { q.rect(27, 4, 1, 10, 'w'); banner(q, 28, 4, 8, 5, air(o)); });
    p.shadow(21, 42, 14, 5);
    return p;
  }
  p.part((q) => { q.rect(5, 38, 32, 3, 'W'); q.rect(5, 38, 32, 1, 'w'); q.rect(9, 41, 28, 2, 'V'); });
  p.part((q) => {
    q.line(9, 38, 20, 14, 'w', 3);
    q.line(32, 38, 22, 14, 'W', 3);
    q.line(14, 30, 28, 30, 'V', 2);
  });
  p.part((q) => {
    const [x, y] = polar(21, 15, angle, 21);
    const [bx, by] = polar(21, 15, angle + 180, 8);
    q.line(bx, by, x, y, 'w', 2);
    q.rect(bx - 4, by, 9, 7, 'Q');
    q.rect(bx - 4, by, 9, 2, 'R');
    q.rect(bx - 4, by + 3, 9, 2, '2');
    q.oval(x + 1, y + 2, 2.5, 2.5, 'r');
  });
  p.part((q) => { q.rect(20, 5, 1, 10, 'w'); banner(q, 21, 4, 9, 5, air(o)); });
  p.shadow(21, 42, 19, 4);
  return p.turned(o.view, 21);
}

function bombard(o: Pose): Pixels {
  return engine(o, (p) => {
    const kick = o.hit !== null && o.hit > 0.5 && o.hit < 0.8 ? -2 : 0;
    p.part((q) => { q.line(4, 28, 20, 22, 'W', 3); q.line(4, 28, 20, 22, 'w'); });
    p.part((q) => {
      q.line(12 + kick, 21, 32 + kick, 13, 'N', 6);
      q.line(12 + kick, 21, 32 + kick, 13, 'M', 2);
      q.rect(18 + kick, 17, 2, 8, 'g');
      q.rect(26 + kick, 14, 2, 8, 'g');
      q.rect(35 + kick, 13, 2, 6, 'k');
    });
    if (kick) p.part((q) => { q.oval(37, 14, 3.5, 3.5, 'z'); q.oval(36, 15, 2, 2, 'y'); });
    pennant(p, 7, 10, 17, air(o));
    wheel(p, 20, o.go, 5);
  }, (p) => {
    const toward = o.view === 's';
    const shot = o.hit !== null && o.hit > 0.5 && o.hit < 0.8;
    wheelsEnd(p, 6, o.go, 10);
    p.part((q) => { q.rect(14, 23, 12, 4, 'W'); q.rect(14, 23, 12, 1, 'w'); q.rect(16, 25, 8, 2, '2'); });
    p.part((q) => {
      const y = 18 + (shot ? (toward ? -1 : 1) : 0);
      q.rect(16, toward ? y - 5 : y - 7, 8, 9, 'N'); q.rect(17, toward ? y - 5 : y - 7, 2, 9, 'M');
      q.rect(16, y - 3, 8, 1, 'g');
      q.oval(20, y + 2, 4.5, 4.5, 'N'); q.oval(20, y + 2, 3.2, 3.2, toward ? 'M' : 'G');
      q.oval(20, y + 2, 2, 2, toward ? 'k' : 'g');
    });
    if (shot) p.part((q) => { const y = toward ? 27 : 7; q.oval(20, y, 4.5, 3.5, 'z'); q.oval(20, y, 2.4, 2, 'y'); });
  });
}

function siegeTower(o: Pose): Pixels {
  const p = new Pixels(42, 58);
  const ground = 51;
  if (endOn(o.view)) {
    p.part((q) => {
      q.quad([12, 12], [30, 12], [32, 48], [10, 48], (a, b) => (b % 8 === 0 ? 'V' : a % 4 === 0 ? 'W' : 'w'));
      q.rect(12, 9, 18, 3, 'W');
      for (let x = 12; x < 30; x += 4) q.rect(x, 7, 2, 2, 'w');
      q.quad([16, 26], [26, 26], [26, 42], [16, 42], (a, b) => (b > 13 ? 'g' : a < 3 ? '1' : a < 7 ? '2' : '3'));
      // The drop bridge is on the front.
      if (o.view === 's') { q.rect(16, 15, 10, 8, 'k'); q.rect(16, 21, 10, 3, 'W'); }
    });
    p.part((q) => { q.rect(20, 0, 1, 8, 'w'); banner(q, 21, 0, 8, 5, air(o)); });
    p.shadow(21, ground - 2, 14, 5);
    return p;
  }
  p.part((q) => {
    q.quad([9, 14], [23, 17], [24, 48], [7, 45], (s, t) => (t % 8 === 0 ? 'V' : s % 4 === 0 ? 'W' : 'w'));
    q.quad([23, 17], [33, 13], [35, 44], [24, 48], (s, t) => (t % 8 === 0 || s % 4 === 0 ? 'V' : 'W'));
    q.quad([9, 14], [19, 10], [33, 13], [23, 17], 'w');
    q.quad([11, 20], [21, 22], [21, 37], [11, 35], (s, t) => (t > 12 ? 'g' : s < 3 ? '1' : s < 8 ? '2' : '3'));
    q.rect(26, 23, 5, 6, 'k');
  });
  p.part((q) => { q.rect(20, 2, 1, 10, 'w'); banner(q, 21, 2, 8, 5, air(o)); });
  for (const [x, y] of [[11, 46], [22, 49], [32, 45]] as const) p.part((q) => { q.oval(x, y, 3.5, 3.5, 'W'); q.oval(x, y, 2, 2, 'V'); });
  p.shadow(21, ground - 2, 17, 5);
  return p.turned(o.view, 21);
}

function tradeCart(o: Pose): Pixels {
  const p = new Pixels(46, 38);
  const lift = Math.round(wave(o.go, 0.2) * 0.8);
  if (endOn(o.view)) {
    const toward = o.view === 's';
    const canvas = new Pixels(p.width, p.height);
    wheelsEnd(canvas, 8, o.go, 10);
    canvas.part((q) => {
      q.rect(12, 21, 16, 7, 'W'); q.rect(12, 21, 16, 1, 'w');
      for (let x = -9; x < 9; x++) {
        const height = Math.round(12 * Math.sqrt(1 - Math.pow((x + 0.5) / 9.5, 2)));
        for (let y = 0; y < height; y++) q.set(20 + x, 21 - y, height - y < 4 || Math.abs(x + 0.5) > 6 ? (Math.floor((x + 9) / 3) % 2 ? '2' : 'c') : 'k');
      }
      if (o.load === 'gold') q.art(16, 17, ['.gg.gg..', 'gGgGgGg.', 'GgGGgGG.', 'GGGGGGG.']);
    });
    handover(canvas, o, [30, 28], [17, 18]);
    const at = (dy: number): void => { for (let y = -MARGIN; y < p.height + MARGIN; y++) for (let x = -MARGIN; x < p.width + MARGIN; x++) { const c = canvas.at(x, y); if (c !== EMPTY) p.set(x + 3, y + dy, String.fromCharCode(c)); } };
    // Whichever of the two is farther away is drawn first.
    if (toward) { at(-6); horseEnd(p, 23, 14 + lift, o, false, false); } else { horseEnd(p, 23, 2 + lift, { ...o, view: 'n' }, false, false); at(0); }
    p.shadow(23, AXLE + 1, 13, 5);
    return p;
  }
  p.part((q) => {
    horseLegs(q, 23, 26 + lift, o.go, ['a', 'B', 'o']);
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
  if (o.load === 'gold') p.part((q) => { q.art(17, 17, ['.gg.', 'gGgG', 'GgGG', 'GGGG']); });
  wheel(p, 13, o.go, 5);
  handover(p, o, [-6, 27], [3, 18]);
  p.shadow(22, AXLE + 1, 20, 4);
  return p.turned(o.view, 23);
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
  readonly draw: (o: Pose) => Sprite;
}

interface Sprite {
  readonly width: number;
  readonly anchorX: number;
  readonly anchorY: number;
  /** Rectangles x, y, w, h per colour, which never overlap. */
  readonly layers: readonly { readonly color: string; readonly rects: readonly number[] }[];
}

/** `cut` is the row down to which the body moves with its breath. Engines have none, only their pennant. */
const mobile = (paint: (o: Pose) => Pixels, ground: number, cut = 0): Model => ({
  structure: false,
  draw: (o) => {
    const p = paint(o);
    if (cut && o.rest !== null && o.rest >= 0.5) p.sink(cut);
    return bake(p, p.width / 2, ground);
  },
});

const building = (paint: Building): Model => ({
  structure: true,
  draw: (o) => { const s = paint(o.hit); return bake(s.p, s.cx, s.cy); },
});

const foot = (paint: (o: Pose) => Pixels): Model => mobile(paint, FOOT, FOOT - 6);
const rider = (paint: (o: Pose) => Pixels): Model => mobile(paint, HOOF - 1, HOOF - 6);
const vessel = (paint: (o: Pose) => Pixels): Model => mobile(paint, WATERLINE - 1, WATERLINE - 3);
const siege = (paint: (o: Pose) => Pixels): Model => mobile(paint, AXLE - 1);

const MODELS = {
  villager: foot(villager),
  militia: foot((o) => swordsman(o, 0)),
  swordsman: foot((o) => swordsman(o, 1)),
  champion: foot((o) => swordsman(o, 2)),
  spearman: foot((o) => spearman(o, false)),
  pikeman: foot((o) => spearman(o, true)),
  archer: foot(archer),
  crossbowman: foot(crossbowman),
  skirmisher: foot((o) => skirmisher(o, false)),
  elite_skirmisher: foot((o) => skirmisher(o, true)),
  monk: foot(monk),
  scout: rider(scout),
  knight: rider((o) => knight(o, false)),
  cavalier: rider((o) => knight(o, true)),
  horse_archer: rider(horseArcher),
  fishing_ship: vessel(fishingShip),
  transport: vessel(transportShip),
  trade_ship: vessel(tradeShip),
  galley: vessel((o) => galley(o, false)),
  war_galley: vessel((o) => galley(o, true)),
  fire_ship: vessel((o) => fireShip(o, false)),
  heavy_fire_ship: vessel((o) => fireShip(o, true)),
  cannon_galleon: vessel(cannonGalleon),
  demolition_ship: vessel(demolitionShip),
  ram: siege(ram),
  mangonel: siege((o) => mangonel(o, false)),
  onager: siege((o) => mangonel(o, true)),
  scorpion: siege(scorpion),
  trebuchet: mobile(trebuchet, 41),
  bombard: siege(bombard),
  siege_tower: mobile(siegeTower, 47),
  trade_cart: mobile(tradeCart, AXLE - 1, 20),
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
  [/hand_cannon/, 'crossbowman'],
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
  [/scout|hussar|light_cav|lancer/, 'scout'],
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
  const byName = isModelName(name) ? name : NAME_RULES.find(([rule]) => rule.test(name))?.[1];
  const model = byName ?? byGroup ?? 'soldier';
  if (resolved.size >= CACHE_LIMIT) resolved.clear();
  resolved.set(key, model);
  return model;
}

/** Which artwork stands for a kind, and how sure that is. A stand-in is never passed off as the real thing. */
export function artwork(kind: string, group: string): { readonly model: string; readonly basis: 'own' | 'shared' | 'group' | 'neutral' } {
  const model = resolveModel(kind, group);
  const name = kind.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_');
  const basis = name === model ? 'own' : NAME_RULES.find(([rule]) => rule.test(name))?.[1] === model ? 'shared'
    : GROUP_MODELS[group] === model ? 'group' : 'neutral';
  return { model, basis };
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

const MOBILE_FRAMES = 10;
const STRUCTURE_FRAMES = 6;

/** What a unit is doing on the picture. Everything is optional: nothing known means standing. */
export interface Look {
  /** 0..7, clockwise from east. Buildings keep one orientation. */
  readonly face?: number | null;
  readonly act?: Motion;
  /** 0..1 in the stride or work cycle. A shot is prepared below 0.5 and carried out above it. */
  readonly phase?: number;
  /** What is known to be carried: a resource, a relic, or 'crew' for passengers. */
  readonly load?: string;
}

/** Seen half from the front, whoever owns the unit, until a heading is known. */
const DEFAULT_FACE = 1;
const COMBAT: readonly Motion[] = ['aim', 'strike'];
const REST_FRAMES = 4;
/** What each model can be seen to carry. */
const CARGO: Partial<Readonly<Record<ModelName, readonly string[]>>> = {
  villager: Object.keys(LOADS), fishing_ship: ['food'], trade_cart: ['gold'], trade_ship: ['gold'], monk: ['relic'], transport: ['crew'],
};
const DEEDS: Partial<Readonly<Record<ModelName, readonly Motion[]>>> = {
  villager: ['chop', 'mine', 'farm', 'forage', 'hunt', 'fish', 'gather', 'build', 'repair', 'unload', 'take', 'store'],
  fishing_ship: ['fish', 'unload'], monk: ['heal', 'take', 'store'], transport: ['board', 'land'],
  trade_cart: ['load', 'unload'], trade_ship: ['load', 'unload'],
};

/** Motions that a model has artwork for. Others show it standing instead of doing something else. */
function motionFor(name: ModelName, act: Motion): Motion {
  return act === 'idle' || act === 'walk' || COMBAT.includes(act) || DEEDS[name]?.includes(act) ? act : 'idle';
}

/** Bounded by construction: headings x motions x frames per model, baked on first use. */
const sprites = new Map<string, Sprite>();

function spriteFor(name: ModelName, look: Look): Sprite {
  const model: Model = MODELS[name];
  const cycle = look.phase !== undefined && Number.isFinite(look.phase) ? look.phase - Math.floor(look.phase) : 0;
  const act = look.act ?? 'idle';
  if (model.structure) {
    const frame = act === 'produce' ? Math.min(STRUCTURE_FRAMES - 1, Math.floor(cycle * STRUCTURE_FRAMES)) : -1;
    return cached(`${name}:${frame}`, () => model.draw({ view: 'e', act, go: null, rest: null, hit: frame < 0 ? null : frame / STRUCTURE_FRAMES, load: '' }));
  }
  const motion = motionFor(name, act);
  const view = HEADINGS[look.face ?? DEFAULT_FACE]?.[0] ?? 'se';
  // Without a phase the picture is still: portraits, drafts, and units whose doings are unknown.
  const frames = motion === 'idle' ? (look.phase === undefined ? 0 : REST_FRAMES) : MOBILE_FRAMES;
  const frame = Math.min(frames - 1, Math.floor(cycle * frames));
  const at = frame < 0 ? null : frame / frames;
  // Working hands are empty. A handover shows its own piece.
  const shown = name === 'villager' ? motion === 'idle' || motion === 'walk' : !HANDOVER.includes(motion) || name === 'transport';
  const load = shown && look.load && CARGO[name]?.includes(look.load) ? look.load : '';
  const kind = COMBAT.includes(motion) ? 'strike' : motion;
  return cached(`${name}:${view}:${kind}:${frame}:${load}`, () => model.draw({
    view, act: kind, load, go: motion === 'walk' ? at : null, rest: motion === 'idle' ? at : null,
    hit: motion === 'walk' || motion === 'idle' ? null : at,
  }));
}

function cached(key: string, draw: () => Sprite): Sprite {
  let sprite = sprites.get(key);
  if (!sprite) {
    sprite = draw();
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
  const s=spriteFor(name,{});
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

/** One sprite in its colours at one scale, ready to copy. `null` was drawn once and is made on the next use. */
type Print = { readonly picture: HTMLCanvasElement; readonly left: number; readonly top: number } | null;
let prints = new Map<string, Print>();
let printed = 0;
const serial = new WeakMap<Sprite, number>();
let serials = 0;
/** Longest side of a copy, pixels of all copies together, and their number. Then the cache starts anew. */
const PRINT_SIDE = 320, PRINT_PIXELS = 8e6, PRINT_COUNT = 4000;

/**
 * Hundreds of rectangles per unit and paint become one copy. Offsets are whole device pixels from a whole
 * origin, so the copy has the same pixels. Without a document (tests) or for huge sprites there is none.
 */
function printOf(sprite: Sprite, color: string, scaleX: number, scaleY: number, direction: number,
                 fill: (ctx: CanvasRenderingContext2D, x: number, y: number) => void): Print {
  if (typeof document === 'undefined') return null;
  let id = serial.get(sprite);
  if (id === undefined) serial.set(sprite, id = ++serials);
  const key = `${id}|${color}|${scaleX}|${scaleY}|${direction}`;
  const known = prints.get(key);
  if (known) return known;
  if (known === undefined) {
    if (prints.size >= PRINT_COUNT) { prints = new Map(); printed = 0; }
    prints.set(key, null);
    return null;
  }
  let [left, top, right, bottom] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const { rects } of sprite.layers) for (let i = 0; i < rects.length; i += 4) {
    const a = ((rects[i] ?? 0) - sprite.anchorX) * scaleX * direction, b = a + (rects[i + 2] ?? 0) * scaleX * direction;
    left = Math.min(left, a, b); right = Math.max(right, a, b);
    top = Math.min(top, ((rects[i + 1] ?? 0) - sprite.anchorY) * scaleY);
    bottom = Math.max(bottom, ((rects[i + 1] ?? 0) - sprite.anchorY + (rects[i + 3] ?? 0)) * scaleY);
  }
  left = Math.floor(left) - 1; top = Math.floor(top) - 1;
  const width = Math.ceil(right) + 1 - left, height = Math.ceil(bottom) + 1 - top;
  if (!(width > 0 && height > 0 && width <= PRINT_SIDE && height <= PRINT_SIDE)) return null;
  if (printed + width * height > PRINT_PIXELS) { prints = new Map(); printed = 0; }
  const picture = document.createElement('canvas');
  picture.width = width; picture.height = height;
  const ctx = picture.getContext('2d');
  if (!ctx) return null;
  fill(ctx, -left, -top);
  const print = { picture, left, top };
  prints.set(key, print); printed += width * height;
  return print;
}

/**
 * Draws one unit or building.
 *
 * @param x,y    centre of the footprint in CSS pixels
 * @param size   total sprite width in CSS pixels (within 10%, see `evenScale`);
 *               height follows the artwork
 * @param color  any CSS colour, used for tabards, sails, roofs and banners
 * @param look   heading, motion and load
 */
export function drawUnit(
  ctx: CanvasRenderingContext2D, kind: string, group: string, x: number, y: number,
  size: number, color: string, look: Look = {},
): void {
  if (!(size > 0) || !Number.isFinite(size + x + y)) return;
  const name = resolveModel(kind, group);
  const sprite = spriteFor(name, look);
  const mirrored = !MODELS[name].structure && HEADINGS[look.face ?? DEFAULT_FACE]?.[1] === true;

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

  const fill = (ctx: CanvasRenderingContext2D, originX: number, originY: number): void => {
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
  };
  const print = upright ? printOf(sprite, color, scaleX, scaleY, direction, fill) : null;
  if (print) ctx.drawImage(print.picture, originX + print.left, originY + print.top);
  else fill(ctx, originX, originY);
  ctx.restore();
}
