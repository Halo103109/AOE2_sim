import type {CombatInfo, Values, Weapon} from './combat'
import type {Actions} from './reel'

export type Point = [number, number]
export type Named = { kind: string; label: string }
export type Soldier = Named & {
  group: string; hp: number; attack: number; reach: number; armor: number; shield: number
  speed: number; medium: string; footprint: number; age: number; pop: number; cost: number[]
  garrison: number; radius: number; dimensions: Point
  accuracy:number; reload:number; windup:number; projectile:number; seconds:number; capacity:number|null
  sight:number; minimum:number; shots:number; pierce:boolean; bonus:Values['bonus']
  attacks:Values['attacks']; armors:Values['armors']; weapon:Weapon
  /** Acts that the loaded rules and modules allow. From the server, never guessed from a name. */
  deeds?:string[]
}
export type WildlifeRelease = {
  schema: string; build: number; release_sha256: string; wildlife_sha256: string
  wildlife_file_sha256?: string; coverage_sha256: string; coverage_file_sha256?: string
  summary_file_sha256?: string; dat_sha256?: string; source_sha256?: string
  groups_sha256?: string; sources_sha256?: string; replaces_sha256?: string
  rms_reference_audit?: string
  calibrated: boolean; training_eligible: boolean
}
export type WildlifeOpening = {
  schema: string; rule: string; verified: boolean
  base_opening_sha256: string; wildlife_sha256: string
  groups_sha256: string; sources_sha256: string; replaces_sha256: string
  derived_opening_sha256: string
}
export type WildlifeSource = {
  available: boolean; verified: boolean; release_verified?: boolean; opening_verified?: boolean
  calibrated: boolean; training_eligible: boolean
  reason?: string; label?: string; build?: string; rules_sha256?: string
  release_sha256?: string; wildlife_sha256?: string; coverage_sha256?: string
  rms_reference_audit?: string
  config?: string; opening_digest?: string; provenance?: Origin
}
export type WildlifeMode = boolean | 'converted' | 'release_only' | 'illustrative'
export type NativePreset = { id: string; label: string; modules: string[] }
export type NativeLibrary = {
  sourceStatus: 'matched' | 'unconfigured' | 'missing' | 'mismatch' | 'drifted' | 'invalid'
  abi: number | null; sha256: string | null; crate: string | null; profile: string | null
  target: string | null; source: string | null; expectedSource: string | null
  compiler: string | null; versions?: Record<string, number>; problems: string[]
}
export type NativeCatalog = {
  available: boolean; default: string; selected: string; reason: string
  library: NativeLibrary; presets: NativePreset[]
  modules: Named[]
}
export type ModuleRun = {
  enabled: boolean; called: boolean; backend: 'rust' | 'python'
  status: 'disabled' | 'active' | 'active_with_fallback' | 'enabled_unused'
  label: string; calls: Record<string, number>; completed: Record<string, number>
  fallback: Record<string, number>; callsTotal: number; completedTotal: number
  fallbackTotal: number; reason: string
}
export type BackendMeta = {
  preset: string; label: string; requested: string[]; enabled: string[]
  library: NativeLibrary
}
export type BackendReport = BackendMeta & {
  scope?: 'referee' | 'seat'
  statsRedacted?: boolean
  redactionReason?: string
  called?: string[]; activeBackend?: 'rust' | 'python'
  modules?: Record<string, ModuleRun>
}
export type Catalog = {
  units: Soldier[]; techs: (Named & { age: number })[]; civs: Named[]; strategies: Named[]
  scripts: (Named & {approximate: boolean;gather:boolean;playable:string[]})[]; levels: (Named & {seconds: number})[]
  label: string; rules: string; provenance:string; mechanics:string; combat:CombatInfo
  wildlife?: {
    available:boolean; verified?:boolean; release_verified?:boolean; opening_verified?:boolean
    calibrated?:boolean; training_eligible?:boolean
    mode?:'converted'|'illustrative'; reason?:string; label?:string; provenance?:Origin
    config?:string; opening_digest?:string
    converted?:WildlifeSource; release_only?:WildlifeSource; illustrative?:WildlifeSource
  }
  native?: NativeCatalog
}
export type Seat = {
  name: string; color: string; team: number | null; age: number; civ: string
  techs: string[]; tactic: string; formation: string; ai: string; strategy: string; difficulty: string
}
export type Mode = 'match' | 'arena'
/** Where species values come from. illustrative: public demonstration values. */
export type Origin = {
  kind:'illustrative'|'converted'; note?:string; build?:string; rules_sha256?:string
  release?:WildlifeRelease; opening?:WildlifeOpening
}
export type Animals = {
  label:string; provenance:Origin; config:string; species:Record<string,string>; unplaced:string[]
  verified?:boolean; release_verified?:boolean; opening_verified?:boolean
  calibrated?:boolean; training_eligible?:boolean; rms_reference_audit?:string
}
/** One animal in sight. id is missing for predators seen by a seat, owner for unowned animals. */
export type Beast = {id?:string; species:string; behavior:string; act:string; pos:Point
  hp?:number; maxHp?:number; food?:number; owner?:string}
