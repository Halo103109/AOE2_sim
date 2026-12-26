import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react'
import {Crosshair, Grid2X2, Minus, Plus, Scan, Swords, Eye, EyeOff, MousePointer2, Hand, Undo2, Redo2, CircleDashed, Target, Bomb} from 'lucide-react'
import {drawUnit,inkBounds} from './art/units'
import {drawResource,drawTerrain} from './art/terrain'
import {relief} from './relief'
import {drawBeast} from './art/animals'
import {beastAt,describeBeast,hostile,trail} from './animals'
import {Beast, Fighter, Frame, Piece, Point, Soldier, snap, stamp, uid, valid} from './model'
import type {Reel} from './reel'
import {Seen, describe, fading, idleWorker, look} from './activity'
import {Blast, effective, engagement, extent, falloff, Mark, marks, round} from './combat'

type Props = {
  heights?:number[][]
  rows:string[]; seed:number; colors:Record<string,string>; types:Map<string,Soldier>
  frame:Frame; hz:number; speed:number; playing:boolean; fog:boolean; interactive:boolean
  selection:string[]; brush:Soldier|null; mark:string|null; owner:number; count:number
  select:(keys:string[])=>void; cancel:()=>void; place:(pieces:Piece[])=>void
  move:(keys:string[],delta:Point)=>void; paint:(cells:Point[])=>void
  undo?:()=>void; redo?:()=>void; error:(msg:string)=>void; resetId:string
  label:string; status:string; inEditor:boolean; follow:boolean; names?:Record<string,string>
  seen?:Map<string,Seen>; reel?:Reel|null; clock:()=>number|null
  calm?:boolean // one paint per picture, nothing in between
  exact:boolean // recorded frames: show stored positions, never a path between samples
}
type Drag = {origin:Point; start:Point; end:Point; keys:string[]; mode:'move'|'pan'|'box'|'stamp'|'paint'; path:Point[]}
type Camera = {x:number;y:number;t:number;w:number;h:number}
const project=([x,y]:Point,c:Camera):Point=>[x*c.t+c.x,y*c.t+c.y]
const unproject=([x,y]:Point,c:Camera):Point=>[(x-c.x)/c.t,(y-c.y)/c.t]
const clamp=(n:number,min:number,max:number)=>Math.max(min,Math.min(n,max))
const diff=([a,b]:Point,[x,y]:Point):Point=>[a-x,b-y]
const delta=(d:Drag)=>diff(d.end,d.start).map(p=>Math.round(p*4)/4) as Point
const makePiece=(u:Fighter):Piece=>({kind:u.kind,owner:Number(u.owner),pos:u.pos})
const hit=(p:Point,units:Fighter[],t:number)=>{
  let best=Infinity, pick:Fighter|undefined
  for(const u of units){
    const [dx,dy]=diff(p,u.pos)
    const offset=inkBounds(u.kind,u.group).top*spriteScale(u,t)*.45/t
    const dist=Math.min(Math.hypot(dx,dy),Math.hypot(dx,dy-offset))
    if(dist<best&&dist<=Math.max(u.size*.55||.65,7/t)){pick=u;best=dist}
  }
  return pick
}
function spriteScale(u:Pick<Fighter,'size'>,t:number){
  return u.size?Math.max(15,t*(u.size+.62)):clamp(t*1.29,7,86)
}
/** Everything whose body touches this outline is within the distance, measured edge to edge. */
function outline(ctx:CanvasRenderingContext2D,[x,y]:Point,u:Soldier,distance:number,t:number){
  const {half:[a,b],corner}=extent(u,distance),r=corner*t,w=a*t,h=b*t,q=Math.PI/2
  ctx.beginPath()
  ctx.arc(x+w,y+h,r,0,q);ctx.arc(x-w,y+h,r,q,2*q);ctx.arc(x-w,y-h,r,2*q,3*q);ctx.arc(x+w,y-h,r,3*q,4*q)
  ctx.closePath()
}
function tag(ctx:CanvasRenderingContext2D,text:string,x:number,y:number){
  ctx.setLineDash([]);ctx.font='600 11px system-ui,sans-serif';ctx.textAlign='center'
  ctx.lineWidth=3;ctx.strokeStyle='#0d191fe0';ctx.strokeText(text,x,y);ctx.fillStyle='#fff3d2';ctx.fillText(text,x,y)
}
/** Shade follows the damage scale: full inside the inner radius, then the configured falloff. */
function drawBlast(ctx:CanvasRenderingContext2D,[x,y]:Point,radius:number,w:Blast|null,t:number,real:boolean){
  ctx.save();ctx.beginPath();ctx.arc(x,y,radius*t,0,Math.PI*2)
  if(w){
    const shade=ctx.createRadialGradient(x,y,0,x,y,radius*t),peak=Math.max(w.scale,1e-9)
    for(let i=0;i<=8;i++)shade.addColorStop(i/8,'rgba(255,122,72,'+((real?.5:.22)*falloff(w,w.radius*i/8)/peak).toFixed(3)+')')
    ctx.fillStyle=shade
  }else ctx.fillStyle='#ff7a4830'
  ctx.fill();ctx.strokeStyle='#ff9a63';ctx.lineWidth=1.5;ctx.setLineDash(real?[]:[4,4]);ctx.stroke()
  if(w&&w.inner_radius>0){ctx.beginPath();ctx.arc(x,y,w.inner_radius*t,0,Math.PI*2);ctx.setLineDash([2,3]);ctx.stroke()}
  ctx.restore()
}
function cross(ctx:CanvasRenderingContext2D,[x,y]:Point,r:number,color:string){
  ctx.beginPath();ctx.moveTo(x-r,y-r);ctx.lineTo(x+r,y+r);ctx.moveTo(x+r,y-r);ctx.lineTo(x-r,y+r)
  ctx.setLineDash([]);ctx.strokeStyle=color;ctx.lineWidth=1.8;ctx.stroke()
}
/** Filled and solid means resolved by the engine. A cross without a ring means nothing exploded. */
function drawMark(ctx:CanvasRenderingContext2D,m:Mark,at:(p:Point)=>Point,t:number,area:boolean){
  const p=at(m.at)
  if(m.state==='landing'){
    ctx.save();ctx.strokeStyle='#f8e89c'
    if(m.from){ctx.beginPath();ctx.moveTo(...at(m.from));ctx.lineTo(...p);ctx.lineWidth=1.2;ctx.stroke()}
    cross(ctx,p,4,'#f8e89c')
    if(area&&m.radius){ctx.beginPath();ctx.arc(...p,m.radius*t,0,Math.PI*2);ctx.setLineDash([2,5]);ctx.lineWidth=1.3;ctx.stroke()}
    ctx.restore()
  }else if(!area)return
  else if(m.state==='preview'||m.state==='blast')drawBlast(ctx,p,m.radius,m.blast,t,m.state==='blast')
  else{
    ctx.save();cross(ctx,p,5,m.state==='dud'?'#b9c7cf':'#8fa0aa')
    if(m.state==='dud'){ctx.beginPath();ctx.arc(...p,8,0,Math.PI*2);ctx.lineWidth=1.2;ctx.stroke()}
    ctx.restore()
  }
}
/** The same ground, trees and non-animal mines. Amounts only matter once a mine is empty. */
export function sameLand(a:Frame,b:Frame){
  if(a===b)return true
  const p=a.forest||[],q=b.forest||[]
  if(p.length!==q.length||!p.every((v,i)=>v[0]===q[i][0]&&v[1]===q[i][1]))return false
  let i=0,j=0
  for(;;i++,j++){
    while(i<a.nodes.length&&(!a.nodes[i].amount||a.nodes[i].species))i++
    while(j<b.nodes.length&&(!b.nodes[j].amount||b.nodes[j].species))j++
    if(i===a.nodes.length||j===b.nodes.length)return i===a.nodes.length&&j===b.nodes.length
    const v=a.nodes[i],w=b.nodes[j]
    if(i!==j||v.kind!==w.kind||v.pos[0]!==w.pos[0]||v.pos[1]!==w.pos[1])return false
  }
}
function preview(props:Props,p:Point|null,d:Drag|null){
  let pieces:Piece[]=[],keys:string[]=[]
  if(d?.mode==='move'){
    keys=d.keys
    const [dx,dy]=delta(d)
    pieces=props.frame.units.filter(u=>keys.includes(uid(u))).map(u=>{
      const item=makePiece(u)
      item.pos=snap([item.pos[0]+dx,item.pos[1]+dy],props.types.get(item.kind)!)
      return item
    })
  }else if(p&&props.brush&&!props.playing){
    pieces=stamp(p,props.brush,props.count).map(pos=>({pos,kind:props.brush!.kind,owner:props.owner}))
  }
  const msg=pieces.length?valid(pieces,props.frame.units.filter(u=>!keys.includes(uid(u))).map(makePiece),props.rows,props.types):''
  return {pieces,msg}
}

