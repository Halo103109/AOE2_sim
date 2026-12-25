// What a unit is seen doing, from recorded facts only. An order is never shown as work.
// Pure functions of the displayed frame and the frames before it, so that playing, seeking,
// pausing and reconnecting give the same picture at the same tick.
import {orders, uid} from './model'
import type {Fallen, Fighter, Frame, Soldier} from './model'
import type {Look, Motion} from './art/units'
import {around} from './reel'
import type {Reel} from './reel'

/** Derived from positions alone, for units whose heading was not recorded. */
export type Seen={face:number|null;moving:boolean}
export const work:Record<string,string>={chop:'砍伐木材',mine:'开采矿石',farm:'耕种农田',forage:'采集浆果',hunt:'宰取肉食',fish:'捕鱼',
  gather:'采集资源',build:'建造',repair:'维修',heal:'治疗',
  load:'装上货物',unload:'卸下物资',board:'接乘员上船',land:'放乘员下船',take:'拾取圣物',store:'安放圣物'}
const goods:Record<string,string>={food:'食物',wood:'木材',gold:'黄金',stone:'石料',relic:'圣物'}
/** Net displacement over a longer gap says little about the way in between. */
const GAP=4
const STRIDE=.8,BREATH=2.6
/** Longest follow-through of a blow in seconds. A fast weapon has less: half of its real interval. */
const RECOVERY=.5
/** Deeds of a single tick. They are shown once, while that tick is executed. */
const once=new Set(['load','unload','board','land','take','store'])
/** One fixed picture of work whose pace was not recorded. */
const STILL=.62
/** Seconds that a dead unit stays in the picture. */
export const FADE=1

/** Nearest of eight headings, clockwise from east. Keeps the old one near a border, as the server does. */
export function heading(dx:number,dy:number,old:number|null=null){
  if(!(Math.hypot(dx,dy)>1e-6))return old
  const angle=Math.atan2(dy,dx),turn=2*Math.PI
  if(old!==null&&Math.abs(((angle-old*Math.PI/4+Math.PI)%turn+turn)%turn-Math.PI)<=Math.PI/8+.14)return old
  return (Math.round(angle/(Math.PI/4))+8)%8
}
const known=new WeakMap<Frame,Map<string,Seen>>()
/**
 * Headings at frames[index] from this and earlier frames, never from later ones. Nothing is kept
 * between calls except results that belong to a frame, so a jump or another view starts clean.
 */
export function observe(frames:Frame[],index:number,hz:number,types:Map<string,Soldier>):Map<string,Seen>{
  if(!frames[index])return new Map()
  let from=index
  while(from>0&&!known.has(frames[from]))from--
  for(let i=from;i<=index;i++){
    const frame=frames[i],out=new Map<string,Seen>()
    if(known.has(frame))continue
    const before=frames[i-1],gap=before?(frame.tick-before.tick)/hz:0
    const last=before&&known.get(before),old=new Map(before&&gap>0?before.units.map(u=>[uid(u),u]):[])
    for(const u of frame.units){
      if(u.face!==undefined&&u.act!==undefined||u.size)continue
      const key=uid(u),was=old.get(key)
      // Out of sight in between, or a gap in the recording: the earlier heading proves nothing now.
      if(!was){out.set(key,{face:null,moving:false});continue}
      const [dx,dy]=[u.pos[0]-was.pos[0],u.pos[1]-was.pos[1]],d=Math.hypot(dx,dy)
      const speed=u.speed||types.get(u.kind)?.speed||1
      const moving=d>Math.max(.02,.15*speed/hz)&&gap<=GAP&&d<=speed*gap*2+.3
      const face=last?.get(key)?.face??null
      out.set(key,{face:moving?heading(dx,dy,face):gap<=GAP&&d<=.3?face:d?null:face,moving})
    }
    known.set(frame,out)
  }
  return known.get(frames[index])!
}

/** Same unit, same offset, every time: a group does not swing in step. */
function offset(key:string){
  let n=7
  for(let i=0;i<key.length;i++)n=(n*31+key.charCodeAt(i))%997
  return n/997
}
/**
 * The picture at a moment. `at` is in ticks and may lie between two of them. `tick` is that of the
 * unit's facts `u`. With a `reel` every blow, wind-up and stroke of work comes from the rows of the
 * ticks around `at`, at the pace that the engine really had. Without one the recorded tick is shown
 * and nothing runs on: what happened between two sparse pictures is then unknown.
 */