export type Piece = {owner: number; pos: Point; kind: string; hp?: number; garrison?: number}
export type Setup = {
  version: 1; mode: Mode; seats: Seat[]; seed: number; reverse: boolean; limit_s: number
  victory: string; rows: string[]; units: Piece[]; terrain: string; spacing: number
  cap: number; stock: number[] | null
  wildlife?: WildlifeMode // separate animals. Absent in every older file and in the default opening.
}
export type Fighter = {
  id: string; pos: Point; kind: string; owner: string; hp: number; maxHp?: number; size: number
  group: string; order?: string; range?: number; attack?: number; sight?: number; speed?: number
  armor?: number; shield?: number; finished?: boolean; crew?: number; queue?: string[]
  windupTicks?:number; cooldownTicks?:number; targetKind?:string; destination?:Point; aimPoint?:Point; targetOwner?:number
  action?:string; aura?:Partial<Values>
  carrying?:number; cargo?:string
  // What really happened in the last tick. Own units only, missing in older recordings.
  // act: deed or reason for none. face: 0..7 clockwise from east. on: kind it refers to.
  // why: what holds up a wait. A gatherer has site, depot or no_depot, another task blocked.
  // Older recordings say blocked or nodrop.
  // Set by the page between two pictures: the earlier tick that a load, an order or the places of
  // the target and the destination are from. Without them these belong to the shown tick.
  loadTick?:number; orderTick?:number; aimTick?:number
  act?:string; face?:number; on?:string; struck?:number; aimIn?:number; why?:string
}
/** An own unit that died a moment ago. tick is the tick of its death. */
export type Fallen = Pick<Fighter,'id'|'owner'|'kind'|'pos'|'size'|'group'|'face'>&{tick:number}
export type Stats = {
  owner: string; team: number | null; forces: number; workers: number; fallen: number; fleet: number
  age: number; pop: number; cap: number; stock: number[]; techs: string[]; trained: Record<string,number>
  lost: Record<string,number>; pending: Record<string,number>; decisions: number; issued: number
  rejected: number; defeated: boolean; last: null | {tick: number;orders: number;verbs: Record<string,number>
    steps?: number; xs?: number; rules?: number[]; fired?: number; blocked?: number
    approximateCalls?:number; totalApproximateCalls?:number}
}
export type Frame = {
  /** Tick of the recorded picture, if `tick` is a later one that has none of its own. */
  pictured?: number
  tick: number; units: Fighter[]; stats: Stats[]
  // species is set on the food site of an animal, which is drawn from wildlife instead.
  nodes: {pos: Point; kind:string; amount:number; species?:string}[]; forest?: Point[]
  wildlife?: Beast[]
  // aim is where the shot itself ends. source, kind and start are missing in older recordings.
  flights?: {pos:Point; aim:Point; owner:string|number; mode?:string; estimated?:boolean
    source?:string; kind?:string; start?:Point}[]
  arrivals?: {pos:Point;owner:string}[]
  fallen?: Fallen[]
  // exploded is recorded for area weapons. Older recordings only have result and radius.
  impacts?: {point:Point;owner:number;result:string;radius:number;source?:string;kind?:string;exploded?:boolean}[]
  // Changed attributes per seat and unit kind. Missing in recordings made before this field.
  defs?: Record<string,Record<string,Partial<Values>&{weapon?:Weapon}>>
}
export type Outcome = {status: 'draw'|'win'|'timeout'; winners: number[]}
export type Status = {tick:number; speed:number; running:boolean; result:Outcome|null; error:string; edits:number}
export type Run = {id:string; parent:null|{run:string;replay:string;tick:number;state:string;checksum:string}}
export type Meta = {
  run?:Run
  config:Setup; rows:string[]; limit:number; hz:number; initial:string; periods:Record<string,number>
  scripts:Record<string,{label:string;digest:string;rules:number;approximate:boolean;gather:boolean}>
  rules:string; label:string; provenance:string; mechanics:string
  wildlife?:Animals
  backend?:BackendMeta
}
export type Live = {
  type:'state'; push?:number; display?:'smooth'|'fast'; status:Status; meta:Meta; frame:Frame; actual:number; saved:string|null
  points:number[]; pointsError:string; saveError:string|null; seat:number|null; ack?:number
  actions?:Actions; backend?:BackendReport
}
export type Replay = {
  schema: 'sim.studio.v1'; meta: Meta; frames: Frame[]; sampleTicks:number; created:string
  /** Every tick's deeds. Missing in recordings from before this field. */
  actions?:Actions
  summary:{interventions:{tick:number;change:{op:string}}[]; status:Status; checksum:string; backend?:BackendReport}
}
export const colors = ['#4a9bff','#ef6359','#36c594','#eeba55','#ae8bff','#e78bb6','#65cfdc','#dd9149']
export const ages = ['黑暗时代','封建时代','城堡时代','帝王时代']
export const tactics = {charge:'突击',focus:'集中火力',kite:'边打边退',guard:'原地防守'}
export const formations = {'':'自由阵型',line:'横队',box:'方阵',column:'纵队',staggered:'交错',spread:'分散',flank:'侧翼'}
export const rates = [.25,.5,1,2,4,8,16,0]
export const orders:Record<string,string> = {
  idle:'待命',attack:'攻击',move:'移动',patrol:'巡逻',guard:'防守',train:'训练',build:'建造',
  research:'研究',gather:'采集',repair:'修理',renew:'补种',trade:'贸易',unload:'卸载',board:'登船',
  stop:'停止',finish:'建造',drop:'返回卸货',heal:'治疗',assault:'攻击移动',rally:'集结',garrison:'驻扎',attack_move:'攻击移动',
  take_relic:'拾取圣物',store_relic:'安放圣物',drop_relic:'放下圣物'
}
export const time = (sec:number) => [Math.floor(sec/60),Math.floor(sec%60)].map(n=>String(n).padStart(2,'0')).join(':')
export const uid = (unit:Fighter)=> unit.owner+':'+unit.id
export const fmtSpeed = (speed:number)=>speed===0?'最大':speed+'×'
export const categories = ['全部','步兵','远程','骑兵','攻城','海军','建筑','其他'] as const
export function category(spec:Soldier) {
  if(spec.footprint) return '建筑'
  if(spec.medium==='water') return '海军'
  if(/caval|scout|knight|horse|camel/.test(spec.group+' '+spec.kind))return '骑兵'
  if(/siege|mangonel|ram|trebuchet/.test(spec.group+' '+spec.kind))return '攻城'
  if(/archer|crossbow|skirm/.test(spec.group+' '+spec.kind))return '远程'
  if(spec.attack && !/villager|monk/.test(spec.kind))return '步兵'
  return '其他'
}
export function seat(i:number):Seat {
  const names=['蓝方','红方','绿方','黄方','紫方','粉方','青方','橙方']
  return {name:names[i]||'玩家 '+(i+1),color:colors[i%8],team:null,age:4,civ:'',techs:[],
    tactic:i===1?'focus':'charge',formation:'',ai:'builtin',strategy:'balanced',difficulty:'moderate'}
}
export function teamMap(seats:Seat[], field:'name'|'color') {
  return Object.fromEntries(seats.map((s,i)=>[String(i+1),s[field]]))
}
export function paint(rows:string[],points:Point[],mark:string) {
  const out=rows.slice()
  for(const [x,y] of points) if(y>=0&&y<rows.length&&x>=0&&x<rows[0].length){
    out[y]=out[y].slice(0,x)+mark+out[y].slice(x+1)
  }
  return out
}