export function Portrait({unit,color,size=44}:{unit:Soldier;color:string;size?:number}){
  const node=useRef<HTMLCanvasElement>(null)
  useLayoutEffect(()=>{
    const canvas=node.current!,ctx=canvas.getContext('2d')!
    ctx.setTransform(2,0,0,2,0,0);ctx.clearRect(0,0,size,size)
    const bounds=inkBounds(unit.kind,unit.group)
    const scale=size*.84/Math.max(bounds.right-bounds.left,bounds.bottom-bounds.top)
    drawUnit(ctx,unit.kind,unit.group,(size-(bounds.left+bounds.right)*scale)/2,
      (size-(bounds.top+bounds.bottom)*scale)/2,scale,color)
  },[unit,color,size])
  return <canvas ref={node} width={size*2} height={size*2} style={{width:size,height:size}} aria-hidden="true"/>
}

export function Board(props:Props){
  const node=useRef<HTMLCanvasElement>(null), box=useRef<HTMLDivElement>(null)
  const drag=useRef<Drag|null>(null), cursor=useRef<Point|null>(null)
  const camera=useRef<Camera>({x:0,y:0,t:1,w:0,h:0})
  const pan=useRef<Point>([0,0]), scale=useRef(1)
  const [grid,setGrid]=useState(false), [health,setHealth]=useState(true), [reach,setReach]=useState(false)
  const [rings,setRings]=useState(true), [area,setArea]=useState(true)
  const [hand,setHand]=useState(false), [zoom,setZoom]=useState(1)
  const [tip,setTip]=useState(''),[hover,setHover]=useState('')
  const redraw=useRef(()=>{})
  const cols=props.rows[0].length, rows=props.rows.length
  const tile=Math.min(40,Math.floor(4096/Math.max(cols,rows)))
  // By content: a reconnect brings equal rows in a new list, and this takes seconds on a slow machine.
  const ground=props.rows.join('\n')
  const map=useMemo(()=>{
    const bitmap=document.createElement('canvas')
    bitmap.width=tile*cols;bitmap.height=tile*rows
    drawTerrain(bitmap.getContext('2d')!,props.rows,tile,props.seed)
    relief(bitmap.getContext('2d')!,props.heights,tile)
    return bitmap
  },[tile,cols,rows,ground,props.seed,props.heights])
  const hide=useMemo(()=>document.createElement('canvas'),[])
  const land=useRef<{key:string;map:unknown;frame:Frame|null;picture:HTMLCanvasElement|null}>({key:'',map:null,frame:null,picture:null})
  const last=useRef<{data:Frame;from:Map<string,Fighter>;tick:number;since:number;span:number;beasts:Beast[]}>({data:props.frame,from:new Map(),tick:props.frame.tick,since:0,span:0,beasts:[]})
  const facing=useRef(new Map<string,boolean>())
  useLayoutEffect(()=>{
    if(last.current.data!==props.frame){
      const old=last.current.data
      const next=props.playing&&props.frame.tick>old.tick
      const now=performance.now()
      // Move for as long as the next picture will take: the nominal time, or the last gap if that was longer.
      const nominal=props.speed?(props.frame.tick-old.tick)*1000/props.hz/props.speed:0
      const gap=last.current.from.size?Math.min(500,now-last.current.since):0
      last.current={data:props.frame,from:next?new Map(old.units.map(u=>[uid(u),u])):new Map(),
        tick:next?old.tick:props.frame.tick,since:now,span:next&&!props.calm?Math.max(nominal,gap):0,beasts:next&&old.wildlife||[]}
    }
  },[props.frame,props.playing])
  function fit(){
    pan.current=[0,0];scale.current=1;setZoom(1);redraw.current()
  }
  useLayoutEffect(()=>{fit();cursor.current=null;drag.current=null;facing.current.clear()},[props.resetId,cols,rows])
  function zoomAt(factor:number, p?:Point){
    const c=camera.current, next=clamp(scale.current*factor,1,7)
    const center=[c.w/2,c.h/2] as Point
    const anchor=diff(p||center,center)
    pan.current=pan.current.map((v,i)=>anchor[i]-(anchor[i]-v)*next/scale.current) as Point
    scale.current=next;setZoom(next);redraw.current()
  }
  useEffect(()=>{
    const el=node.current!
    function wheel(e:WheelEvent){
      e.preventDefault()
      const r=el.getBoundingClientRect()
      zoomAt(e.deltaY<0?1.16:1/1.16,[e.clientX-r.left,e.clientY-r.top])
    }
    el.addEventListener('wheel',wheel,{passive:false})
    const observer=new ResizeObserver(()=>redraw.current());observer.observe(box.current!)
    return ()=>{observer.disconnect();el.removeEventListener('wheel',wheel)}
  },[])
  useLayoutEffect(()=>{
    let next=0
    function paint(){
      cancelAnimationFrame(next)
      const canvas=node.current!
      if(!canvas)return
      const w=canvas.clientWidth,h=canvas.clientHeight
      if(!w||!h)return
      const dpi=Math.min(2,window.devicePixelRatio||1)
      if(canvas.width!==Math.round(w*dpi)||canvas.height!==Math.round(h*dpi)){
        canvas.width=Math.round(w*dpi);canvas.height=Math.round(h*dpi)
      }
      const ctx=canvas.getContext('2d')!
      ctx.setTransform(dpi,0,0,dpi,0,0);ctx.clearRect(0,0,w,h)
      const t=Math.min((w-20)/cols,(h-20)/rows)*scale.current
      const selected=new Set(props.selection)
      if(props.follow&&selected.size){
        const f=props.frame.units.find(u=>selected.has(uid(u)))
        if(f)pan.current=[(cols/2-f.pos[0])*t,(rows/2-f.pos[1])*t]
      }
      const dx=Math.max(0,(cols*t-w+20)/2),dy=Math.max(0,(rows*t-h+20)/2)
      const px=clamp(pan.current[0],-dx,dx),py=clamp(pan.current[1],-dy,dy)
      pan.current=[px,py]
      const cam=camera.current={t,x:(w-cols*t)/2+px,y:(h-rows*t)/2+py,w,h}
      const at=(p:Point)=>project(p,cam)
      const frame=props.frame
      function still(ctx:CanvasRenderingContext2D){
        ctx.save()
        ctx.shadowColor='#020608cc';ctx.shadowBlur=22;ctx.fillStyle='#415335'
        ctx.fillRect(cam.x,cam.y,t*cols,t*rows)
        ctx.restore()
        ctx.save()
        ctx.beginPath();ctx.rect(cam.x,cam.y,t*cols,t*rows);ctx.clip()
        ctx.imageSmoothingEnabled=t<tile
        ctx.drawImage(map,cam.x,cam.y,t*cols,t*rows)
        if(grid){
          ctx.beginPath();ctx.lineWidth=.75;ctx.strokeStyle='#1c281c50'
          for(let i=1;i<cols;i++){ctx.moveTo(cam.x+i*t,cam.y);ctx.lineTo(cam.x+i*t,cam.y+t*rows)}
          for(let i=1;i<rows;i++){ctx.moveTo(cam.x,cam.y+i*t);ctx.lineTo(cam.x+t*cols,cam.y+i*t)}
          ctx.stroke()
        }
        for(const [i,p] of (frame.forest||[]).entries()){
          drawResource(ctx,'wood',...at([p[0]+.5,p[1]+.5]),t*1.4,i+props.seed)
        }
        for(const [i,n] of frame.nodes.entries())if(n.amount&&!n.species){
          const [x,y]=at(n.pos);drawResource(ctx,n.kind,x,y,t*1.5,i+props.seed)
        }
        ctx.restore()
      }
      // Ground, trees and mines stay the same over many paints. Keep them once the camera rests.
      const layer=land.current,key=[canvas.width,canvas.height,dpi,cam.x,cam.y,t,grid,props.seed].join()
      if(layer.key!==key||layer.map!==map||!layer.frame||!sameLand(layer.frame,frame)){
        Object.assign(layer,{key,map,frame});if(layer.picture)layer.picture.width=0
        still(ctx)
      }else{
        layer.frame=frame
        const copy=layer.picture??=document.createElement('canvas')
        if(copy.width!==canvas.width||copy.height!==canvas.height){
          copy.width=canvas.width;copy.height=canvas.height
          const c=copy.getContext('2d')!
          c.setTransform(dpi,0,0,dpi,0,0);still(c)
        }
        ctx.setTransform(1,0,0,1,0,0);ctx.drawImage(copy,0,0);ctx.setTransform(dpi,0,0,dpi,0,0)
      }
      ctx.save()
      ctx.beginPath();ctx.rect(cam.x,cam.y,t*cols,t*rows);ctx.clip()
      ctx.imageSmoothingEnabled=t<tile
      if(props.fog){
        hide.width=canvas.width; hide.height=canvas.height
        const fog=hide.getContext('2d')!
        fog.setTransform(dpi,0,0,dpi,0,0);fog.fillStyle='#0c1725da';fog.fillRect(0,0,w,h)
        // Fixed maps carry the same explored cells as the selected controller.
        // Never show a faint coastline or hill through unexplored ground.
        if(frame.explored){
          fog.fillStyle='#0c1725'
          for(const [y,row] of frame.explored.entries()){
            for(const span of row.matchAll(/0+/g)){
              const [x0,y0]=at([span.index!,y])
              fog.fillRect(x0-.5,y0-.5,span[0].length*t+1,t+1)
            }
          }
        }
        fog.globalCompositeOperation='destination-out'
        for(const u of frame.units) if(u.sight!==undefined){
          fog.beginPath();fog.arc(...at(u.pos),u.sight*t,0,2*Math.PI);fog.fill()
        }
        ctx.drawImage(hide,0,0,w,h)
      }
      const now=performance.now(), anim=props.playing&&!props.exact?last.current.span?clamp((now-last.current.since)/last.current.span,0,1):1:1
      // Poses follow match time: between two live frames, or the playback position after the shown tick.
      // Every still picture is drawn at its own tick, however it was reached.
      const ticks=!props.playing?frame.tick:!props.exact?last.current.tick+(frame.tick-last.current.tick)*anim
        :Math.max(frame.tick,props.clock()??frame.tick)
      const positions=new Map<string,Point>()
      for(const u of frame.units){
        const name=uid(u),before=last.current.from.get(name)
        const p=before?before.pos.map((v,i)=>v+(u.pos[i]-v)*anim) as Point:u.pos
        const [x,y]=at(p)
        positions.set(name,[x,y])
        const target = u.aimPoint || u.destination
        if(target&&selected.has(name)){
          const [a,b]=at(target)
          ctx.save();ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(a,b)
          ctx.strokeStyle=u.aimPoint?'#ffe7a4':'#d4eaf5';ctx.setLineDash([5,4]);ctx.lineWidth=1.4
          ctx.stroke();ctx.beginPath()
          // An open box around the current target. Only shots get a landing point.
          if(u.aimPoint){ctx.setLineDash([]);ctx.strokeRect(a-7,b-7,14,14)}
          else{ctx.arc(a,b,4,0,Math.PI*2);ctx.fillStyle=ctx.strokeStyle;ctx.fill()}
          const type=props.types.get(u.kind),text=type&&selected.size===1?engagement(u,effective(type,u,frame),props.types):''
          if(text)tag(ctx,text,a,b+21)
          ctx.restore()
        }
        // Contacts carry no range, so a seat never sees rings for foreign units.
        const base=(selected.has(name)&&rings||reach&&u.size)&&u.range?props.types.get(u.kind):undefined
        if(!base)continue
        const spec=effective(base,u,frame),alone=selected.size===1&&selected.has(name)
        ctx.save();outline(ctx,[x,y],spec,spec.reach,t)
        ctx.fillStyle=props.colors[u.owner]+'19';ctx.fill();ctx.strokeStyle=props.colors[u.owner]
        ctx.setLineDash([6,4]);ctx.lineWidth=1.4;ctx.stroke()
        if(spec.minimum>0){outline(ctx,[x,y],spec,spec.minimum,t);ctx.setLineDash([2,4]);ctx.stroke()}
        const {half,corner}=extent(spec,spec.reach)
        if(alone)tag(ctx,'射程 '+round(spec.reach),x,y+(half[1]+corner)*t+13)
        ctx.restore()
      }
      const shown=marks(frame,props.types,props.selection,cursor.current,props.inEditor)
      const bars: (()=>void)[]=[]
      const beasts=frame.wildlife||[],came=trail(beasts,last.current.from.size?last.current.beasts:[])
      for(const [i,b] of beasts.entries()){
        const old=came[i],p=old?old.map((v,j)=>v+(b.pos[j]-v)*anim) as Point:b.pos
        const [x,y]=at(p),size=clamp(t*1.5,10,96),dx=old?b.pos[0]-old[0]:0
        if(Math.abs(dx)>.01&&b.id)facing.current.set(b.id,dx<0)
        if(x<-size||y<-size||x>w+size||y>h+size)continue
        drawBeast(ctx,b.species,x,y,size,{left:b.id?facing.current.get(b.id):dx<0,down:b.act==='carcass',
          stride:old&&anim<1&&(b.pos[0]!==old[0]||b.pos[1]!==old[1])?ticks/props.hz*2+.01:0,
          band:b.owner?props.colors[b.owner]:'',alert:hostile(b)})
        if(health&&b.maxHp&&b.hp!<b.maxHp&&b.act!=='carcass'){
          const a=size*.6
          bars.push(()=>{ctx.fillStyle='#152016dc';ctx.fillRect(x-a/2-1,y-size*.34-1,a+2,4.5)
            ctx.fillStyle='#e8c25a';ctx.fillRect(x-a/2,y-size*.34,a*clamp(b.hp!/b.maxHp!,0,1),2.5)})
        }
      }
      // The dead lie below the living. People and riders fall over, everything else sinks away.
      for(const f of frame.fallen||[]){
        const gone=fading(f,ticks,props.hz),type=props.types.get(f.kind)
        if(gone>=1)continue
        const [x,y]=at(f.pos),topples=!f.size&&type?.medium!=='water'&&!/siege|merchant/.test(f.group)
        ctx.save();ctx.globalAlpha=.9*(1-gone);ctx.translate(x,y)
        if(topples)ctx.rotate(Math.min(1,gone*3)*Math.PI/2*((f.face??1)>2&&(f.face??1)<6?-1:1))
        else ctx.scale(1,1-.6*gone)
        drawUnit(ctx,f.kind,f.group,0,0,spriteScale(f,t),props.colors[f.owner]||'#eee',{face:f.face})
        ctx.restore()
      }
      for(const u of [...frame.units].sort((a,b)=>a.pos[1]-b.pos[1])){
        const name=uid(u),selectedHere=selected.has(name), c=props.colors[u.owner]||'#eee'
        const [x,y]=positions.get(name)!
        const size=spriteScale(u,t),type=props.types.get(u.kind)
        if(x<-size||y<-size||x>w+size||y>h+size)continue
        if(selectedHere||hover===name){
          ctx.beginPath();ctx.ellipse(x,y+size*.04,size*.51,size*.23,0,0,Math.PI*2)
          ctx.fillStyle='#fff6cd40';ctx.fill();ctx.strokeStyle=selectedHere?'#fff0ad':'#ffffffcc';ctx.lineWidth=1.75;ctx.stroke()
        }
        if(!u.finished)ctx.globalAlpha=.65
        drawUnit(ctx,u.kind,u.group,x,y,size,c,look(u,props.seen?.get(name),u.act===undefined?frame.pictured??frame.tick:frame.tick,ticks,props.hz,
          type&&(u.aimIn||u.windupTicks)?effective(type,u,frame).windup:0,u.speed||type?.speed,props.reel))
        ctx.globalAlpha=1
        if(size>=18&&!props.inEditor&&idleWorker(u,type)){
          ctx.save();ctx.font='600 10px system-ui,sans-serif';ctx.textAlign='left';ctx.globalAlpha=.8
          ctx.lineWidth=2;ctx.strokeStyle='#16211c';ctx.fillStyle='#f4ecd2'
          const top=y+size*inkBounds(u.kind,u.group).top+5
          ctx.strokeText('z',x+size*.2,top);ctx.fillText('z',x+size*.2,top);ctx.restore()
        }
        if(u.maxHp&&(selectedHere||hover===name||health&&(!props.inEditor||u.hp<u.maxHp))){
          const bounds=inkBounds(u.kind,u.group)
          const a=clamp(size*.67,9,64),b=y+size*bounds.top-4
          bars.push(()=>{
            ctx.fillStyle='#152016dc';ctx.fillRect(x-a/2-1,b-1,a+2,4.5)
            ctx.fillStyle=u.hp/u.maxHp!<.28?'#ff835b':c;ctx.fillRect(x-a/2,b,a*clamp(u.hp/u.maxHp!,0,1),2.5)
          })
        }
      }
      for(const m of shown)drawMark(ctx,m,at,t,area)
      // Name each state once: a volley would stack the same words.
      const named=new Set<string>()
      for(const m of shown)if(m.chosen&&selected.size===1&&(area||m.state==='landing')&&!named.has(m.label)){
        named.add(m.label)
        const [a,b]=at(m.at);ctx.save();tag(ctx,m.label,a,b-(area&&m.radius?m.radius*t:9)-5);ctx.restore()
      }
      bars.forEach(f=>f())
      for(const f of frame.flights||[]){
        const [x,y]=at(f.pos),[ax,ay]=at(f.aim),l=Math.hypot(ax-x,ay-y)||1
        ctx.beginPath();ctx.moveTo(x-(ax-x)*8/l,y-(ay-y)*8/l);ctx.lineTo(x,y)
        ctx.strokeStyle='#f8e89c';ctx.lineWidth=1.8;ctx.stroke()
      }
      for(const f of frame.arrivals||[]){
        ctx.beginPath();ctx.arc(...at(f.pos),3+anim*6,0,2*Math.PI)
        ctx.strokeStyle='#fff4c999';ctx.stroke()
      }
      const current=drag.current
      if(current?.mode==='box'){
        const [x,y]=at(current.start),[a,b]=at(current.end)
        ctx.fillStyle='#ffe9a22a';ctx.fillRect(x,y,a-x,b-y)
        ctx.strokeStyle='#fff4bf';ctx.strokeRect(x,y,a-x,b-y)
      }
      if(props.interactive){
        const {pieces,msg}=preview(props,cursor.current,current)
        ctx.globalAlpha=.7
        for(const u of pieces){
          const spec=props.types.get(u.kind)!
          const [x,y]=at(u.pos)
          const size=t*(spec.footprint?spec.footprint+.62:1.29)
          drawUnit(ctx,u.kind,spec.group,x,y,size,props.colors[u.owner])
          ctx.strokeStyle=msg?'#ff6759':'#fff1b3';ctx.lineWidth=2;ctx.strokeRect(x-size/2,y-size/2,size,size)
        }
        if(props.mark&&cursor.current){
          const path=current?.path||[cursor.current]
          ctx.fillStyle=props.mark==='#'?'#4c4b45':props.mark==='~'?'#449fbf':'#8aab60'
          for(const [x,y] of path)ctx.fillRect(...at([Math.floor(x),Math.floor(y)]),t,t)
        }
        ctx.globalAlpha=1
      }
      ctx.restore();ctx.strokeStyle='#cab89562';ctx.lineWidth=1;ctx.strokeRect(cam.x,cam.y,t*cols,t*rows)
      // A live picture that has arrived at its tick stays as it is until the next one.
      if(props.playing&&(props.exact||anim<1))next=requestAnimationFrame(paint)
    }
    redraw.current=paint;paint()
    return ()=>{cancelAnimationFrame(next)}
  },[props,map,grid,health,reach,rings,area,hover,hide,cols,rows,tile])

  const loc=(e:React.PointerEvent):Point=>{
    const r=e.currentTarget.getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top]
  }
  function down(e:React.PointerEvent<HTMLCanvasElement>){
    e.preventDefault()
    const c=camera.current,p=unproject(loc(e),c),piece=hit(p,props.frame.units,c.t)
    e.currentTarget.setPointerCapture(e.pointerId)
    let mode:Drag['mode']='box', keys=props.selection
    if(e.button===1||hand||e.altKey)mode='pan'
    else if(e.button===2){props.cancel();setHand(false);return}
    else if(props.interactive&&props.mark)mode='paint'
    else if(props.interactive&&props.brush)mode='stamp'
    else if(piece){
      const key=uid(piece)
      if(e.shiftKey)keys=keys.includes(key)?keys.filter(k=>k!==key):[...keys,key]
      else if(!keys.includes(key))keys=[key]
      props.select(keys)
      mode=props.interactive?'move':'pan'
    }else if(!props.interactive&&scale.current>1)mode='pan'
    cursor.current=p
    drag.current={mode,keys,start:p,end:p,origin:loc(e),path:[p]}
    redraw.current()
  }
  function move(e:React.PointerEvent<HTMLCanvasElement>){
    const c=camera.current,p=unproject(loc(e),c),d=drag.current
    cursor.current=p
    if(d){
      d.end=p
      if(d.mode==='pan'){
        const [dx,dy]=diff(loc(e),d.origin)
        pan.current=[pan.current[0]+dx,pan.current[1]+dy];d.origin=loc(e)
      } else if(d.mode==='paint'){
        const [x,y]=d.path[d.path.length-1]
        const steps=Math.ceil(Math.hypot(x-p[0],y-p[1])*1.5)
        for(let i=1;i<=steps;i++)d.path.push([x+(p[0]-x)*i/steps,y+(p[1]-y)*i/steps])
      }
    }
    const h=hit(p,props.frame.units,c.t)
    setHover(!d&&h?uid(h):'')
    const beast=!d&&!h&&beastAt(p,props.frame.wildlife||[],c.t)
    setTip(props.interactive&&props.brush?preview(props,p,d).msg:beast?describeBeast(beast,props.names):'')
    redraw.current()
  }
  function up(e:React.PointerEvent<HTMLCanvasElement>){
    const d=drag.current
    if(!d)return
    drag.current=null
    const p=unproject(loc(e),camera.current)
    d.end=p
    if(d.mode==='stamp'||d.mode==='move'){
      if(d.mode==='move'&&delta(d).every(x=>!x))return redraw.current()
      const {pieces,msg}=preview(props,p,d)
      if(msg)props.error(msg)
      else if(d.mode==='move')props.move(d.keys,delta(d))
      else props.place(pieces)
    }else if(d.mode==='paint')props.paint(d.path.map(([x,y])=>[Math.floor(x),Math.floor(y)]))
    else if(d.mode==='box'){
      const [a,b]=d.start
      const picks=props.frame.units.filter(({pos:[x,y]})=>(x-a)*(x-p[0])<=0&&(y-b)*(y-p[1])<=0).map(uid)
      props.select(e.shiftKey?[...new Set([...props.selection,...picks])]:picks)
    }
    redraw.current()
  }
  const hovered=props.frame.units.find(u=>uid(u)===hover)
  return <div className="board" ref={box}>
    <canvas aria-label="战场地图" data-testid="field" className={hand?'pan':props.brush||props.mark?'stamp':''} ref={node}
      onPointerDown={down} onPointerMove={move} onPointerUp={up}
      onPointerLeave={()=>{cursor.current=null;setHover('');setTip('');redraw.current()}}
      onPointerCancel={()=>{drag.current=null;redraw.current()}} onContextMenu={e=>e.preventDefault()}/>
    <div className="boardTop">
      <span className="mapTitle"><i className={props.playing?'dot on':'dot'}/>{props.status}<b/>{props.label}</span>
      <div className="tools">
        <button title="选择单位 · Esc" className={!props.brush&&!hand&&!props.mark?'on':''} onClick={()=>{setHand(false);props.cancel()}}><MousePointer2/></button>
        <button title="拖动地图 · Alt" className={hand?'on':''} onClick={()=>setHand(!hand)}><Hand/></button>
        {props.inEditor&&<><i/><button title="撤销 · Ctrl Z" disabled={!props.undo} onClick={props.undo}><Undo2/></button>
          <button title="重做 · Ctrl Y" disabled={!props.redo} onClick={props.redo}><Redo2/></button></>}
      </div>
    </div>
    <div className="boardFoot">
      <div className="tools">
        <button title="网格" className={grid?'on':''} onClick={()=>setGrid(!grid)}><Grid2X2/></button>
        <button title="血条" className={health?'on':''} onClick={()=>setHealth(!health)}>{health?<Eye/>:<EyeOff/>}</button>
        <button title="建筑攻击范围" className={reach?'on':''} onClick={()=>setReach(!reach)}><CircleDashed/></button>
        <button title="所选单位攻击范围" aria-pressed={rings} className={rings?'on':''} onClick={()=>setRings(!rings)}><Target/></button>
        <button title="范围伤害圈" aria-pressed={area} className={area?'on':''} onClick={()=>setArea(!area)}><Bomb/></button>
      </div>
      {(tip||hovered)&&<span className="hoverTag">{tip||<><Swords size={14}/>{props.types.get(hovered!.kind)?.label||hovered!.kind} · {Math.ceil(hovered!.hp)} HP{props.inEditor?'':' · '+describe(hovered!,props.seen?.get(hover),props.types).activity}</>}</span>}
      <div className="tools">
        <button title="缩小" onClick={()=>zoomAt(1/1.22)}><Minus/></button><button className="zoomLabel" title="重置缩放" onClick={fit}>{Math.round(zoom*100)}%</button>
        <button title="放大" onClick={()=>zoomAt(1.22)}><Plus/></button><i/>
        <button title="适应战场" onClick={fit}><Scan/></button>
      </div>
    </div>
  </div>
}
