// When each displayed deed happened, tick by tick, however few pictures there are.
// Rows come from sim/studio/film.py, for a live match with every message and for a replay in its
// file. Nothing here repeats, extends or guesses a deed: outside the recorded ticks there is no answer.
import type {Fallen, Fighter, Frame} from './model'

export type Act={tick:number;act:string;face?:number;on?:string;a?:number;b?:number
  load?:string;amount?:number;crew?:number;why?:string;fallen?:Fallen}
type Shot={start:number;source:string;owner:string;from:[number,number];aim:[number,number];due:number;end:number}
type Hit={tick:number;pos:[number,number];owner:number;result:string;radius:number;source?:string;kind?:string;exploded?:boolean}
type Cell=number|string|boolean|null
/** `base` and `from` come with a message that stands on its own. */
export type Actions={to:number;from?:number;complete?:boolean;base?:Cell[][];acts:Cell[][];shots?:number[][];shot?:number;hits?:Cell[][]}
export type Reel={spans:[number,number][];units:Map<string,Act[]>;shots:Map<number,Shot>;hits:Hit[];size:number}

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
/** Add one message. Ticks that never arrived stay a gap between two spans. */
export function extend(reel:Reel,news:Actions):Reel{
  const span=reel.spans[reel.spans.length-1],whole=news.from!==undefined
  const joined=!!span&&(!whole||news.from!<=span[1]),from=joined?span[1]:news.from??news.to
  // A message on its own repeats what is known up to `from`. Of the last tick it knows more.
  const again=whole&&joined
  if(again)for(const rows of reel.units.values())while(rows.length&&rows[rows.length-1].tick>=from){rows.pop();reel.size--}
  for(const cells of [...news.base||[],...news.acts]){
    const [key,row]=decode(cells)
    if(again&&row.tick<from)continue
    const rows=reel.units.get(key)
    if(rows)rows.push(row);else reel.units.set(key,[row])
    reel.size++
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
/**
 * The picture of a tick between two recorded ones. Positions and numbers are those of `frame`, the last
 * recorded picture. Deeds, loads, deaths and missiles are those of the tick. Nobody is moved.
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
