import React,{useState} from 'react'
import { Users, Search, Plus, LandPlot, Castle, ChevronDown, SlidersHorizontal, Minus, Paintbrush, X, MousePointer2, Shield, Settings2 } from 'lucide-react'
import {category,categories,Seat,Soldier,Setup,Piece,Frame,Fighter,uid,Named,Catalog} from './model'
import {Portrait} from './Board'
import {Numeric} from './forms'
import {target} from './combat'

export function Palette({cfg,types,owner,choose,settings,brush,arm,mark,terrain,count,setCount,live=false}:{
  cfg:Setup;types:Map<string,Soldier>;owner:number;choose:(owner:number)=>void;settings:()=>void
  brush:Soldier|null;arm:(item:Soldier|null)=>void;mark:string|null;terrain:(t:string)=>void
  count:number;setCount:(n:number)=>void;live?:boolean
}){
  const [tab,setTab]=useState('全部'),[search,find]=useState('')
  const team=cfg.seats[owner-1]||cfg.seats[0]
  const favorites=['archer','crossbowman','skirmisher','spearman','pikeman','knight','scout','militia','ram','mangonel','monk','villager','tower','castle','town_center','galley','fire_ship','cannon_galleon']
  const list=Array.from(types.values()).filter(s=>(!live||!s.footprint)&&(
    search.trim()?(s.label+s.kind).toLowerCase().includes(search.trim().toLowerCase()):tab==='全部'||category(s)===tab))
  const rank=(k:string)=>{const i=favorites.indexOf(k);return i<0?1000:i}
  list.sort((a,b)=>rank(a.kind)-rank(b.kind))
  return <aside className="panel palette">
    <div className="panelTitle"><h2><Users/>{live?'增援部队':'阵营与部队'}</h2>
      {!live&&<button className="icon" title="阵营与科技" onClick={settings}><SlidersHorizontal/></button>}</div>
    <div className="sides">
      {cfg.seats.map((s,i)=><button className={(i+1===owner?'current':'')} onClick={()=>choose(i+1)} key={i}
        style={{'--team':s.color} as React.CSSProperties} title={s.name}><Shield fill={s.color}/><span>{s.name}</span></button>)}
      {!live&&<button className="addSide" title="添加或管理阵营" onClick={settings}><Plus/></button>}
    </div>
    <div className="paletteSearch"><Search/><input placeholder="搜索兵种或建筑" aria-label="搜索兵种或建筑" value={search} onChange={e=>find(e.target.value)}/>{search&&<button onClick={()=>find('')} title="清除搜索"><X/></button>}</div>
    <div className="categories">{categories.filter(c=>!live||c!=='建筑').map(c=>
      <button className={c===tab&&!search?'selected':''} key={c} onClick={()=>{find('');setTab(c)}}>{c}</button>)}</div>
    <div className="unitList">{list.map(s=><button data-kind={s.kind} title={s.label+' · '+s.hp+' 生命'+(s.attack?' · '+s.attack+' 攻击'+s.bonus.map(([k,v])=>' · 对'+target(k,types)+' +'+v).join(''):'')} key={s.kind}
      className={'unitTile'+(brush===s?' armed':'')} onClick={()=>arm(brush===s?null:s)}>
      <Portrait unit={s} color={team.color} size={43}/><span>{s.label}</span>
    </button>)}{!list.length&&<div className="empty">没有匹配的单位</div>}</div>
    <div className="deployment">
      <div className="inline"><strong>每次放置</strong><Numeric label="放置数量" min={1} max={100} value={count} onChange={setCount} arrows/></div>
      {brush&&<div className="brushTag"><MousePointer2/>{brush.label} × {count}<button title="取消放置" onClick={()=>arm(null)}><X/></button></div>}
      {!live&&<div className="brushes"><Paintbrush size={15}/>{Object.entries({'.':'草地','~':'水域','#':'岩壁'}).map(([t,label])=>
        <button key={t} title={'绘制'+label} onClick={()=>terrain(t)} className={mark===t?'selected':''}><i className={'swatch '+(t==='.'?'land':t==='~'?'water':'cliff')}/>{label}</button>)}</div>}
    </div>
  </aside>
}

export function draftFrame(cfg:Setup,types:Map<string,Soldier>):Frame{
  const units:Fighter[]=cfg.units.flatMap((u,i)=>{
    const s=types.get(u.kind)
    if(!s)return []
    return [{id:String(i),owner:String(u.owner),kind:u.kind,pos:u.pos,hp:u.hp??s.hp,maxHp:s.hp,
      group:s.group,range:s.attack?s.reach:0,size:s.footprint,finished:true,crew:u.garrison,order:'idle'}]
  })
  return {units,tick:0,stats:[],nodes:[]}
}
