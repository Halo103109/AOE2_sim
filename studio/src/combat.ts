// Pure combat arithmetic for display. strike() mirrors sim.combat.damage and is compared
// with it for every pair of units in tests/combat.test.mjs. The engine never reads this file.
import type {Catalog, Fighter, Frame, Point, Seat, Soldier, Stats} from './model'

export type Blast={radius:number;inner_radius:number;falloff:'flat'|'linear'|'quadratic';scale:number;edge_scale:number
  friendly_fire:'none'|'own'|'all';friendly_scale:number;self_damage:boolean;on_miss:'none'|'splash';miss_scale:number
  min_damage:number;target_groups:string[];distance:'edge'|'center'}
export type Missile={mode:'line'|'ground'|'pierce';radius:number;spread:number;incidental:number;extension:number
  lead:boolean;lead_tech:string;accuracy_tech:string}
export type Volley={base:number|null;every:number;maxExtra:number;weights:Record<string,number>|null;anonymous:number}
export type Burst={source:string;interrupt:'cancel'|'commit';segments:{at:number;shots:number;attack:number|null}[]}
export type Weapon={blast:Blast|null;missile:Missile|null;volley:Volley|null;burst:Burst|null}
export type EffectRow={kinds:string[];add:Record<string,number>;multiply:Record<string,number>}
export type Aura={name:string;source:string;targets:string[];radius:number;relation:string;speed:number;reload:number
  attack:number;regen:number;tech?:string}
export type CombatInfo={
  demo:string;calibrated:boolean;unmodelled:string[];auras:Aura[]
  elevation:null|{high_multiplier:number;low_multiplier:number;threshold:number;min_damage:number}
  modifiers:{techs:Record<string,{age:number;effects:EffectRow[];upgrades:[string,string][]}>
    civs:Record<string,{effects:EffectRow[];research:Record<string,EffectRow[]>}>}
}
export type Vector=[number,number][]
export type Values={hp:number;attack:number;armor:number;shield:number;speed:number;sight:number;reach:number;minimum:number
  reload:number;windup:number;projectile:number;accuracy:number;shots:number;garrison:number;pierce:boolean
  bonus:[string,number][];attacks:Vector;armors:Vector}

export const round=(v:number)=>String(+v.toFixed(3))
const groupNames:Record<string,string>={infantry:'步兵',cavalry:'骑兵',archer:'弓兵',skirmisher:'掷矛手',siege:'攻城武器',
  ship:'舰船',building:'建筑',worker:'村民与渔船',merchant:'商队',support:'辅助单位'}
export const target=(key:string,types:Map<string,Soldier>)=>groupNames[key]||types.get(key)?.label||key
export const fieldNames:Record<string,string>={hp:'生命',attack:'攻击',armor:'近防',shield:'远防',speed:'移速',sight:'视野',
  reach:'射程',minimum:'最小射程',reload:'攻击间隔',windup:'前摇',projectile:'弹速',accuracy:'命中率',shots:'发射数',garrison:'驻军'}

// The kernel itself gives a meaning to 3 and 4 only. Other numbers are named by who carries them.
export function className(id:number,types:Map<string,Soldier>){
  if(id===3)return '穿刺 (3)'
  if(id===4)return '近战 (4)'
  const names=[...types.values()].filter(u=>u.armors.some(([k])=>k===id)).map(u=>u.label)
  return '类别 '+id+(names.length?' · '+names.slice(0,2).join('、')+(names.length>2?' 等 '+names.length+' 种':''):' · 无对象带此护甲')
}

export type Scope='base'|'live'|'legacy'|'contact'
/** What the selected row can tell: rules only, engine values, an old recording, or a foreign contact. */
export function scope(unit:Fighter|undefined,frame:Frame,editing:boolean):Scope{
  if(!unit||editing)return 'base'
  if(!unit.maxHp)return 'contact'
  return frame.defs?'live':'legacy'
}
/** Base rules, then this seat's research and civilization, then auras on this very unit. */
export function effective(base:Soldier,unit?:Fighter,frame?:Frame):Soldier{
  if(!unit?.maxHp)return base
  const own=frame?.defs?.[unit.owner]?.[unit.kind]
  const old:Partial<Values>={}
  if(!frame?.defs){
    if(unit.attack!=null)old.attack=unit.attack
    if(unit.range!=null&&unit.attack)old.reach=unit.range
    if(unit.armor!=null)old.armor=unit.armor
    if(unit.shield!=null)old.shield=unit.shield
    if(unit.speed!=null)old.speed=unit.speed
    if(unit.sight!=null&&unit.finished)old.sight=unit.sight
    old.hp=unit.maxHp
  }
  return {...base,...old,...own,...unit.aura}
}

