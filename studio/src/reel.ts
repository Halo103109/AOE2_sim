// When each displayed deed happened, tick by tick, however few pictures there are.
// Rows come from sim/studio/film.py, for a live match with every message and for a replay in its
// file. Nothing here repeats, extends or guesses a deed: outside the recorded ticks there is no answer.
import type {Fallen, Fighter, Frame, Point} from './model'

export type Act={tick:number;act:string;face?:number;on?:string;a?:number;b?:number
  load?:string;amount?:number;crew?:number;why?:string;fallen?:Fallen}
type Shot={start:number;source:string;owner:string;from:[number,number];aim:[number,number];due:number;end:number}
type Hit={tick:number;pos:[number,number];owner:number;result:string;radius:number;source?:string;kind?:string;exploded?:boolean}
type Cell=number|string|boolean|null
/** What only the amount, the order or the target of a unit did, apart from its deeds. */
type Load={tick:number;amount:number}
type Task={tick:number;order:string}
type Aim={tick:number;action:string;kind?:string;seat?:number;spot?:Point;way?:Point}
/** `base` and `from` come with a message that stands on its own. Recordings without `loads`, `orders`
 *  or `aims` did not keep them, and a seat is never sent aims. */
export type Actions={to:number;from?:number;complete?:boolean;base?:Cell[][];acts:Cell[][]
  loads?:Cell[][];orders?:Cell[][];aims?:Cell[][];shots?:number[][];shot?:number;hits?:Cell[][]}
type Rows<T>=Map<string,T[]>
export type Reel={spans:[number,number][];units:Rows<Act>;loads?:Rows<Load>;orders?:Rows<Task>;aims?:Rows<Aim>;shots:Map<number,Shot>;hits:Hit[];size:number}

