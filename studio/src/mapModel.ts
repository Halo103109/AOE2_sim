import {seat, preset} from './model'
import type {Catalog,Setup,Point,Meta} from './model'

export type NeutralLot = {id:12|70;ref:number;pos:Point;size:Point;capture:number|null}

export function lotName(lot:NeutralLot){
  return (lot.id===70?'中立房屋':lot.id===12?'中立兵营':'中立建筑')+' #'+lot.id
}
export function lotInfo(lot:NeutralLot){
  return lotName(lot)+' · '+lot.size.join(' × ')+' · 俘获标记 '+(lot.capture??'未知')
}
export type GateMarker = {id:64|88;ref:number;owner:number;pos:Point;size:Point|null;capture:number|null
  ends?:{id:81|95;ref:number;pos:Point}[]}

export function gateInfo(gate:GateMarker){
  const span=gate.size?'墙间 '+gate.size.join(' × '):'跨度未知'
  const ends=gate.ends?.length?' · 端部 #'+gate.ends[0].id+' × '+gate.ends.length:''
  return 'P'+gate.owner+' 城门 #'+gate.id+' · '+span+ends+' · 通行未知'
}

export function lotAt<T extends NeutralLot|GateMarker>(lots:T[]|undefined,x:number,y:number){
  return lots?.find(({pos:[a,b],size})=>{
    if(!size)return Math.floor(a)===x&&Math.floor(b)===y
    const [w,h]=size
    return x>=a-w/2&&x<a+w/2&&y>=b-h/2&&y<b+h/2
  })
}

export type Whale = {id:2625;ref:number;owner:number;pos:Point;resource:number|null;gold:number|null}
export type OffshoreGold = {whales:number;knownGold:number|null;unknown:number;includedInSupply:false}

export function whaleInfo(w:Whale){
  const amount=w.gold===null?'未知':w.gold.toLocaleString('zh-CN')
  return '鲸 #2625 · '+(w.owner?'P'+w.owner:'中立')+' · 海上黄金 '+amount
}

export type Terrain = {
  whales?:Whale[]
  neutralBuildings?:NeutralLot[]
  gates?:GateMarker[]
  rules:string; rows:string[]; forest:Point[]; heights?:number[][]; terrainIds?:number[][]
  terrainLayers?:[number,number,number][]
  resources:[string,Point][]; spawns:[string,Point][]; wildlife?:[string,string,Point][]
  sites?:[string,number,Point][]
  animals?:[string,Point][]; relics?:Point[]; units?:[number,string,Point][]
}
type Slot = {id:number;team:number|null;age:number;civ:string;cap:number;stock:number[]}
type Issue = {level:'info'|'review'|'block';code:string;message:string;count:number;examples:unknown[]}
export type MapCard = {
  id:string;name:string;players:number;slots:Slot[];width:number;height:number;levels:[number,number]
  issues:Issue[];blocked:boolean;tags:[string,string|null];rules:string
  workersBySeat?:Record<string,number>|null
  counts:Record<string,number>;supply:Record<string,number>;trainingEligible:false;offshoreGold?:OffshoreGold
  source:{format:string;version:string;teamPositions?:boolean;registrationOrder?:'editor.v1';build?:number;mapId?:number;sha256:string;seed?:number;dependencies?:Record<string,string>
    resourceRecord?:{mapKey:string;sha256:string;version:string;build:number;matched:number;different:number
      changes:{id:number;count:number;estimate:number|null;measured:number}[]}
    placementFailure?:{limit:'distance'|'spacing'|'search';objectId:number}
    parsed?:boolean;generated?:boolean;statements?:number;blocks?:number;baseTerrain?:boolean}
}
export type MapDetail = MapCard & {preview:Terrain|null}
export type MapList = {maps:MapCard[];errors:{id:string;message:string}[]}

// An opening GET can finish after several imports. The server may already
// have included some of them. Keep successful local imports in selection order.
export function withImports(list:MapList,items:MapCard[]):MapList{
  if(!items.length)return list
  const added=new Set(items.map(item=>item.id))
  return {...list,maps:[...items,...list.maps.filter(item=>!added.has(item.id))],
    errors:list.errors.filter(e=>!added.has(e.id))}
}

export type MapFilters={text:string;format:string;players:string;status:string}
export const emptyMapFilters:MapFilters={text:'',format:'',players:'',status:''}

export function filterMaps(maps:MapCard[],filters:MapFilters){
  const terms=filters.text.toLowerCase().split(/\s+/).filter(Boolean)
  return maps.filter(m=>{
    if(filters.format&&m.source.format!==filters.format)return false
    if(filters.players&&String(m.players)!==filters.players)return false
    const status=m.source.generated===false?'missing':m.blocked?'blocked':'ready'
    if(filters.status&&status!==filters.status)return false
    if(!terms.length)return true
    const details=[m.name,m.source.seed==null?'':'种子 '+m.source.seed,
      m.source.build==null?'':'版本 '+m.source.build,
      m.source.registrationOrder==='editor.v1'?'编辑器顺序 editor.v1':''].join(' ').toLowerCase()
    return terms.every(word=>details.includes(word)||(
      word.length>=6&&(m.id.startsWith(word)||m.source.sha256?.startsWith(word))))
  })
}

