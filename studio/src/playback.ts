// Recorded frames on a movable cursor. Nothing here talks to the simulator or invents a frame.
import {useEffect,useRef,useState} from 'react'
import type {Frame,Live} from './model'

/** Wall time that one paint may account for. A hidden tab must not jump ahead when it returns. */
const STALL=250
/** "最大": at least one recorded frame per paint and never slower than this multiple. */
const TOP=128

/** Index of the last frame at or before a tick. The cursor is a tick, so trimming old frames cannot move it. */
export function locate(frames:{tick:number}[],tick:number){
  let lo=0,hi=frames.length-1
  while(lo<hi){
    const mid=Math.ceil((lo+hi)/2)
    if(frames[mid].tick<=tick)lo=mid
    else hi=mid-1
  }
  return Math.max(0,lo)
}
/** Move a position (in ticks) by elapsed wall time. Sparse samples are held, not interpolated. */
export function advance(frames:{tick:number}[],position:number,elapsed:number,hz:number,speed:number){
  const last=frames.length-1
  let at=position+Math.min(STALL,Math.max(0,elapsed))*hz*(speed||TOP)/1000
  if(!speed)at=Math.max(at,frames[Math.min(last,locate(frames,position)+1)]?.tick??at)
  const index=locate(frames,at)
  return {position:at,index,done:index>=last}
}
/** Keep one continuous observation of one run through one view, also across a reconnect. */
export function remember(history:Frame[],old:Live|null,next:Live){
  const run=next.meta.run?.id
  const same=!!old&&old.seat===next.seat&&!!run&&old.meta.run?.id===run
    &&(!history.length||next.frame.tick>=history[history.length-1].tick)
  const frames=same?history:[]
  if(frames.length&&frames[frames.length-1].tick===next.frame.tick)frames.pop()
  frames.push(next.frame)
  if(frames.length>Math.min(1800,Math.max(80,Math.floor(180000/Math.max(1,next.frame.units.length)))))frames.shift()
  return frames
}
/**
 * Where a jump to a tick can stop: on that tick if its deeds are recorded, else on the last picture
 * before it. A step forward from there goes on to the next picture instead of staying.
 */
export function settle(frames:{tick:number}[],from:number,to:number,known:(tick:number)=>boolean){
  if(!frames.length)return to
  const at=Math.max(frames[0].tick,Math.min(frames[frames.length-1].tick,Math.round(to)))
  if(known(at))return at
  const n=locate(frames,at)
  return at>from&&frames[n].tick<=from?frames[Math.min(frames.length-1,n+1)].tick:frames[n].tick
}
/** Exact restore points around a tick: the point itself, or the closest on each side. */
export function nearby(points:number[],tick:number){
  if(points.includes(tick))return [tick]
  const before=points.filter(t=>t<tick).slice(-2),after=points.filter(t=>t>tick).slice(0,2)
  return [...before,...after]
}

type Cursor={id:string;tick:number|null;on:boolean}
/**
 * One cursor for live history and saved replays. `tick===null` is the live front.
 * `start` is null for a live run and the first tick for a saved replay, which has no front.
 * It moves by ticks where `known` says that their deeds are recorded, and by pictures elsewhere.
 * State belongs to `id`: another run or replay begins with a clean cursor in the same render.
 */
export function useTimeline({id,frames,start,hz,speed,front,known}:{
  id:string;frames:Frame[];start:number|null;hz:number;speed:number;front:()=>void;known:(tick:number)=>boolean
}){
  const [state,set]=useState<Cursor>({id,tick:start,on:false})
  const cursor=state.id===id?state:{id,tick:start,on:false}
  const latest=useRef({frames,front,known});latest.current={frames,front,known}
  const position=useRef(0)
  const last=frames.length-1
  const index=cursor.tick===null?last:locate(frames,cursor.tick)
  const end=frames[last]?.tick??start??0,tick=cursor.tick===null?end:cursor.tick
  function seek(to:number){
    const at=settle(frames,tick,to,known)
    set({id,tick:start===null&&at===end?null:at,on:false})
  }
  function play(from=tick){
    if(last<1)return
    position.current=from
    set({id,tick:from,on:true})
  }
  useEffect(()=>{
    if(!cursor.on)return
    let next=0,before=performance.now(),shown=-1
    function paint(now:number){
      const rows=latest.current.frames
      const at=advance(rows,position.current,now-before,hz,speed)
      before=now;position.current=at.position
      if(at.done){
        set({id,tick:start===null?null:rows[rows.length-1].tick,on:false})
        latest.current.front();return
      }
      const whole=Math.floor(at.position+1e-9),mark=latest.current.known(whole)?whole:rows[at.index].tick
      if(mark!==shown){shown=mark;set({id,tick:shown,on:true})}
      next=requestAnimationFrame(paint)
    }
    next=requestAnimationFrame(paint)
    return ()=>cancelAnimationFrame(next)
  },[id,cursor.on,start,hz,speed])
  /** Playback position in ticks, between recorded frames, or null while nothing plays. */
  const clock=()=>cursor.on?position.current:null
  return {index,tick,clock,on:cursor.on,live:cursor.tick===null,seek,play,
    hold:()=>set({id,tick:cursor.tick,on:false}),
    leave:()=>set({id,tick:start,on:false})}
}

/** Facts that tell a historical picture, a paused run and a run without activity apart. */
export function diagnose(live:Live,frames:Frame[],shown:Frame,source:string,connected:boolean){
  const front=live.frame,hz=live.meta.hz
  const mark=(f:Frame)=>JSON.stringify(f.units.map(u=>[u.owner,u.id,u.pos,u.hp,u.order,u.queue]))
  const now=mark(front)
  let still=front.tick
  for(let i=frames.length-1;i>=0&&mark(frames[i])===now;i--)still=frames[i].tick
  return {
    source,connected,running:live.status.running,error:live.status.error,result:live.status.result?.status??null,
    shownTick:shown.tick,frontTick:front.tick,hz,speed:live.status.speed,actual:live.actual,view:live.seat??'all',
    run:live.meta.run??null,recordedFrames:frames.length,
    backend:live.seat!==null&&!live.backend?.statsRedacted?(live.meta.backend??null):(live.backend??live.meta.backend??null),
    unchangedTicks:front.tick-still,
    seats:front.stats.map(s=>({seat:s.owner,controller:live.meta.scripts[s.owner]?.label??'builtin',
      period:live.meta.periods[s.owner],defeated:s.defeated,decisions:s.decisions,issued:s.issued,rejected:s.rejected,
      lastDecisionTick:s.last?.tick??null,lastOrders:s.last?.orders??null}))
  }
}
