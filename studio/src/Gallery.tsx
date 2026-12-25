// Every type of the loaded catalogue with its poses. Samples only: no match, no simulator.
import React,{useEffect,useMemo,useRef,useState} from 'react'
import {artwork,drawUnit,inkBounds} from './art/units'
import type {Look,Motion} from './art/units'
import {work} from './activity'
import {category,Catalog,Mode,Soldier} from './model'

const headings=['东','东南','南','西南','西','西北','北','东北']
const basis={own:'专用画面',shared:'同类共用画面',group:'按兵种类别共用',neutral:'通用画面（没有对应素材）'}
type Cell={label:string;look:(seconds:number,face:number)=>Look}
const loop=(seconds:number,period:number)=>seconds/period%1
/** One attack at the base values: wind-up, blow, then rest until the weapon is ready again. */
function attack(u:Soldier,seconds:number,face:number):Look{
  const wind=Math.max(.15,u.windup),t=seconds%Math.max(u.reload,wind+.3)
  if(t<wind)return {face,act:'aim',phase:.48*t/wind}
  const since=(t-wind)/Math.min(.5,(Math.max(u.reload,wind+.3)-wind)/2)
  return since<1?{face,act:'strike',phase:.7+.29*since}:{face,act:'idle',phase:0}
}

/** Poses of one type: standing, moving, then only what the loaded rules let it do. */
export function samples(u:Soldier):Cell[]{
  const cells:Cell[]=[{label:'待机',look:(s,face)=>({face,act:'idle',phase:loop(s,2.6)})},
    {label:'移动',look:(s,face)=>({face,act:'walk',phase:loop(s,.8)})}]
  for(const act of u.deeds||[])cells.push({label:act==='strike'?'攻击':work[act]||act,
    look:(s,face)=>act==='strike'?attack(u,s,face):{face,act:act as Motion,phase:loop(s,1.1)}})
  return cells
}
function Row({unit,color,face}:{unit:Soldier;color:string;face:number|null}){
  const node=useRef<HTMLCanvasElement>(null),cells=useMemo(()=>samples(unit),[unit]),size=74,top=74
  useEffect(()=>{
    let next=0
    const ctx=node.current!.getContext('2d')!,b=inkBounds(unit.kind,unit.group)
    const scale=size*.78/Math.max(b.right-b.left,b.bottom-b.top)
    // Off the screen nothing is drawn, and with the dialog the loop ends.
    let seen=false
    const watch=new IntersectionObserver(([e])=>{seen=e.isIntersecting});watch.observe(node.current!)
    function paint(now:number){
      next=requestAnimationFrame(paint)
      if(!seen)return
      ctx.setTransform(2,0,0,2,0,0);ctx.clearRect(0,0,size*cells.length,top)
      const turned=face??Math.floor(now/1500)%8
      cells.forEach((c,i)=>drawUnit(ctx,unit.kind,unit.group,size*(i+.5),top/2-(b.top+b.bottom)*scale/2+4,scale,color,c.look(now/1000,turned)))
    }
    next=requestAnimationFrame(paint)
    return ()=>{cancelAnimationFrame(next);watch.disconnect()}
  },[unit,color,face,cells])
  return <div className="poses"><canvas ref={node} width={size*2*cells.length} height={top*2} style={{width:size*cells.length,height:top}} aria-hidden="true"/>
    <div>{cells.map(c=><span key={c.label} style={{width:size}}>{c.label}</span>)}</div></div>
}
export function Gallery({catalog,mode,color}:{catalog:Catalog;mode:Mode;color:string}){
  const [face,turn]=useState('')
  const list=catalog.units.filter(u=>!u.footprint),still=list.filter(u=>!u.deeds?.length)
  return <><p className="hint" data-mode={mode}><b>{mode==='match'?'常规对局':'自由布兵'}</b> · {catalog.provenance}。以下动作由这个模式已启用的规则和机制推导，另一模式可能不同。示例画面不来自对局：攻击按基础前摇和间隔播放，其余动作的快慢只作示意，对局中按真实进度显示。
    {still.length>0&&<> 在此模式下只能待机和移动：{still.map(u=>u.label).join('、')}。</>}</p>
    <label className="field">朝向<select aria-label="朝向" value={face} onChange={e=>turn(e.target.value)}>
      <option value="">依次转动</option>{headings.map((h,i)=><option key={h} value={i}>{h}</option>)}</select></label>
    <div className="gallery">{list.map(u=><section key={u.kind} data-kind={u.kind}>
      <header><b>{u.label}</b><small>{category(u)} · {basis[artwork(u.kind,u.group).basis]}</small></header>
      <Row unit={u} color={color} face={face===''?null:+face}/>
    </section>)}</div></>
}
