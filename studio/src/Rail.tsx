import React from 'react'
import {Activity, BarChart3, Castle, ChevronsRight, Copy, Crosshair, Eye, Focus, HeartPulse, Landmark, MousePointer2, PencilLine, Settings2, Shield, ShieldCheck, Swords, Target, Trash2, UsersRound, X} from 'lucide-react'
import {ages, Catalog, Fighter, Frame, Meta, NativeCatalog, orders, Piece, Setup, Soldier, Stats, tactics, time, uid} from './model'
import {BackendPicker} from './BackendPanel'
import {Portrait} from './Board'
import {Numeric, Pick, options} from './forms'
import {CombatPanel} from './CombatPanel'
import {effective, target as bonusName} from './combat'
import {dated, describe, Seen} from './activity'
import {behaviors, census, originText, wildlifeDigestText} from './animals'
import {beastName} from './art/animals'

type Props={
  cfg:Setup; frame:Frame; seen?:Map<string,Seen>; types:Map<string,Soldier>; catalog:Catalog; selected:Fighter[]
  brush:Soldier|null; field:()=>void; manage:()=>void; clear:()=>void
  setOwner:(n:number)=>void; owner:number; onSelect:(keys:string[])=>void
  patch:(p:Partial<Piece>)=>void; copy:()=>void; remove:()=>void
  editing:boolean; meta?:Meta; follow:boolean; toggleFollow:()=>void; stats:()=>void; seatView:boolean
  native?:NativeCatalog; selectedBackend:string; backendBusy:boolean; onSelectBackend:(id:string)=>void
}
const fmt=(v:number)=>String(+v.toFixed(2))
function Property({label,value}:{label:string;value:string|number}){
  return <div className="infoRow"><span>{label}</span><b>{value}</b></div>
}
export function Rail(p:Props){
  const {cfg,types,frame,selected,editing}=p, n=selected.length
  const first=selected[0],spec=p.brush||first&&types.get(first.kind)
  const player=p.brush||!first?cfg.seats[p.owner-1]:cfg.seats[+first.owner-1]
  const target=first&&!p.brush?first:null
  const actual=spec&&target?.maxHp?target:undefined
  const now=spec&&effective(spec,actual,frame)
  const doing=target&&describe(target,p.seen?.get(uid(target)),types)
  const multiple=n>1&&selected.some(u=>u.kind!==first.kind)
  const owners=Object.fromEntries(cfg.seats.map((s,i)=>[String(i+1),s.name]))
  const buckets=cfg.seats.map((s,i)=>{
    const units=frame.units.filter(u=>+u.owner===i+1)
    const counts:Record<string,Fighter[]>={}
    for(const u of units)(counts[u.kind]??=[]).push(u)
    return {s,i,units,counts}
  })
  return <aside className="panel rail">
    <div className="panelTitle"><h2>{spec?<><Crosshair/>{p.brush?'放置单位':'所选单位'}{n>1&&' · '+n}</>:editing?<><Landmark/>战场概况</>:<><Activity/>战局动态</>}</h2>
      {spec?<button className="icon" title="取消选择" onClick={p.clear}><X/></button>:editing&&<button className="icon" title="战场设置" onClick={p.field}><Settings2/></button>}</div>
    {spec&&player?<div className="panelScroll inspected">
      {!multiple&&<>
        <div className="unitProfile"><Portrait unit={spec} color={player.color} size={66}/>
          <div><strong>{spec.label}</strong><span><i style={{background:player.color}}/>{player.name}</span></div></div>
        {actual&&<div className="health"><div><span>生命值</span><strong>{Math.ceil(actual.hp)} / {actual.maxHp}</strong></div>
          <div className="meter"><div style={{width:Math.min(100,actual.hp/actual.maxHp!*100)+'%',background:player.color}}/></div></div>}
        <div className="attrGrid">{[
          [<Swords/>, '攻击',now!.attack],[<Target/>, '射程',now!.attack?now!.reach:0],
          [<Shield/>, '近防',now!.armor],[<ShieldCheck/>, '远防',now!.shield],
          [<ChevronsRight/>, '移速',now!.speed],[<HeartPulse/>, '生命',actual?.maxHp??spec.hp]
        ].map(([icon,label,val])=><div key={String(label)}>{icon}<span>{label}</span><strong>{fmt(Number(val))}</strong></div>)}</div>
        {now!.attack>0&&now!.bonus.length>0&&<p className="counter">克制 {now!.bonus.map(([k,v])=>bonusName(k,types)+' +'+fmt(v)).join(' · ')}</p>}
        {!target||editing?<p className="hint">基础属性。文明和科技效果在开局时计算。</p>:null}
        <CombatPanel spec={spec} unit={target||undefined} frame={frame} types={types} catalog={p.catalog} seat={player}
          editing={editing} seatView={p.seatView} meta={p.meta}/>
        <details className="reference" open={!!p.brush}>
          <summary>转换档基础值</summary>
          {spec.seconds>0&&<Property label={spec.footprint?'建造时间':'训练时间'} value={fmt(spec.seconds)+' 秒'}/>}
          {spec.cost.some(Number)&&<Property label="成本" value={spec.cost.map((c,i)=>c?['食','木','金','石'][i]+c:'').filter(Boolean).join(' · ')}/>}
          {spec.capacity!=null&&<Property label="采集载量" value={fmt(spec.capacity)}/>}
          {spec.attack>0&&<>
            <Property label="攻击间隔" value={fmt(spec.reload)+' 秒'}/>
            <Property label="前摇" value={fmt(spec.windup)+' 秒'}/>
            {spec.projectile>0&&<>
              <Property label="弹速" value={fmt(spec.projectile)+' 格/秒'}/>
              <Property label="基础命中率" value={fmt(100*spec.accuracy)+'%'}/>
              <small>实际命中还受走位、弹道和科技影响。</small>
            </>}
          </>}
        </details>
      </>}
      {n>0&&<>
        {multiple&&<div className="hint">选中了 {n} 个不同类型的对象，可整体拖动。</div>}
        {editing?<div className="editProps">
          <label>所属阵营<Pick label="所属阵营" value={String(first.owner)} options={owners} onChange={v=>p.patch({owner:+v})}/></label>
          {!multiple&&<><label>初始生命值<Numeric label="初始生命值" value={Math.ceil(first.hp)} min={1} max={Math.max(9999,spec.hp)} onChange={hp=>p.patch({hp})}/></label>
          {!!spec.garrison&&<label>驻军人数<Numeric label="驻军人数" value={first.crew??0} max={spec.garrison} onChange={garrison=>p.patch({garrison})}/></label>}</>}
          <div className="editActions"><button className="outline" onClick={p.copy}><Copy/>复制</button><button className="outline danger" onClick={p.remove}><Trash2/>删除</button></div>
        </div>:<>
          {doing&&!multiple&&<><Property label="实际活动" value={doing.activity}/>
            {doing.order&&<Property label="当前命令" value={doing.order}/>}
            {doing.cargo&&<Property label="携带" value={doing.cargo}/>}
            {doing.target&&<Property label="目标" value={doing.target}/>}</>}
          {target&&<Property label="当前坐标" value={target.pos.map(x=>x.toFixed(1)).join(' , ')}/>}
          {target?.destination&&<Property label="目的地" value={target.destination.map(x=>x.toFixed(1)).join(' , ')+dated(target.aimTick)}/>}
          {target?.windupTicks!=null&&p.meta&&<Property label="攻击前摇" value={fmt(target.windupTicks/p.meta.hz)+' 秒'}/>}
          {target?.cooldownTicks!=null&&p.meta&&<Property label="攻击冷却" value={fmt(target.cooldownTicks/p.meta.hz)+' 秒'}/>}
          {target?.queue?.length?<Property label="队列" value={target.queue.map(t=>types.get(t)?.label||t).join('、')}/>:null}
          <button className={'outline full'+(p.follow?' active':'')} onClick={p.toggleFollow}><Focus/>{p.follow?'结束跟随':'跟随单位'}</button>
        </>}
      </>}
      {p.brush&&<div className="infoCard">在地图上单击放置。继续点击可以重复部署，右键或 Esc 结束放置。</div>}
    </div>:editing?<div className="panelScroll">
      <div className="summaryLine"><div><b>{cfg.seats.length}</b><span>阵营</span></div><div><b>{frame.units.length}</b><span>对象</span></div><div><b>{time(cfg.limit_s)}</b><span>时限</span></div></div>
      <div className="railTitle"><h3>兵力编成</h3><button onClick={p.manage}>调整阵营</button></div>
      {buckets.map(({s,i,units,counts})=><section className={'roster'+(p.owner===i+1?' current':'')} key={i}>
        <button className="rosterName" onClick={()=>p.setOwner(i+1)}><i style={{background:s.color}}/>{s.name}<small>{units.length}</small></button>
        <div className="armySettings">{ages[s.age-1]} · {tactics[s.tactic as keyof typeof tactics]}{s.team?' · 队伍 '+s.team:''}</div>
        {Object.entries(counts).map(([k,list])=><button className="rowUnits" key={k} onClick={()=>p.onSelect(list.map(uid))}>
          <Portrait unit={types.get(k)!} color={s.color} size={26}/>{types.get(k)?.label}<b>× {list.length}</b></button>)}
        {units.length===0&&<small>从左侧选择兵种布置</small>}
      </section>)}
      <button className="outline full" onClick={p.field}><Settings2/>地图与规则</button>
      <BackendPicker native={p.native} selected={p.selectedBackend} disabled={p.backendBusy} onSelect={p.onSelectBackend}/>
    </div>:<div className="panelScroll">
      <button className="outline full" onClick={p.stats}><BarChart3/>查看数据走势</button>
      {frame.stats.map(row=><SeatStats key={row.owner} row={row} cfg={cfg} meta={p.meta!}/>)}
      {p.meta?.wildlife&&<section className="seatStats" data-testid="wildlifeCensus">
        <div className="rosterName">野生动物<small>{p.seatView?'当前视野内':'全图'}</small></div>
        {census(frame).map(r=><Property key={r.species} label={beastName(r.species)+' · '+(behaviors[r.behavior]||r.behavior)}
          value={[r.alive?'存活 '+r.alive:'',r.down?'倒下 '+r.down:'',r.food?'食物 '+r.food:''].filter(Boolean).join(' · ')}/>)}
        {!frame.wildlife?.length&&<small>{p.seatView?'视野内没有动物':'没有剩余动物'}</small>}
        {p.meta.wildlife.unplaced.length>0&&<small>地图放不下 {p.meta.wildlife.unplaced.length} 组动物，已对所有席位略去。</small>}
        <small>{originText(p.meta.wildlife.provenance,p.meta.wildlife.verified,p.meta.wildlife.release_verified,p.meta.wildlife.opening_verified)}。</small>
        {wildlifeDigestText(p.meta.wildlife)&&<small data-testid="wildlifeDigest">{wildlifeDigestText(p.meta.wildlife)}</small>}
      </section>}
      <div className="infoCard">选择战场上的单位，可查看生命、射程与当前行动。</div>
    </div>}
  </aside>
}
export function SeatStats({row,cfg,meta}:{row:Stats;cfg:Setup;meta:Meta}){
  const seat=cfg.seats[+row.owner-1],script=meta.scripts[row.owner]
  return <section className="seatStats">
    <div className="rosterName"><i style={{background:seat.color}}/>{seat.name}<small>{row.defeated?'出局':ages[row.age-1]}</small></div>
    <div className="armySettings">{script?script.label+' · '+(script.approximate?'近似':'严格')+(script.gather?' · 辅助派工':''):cfg.mode==='arena'?tactics[seat.tactic as keyof typeof tactics]:'内置 AI'} · {meta.periods[row.owner]/meta.hz} 秒决策</div>
    <div className="quick"><span>战力 <b>{row.forces}</b></span><span>战损 <b>{row.fallen}</b></span><span>村民 <b>{row.workers}</b></span></div>
    {cfg.mode==='match'&&<><Property label="人口" value={row.pop+' / '+row.cap}/>
      <div className="stocks">{row.stock.map((n,i)=><span key={i}><i/>{['食','木','金','石'][i]} <b>{Math.floor(n)}</b></span>)}</div></>}
    <details><summary>决策详情</summary>
    <Property label="累计决策" value={row.decisions}/><Property label="下令 / 拒单" value={row.issued+' / '+row.rejected}/>
    {row.last&&<>
      <Property label="上一轮" value={time(row.last.tick/meta.hz)}/>
      {Object.entries(row.last.verbs).map(([v,n])=><Property key={v} label={orders[v]||v} value={n}/>)}
      {row.last.fired!=null&&<><Property label="触发规则" value={row.last.fired}/><Property label="XS 调用" value={row.last.xs||0}/>
        <Property label="受限操作" value={row.last.blocked||0}/>
        <Property label="近似调用 / 累计" value={(row.last.approximateCalls??0)+' / '+(row.last.totalApproximateCalls??0)}/>
        <small>最近规则 {row.last.rules?.join(' / ')||'无'}</small></>}
    </>}
    </details>
  </section>
}
