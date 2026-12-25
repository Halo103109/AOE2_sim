// Pure combat arithmetic for display. strike() mirrors sim.combat.damage and is compared
// with it for every pair of units in tests/combat.test.mjs. The engine never reads this file.
import type {Catalog, Fighter, Frame, Point, Seat, Soldier, Stats} from './model'

export type Blast={radius:number;inner_radius:number;falloff:'flat'|'linear'|'quadratic';scale:number;edge_scale:number
  friendly_fire:'none'|'own'|'all';friendly_scale:number;self_damage:boolean;on_miss:'none'|'splash';miss_scale:number
  min_damage:number;target_groups:string[];distance:'edge'|'center'}
export type Missile={mode:'line'|'ground'|'pierce';radius:number;spread:number;incidental:number;extension:number
  lead:boolean;lead_tech:string;accuracy_tech:string;source?:'weapon'|'default'}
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

/** ``fields`` names the attributes that this source changes. */
export type Source={name:string;text:string;fields:string[]}
const factor=(n:number)=>'×'+round(n)
function wording(rows:EffectRow[],kind:string){
  return rows.filter(r=>r.kinds.includes(kind)).flatMap(r=>[
    ...Object.entries(r.multiply).map(([k,v])=>(fieldNames[k]||k)+' '+factor(v)),
    ...Object.entries(r.add).map(([k,v])=>(fieldNames[k]||k)+' '+(v<0?'':'+')+round(v))]).join('，')
}
const touched=(rows:EffectRow[],kind:string)=>
  rows.filter(r=>r.kinds.includes(kind)).flatMap(r=>[...Object.keys(r.multiply),...Object.keys(r.add)])
/** Declared modifiers that this seat owns and that name this kind, in the engine's order. */
export function sources(kind:string,seat:Seat|undefined,stats:Stats|undefined,catalog:Catalog,ages:string[]):Source[]{
  if(!seat||!stats)return []
  const {techs,civs}=catalog.combat.modifiers,out:Source[]=[]
  const civ=civs[seat.civ],civName=catalog.civs.find(c=>c.kind===seat.civ)?.label||seat.civ
  const push=(name:string,rows:EffectRow[])=>{
    const text=wording(rows,kind)
    if(text)out.push({name,text,fields:touched(rows,kind)})
  }
  if(civ)push('文明 '+civName,civ.effects)
  for(const key of stats.techs){
    const row=techs[key],name=row?.age?ages[row.age-1]||key:catalog.techs.find(t=>t.kind===key)?.label||key
    if(row){
      push(name,row.effects)
      if(row.upgrades.some(([,to])=>to===kind))out.push({name,text:'升级为当前兵种',fields:[]})
    }
    if(civ?.research[key])push(civName+' · '+name,civ.research[key])
  }
  return out
}

/** Ranges run from body to body: a target is in reach when its body touches this outline. */
export const extent=(u:Soldier,distance:number)=>({
  half:(u.footprint?u.dimensions.map(n=>n/2):[0,0]) as Point,corner:distance+(u.footprint?0:u.radius)})
/** Shortest distance between two bodies whose centers are (dx, dy) apart, as the engine's
 *  separation() measures it. Without a second body it is the distance to a point. */
export function separation(a:Soldier,b:Soldier|undefined,[dx,dy]:Point){
  const p=extent(a,0),q=b?extent(b,0):{half:[0,0],corner:0}
  return Math.max(0,Math.hypot(Math.max(0,Math.abs(dx)-p.half[0]-q.half[0]),Math.max(0,Math.abs(dy)-p.half[1]-q.half[1]))
    -p.corner-q.corner)
}
/** How far along the unit direction (x, y) from the center the outline at ``distance`` lies. */
function outlineAt(u:Soldier,x:number,y:number,distance:number){
  const {half:[a,b],corner}=extent(u,distance)
  x=Math.abs(x);y=Math.abs(y)
  const flatX=x?(a+corner)/x:Infinity,flatY=y?(b+corner)/y:Infinity
  if(flatX*y<=b)return flatX   // through a straight side of the body
  if(flatY*x<=a)return flatY
  const along=a*x+b*y          // through a rounded corner
  return along+Math.sqrt(Math.max(0,along*along-a*a-b*b+corner*corner))
}
/** Cursor preview only: the cursor as a target without a body, held between minimum and maximum
 *  reach of the real outline. It says nothing about shots that were or will be fired. */
