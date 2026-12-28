import React from 'react'
import {Download, GitBranch} from 'lucide-react'
import {Frame, Live, Meta, time} from './model'
import {diagnose, nearby} from './playback'
import {saveFile} from './connect'
import {Modal} from './forms'

/** Offers only ticks whose complete state was kept. A recorded picture alone is never enough. */
export function BranchDialog({tick,hz,points,reason,busy,saved,backendLabel,close,start}:{
  tick:number;hz:number;points:number[];reason:string;busy:boolean;saved:boolean;backendLabel?:string;close:()=>void;start:(tick:number)=>void
}){
  const options=nearby(points,tick),exact=options.length===1&&options[0]===tick
  return <Modal title="从历史时刻创建分支" close={close}>
    <p>{exact?<>第 {tick} 拍（{time(tick/hz)}）保存了完整状态，可以从这里开始新的对局。</>:
      options.length?<>第 {tick} 拍（{time(tick/hz)}）只有画面记录，不能精确恢复。请改选邻近的精确恢复点。</>:
      <>没有可用的精确恢复点，不能分支。{reason}</>}</p>
    <div className="examples">{options.map(t=><button className="example" key={t} disabled={busy} onClick={()=>start(t)}>
      <GitBranch/><span><b>从 {time(t/hz)} 分支</b><small>第 {t} 拍{t===tick?' · 当前画面':t<tick?' · 早 '+(tick-t)+' 拍':' · 晚 '+(t-tick)+' 拍'}</small></span></button>)}</div>
    <p className="hint">世界、全部 AI 的记忆、计时器和随机状态会一起恢复，并在开始前核对。{backendLabel?'新分支将使用后端：'+backendLabel+'。':''}{saved?'原回放文件不会改动。':'原对局会先存入回放库，之后可从它的末尾继续。'}</p>
    {options.length>0&&reason&&<p className="warn">{reason}</p>}
  </Modal>
}

export function Lineage({meta}:{meta:Meta}){
  const parent=meta.run?.parent
  if(!meta.run)return null
  return <>
    <div className="infoRow"><span>对局编号</span><b title={meta.run.id}>{meta.run.id.slice(0,8)}</b></div>
    {parent&&<div className="infoRow"><span>分支自</span><b title={'原回放 '+parent.replay+'\n状态摘要 '+parent.state+'\n世界校验 '+parent.checksum}>
      {parent.run.slice(0,8)} · {time(parent.tick/meta.hz)}</b></div>}
  </>
}

export function Diagnostics({live,frames,shown,source,connected}:{
  live:Live;frames:Frame[];shown:Frame;source:string;connected:boolean
}){
  const [open,toggle]=React.useState(false)
  const d=open?diagnose(live,frames,shown,source,connected):null
  const at=(tick:number|null)=>tick===null?'尚无':time(tick/live.meta.hz)+' · '+tick+' 拍'
  return <details className="reference" onToggle={e=>toggle(e.currentTarget.open)}>
    <summary>运行诊断</summary>
    {d&&<>
      <div className="infoRow"><span>画面来源</span><b>{source}</b></div>
      <div className="infoRow"><span>当前画面</span><b>{at(d.shownTick)}</b></div>
      <div className="infoRow"><span>实时前沿</span><b>{at(d.frontTick)}{d.running?' · 推进中':' · 未推进'}</b></div>
      <div className="infoRow"><span>前沿对象无变化</span><b>{d.unchangedTicks} 拍</b></div>
      {d.seats.map(s=><div className="infoRow" key={s.seat}><span>席位 {s.seat} 最近决策</span><b>{at(s.lastDecisionTick)} · {s.lastOrders??0} 令</b></div>)}
      <button className="outline full" onClick={()=>saveFile(d,'aoe2-diagnostics-'+d.frontTick+'.json')}><Download/>导出诊断</button>
    </>}
  </details>
}
