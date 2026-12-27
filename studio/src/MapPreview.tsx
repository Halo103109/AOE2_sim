import React,{useEffect,useMemo,useRef,useState} from 'react'
import {drawBeast} from './art/animals'
import {gateInfo,lotAt,lotInfo,requestConfig,whaleInfo} from './mapModel'
import type {Terrain} from './mapModel'
import {colors, type Point, type Setup} from './model'
import {relief} from './relief'

const minerals:Record<string,string>={wood:'#244c39',gold:'#ffd362',stone:'#dae0e3',food:'#f28354'}
const surfaces:Record<string,string>={'~':'深水','#':'障碍','=':'浅滩 / 海岸','.':'陆地'}

function paint(c:CanvasRenderingContext2D,land:Terrain,t:number,seats:Setup['seats'],focus?:Point,cut?:Point[]){
  const span=Math.max(c.canvas.width,c.canvas.height)
  for(const [j,row] of land.rows.entries())for(let i=0;i<row.length;i++){
    const id=land.terrainIds?.[j]?.[i]
    c.fillStyle=row[i]==='~'?'#236574':row[i]==='#'?'#655745':row[i]==='='?'#67a69a':
      id===14||id===25?'#bda672':id===6||id===10?'#658054':'#899861'
    c.fillRect(i*t,j*t,t,t)
  }
  relief(c,land.heights,t)
  for(const [a,b] of land.forest){
    c.fillStyle=(a*13+b*23)%3===0?'#315f3b':'#204d37'
    c.fillRect(a*t,b*t,t,t)
  }
  const dot=([a,b]:Point,radius:number,fill:string,border='#202e2b')=>{
    c.fillStyle=fill;c.strokeStyle=border;c.lineWidth=Math.max(.9,radius*.23)
    c.beginPath();c.arc(a*t,b*t,radius,0,Math.PI*2);c.fill();c.stroke()
  }
  const r=Math.max(3,Math.min(t*.65,span*.009))
  for(const [kind,p] of land.resources){
    if(kind==='wood'&&land.forest.length)continue
    dot(p,r,minerals[kind]||'#c9d6d7')
  }
  // Neutral footprints belong solely to the pregame diagnostic view.
  for(const {pos:[x,y],size:[w,h]} of land.neutralBuildings||[]){
    c.save()
    c.fillStyle='#fff1ce';c.strokeStyle='#472335';c.lineWidth=Math.max(1,t*.28)
    const left=(x-w/2)*t,top=(y-h/2)*t
    c.fillRect(left,top,w*t,h*t)
    c.strokeRect(left,top,w*t,h*t)
    c.beginPath();c.moveTo(left,top+h*t);c.lineTo(left+w*t,top);c.stroke()
    c.restore()
  }
  for(const [owner,kind,p] of land.units||[]){
    const color=seats[owner-1]?.color||colors[(owner-1)%8]
    if(kind!=='wall'){dot(p,r*.85,color);continue}
    const x=(p[0]-.5)*t,y=(p[1]-.5)*t
    c.fillStyle='#13232e';c.fillRect(x,y,t,t)
    c.fillStyle=color;c.fillRect(x+t*.16,y+t*.16,t*.68,t*.68)
  }
  // A bracketed space in the wall has known grid dimensions only.
  for(const {pos:[x,y],size} of land.gates||[]){
    if(!size){dot([x,y],r,'#70edff');continue}
    const [w,h]=size
    c.save()
    c.fillStyle='#74effc';c.strokeStyle='#102a34';c.lineWidth=Math.max(1,t*.28)
    const left=(x-w/2)*t,top=(y-h/2)*t
    c.fillRect(left,top,w*t,h*t)
    c.strokeRect(left,top,w*t,h*t)
    c.beginPath()
    if(w>h){c.moveTo(x*t,top);c.lineTo(x*t,top+h*t)}
    else{c.moveTo(left,y*t);c.lineTo(left+w*t,y*t)}
    c.stroke()
    c.restore()
  }
  for(const g of land.gates||[])for(const end of g.ends||[]){
    const [x,y]=end.pos
    c.fillStyle='#063845';c.fillRect((x-.32)*t,(y-.32)*t,t*.64,t*.64)
  }
  for(const [species,,[a,b]] of land.wildlife||[])drawBeast(c,species,a*t,b*t,span*.031)
  for(const [kind,p] of land.animals||[])if(kind!=='whale')dot(p,r*.87,'#ffdbaf','#a54524')
  for(const w of land.whales||[]){
    dot(w.pos,r*1.4,'#07526a','#b3f4fb')
    dot(w.pos,r*.73,w.gold===null?'#91b6ba':'#ffca39','#07526a')
  }
  for(const [a,b] of land.relics||[]){
    c.save();c.translate(a*t,b*t);c.rotate(Math.PI/4);c.fillStyle='#fff6b8'
    c.strokeStyle='#8c561c';c.lineWidth=2;c.fillRect(-r,-r,r*2,r*2);c.strokeRect(-r,-r,r*2,r*2);c.restore()
  }
  for(const [owner,p] of land.spawns){
    const id=Number(owner),color=seats[id-1]?.color||colors[(id-1)%8]
    const size=land.spawns.length>16?14:land.spawns.length>8?18:23
    dot(p,size,'#10222e',color)
    c.font='bold '+(size+3)+'px sans-serif';c.textAlign='center';c.textBaseline='middle'
    c.fillStyle='#ffffff';c.fillText(owner,p[0]*t,p[1]*t+1)
  }
  if(cut?.length){
    c.save()
    const w=Math.max(5,t),d=(t-w)/2
    c.strokeStyle='#fff5e6';c.lineWidth=Math.max(1,t*.16);c.fillStyle='#e5145d'
    for(const [x,y]of cut){
      c.strokeRect(x*t+d,y*t+d,w,w)
      c.fillRect(x*t+d,y*t+d,w,w)
    }
    c.restore()
  }
  if(focus){
    // One optional locator ring. Painting every layer hides the underlying map.
    const [x,y]=focus
    c.beginPath()
    c.arc(x*t,y*t,Math.max(19,t*2.8),0,Math.PI*2)
    c.lineWidth=7;c.strokeStyle='#15232e';c.stroke()
    c.lineWidth=3.5;c.strokeStyle='#fff8dd';c.stroke()
  }
}

