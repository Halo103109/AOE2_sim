// Every type of the loaded catalogue with its poses. Samples only: no match, no simulator.
import React,{useEffect,useMemo,useRef,useState} from 'react'
import {artwork,drawUnit,inkBounds} from './art/units'
import type {Look,Motion} from './art/units'
import {work} from './activity'
import {category,Soldier} from './model'

const headings=['东','东南','南','西南','西','西北','北','东北']
const basis={own:'专用画面',shared:'同类共用画面',group:'按兵种类别共用',neutral:'通用画面（没有对应素材）'}
type Cell={label:string;look:(seconds:number,face:number)=>Look}
const loop=(seconds:number,period:number)=>seconds/period%1

/** Poses of one type: standing, moving, then only what the loaded rules let it do. */
export function samples(u:Soldier):Cell[]{
  const cells:Cell[]=[{label:'待机',look:(s,face)=>({face,act:'idle',phase:loop(s,2.6)})},
    {label:'移动',look:(s,face)=>({face,act:'walk',phase:loop(s,.8)})}]
  for(const act of u.deeds||[])cells.push({label:act==='strike'?'攻击':work[act]||act,
    look:(s,face)=>({face,act:act as Motion,phase:loop(s,act==='strike'?1.6:1.1)})})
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
export function Gallery({units,color}:{units:Soldier[];color:string}){
  const [face,turn]=useState('')
  const list=units.filter(u=>!u.footprint)
  return <><p className="hint">示例画面，不代表任何对局。每种单位列出待机、移动，以及当前模式的规则允许的动作。没有列出动作的单位在当前规则中只能移动。</p>
    <label className="field">朝向<select aria-label="朝向" value={face} onChange={e=>turn(e.target.value)}>
      <option value="">依次转动</option>{headings.map((h,i)=><option key={h} value={i}>{h}</option>)}</select></label>
    <div className="gallery">{list.map(u=><section key={u.kind} data-kind={u.kind}>
      <header><b>{u.label}</b><small>{category(u)} · {basis[artwork(u.kind,u.group).basis]}</small></header>
      <Row unit={u} color={color} face={face===''?null:+face}/>
    </section>)}</div></>
}