// Compare the literal opening counts. A positive stock alone says nothing
// about what a particular civilization can afford or what its AI will do.
export function openingWarnings(card:MapCard){
  if(card.blocked)return []
  const workers=card.workersBySeat
  if(!workers)return card.issues.some(i=>i.code==='no_workers')?['脚本未放置开局村民，部分 AI 可能无法启动经济。']:[]
  const empty:string[]=[],other:string[]=[]
  for(const slot of card.slots){
    if(workers[slot.id]!==0)continue
    const zero=slot.stock.length===4&&slot.stock.every(n=>n===0)
    const group=zero?empty:other
    group.push('P'+slot.id)
  }
  const lines:string[]=[]
  if(empty.length)lines.push(empty.join('、')+' 没有开局村民，食物、木材、黄金和石料库存均为 0。按原图开局，经济可能无法启动。')
  if(other.length)lines.push(other.join('、')+' 没有开局村民。请检查城镇中心是否能训练村民，以及 AI 是否下达生产命令。')
  return lines
}

// Metadata only. Never read the contents of directory candidates until the
// user selects them. Names are relative to the RMS, not to the drive or scan.
export function nearbyIncludes(script:File,candidates:File[]){
  const path=script.webkitRelativePath
  if(!path||!path.includes('/'))return []
  const base=path.slice(0,path.lastIndexOf('/')+1)
  return candidates.flatMap(file=>{
    const item=file.webkitRelativePath
    if(!item.startsWith(base)||!/\.(inc|def)$/i.test(item))return []
    const name=item.slice(base.length)
    if(name.split('/').some(k=>!k||k.startsWith('.'))||/[\\:]/.test(name))return []
    return [{file,name}]
  }).sort((a,b)=>a.name.localeCompare(b.name))
}

// Keep the user's catalog immutable. Only the selected diagnostic match
// and its own replay may describe a different effective civilization table.
export function panelCatalog(base:Catalog,meta?:Meta):Catalog{
  if(!meta?.config.mapKey||meta.trainingEligible!==false||meta.rules!==base.rules||
     !meta.effectiveRules||meta.effectiveRules===base.rules||!meta.mapCivModifiers)return base
  const {combat}=base,{modifiers}=combat
  const civs={...modifiers.civs,...meta.mapCivModifiers}
  return {...base,provenance:meta.provenance,combat:{...combat,modifiers:{...modifiers,civs}}}
}

export function selectMap(cfg:Setup,card:MapCard):Setup{
  if(card.blocked)throw Error('本地图只能预览')
  const same=cfg.mapKey===card.id
  return {...preset('match'),seed:cfg.seed,limit_s:cfg.limit_s,mapKey:card.id,mapReview:true,reverse:same&&cfg.reverse,
    cap:card.slots[0].cap,seats:card.slots.map(({age,civ,team},i)=>{
      const {name,color,ai,strategy,difficulty,woodScout,foodScout}=cfg.seats[i]??seat(i)
      return {...seat(i),name,color,ai,strategy,difficulty,age,civ:civ||(same?cfg.seats[i]?.civ||'':''),team,
        ...(ai==='builtin'&&woodScout?{woodScout:true}:{}),
        ...(ai==='builtin'&&foodScout?{foodScout:true}:{})}
    })}
}

export function swapControls(cfg:Setup,a:number,b:number):Setup{
  if(a===b||!cfg.seats[a]||!cfg.seats[b])return cfg
  const seats=cfg.seats.map((s,i)=>{
    if(i!==a&&i!==b)return s
    const {ai,strategy,difficulty,woodScout,foodScout}=cfg.seats[i===a?b:a]
    const swapped={...s,ai,strategy,difficulty,woodScout,foodScout}
    if(woodScout===undefined)delete swapped.woodScout
    if(foodScout===undefined)delete swapped.foodScout
    return swapped
  })
  return {...cfg,seats}
}

// A fixed opening is referred to by content. Generator defaults and editor
// geometry are deliberately absent from the wire format and saved request.
export function requestConfig(cfg:Setup){
  if(!cfg.mapKey)return cfg
  const {version,mode,seats,seed,limit_s,reverse,mapKey,mapReview}=cfg
  return {version,mode,seats,seed,limit_s,reverse,mapKey,mapReview}
}

export function blockedReason(cfg:Setup,card:MapCard|undefined,catalog:Catalog){
  if(!cfg.mapKey)return ''
  if(!card||cfg.mapKey!==card.id)return '正在核对本机地图'
  if(card.rules!==catalog.rules||card.blocked)return '该地图不可用于当前规则'
  if(!cfg.mapReview)return '请在地图库确认地图差异'
  if(card.slots.length!==cfg.seats.length)return '席位数与地图不符'
  for(const [i,s] of cfg.seats.entries()){
    const original=card.slots[i], label='席位 '+(i+1)+' · '
    if(!s.civ)return label+'请选择明确文明'
    if(original.civ&&original.civ!==s.civ||s.age!==original.age||s.team!==original.team)return label+'与地图开局不符'
    if(s.ai==='builtin')continue
    if(s.foodScout!==undefined)return label+'外部 AI 不能使用内置寻食策略'
    if(s.woodScout!==undefined)return label+'外部 AI 不能使用内置寻林策略'
    const ai=catalog.scripts.find(a=>a.kind===s.ai)
    if(!ai)return label+'未找到本机 AI'
    if(ai.playable.length&&!ai.playable.includes(s.civ))return label+ai.label+' 不支持此文明，请换用其他控制器'
  }
  return ''
}

export async function queryMaps<T>(path='',init?:RequestInit):Promise<T>{
  const res=await fetch('/api/maps'+path,init)
  const data=await res.json()
  if(!res.ok)throw Error(data.message||'无法读取本机地图库')
  return data
}