export function MapCanvas({land,seats,inspect=false,estimates=false,focus,cut}:{
  land:Terrain;seats:Setup['seats'];inspect?:boolean;estimates?:boolean;focus?:Point;cut?:Point[]
}){
  const node=useRef<HTMLCanvasElement>(null)
  const [hover,setHover]=useState('')
  const w=land.rows[0].length,h=land.rows.length,t=Math.max(1,Math.floor(1024/Math.max(w,h)))
  const layers=useMemo(()=>{
    const cells=new Map<number,number>()
    if(inspect)for(const [x,y,id] of land.terrainLayers||[])cells.set(y*w+x,id)
    return cells
  },[inspect,land.terrainLayers,w])
  useEffect(()=>{
    const c=node.current?.getContext('2d')
    if(c)paint(c,land,t,seats,focus,cut)
    setHover('')
  },[land,seats,t,focus,cut])
  function look(event:React.MouseEvent<HTMLCanvasElement>){
    const b=event.currentTarget.getBoundingClientRect()
    const x=Math.floor((event.clientX-b.left)*w/b.width),y=Math.floor((event.clientY-b.top)*h/b.height)
    const mark=land.rows[y]?.[x]
    if(!mark)return setHover('')
    const terrainId=land.terrainIds?.[y]?.[x],level=land.heights?.[y]?.[x]
    const layer=layers.get(y*w+x)
    const here=([a,b]:Point)=>Math.floor(a)===x&&Math.floor(b)===y
    const lot=lotAt(land.neutralBuildings,x,y)
    const gate=lotAt(land.gates,x,y)
    const item=land.sites?.find(([,,p])=>here(p))
    const animal=land.animals?.find(([kind,p])=>kind!=='whale'&&here(p))
    const whale=land.whales?.find(w=>here(w.pos))
    const unit=land.units?.find(([,,p])=>here(p))
    setHover([x+' , '+y,surfaces[mark]+(terrainId!==undefined?' #'+terrainId:''),
      layer!==undefined?'附加层 #'+layer:'',level!==undefined?'高程 '+level:'',animal?.[0],
      cut?.some(here)?'最少清树示意格':'',item?item[0]+' × '+item[1]+(estimates?'（估计）':''):'',
      lot?lotInfo(lot):'',gate?gateInfo(gate):'',whale?whaleInfo(whale)+'（未计入）':'',
      unit?'P'+unit[0]+' '+unit[1]:'',land.relics?.some(here)?'遗迹':''].filter(Boolean).join(' · '))
  }
  return <>
    <canvas width={w*t} height={h*t} ref={node} aria-label={inspect?'本机地图预览':'出生位置预览'}
      onMouseMove={inspect?look:undefined} onMouseLeave={()=>setHover('')}/>
    {inspect&&<div className="mapReadout">{hover||'移动指针查看地形编号、高程和物资'}</div>}
  </>
}

export function MapPreview({cfg,rules}:{cfg:Setup;rules:string}){
  const [land,set]=useState<Terrain>(),[error,warn]=useState('')
  const body=JSON.stringify(requestConfig(cfg))
  useEffect(()=>{
    const task=new AbortController()
    warn('');set(undefined)
    const timer=window.setTimeout(async()=>{
      try{
        const res=await fetch('/api/preview',{method:'POST',headers:{'Content-Type':'application/json'},
          body,signal:task.signal})
        const value=await res.json()
        if(!res.ok)throw Error(value.message||'无法生成地图')
        if(value.rules!==rules)throw Error('地图数据版本不符')
        if(!task.signal.aborted)set(value)
      }catch(e){if(!task.signal.aborted)warn((e as Error).message)}
    },250)
    return ()=>{task.abort();window.clearTimeout(timer)}
  },[body,rules])
  return <div className={'previewMap'+(cfg.mapKey?' fixedMap':'')} title="开局地形和出生点，横纵比例相同">
    {land?<MapCanvas land={land} seats={cfg.seats}/>:
      <small className={error?'warn':''}>{error||'正在生成开局地图…'}</small>}
  </div>
}