export type Term={key:string;kind:'base'|'bonus'|'class';attack:number;armor:number|null;value:number}
export type Strike={mode:'classes'|'simple';terms:Term[];sum:number;total:number;floored:boolean}
/** One hit at full scale. Paired classes only when both sides have them, exactly as in the kernel. */
export function strike(a:Soldier,b:Soldier):Strike{
  const terms:Term[]=[]
  if(a.attacks.length&&b.armors.length){
    const defense=new Map(b.armors)
    for(const [id,attack] of a.attacks){
      const armor=defense.get(id)
      terms.push({key:String(id),kind:'class',attack,armor:armor??null,value:armor===undefined?0:Math.max(0,attack-armor)})
    }
  }else{
    const armor=a.pierce?b.shield:b.armor
    terms.push({key:a.pierce?'shield':'armor',kind:'base',attack:a.attack,armor,value:Math.max(0,a.attack-armor)})
    for(const [key,value] of a.bonus)if(key===b.group||key===b.kind)
      terms.push({key,kind:'bonus',attack:value,armor:null,value})
  }
  const sum=terms.reduce((n,t)=>n+t.value,0)
  return {mode:terms[0]?.kind==='class'||a.attacks.length&&b.armors.length?'classes':'simple',terms,sum,
    total:Math.max(1,sum),floored:sum<1}
}
/** A burst segment with its own number replaces the attack and drops bonuses. */
export const segment=(a:Soldier,attack:number|null):Soldier=>attack===null?a:{...a,attack,bonus:[]}
export const canTarget=(a:Soldier,b:Soldier)=>a.medium===b.medium||a.reach>=1||!!b.footprint

/** Damage scale at a distance from the impact point. Same cases as battlefield._falloff_factor. */
export function falloff(w:Blast,distance:number){
  if(distance>w.radius+1e-9)return 0
  const span=w.radius-w.inner_radius
  if(w.falloff==='flat'||distance<=w.inner_radius+1e-9||span<=0)return w.scale
  const t=Math.min(1,Math.max(0,(distance-w.inner_radius)/span))
  return w.falloff==='linear'?w.scale+(w.edge_scale-w.scale)*t:w.edge_scale+(w.scale-w.edge_scale)*(1-t)*(1-t)
}

export type Source={name:string;text:string}
const factor=(n:number)=>'×'+round(n)
function wording(rows:EffectRow[],kind:string){
  return rows.filter(r=>r.kinds.includes(kind)).flatMap(r=>[
    ...Object.entries(r.multiply).map(([k,v])=>(fieldNames[k]||k)+' '+factor(v)),
    ...Object.entries(r.add).map(([k,v])=>(fieldNames[k]||k)+' '+(v<0?'':'+')+round(v))]).join('，')
}
/** Declared modifiers that this seat owns and that name this kind, in the engine's order. */
export function sources(kind:string,seat:Seat|undefined,stats:Stats|undefined,catalog:Catalog,ages:string[]):Source[]{
  if(!seat||!stats)return []
  const {techs,civs}=catalog.combat.modifiers,out:Source[]=[]
  const civ=civs[seat.civ],civName=catalog.civs.find(c=>c.kind===seat.civ)?.label||seat.civ
  const push=(name:string,text:string)=>{if(text)out.push({name,text})}
  if(civ)push('文明 '+civName,wording(civ.effects,kind))
  for(const key of stats.techs){
    const row=techs[key],name=row?.age?ages[row.age-1]||key:catalog.techs.find(t=>t.kind===key)?.label||key
    if(row){
      push(name,wording(row.effects,kind))
      if(row.upgrades.some(([,to])=>to===kind))push(name,'升级为当前兵种')
    }
    if(civ?.research[key])push(civName+' · '+name,wording(civ.research[key],kind))
  }
  return out
}

/** Ranges run from body to body: a target is in reach when its body touches this outline. */
export const extent=(u:Soldier,distance:number)=>({
  half:(u.footprint?u.dimensions.map(n=>n/2):[0,0]) as Point,corner:distance+(u.footprint?0:u.radius)})
/** Preview impact for a unit without a target: the cursor, held between minimum and maximum reach. */
export function previewAim(u:Soldier,from:Point,cursor:Point|null,side:number):Point{
  const pad=u.footprint?Math.min(...u.dimensions)/2:u.radius,far=pad+u.reach,near=u.minimum?pad+u.minimum:0
  if(!cursor)return [from[0]+side*far,from[1]]
  const dx=cursor[0]-from[0],dy=cursor[1]-from[1],d=Math.hypot(dx,dy)
  if(!d)return [from[0]+side*Math.max(near,0),from[1]]
  const k=Math.min(far,Math.max(near,d))/d
  return [from[0]+dx*k,from[1]+dy*k]
}
export const striking=(u:Fighter)=>!!u.aimPoint&&['attack','pursue','back_off'].includes(u.action||'')