export const blank=():Reel=>({spans:[],units:new Map(),shots:new Map(),hits:[],size:0})
const given=<T,>(v:Cell|undefined)=>v===null||v===undefined?undefined:v as T
/** Index of the last row at or before a tick, or -1. */
function last(rows:{tick:number}[],tick:number){
  let lo=-1,hi=rows.length-1
  while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(rows[mid].tick<=tick)lo=mid;else hi=mid-1}
  return lo
}
function decode([tick,id,owner,act,face,on,a,b,load,amount,crew,why]:Cell[]):[string,Act]{
  const row:Act={tick:tick as number,act:act as string,face:given(face),on:given(on)}
  if(act==='fell')row.fallen={id:'u'+id,owner:String(owner),kind:on as string,pos:[a as number,b as number],
    size:load as unknown as number,group:amount as unknown as string,face:row.face,tick:row.tick}
  else Object.assign(row,{a:given(a),b:given(b),load:given(load),amount:given(amount),crew:given(crew),why:given(why)})
  return [owner+':u'+id,row]
}
const spot=(x:Cell|undefined,y:Cell|undefined):Point|undefined=>typeof x==='number'&&typeof y==='number'?[x,y]:undefined
const decoders={
  loads:([tick,,,amount]:Cell[]):Load=>({tick:tick as number,amount:amount as number}),
  orders:([tick,,,order]:Cell[]):Task=>({tick:tick as number,order:order as string}),
  aims:([tick,,,action,kind,seat,x,y,tx,ty]:Cell[]):Aim=>({tick:tick as number,action:action as string,kind:given(kind),seat:given(seat),
    spot:spot(x,y),way:spot(tx,ty)}),
}
const streams=['loads','orders','aims'] as const
/** Add one message. Ticks that never arrived stay a gap between two spans. */
export function extend(reel:Reel,news:Actions):Reel{
  const span=reel.spans[reel.spans.length-1],whole=news.from!==undefined
  const joined=!!span&&(!whole||news.from!<=span[1]),from=joined?span[1]:news.from??news.to
  // A message on its own repeats what is known up to `from`. Of the last tick it knows more.
  const again=whole&&joined
  if(again)for(const map of [reel.units,...streams.map(name=>reel[name])])
    for(const rows of map?.values()||[])while(rows.length&&rows[rows.length-1].tick>=from){rows.pop();reel.size--}
  for(const cells of [...news.base||[],...news.acts]){
    const [key,row]=decode(cells)
    if(again&&row.tick<from)continue
    const rows=reel.units.get(key)
    if(rows)rows.push(row);else reel.units.set(key,[row])
    reel.size++
  }
  for(const name of streams){
    if(!news[name])continue
    const map=(reel[name]??=new Map()) as Rows<{tick:number}>
    for(const cells of news[name]!){
      const row=decoders[name](cells),key=cells[2]+':u'+cells[1],rows=map.get(key)
      if(again&&row.tick<from)continue
      if(rows)rows.push(row);else map.set(key,[row])
      reel.size++
    }
  }
  let n=news.shot??1
  for(const cells of news.shots||[]){
    if(cells.length>2){
      const [start,source,owner,x,y,ax,ay,due]=cells,old=reel.shots.get(n)
      reel.shots.set(n++,{start,source:'u'+source,owner:String(owner),from:[x,y],aim:[ax,ay],due,end:old?.end??Infinity})
    }else{const shot=reel.shots.get(-cells[1]);if(shot)shot.end=cells[0]}
  }
  for(const [tick,x,y,owner,result,radius,source,kind,exploded] of news.hits||[])if(!again||(tick as number)>from)
    reel.hits.push({tick:tick as number,pos:[x as number,y as number],owner:owner as number,result:result as string,radius:radius as number,
      source:given(source),kind:given(kind),exploded:given(exploded)})
  if(joined)span[1]=Math.max(span[1],news.to);else reel.spans.push([from,news.to])
  return reel
}
export const wind=(actions:Actions|undefined):Reel|null=>actions?extend(blank(),actions):null
/** Forget what lies before the oldest picture. The row that still holds there stays. */
export function trim(reel:Reel,tick:number){
  reel.size=0
  for(const [key,rows] of reel.units){
    const n=last(rows,tick)
    if(n>0)rows.splice(0,n)
    if(rows.length===1&&rows[0].tick<tick&&ended(rows[0]))reel.units.delete(key);else reel.size+=rows.length
  }
  for(const name of streams)for(const [key,rows] of (reel[name] as Rows<{tick:number}>|undefined)||[]){
    if(!reel.units.has(key)){reel[name]!.delete(key);continue}
    rows.splice(0,Math.max(0,last(rows,tick)))
    reel.size+=rows.length
  }
  for(const [n,s] of reel.shots)if(Math.min(s.end,s.due)<tick)reel.shots.delete(n)
  reel.hits.splice(0,last(reel.hits,tick-1)+1)
  reel.spans=reel.spans.filter(s=>s[1]>=tick)
}
export const covers=(reel:Reel|null|undefined,tick:number)=>!!reel&&reel.spans.some(([a,b])=>a<=tick&&tick<=b)
const ended=(row:Act)=>row.act==='fell'||row.act==='inside'||row.act==='gone'

/**
 * The deeds around a moment, which may lie between two ticks. `now` is the row of the tick that is
 * being executed. `hit` is the last shot or blow that has already left, `cut` the wind-up before `now`.
 */
export function around(reel:Reel,key:string,at:number):{now:Act;hit?:Act;cut?:Act}|null{
  const rows=reel.units.get(key),step=Math.ceil(at-1e-9)
  if(!rows||!covers(reel,at))return null
  const i=last(rows,step)
  if(i<0)return null
  let j=i
  while(j>=0&&(rows[j].act!=='strike'||rows[j].tick>at+1e-9))j--
  return {now:rows[i],hit:rows[j],cut:rows[i-1]}
}
/** What was known of a unit at a whole tick. */
export function state(reel:Reel,key:string,tick:number){
  const rows=covers(reel,tick)?reel.units.get(key):undefined
  return rows?.[last(rows,tick)]
}
const latest=<T extends {tick:number}>(rows:T[]|undefined,tick:number)=>rows?.[last(rows,tick)] as T|undefined
/**
 * Load, order and target of one unit at a tick. Whatever the recording did not keep is that of the
 * picture and gets its tick, `loadTick` or `orderTick`. A line to a target is then not drawn at all.
 */