export function previewAim(u:Soldier,from:Point,cursor:Point|null,side:number):Point{
  const dx=cursor?cursor[0]-from[0]:0,dy=cursor?cursor[1]-from[1]:0,d=Math.hypot(dx,dy)
  const x=d?dx/d:side,y=d?dy/d:0
  const near=u.minimum>0?outlineAt(u,x,y,u.minimum):0,far=outlineAt(u,x,y,u.reach)
  const s=Math.min(far,Math.max(near,cursor?d:far))
  return s===d?[cursor![0],cursor![1]]:[from[0]+x*s,from[1]+y*s]
}

/** preview: under the cursor, nothing fired. landing: end point of a shot that is in the air.
 *  blast: the engine resolved an explosion. dud: the shot arrived and set nothing off.
 *  unsure: an old recording that does not say whether a miss exploded. */
export type Mark={state:'preview'|'landing'|'blast'|'dud'|'unsure';at:Point;radius:number;blast:Blast|null
  owner:string;label:string;from?:Point;chosen:boolean}
const results:Record<string,string>={hit:'命中',indirect:'波及',miss:'未波及'}
/** Everything the map may show about area damage and shots of this frame. Never uses aimPoint:
 *  that is where the current target stands, also while chasing, backing off or reloading. */
export function marks(frame:Frame,types:Map<string,Soldier>,selection:string[],cursor:Point|null,editing:boolean):Mark[]{
  const out:Mark[]=[],chosen=new Set(selection)
  const alone=chosen.size===1?frame.units.find(u=>chosen.has(u.owner+':'+u.id)):undefined
  // Contacts carry no range. In a running game an absent cursor means there is nothing to preview.
  if(alone?.range&&types.has(alone.kind)&&(cursor||editing)){
    const spec=effective(types.get(alone.kind)!,alone,frame),blast=spec.weapon.blast
    if(blast)out.push({state:'preview',at:previewAim(spec,alone.pos,cursor,Number(alone.owner)%2?1:-1),radius:blast.radius,
      blast,owner:alone.owner,label:'光标预览 '+round(blast.radius),chosen:true})
  }
  for(const f of frame.flights||[]){
    const owner=String(f.owner)
    if(!f.source||!chosen.has(owner+':'+f.source))continue
    const blast=types.get(f.kind||'')?.weapon.blast||null
    // A line shot may still meet somebody before its end. A ground shot lands exactly there.
    const name=f.mode==='line'||f.mode==='pierce'?'弹道终点':'落点'
    out.push({state:'landing',at:f.aim,from:f.start,radius:blast?.radius||0,blast,owner,label:name+' · 飞行中',chosen:true})
  }
  for(const hit of frame.impacts||[]){
    if(!hit.radius)continue
    const owner=String(hit.owner),mine=chosen.has(owner+':'+hit.source)
    const known=hit.exploded??(hit.result==='miss'?undefined:true)
    out.push({state:known===undefined?'unsure':known?'blast':'dud',at:hit.point,radius:known?hit.radius:0,
      blast:known&&types.get(hit.kind||'')?.weapon.blast||null,owner,chosen:mine,
      label:known===undefined?'未命中 · 是否爆炸未记录':known?'爆炸 '+round(hit.radius)+' · '+(results[hit.result]||hit.result):'未爆'})
  }
  return out
}
/** What the unit is doing about its current target. An order or a target alone is not a shot:
 *  the engine only fires between minimum and maximum reach. */
export function engagement(u:Fighter,spec:Soldier,types:Map<string,Soldier>){
  // Positions in a frame are rounded to five decimals, hence the tolerance below.
  if(!u.aimPoint||!['attack','pursue','back_off','guard','assault','patrol','idle'].includes(u.action||''))return ''
  const gap=separation(spec,types.get(u.targetKind||''),[u.aimPoint[0]-u.pos[0],u.aimPoint[1]-u.pos[1]])
  if(u.action==='pursue')return '追赶目标，当前不开火'
  if(u.action==='back_off'||gap<spec.minimum-1e-4)return '目标过近，当前不开火'
  if(gap>spec.reach+1e-4)return '目标在射程外，当前不开火'
  return '目标在射程内'
}
