// What a unit is seen doing, from recorded facts only. An order is never shown as work.
// Pure functions of the displayed frame and the frames before it, so that playing, seeking,
// pausing and reconnecting give the same picture at the same tick.
import {orders, uid} from './model'
import type {Fallen, Fighter, Frame, Soldier} from './model'
import type {Look, Motion} from './art/units'

/** Derived from positions alone, for units whose heading was not recorded. */
export type Seen={face:number|null;moving:boolean}
export const work:Record<string,string>={chop:'砍伐木材',mine:'开采矿石',farm:'耕种农田',forage:'采集浆果',hunt:'宰取肉食',fish:'捕鱼',
  gather:'采集资源',build:'建造',repair:'维修',heal:'治疗',
  load:'装上货物',unload:'卸下物资',board:'接乘员上船',land:'放乘员下船',take:'拾取圣物',store:'安放圣物'}
const goods:Record<string,string>={food:'食物',wood:'木材',gold:'黄金',stone:'石料',relic:'圣物'}
const held:Record<string,string>={blocked:'没有可走的路',nodrop:'没有可卸货的建筑'}
/** Net displacement over a longer gap says little about the way in between. */
const GAP=4
/** Seconds that a pose may run on after a recorded tick. Sparse recordings then hold still. */
export const HOLD=2
const STRIDE=.8,CYCLE=1.1,RECOVERY=.5,BREATH=2.6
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
 * The picture at a moment. `at` is in ticks and may run a little before or after `tick`, the
 * recorded tick of the unit's facts. A still picture passes the same value twice.
 */
export function look(u:Fighter,seen:Seen|undefined,tick:number,at:number,hz:number,windup:number,speed=u.speed):Look{
  const face=u.face??seen?.face??null,load=u.carrying&&u.cargo?u.cargo:u.crew&&!u.size?'crew':undefined
  const loop=(period:number)=>{const n=at/hz/period+offset(uid(u));return n-Math.floor(n)}
  const pose=(act:Motion,phase=0):Look=>({face,act,phase,load})
  const aiming=(left:number)=>pose('aim',.48*(1-Math.min(1,Math.max(0,left-(at-tick))/Math.max(1,windup*hz))))
  // Standing, but alive. Without a phase the picture is still.
  const rest=():Look=>u.size?pose('idle'):pose('idle',loop(BREATH))
  // A ram does not trot like a scout. The bounds keep neighbouring ticks apart.
  const stride=Math.min(1.5,Math.max(.6,STRIDE/(speed||1)))
  if(u.act===undefined){
    // A contact, or a recording from before this field. Only what can be seen is shown,
    // and a unit whose doings are unknown keeps still.
    if(seen?.moving)return pose('walk',loop(stride))
    return u.windupTicks?aiming(u.windupTicks):{face,act:'idle',load}
  }
  if(u.act==='walk'||u.act==='return')return pose('walk',loop(stride))
  if(u.act in work)return pose(u.act as Motion,loop(CYCLE))
  if(u.act==='produce')return pose('produce',loop(2))
  if(u.struck!==undefined){
    const since=(at-u.struck)/hz
    if(since<0)return pose('aim',.48)
    // From the first picture on the arrow has left and the blade is down.
    if(since<RECOVERY)return pose('strike',.7+.29*since/RECOVERY)
  }
  return u.act==='aim'?aiming(u.aimIn||0):rest()
}
/** 0 at the moment of death, 1 when gone. Match time only, so a pause holds it. */
export const fading=(f:Fallen,at:number,hz:number)=>Math.min(1,Math.max(0,(at-f.tick)/hz/FADE))

/** Own worker without a task. Never said of a contact or of an old recording. */
export const idleWorker=(u:Fighter,type?:Soldier)=>u.act==='idle'&&u.maxHp!==undefined&&!u.size&&type?.capacity!=null

export function describe(u:Fighter,seen:Seen|undefined,types:Map<string,Soldier>){
  const kind=u.on??u.targetKind
  const target=kind?goods[kind]||types.get(kind)?.label||kind:''
  const cargo=u.carrying&&u.cargo?(goods[u.cargo]||u.cargo)+' '+u.carrying:''
  const order=u.order&&u.order!=='idle'?orders[u.order]||u.order:''
  return {activity:doing(u,seen,order),target,cargo,order}
}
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
    case 'wait':return u.why&&held[u.why]?'等待（'+held[u.why]+'）':order?'等待（'+order+'尚未进行）':'等待'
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
