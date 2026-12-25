/**
 * Procedural pixel art for map animals: one silhouette per species, no images and no clocks.
 * The same arguments always issue the same drawing commands.
 */

interface Build {
  /** Shadow, dark, body and light tone. */
  readonly coat: readonly [string, string, string, string]
  readonly rows: readonly string[]
  readonly lying: readonly string[]
}

/* '.' nothing, 'd' dark, 'b' body, 'l' light, 'k' eye or hoof, 'h' horn, antler, tusk or beak, 'r' red. All face right. */
const FOUR_LEGS_DOWN = [
  '....................',
  '....................',
  '....................',
  '....bbbbbbbbb.......',
  '..bblllllllbbbbb....',
  '.dbbbbbbbbbbbblbb...',
  '.ddbbbbbbbbbdddbkh..',
  '..dkddkddddkkd......',
]
const BUILDS: Record<string, Build> = {
  sheep: {
    coat: ['#6f6a5b', '#a59f8c', '#d8d3c0', '#f4f1e3'],
    rows: [
      '....................',
      '...lllblllb.........',
      '..lllllllllb.ddd....',
      '.bllblllbllbbddkd...',
      '.blllllllllbbdddd...',
      '.bbllbllblbbb.dd....',
      '..bbbbbbbbbb........',
      '...kk....kk.........',
    ],
    lying: [
      '....................',
      '....................',
      '....................',
      '....lllllblb........',
      '..bllllllllllb......',
      '.bllblllbllbbbddd...',
      '.bbbbbbbbbbbbddkd...',
      '..dddddddddd.dd.....',
    ],
  },
  goat: {
    coat: ['#4b4034', '#7d6a53', '#b39a78', '#e4d6b8'],
    rows: [
      '...........h........',
      '............hh......',
      '..bbbbbbbbb.bbbb....',
      '.dbbllllbbbbbbkbb...',
      '.dbbbbbbbbbbb.ll....',
      '..bb.....bb...l.....',
      '..db.....db.........',
      '..kk.....kk.........',
    ],
    lying: FOUR_LEGS_DOWN,
  },
  turkey: {
    coat: ['#2c231d', '#4f3b2c', '#7a5a3f', '#b98f5f'],
    rows: [
      '..lbl...............',
      '.lbdbl......rr......',
      '.bdbdbb.....rkh.....',
      '.lbdbbbbb..rr.......',
      '..bbbbbbbbbb........',
      '...dbbbbbbb.........',
      '.....dddd...........',
      '.....h..h...........',
    ],
    lying: [
      '....................',
      '....................',
      '....................',
      '....................',
      '.lb..bbbbb..........',
      '.bdbbbbbbbbb........',
      '.lbddbbbbbbrrkh.....',
      '....dddddd..r.......',
    ],
  },
  deer: {
    coat: ['#4d3622', '#7c5836', '#ab7f50', '#dcc298'],
    rows: [
      '...........h.h.h....',
      '............hhh.....',
      '.............bbb....',
      '..bbbbbbbbb.bbkbb...',
      '.lbblblblbbbbb......',
      '..bbbbbbbbbb........',
      '..b.b....b.b........',
      '..k.k....k.k........',
    ],
    lying: FOUR_LEGS_DOWN,
  },
  boar: {
    coat: ['#211a18', '#3d302a', '#5d4a3f', '#8a7160'],
    rows: [
      '....d.d.d.d.........',
      '...dddddddddd.......',
      '.dbbbbbbbbbbbbb.....',
      '.dbbbbbbbbbbbbkbb...',
      '.dbbbbbbbbbbbbbbbk..',
      '..dbbbbbbbbbbb.h....',
      '...dd.....dd........',
      '...kk.....kk........',
    ],
    lying: FOUR_LEGS_DOWN,
  },
  wolf: {
    coat: ['#2d3035', '#50555c', '#7d838a', '#b9bdc0'],
    rows: [
      '.............d.d....',
      '.............bbb....',
      '...bbbbbbbbbbbkbb...',
      '.dbbbbbbbbbbbbbllk..',
      'dd.bbllllbbbb.......',
      'd..bb.....bb........',
      '...d.d....d.d.......',
      '...k.k....k.k.......',
    ],
    lying: FOUR_LEGS_DOWN,
  },
  jaguar: {
    coat: ['#3c2a14', '#6b4a1c', '#c08b38', '#e8c987'],
    rows: [
      '....................',
      '.............d.d....',
      'd...bdbbdbbd.bbb....',
      'd.bbbbdbbdbbbbkbl...',
      '.dbdbbbdbbdbbbbl....',
      '..bbbllllbbb........',
      '..bd......bd........',
      '..kk......kk........',
    ],
    lying: FOUR_LEGS_DOWN,
  },
}
const STAND_IN: Record<string, string> = {javelina: 'boar'}