export function preset(mode:Mode='arena',kind='pass',types?:Map<string,Soldier>):Setup {
  const seats = [seat(0),seat(1)]
  const units:Piece[]=[]
  let rows=Array<string>(27).fill('.'.repeat(40))
  function group(owner:number, type:string,x:number,y:number,cols:number,n:number,dx=1.18,dy=1.26){
    for(let i=0;i<n;i++) units.push({owner,kind:type,pos:[+(x+dx*(i%cols)).toFixed(2),+(y+dy*Math.floor(i/cols)).toFixed(2)]})
  }
  if(mode==='match') seats.forEach(s=>s.age=1)
  else if(kind==='pass') {
    // A symmetric waterfront around the open engagement area. All banks are real cells.
    rows=rows.map((r,y)=>{
      const depth=Math.min(y, rows.length-1-y)
      const bank=[10,9,7,6,4,3,1][depth]||0
      const rock=[0,0,1,2,3,1][depth]||0
      const corner='~'.repeat(bank)+'#'.repeat(rock)
      return corner+'.'.repeat(r.length-2*corner.length)+corner.split('').reverse().join('')
    })
    group(1,'crossbowman',7.5,8.8,3,24,1.24,1.32)
    group(1,'knight',12.1,9.15,2,14,1.47,1.45)
    group(1,'ram',5.5,11.5,1,2,1,4)
    group(2,'pikeman',26.6,8.75,2,16,1.25,1.36)
    group(2,'skirmisher',30.55,9.25,3,21,1.24,1.36)
    group(2,'tower',35,13,1,1)
  }else if(kind==='choke'){
    rows=rows.map((r,i)=>i>=11&&i<=15?r:r.slice(0,18)+'####'+r.slice(22))
    group(1,'knight',9,7.9,3,24,1.4,1.5)
    group(2,'pikeman',27,7.9,4,32,1.1,1.48)
  }else if(kind==='sea'){
    rows=rows.map((r,i)=>'~'.repeat(r.length))
    group(1,'galley',7,7.5,3,15,2,2.8)
    group(2,'fire_ship',27,7.5,2,10,2,2.8)
  }else if(kind==='shore'){
    rows=rows.map((r,y)=>y>=10?'~'.repeat(r.length):r)
    group(1,'castle',21,7,1,1)
    group(1,'galley',12,12,3,6,2,2)
    group(2,'cannon_galleon',16,21,4,4,2.6,2.5)
    group(2,'fire_ship',16,16,5,10,2,2.1)
  }else if(kind==='duel'){
    group(1,'archer',10,8.2,4,32,1.2,1.45)
    group(2,'skirmisher',26,8.2,4,32,1.2,1.45)
  }
  for(const item of units){
    const spec=types?.get(item.kind)
    if(spec?.footprint)item.pos=snap(item.pos,spec)
  }
  return {version:1,mode,seats,seed:771,reverse:false,limit_s:mode==='arena'?300:3000,
    victory:mode==='arena'?'last_standing':'conquest',rows,units,terrain:'open',spacing:36,cap:100,stock:null}
}