export function look(u:Fighter,seen:Seen|undefined,tick:number,at:number,hz:number,windup:number,speed=u.speed,reel?:Reel|null):Look{
  const film=reel&&u.act!==undefined?around(reel,uid(u),at):null,now=film?.now
  const face=now?.face??u.face??seen?.face??null
  const load=now?now.load||(now.crew&&!u.size?'crew':undefined):u.carrying&&u.cargo?u.cargo:u.crew&&!u.size?'crew':undefined
  const turn=(n:number)=>n-Math.floor(n)
  const loop=(period:number,when=at)=>turn(when/hz/period+offset(uid(u)))
  const pose=(act:Motion,phase=0):Look=>({face,act,phase,load})
  // Standing, but alive. Without a phase the picture is still.
  const rest=():Look=>u.size?pose('idle'):pose('idle',loop(BREATH))
  if(now)return filmed(film!,at,hz,offset(uid(u)),pose,rest)
  const aiming=(left:number)=>pose('aim',.48*(1-Math.min(1,left/Math.max(1,windup*hz))))
  // A ram does not trot like a scout. The bounds keep neighbouring ticks apart.
  const stride=Math.min(1.5,Math.max(.6,STRIDE/(speed||1)))
  // Seen to move up to this tick. One more is the most that this says.
  const walk=()=>pose('walk',loop(stride,Math.min(at,tick+1)))
  if(u.act===undefined){
    // A contact, or a recording from before this field. Only what can be seen is shown,
    // and a unit whose doings are unknown keeps still.
    if(seen?.moving)return walk()
    return u.windupTicks?aiming(u.windupTicks):{face,act:'idle',load}
  }
  if(u.act==='walk'||u.act==='return')return walk()
  if(u.act in work||u.act==='produce')return pose(u.act as Motion,STILL)
  if(u.struck!==undefined&&(tick-u.struck)/hz<RECOVERY)return pose('strike',.7+.29*(tick-u.struck)/hz/RECOVERY)
  return u.act==='aim'?aiming(u.aimIn||0):rest()
}
function filmed({now,hit,cut}:NonNullable<ReturnType<typeof around>>,at:number,hz:number,own:number,
    pose:(act:Motion,phase?:number)=>Look,rest:()=>Look):Look{
  const coming=now.act==='strike'&&now.tick>at+1e-9
  // The follow-through ends early if the unit does something else, prepares again or is a fast shooter.
  let through=0
  if(hit){
    const still=now===hit||now.act==='reload'||now.act==='aim'||now.act==='idle'||now.act==='wait'
    const room=coming?(now.tick-hit.tick)/2:still?Math.max(.5,((hit.a??Infinity)-hit.tick)/2):1
    through=Math.min(RECOVERY*hz,room)
    if(at-hit.tick<through-1e-9)return pose('strike',.7+.29*Math.max(0,at-hit.tick)/through)
  }
  const after=hit?hit.tick+through:-Infinity
  const wind=(from:number,due:number)=>pose('aim',.48*Math.min(1,Math.max(0,(at-Math.max(from,after))/Math.max(1e-9,due-Math.max(from,after)))))
  // Up to the very tick the blow has not fallen. A weapon without a wind-up is raised within that tick.
  if(coming)return wind(cut?.act==='aim'?cut.a!:now.tick-1,now.tick)
  if(now.act==='aim')return wind(now.a!,now.b!)
  if(once.has(now.act))return pose(now.act as Motion,.25+.4*Math.min(1,Math.max(0,at-now.tick+1)))
  if(now.b!==undefined&&now.act!=='strike'){
    // Whole numbers are finished strokes. Walkers do not swing in step, workers show their own progress.
    const n=now.a!+now.b*(at-now.tick),walking=now.act==='walk'||now.act==='return',phase=n+(walking?own:0)
    return pose(walking?'walk':now.act as Motion,phase-Math.floor(phase))
  }
  return rest()
}
/** 0 at the moment of death, 1 when gone. Match time only, so a pause holds it. */
export const fading=(f:Fallen,at:number,hz:number)=>Math.min(1,Math.max(0,(at-f.tick)/hz/FADE))

/** Own worker without a task. Never said of a contact or of an old recording. */
export const idleWorker=(u:Fighter,type?:Soldier)=>u.act==='idle'&&u.maxHp!==undefined&&!u.size&&type?.capacity!=null

export const dated=(tick?:number)=>tick===undefined?'':'（第 '+tick+' 拍）'
export function describe(u:Fighter,seen:Seen|undefined,types:Map<string,Soldier>){
  const kind=u.on??u.targetKind
  const target=kind?goods[kind]||types.get(kind)?.label||kind:''
  const cargo=u.carrying&&u.cargo?(goods[u.cargo]||u.cargo)+' '+u.carrying:''
  const order=u.order&&u.order!=='idle'?orders[u.order]||u.order:''
  // Something the recording did not keep for this tick is shown with the tick it is from.
  // An order from an earlier picture explains nothing about the deed of this tick.
  const told=u.orderTick===undefined
  return {activity:doing(told?u:{...u,order:undefined},seen,told?order:''),target,cargo:cargo&&cargo+dated(u.loadTick),order:order&&order+dated(u.orderTick)}
}
const stops:Record<string,string>={site:'等待（无路可达资源点）',depot:'等待（载货，无路可达存放点）',
  no_depot:'等待（载货，没有可用存放点）',
  // Another task without a way, and both words of recordings made before the three above.
  blocked:'等待（没有可走的路）',nodrop:'等待（没有可卸货的建筑）'}
function doing(u:Fighter,seen:Seen|undefined,order:string){
  if(u.act===undefined){
    if(u.maxHp===undefined)return seen?.moving?'移动（按可见位移）':'未知（视野受限）'
    if(seen?.moving)return '移动（按记录位移）'
    return u.windupTicks?'准备攻击':'未知（旧记录未包含）'
  }
  if(work[u.act])return work[u.act]
  switch(u.act){
    case 'strike':return u.size?'开火':'攻击'
    case 'aim':return '准备攻击'
    case 'reload':return '攻击间隔'
    case 'return':return '携货返回'
    case 'foundation':return '等待建造'
    case 'renewing':return '等待补种'
    case 'produce':return '生产或研究'
    case 'idle':return u.size?'空闲':u.order==='guard'?'驻守待命':'闲置'
    case 'wait':return stops[u.why||'']||(order?'等待（'+order+'尚未进行）':'等待')
  }
  if(u.order==='gather')return '前往采集'
  if(u.order==='finish')return '前往建造'
  if(u.order==='repair')return '前往维修'
  if(u.order==='trade')return '前往贸易'
  if(u.order==='heal')return '前往治疗'
  if(u.order==='board')return '前往登船'
  if(u.order==='take_relic')return '前往拾取圣物'
  return u.on&&u.order!=='move'?'接近目标':'移动'
}