export const beastNames: Record<string, string> = {
  sheep: '羊', goat: '山羊', turkey: '火鸡', deer: '鹿', boar: '野猪', javelina: '西猯', wolf: '狼', jaguar: '美洲豹',
}
export const beastName = (species: string) => beastNames[species] || species

/** Species without artwork: a plain paw mark, never another animal's picture. */
const UNKNOWN: Build = {
  coat: ['#3a3a3a', '#6d6d6d', '#a7a7a7', '#dddddd'],
  rows: ['....................', '......bb...bb.......', '...bb.bb...bb.bb....', '...bb.........bb....',
    '......bbbbbbb.......', '.....bbbbbbbbb......', '......bb...bb.......', '....................'],
  lying: FOUR_LEGS_DOWN,
}

/**
 * Draw one animal in a `size` wide square centered on (x, y).
 * `left` turns it around, `down` shows a carcass, `band` is its owner's color and
 * `alert` marks an animal that is chasing or attacking.
 */
export function drawBeast(ctx: CanvasRenderingContext2D, species: string, x: number, y: number, size: number,
                          {left = false, down = false, stride = 0, band = '', alert = false}:
                          {left?: boolean; down?: boolean; stride?: number; band?: string; alert?: boolean} = {}): void {
  if (!(size > 0) || !Number.isFinite(x + y + size)) return
  const {coat, rows, lying} = BUILDS[STAND_IN[species] || species] || UNKNOWN
  const picture = down ? lying : rows, width = 20, unit = size / width
  const tones: Record<string, string> = {d: coat[0], b: coat[2], l: coat[3], k: '#14110f', h: '#e9dfc3', r: '#b5362c'}
  ctx.save()
  ctx.translate(x, y)
  ctx.fillStyle = '#1e241a55'
  ctx.beginPath(); ctx.ellipse(0, unit * 4.2, size * .4, size * .1, 0, 0, Math.PI * 2); ctx.fill()
  if (band) {
    ctx.beginPath(); ctx.ellipse(0, unit * 4.2, size * .46, size * .15, 0, 0, Math.PI * 2)
    ctx.strokeStyle = band; ctx.lineWidth = Math.max(1.2, unit); ctx.stroke()
  }
  if (left) ctx.scale(-1, 1)
  if (down) ctx.globalAlpha = .85
  const step = stride && !down ? (stride % 1 < .5 ? 1 : 0) : 0
  picture.forEach((row, j) => {
    for (let i = 0; i < row.length;) {
      const mark = row[i]
      let end = i + 1
      while (end < row.length && row[end] === mark) end++
      if (mark !== '.') {
        // Legs are the last two rows. They swing by one art pixel while walking.
        const sway = j >= 6 ? step : 0
        ctx.fillStyle = tones[mark]
        ctx.fillRect((i - width / 2 + sway) * unit, (j - 4) * unit * 1.1, (end - i) * unit + .4, unit * 1.1 + .4)
      }
      i = end
    }
  })
  ctx.restore()
  if (alert) {
    ctx.save()
    ctx.font = `700 ${Math.max(9, size * .34)}px system-ui,sans-serif`; ctx.textAlign = 'center'
    ctx.lineWidth = 3; ctx.strokeStyle = '#2a0d08'; ctx.fillStyle = '#ff8a5c'
    ctx.strokeText('!', x, y - size * .28); ctx.fillText('!', x, y - size * .28)
    ctx.restore()
  }
}