export function parseSetup(input:unknown, profiles:Record<Mode,Catalog>,replay=false):Setup {
  const s=input as Setup
  const no=()=>{throw new Error('文件不符合场景格式，请选择 Studio 导出的场景 JSON')}
  if(!s||s.version!==1||!['match','arena'].includes(s.mode)||!Array.isArray(s.seats)
     ||s.seats.length<2||s.seats.length>32||!Array.isArray(s.units)||s.units.length>1500
     ||!Array.isArray(s.rows)||s.rows.length<8||s.rows.length>128
     ||s.rows.some(r=>typeof r!=='string'||r.length<8||r.length>192||r.length!==s.rows[0].length||/[^.#~]/.test(r)))no()
  const catalog=profiles[s.mode]
  const integer=(n:unknown,lo:number,hi:number)=>typeof n==='number'&&Number.isInteger(n)&&lo<=n&&n<=hi
  const known=(k:unknown,all:Named[])=>typeof k==='string'&&all.some(n=>n.kind===k)
  if(!integer(s.limit_s,1,14400)||!integer(s.seed,0,2147483647)||typeof s.reverse!=='boolean'
    ||s.wildlife!==undefined&&typeof s.wildlife!=='boolean'&&s.wildlife!=='converted'&&s.wildlife!=='release_only'&&s.wildlife!=='illustrative'
    ||!integer(s.spacing,25,80)||!integer(s.cap,5,500)||!['open','coast','islands'].includes(s.terrain)
    ||!(s.mode==='arena'?['last_standing','sandbox','conquest']:['conquest']).includes(s.victory)
    ||s.stock!==null&&(!Array.isArray(s.stock)||s.stock.length!==4||s.stock.some(n=>!integer(n,0,99999))))no()
  if(!replay&&s.mode==='match'){
    if(s.wildlife==='converted'&&!(catalog.wildlife?.converted?.available&&catalog.wildlife?.converted?.verified))
      throw Error(catalog.wildlife?.converted?.reason||'该场景需要已完整核验的版本化野生动物发布档，当前未挂载或开局未核验')
    if(s.wildlife==='release_only'&&!catalog.wildlife?.release_only?.available)
      throw Error(catalog.wildlife?.release_only?.reason||'该场景需要仅发布档已核验的研究模式，当前配置不可用')
    if(s.wildlife===true&&catalog.wildlife&&!catalog.wildlife.available)
      throw Error(catalog.wildlife.reason||'当前配置无法启用野生动物')
    if(s.wildlife==='illustrative'&&catalog.wildlife?.illustrative&&!catalog.wildlife.illustrative.available)
      throw Error(catalog.wildlife.illustrative.reason||'野生动物演示模式不可用')
  }
  for(const a of s.seats){
    if(!a||typeof a.name!=='string'||!a.name.trim()||a.name.length>32||typeof a.color!=='string'
      ||!/^#[0-9a-f]{6}$/i.test(a.color)||!integer(a.age,1,4)||a.team!==null&&!integer(a.team,1,32)
      ||a.civ!==''&&!known(a.civ,catalog.civs)||!Array.isArray(a.techs)||a.techs.some(t=>!known(t,catalog.techs))
      ||typeof a.tactic!=='string'||!Object.keys(tactics).includes(a.tactic)
      ||typeof a.formation!=='string'||!Object.keys(formations).includes(a.formation)
      ||!known(a.difficulty,catalog.levels)||!known(a.strategy,catalog.strategies)||typeof a.ai!=='string')no()
    if(a.ai!=='builtin'&&(s.mode!=='match'||!replay&&!known(a.ai,catalog.scripts)))throw Error('该场景需要未挂载的本机 AI，请先加载对应脚本')
  }
  const kinds=new Set(catalog.units.map(u=>u.kind))
  for(const u of s.units)if(!u||!Number.isInteger(u.owner)||u.owner<1||u.owner>s.seats.length
     ||!kinds.has(u.kind)||!Array.isArray(u.pos)||u.pos.length!==2
     ||!u.pos.every(n=>Number.isFinite(n)&&Math.abs(n)<=4096)
     ||u.hp!==undefined&&!integer(u.hp,1,1000000)||u.garrison!==undefined&&!integer(u.garrison,0,1000000))no()
  return s
}
export function snap(pos:Point,spec:Soldier):Point{
  if(!spec.footprint)return pos.map(n=>Math.round(n*4)/4) as Point
  return pos.map((n,i)=> Math.round(n-spec.dimensions[i]/2)+spec.dimensions[i]/2) as Point
}
export function stamp(pos:Point,spec:Soldier,count:number):Point[] {
  const cols=Math.ceil(Math.sqrt(count)),rows=Math.ceil(count/cols)
  const dx=spec.footprint?spec.dimensions[0]+1:Math.max(1.2,spec.radius*2+.38)
  const dy=spec.footprint?spec.dimensions[1]+1:dx
  return Array.from({length:count},(_,i)=>snap([pos[0]+(i%cols-(cols-1)/2)*dx,pos[1]+(Math.floor(i/cols)-(rows-1)/2)*dy],spec))
}
export function valid(points: Piece[], existing: Piece[], rows:string[],types: Map<string,Soldier>): string {
  const work=existing.slice()
  for(const unit of points){
    const s=types.get(unit.kind)!
    const [x,y]=unit.pos
    const cells = s.footprint ? s.dimensions : [1,1]
    const left=s.footprint?x-cells[0]/2:Math.floor(x),top=s.footprint?y-cells[1]/2:Math.floor(y)
    for(let j=top;j<top+cells[1];j++)for(let i=left;i<left+cells[0];i++){
      const tile=rows[j]?.[i]
      if(!tile)return '请放在战场范围内'
      if(tile==='#'||(s.medium==='water')!==(tile==='~'))return s.medium==='water'?'请放在水域内':'请放在可通行陆地上'
    }
    for(const other of work){
      const o=types.get(other.kind)
      if(!o)continue
      const [a,b]=other.pos
      if(!s.footprint&&!o.footprint){
        if(Math.hypot(x-a,y-b)<s.radius+o.radius-1e-7)return '单位之间需要留出空间'
      }else{
        const ax=o.footprint?a:Math.floor(a)+.5, ay=o.footprint?b:Math.floor(b)+.5
        if(Math.abs(ax-left-cells[0]/2)<(cells[0]+(o.dimensions[0]||1))/2 &&
           Math.abs(ay-top-cells[1]/2)<(cells[1]+(o.dimensions[1]||1))/2)return '建筑占地与其他对象重叠'
      }
    }
    work.push(unit)
  }
  return ''
}
