import React,{useEffect,useRef,useState} from 'react'
import {drawBeast} from './art/animals'
import type {Point,Setup} from './model'

type Terrain = {
  rules:string; rows:string[]; forest:Point[]
  resources:[string,Point][]; spawns:[string,Point][]; wildlife?:[string,string,Point][]
}
const minerals:Record<string,string>={wood:'#31573b',gold:'#f4c855',stone:'#d6d3bb',food:'#d87a49'}

export function MapPreview({cfg,rules}:{cfg:Setup;rules:string}){
  const node=useRef<HTMLCanvasElement>(null)
  const [land,set]=useState<Terrain>(),[error,warn]=useState('')
  useEffect(()=>{
    const task=new AbortController()
    warn('');set(undefined)
    const timer=window.setTimeout(async()=>{
      try{
        const res=await fetch('/api/preview',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify(cfg),signal:task.signal})
        const value=await res.json()
        if(!res.ok)throw Error(value.message||'无法生成地图')
        if(value.rules!==rules)throw Error('地图数据版本不符')
        if(!task.signal.aborted)set(value)
      }catch(e){if(!task.signal.aborted)warn((e as Error).message)}
    },250)
    return ()=>{task.abort();window.clearTimeout(timer)}
  },[cfg,rules])
  useEffect(()=>{
    const c=node.current?.getContext('2d')
    if(!c||!land)return
    const w=520,h=190,x=w/land.rows[0].length,y=h/land.rows.length
    for(const [j,row] of land.rows.entries())for(let i=0;i<row.length;i++){
      c.fillStyle=row[i]==='~'?'#236574':row[i]==='#'?'#736c5b':row[i]==='='?'#558f8c':'#788654'
      c.fillRect(Math.floor(i*x),Math.floor(j*y),Math.ceil(x+1),Math.ceil(y+1))
    }
    c.fillStyle='#325737'
    for(const [a,b] of land.forest)c.fillRect(a*x,b*y,Math.max(2,x),Math.max(2,y))
    for(const [kind,[a,b]] of land.resources){
      c.fillStyle=minerals[kind]||'#c9d6d7'
      c.beginPath();c.arc(a*x,b*y,3.4,0,Math.PI*2);c.fill()
    }
    for(const [species,,[a,b]] of land.wildlife||[])drawBeast(c,species,a*x,b*y,13)
    for(const [owner,[a,b]] of land.spawns){
      const id=Number(owner),color=cfg.seats[id-1].color
      const size=land.spawns.length>16?9:land.spawns.length>8?13:17
      c.fillStyle='#10222e';c.strokeStyle=color;c.lineWidth=4
      c.beginPath();c.arc(a*x,b*y,size,0,Math.PI*2);c.fill();c.stroke()
      c.font='bold '+(size+2)+'px sans-serif';c.textAlign='center';c.textBaseline='middle'
      c.fillStyle='#ffffff';c.fillText(owner,a*x,b*y+1)
    }
  },[land,cfg])
  return <div className="previewMap" title="开局地形和出生点示意，按面板宽度缩放">
    {land?<canvas width={520} height={190} ref={node} aria-label="出生位置预览"/>:
      <small className={error?'warn':''}>{error||'正在生成开局地图…'}</small>}
  </div>
}