function task(u:Fighter,next:Fighter,row:Act,reel:Reel,key:string,pictured:number,tick:number){
  if(row.load){
    const load=latest(reel.loads?.get(key),tick)
    if(load&&load.tick>=row.tick)next.carrying=load.amount
    else if(!reel.loads&&row.tick<tick){
      const newer=row.tick<=pictured&&u.cargo===row.load&&u.carrying!==undefined
      if(newer)next.carrying=u.carrying
      next.loadTick=newer?pictured:row.tick
    }
  }
  const order=latest(reel.orders?.get(key),tick)
  if(order)next.order=order.order;else if(u.order)next.orderTick=pictured
  const aim=latest(reel.aims?.get(key),tick)
  if(aim&&aim.tick<=pictured){
    // The same target as in the picture. It is drawn where the picture has it, like everything else.
    if(next.aimPoint||next.destination)next.aimTick=pictured
    return
  }
  delete next.action;delete next.targetKind;delete next.targetOwner;delete next.aimPoint;delete next.destination
  if(aim){
    next.action=aim.action
    if(aim.kind)next.targetKind=aim.kind
    if(aim.seat!==undefined)next.targetOwner=aim.seat
    if(aim.spot)next.aimPoint=aim.spot
    if(aim.way)next.destination=aim.way
    if(aim.tick<tick&&(aim.spot||aim.way))next.aimTick=aim.tick
  }
}
/**
 * The picture of a tick between two recorded ones. Positions and numbers are those of `frame`, the last
 * recorded picture. Deeds, loads, orders, deaths and missiles are those of the tick. Nobody is moved.
 */
export function moment(frame:Frame,reel:Reel|null,tick:number,hz:number):Frame{
  if(!reel||tick===frame.tick||!covers(reel,tick))return frame
  const units:Fighter[]=[],fallen:Fallen[]=[]
  for(const u of frame.units){
    if(u.act===undefined){units.push(u);continue}
    const row=state(reel,u.owner+':'+u.id,tick)
    if(!row){units.push(u);continue}
    // A unit that left and came back since is only shown again with the next picture.
    const rows=reel.units.get(u.owner+':'+u.id)!
    if(rows.slice(last(rows,frame.tick)+1,last(rows,tick)+1).some(ended))continue
    const next:Fighter={...u,act:row.act,face:row.face??u.face,on:row.on,why:row.why,
      carrying:row.amount??0,cargo:row.load??'',crew:u.crew===undefined?undefined:row.crew??0}
    // Counters of the recorded tick would be wrong here.
    delete next.struck;delete next.aimIn;delete next.windupTicks;delete next.cooldownTicks
    if(row.act==='aim')next.aimIn=row.b!-tick
    task(u,next,row,reel,u.owner+':'+u.id,frame.tick,tick)
    units.push(next)
  }
  for(const rows of reel.units.values()){
    const row=rows[last(rows,tick)]
    if(row?.fallen&&tick-row.tick<=hz)fallen.push(row.fallen)
  }
  const flights:NonNullable<Frame['flights']>=[]
  for(const s of reel.shots.values())if(s.start<=tick&&tick<Math.min(s.end,s.due)){
    const t=(tick-s.start)/Math.max(1e-9,s.due-s.start)
    flights.push({pos:[s.from[0]+(s.aim[0]-s.from[0])*t,s.from[1]+(s.aim[1]-s.from[1])*t],aim:s.aim,owner:s.owner,source:s.source,start:s.from})
  }
  const kinds=new Map(frame.units.map(u=>[u.id,u.kind]))
  for(const f of flights)f.kind=kinds.get(f.source!)
  const hits=reel.hits.slice(last(reel.hits,tick-1)+1,last(reel.hits,tick)+1)
  return {...frame,tick,pictured:frame.tick,units,fallen,flights,
    arrivals:hits.filter(h=>h.result==='arrive').map(h=>({pos:h.pos,owner:String(h.owner)})),
    impacts:hits.filter(h=>h.result!=='arrive').map(h=>({point:h.pos,owner:h.owner,result:h.result,radius:h.radius,source:h.source,kind:h.kind,exploded:h.exploded}))}
}
