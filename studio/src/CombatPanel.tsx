import React,{useState} from 'react'
import {ages,Catalog,Fighter,Frame,Meta,Seat,Soldier} from './model'
import {canTarget,className,effective,engagement,falloff,fieldNames,marks,round,scope,segment,sources,strike,Strike,target,Values} from './combat'
import {Pick} from './forms'
import {dated} from './activity'

type Props={spec:Soldier;unit?:Fighter;frame:Frame;types:Map<string,Soldier>;catalog:Catalog;seat:Seat
  editing:boolean;seatView:boolean;meta?:Meta}
const notes={base:'规则基础值。文明和科技在开局时才计入。',live:'本席当局实际值，已计入文明和科技。',
  legacy:'此回放未记录完整的当局属性。仅攻击、射程、护甲、移速和生命为实际值，其余为基础值。',
  contact:'仅显示规则基础值。对方的文明与科技修正在当前视角未知。'}
const modes={line:'直线，命中途中首个目标',ground:'落地，只在落点结算',pierce:'贯穿，途中逐个命中'}
const falloffs={flat:'不衰减',linear:'线性',quadratic:'平方'}
const friendly={none:'不伤友军',own:'波及本席单位',all:'波及本席与盟友'}
const blastGroups:Record<string,string>={structures:'建筑',mobile:'可移动单位',water:'水上单位',land:'陆上单位'}
const relations:Record<string,string>={own:'本席',allies:'本席与盟友',enemy:'敌方'}
const row=(label:React.ReactNode,value:React.ReactNode,title?:string)=>
  <div className="infoRow" title={title}><span>{label}</span><b>{value}</b></div>

export function CombatPanel(p:Props){
  const {spec:base,unit,types,catalog,frame}=p,info=catalog.combat
  const [open,setOpen]=useState(true)
  const known=scope(unit,frame,p.editing),spec=effective(base,unit,frame),weapon=spec.weapon
  const stats=known==='live'?frame.stats.find(s=>s.owner===unit!.owner):undefined
  const applied=sources(base.kind,p.seat,stats,catalog,ages)
  const {blast,missile,volley,burst}=weapon
  // Research can turn a hit at once into a missile. A recording must then also say which kind.
  const switched=(spec.projectile>0)!==(base.projectile>0),unrecorded=switched&&!frame.defs?.[unit!.owner]?.[base.kind]?.weapon
  const givers=applied.filter(s=>s.fields.includes('projectile')).map(s=>s.name).join('、')
  const sure=!!(missile?.accuracy_tech&&stats?.techs.includes(missile.accuracy_tech))
  const leads=!!missile&&(missile.lead||!!missile.lead_tech&&!!stats?.techs.includes(missile.lead_tech))
  const tech=(key:string)=>catalog.techs.find(t=>t.kind===key)?.label||key
  // Show the rule value next to every number that this game changed.
  const val=(key:keyof Values,unitName='',scale=1)=>{
    const now=Number(spec[key])*scale,was=Number(base[key])*scale
    return <>{round(now)+unitName}{now!==was&&<em> 基础 {round(was)}</em>}</>
  }
  const pairs=(key:'attacks'|'armors')=>spec[key].map(([id,n])=>{
    const was=base[key].find(([k])=>k===id)?.[1]
    return <React.Fragment key={id}>{row(className(id,types),<>{round(n)}{was!==n&&<em> 基础 {was===undefined?'无':round(was)}</em>}</>)}</React.Fragment>
  })
  const lifts=info.elevation,auras=info.auras.filter(a=>a.targets.includes(base.kind))
  return <details className="combat" data-testid="combat" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>战斗属性<span data-scope={known}>{{base:'基础',live:'当局',legacy:'部分',contact:'基础'}[known]}</span></summary>
    <p className="source">{info.demo?<mark>演示数据 · {info.demo}</mark>:catalog.provenance}<br/>
      {notes[known]}{!info.calibrated&&' 未经实机校准。'}</p>
    <h4>攻击与反制</h4>
    {!spec.attack?<p>没有攻击能力</p>:<>
      {spec.attacks.length?pairs('attacks'):<>
        {row(spec.pierce?'穿刺攻击':'近战攻击',val('attack',' 点'))}
        {spec.bonus.map(([k,v])=><React.Fragment key={k}>{row('对'+target(k,types)+'额外',<strong className="bonus">+{round(v)} 点</strong>)}</React.Fragment>)}
        {!spec.bonus.length&&row('反制加成','规则未设定')}
      </>}
      <Versus {...p} spec={spec} key={base.kind}/>
    </>}
    <h4>护甲</h4>
    {spec.armors.length?pairs('armors'):<>{row('近防',val('armor',' 点'))}{row('远防',val('shield',' 点'))}</>}
    {!!spec.attack&&<>
      <h4>范围与节奏</h4>
      {row('射程',val('reach',' 格'),'从双方身体边缘起算')}
      {spec.minimum>0&&row('最小射程',val('minimum',' 格'))}
      {row('攻击间隔',val('reload',' 秒'),'连续出手的间隔取攻击间隔与前摇中较大者')}
      {row('前摇',val('windup',' 秒'))}
      {burst?<>
        {row('多段攻击',burst.segments.length+' 段 · '+(burst.interrupt==='commit'?'不中断':'可被中断'))}
        {burst.segments.map((s,i)=><React.Fragment key={i}>{row('第 '+(i+1)+' 段 · '+round(s.at)+' 秒',s.shots+' 发 · '+(s.attack===null?'按攻击属性':'固定 '+round(s.attack)+' 点'))}</React.Fragment>)}
        <small>多段来源 {burst.source}</small></>
      :volley?<>{row('每次发射',volley.base===null?val('shots',' 发'):round(volley.base)+' 发')}
        {row('驻军加成','每 '+volley.every+' 点 +1，最多 +'+volley.maxExtra)}
        {volley.weights&&row('驻军计点',Object.entries(volley.weights).map(([k,n])=>target(k,types)+' '+n).join('、')||'均不计')}</>
      :<>{row('每次发射',val('shots',' 发'))}{spec.garrison>0&&row('驻军加成','每 2 名 +1 发')}</>}
      {spec.projectile>0?<>
        {switched&&row('投射物',<>{givers?'由 '+givers+' 启用':'本局启用'}<em> 基础 无</em></>)}
        {row('弹速',val('projectile',' 格/秒'))}
        {row('命中率',sure?<>100%<em> {tech(missile!.accuracy_tech)}</em></>:val('accuracy','%',100))}
        {unrecorded?row('弹道','未知','此回放只记录了弹速变化'):missile?<>
          {row('弹道',modes[missile.mode])}
          {missile.source&&row('弹道来源',missile.source==='weapon'?'机制配置 · 本兵种条目':'机制配置 · 默认条目')}
          {row('弹体半径',round(missile.radius)+' 格')}
          {row('误差散布',round(missile.spread)+' 格')}
          {row('误中伤害',factorText(missile.incidental))}
          {missile.extension>0&&row('越过目标',round(missile.extension)+' 格')}
          {row('预判移动',leads?'是':missile.lead_tech?'需 '+tech(missile.lead_tech):'否')}
        </>:row('弹道','按目标是否离开落点判定','当前机制未配置移动弹体')}
      </>:row('投射物',<>无，出手即结算{switched&&<em> 基础 {round(base.projectile)} 格/秒{givers&&' · '+givers}</em>}</>)}
      <h4>范围伤害</h4>
      {blast?<div data-testid="blast">
        {row('形状与半径','圆形 · '+round(blast.radius)+' 格')}
        {row('全额半径',round(blast.inner_radius)+' 格')}
        {row('衰减',falloffs[blast.falloff]+' · '+factorText(falloff(blast,0))+' → '+factorText(falloff(blast,blast.radius)))}
        {row('距离算到',blast.distance==='edge'?'目标边缘':'目标中心')}
        {row('友军',friendly[blast.friendly_fire]+(blast.friendly_fire==='none'?'':' '+factorText(blast.friendly_scale)))}
        {blast.friendly_fire!=='none'&&row('攻击者自身',blast.self_damage?'会受伤':'不受伤')}
        {row('打空时',blast.on_miss==='splash'?'仍爆炸 '+factorText(blast.miss_scale):'不爆炸')}
        {blast.min_damage>0&&row('波及最低伤害',round(blast.min_damage)+' 点')}
        {blast.target_groups.length>0&&row('只波及',blast.target_groups.map(g=>blastGroups[g]||target(g,types)).join('、'))}
        <small>直接命中的目标只受一次全额伤害。</small>
      </div>:<p>当前机制未配置范围伤害，只伤害命中的目标。</p>}
    </>}
    {known==='live'&&!p.seatView&&!!spec.attack&&<Shots unit={unit!} spec={spec} frame={frame} types={types}/>}
    <h4>文明与科技修正</h4>
    {known==='live'?applied.length?applied.map((s,i)=><React.Fragment key={i}>{row(s.name,s.text)}</React.Fragment>):<p>没有影响此单位的修正</p>
      :<p>{known==='base'?'开局后显示':'未知'}</p>}
    {auras.map(a=><React.Fragment key={a.name}>{row('光环 '+(types.get(a.source)?.label||a.source),
      [relations[a.relation]||a.relation,round(a.radius)+' 格内',a.attack?'攻击 +'+round(a.attack):'',a.reload!==1?'攻击间隔 '+factorText(a.reload):'',
        a.speed!==1?'移速 '+factorText(a.speed):'',a.regen?'每秒回复 '+round(a.regen):''].filter(Boolean).join('，'),a.name)}</React.Fragment>)}
    {auras.length>0&&known==='live'&&<p>{p.seatView?'席位视角不显示光环是否生效。':unit?.aura?'光环正在影响此单位，已计入上方数值。':'此刻没有改变攻击或移速的光环。'}</p>}
    {lifts&&row('高低差伤害','高打低 '+factorText(lifts.high_multiplier)+' · 低打高 '+factorText(lifts.low_multiplier),
      '高差超过 '+round(lifts.threshold)+' 时生效')}
    <h4>未知或未实现</h4>
    {info.unmodelled.map(name=><React.Fragment key={name}>{row(name,'未知')}</React.Fragment>)}
    <small>基础属性取自规则 {catalog.rules.slice(0,8)}，弹道、范围、多段和光环取自机制配置 {catalog.mechanics.slice(0,8)}。</small>
  </details>
}
const factorText=(n:number)=>'×'+round(n)
/** What this unit has really fired, apart from what it is aiming at. Referee view only. */
function Shots({unit,spec,frame,types}:{unit:Fighter;spec:Soldier;frame:Frame;types:Map<string,Soldier>}){
  const mine=marks(frame,types,[unit.owner+':'+unit.id],null,false).filter(m=>m.chosen)
  const spot=(p:Fighter['pos'])=>'['+p.map(n=>round(+n.toFixed(2))).join(', ')+']'
  const state=engagement(unit,spec,types)
  const flying=mine.filter(m=>m.state==='landing'),landed=mine.filter(m=>m.state!=='landing')
  return <div data-testid="shots">
    <h4>实际射击</h4>
    {row('当前状态',state||'没有目标')}
    {state&&row('目标位置',spot(unit.aimPoint!)+dated(unit.aimTick),unit.aimTick===undefined?'目标当前所在的中心，不是落点':'目标在该拍所在的中心，不是落点')}
    {flying.length?flying.slice(0,4).map((m,i)=><React.Fragment key={i}>{row(m.label,spot(m.at),'弹丸自身的终点，已含散布和预判')}</React.Fragment>)
      :row('飞行中','无')}
    {flying.length>4&&<small>另有 {flying.length-4} 发在飞行中。</small>}
    {landed.slice(0,4).map((m,i)=><React.Fragment key={i}>{row(m.label,spot(m.at),'本拍由内核结算')}</React.Fragment>)}
  </div>
}

function Versus({spec,unit,frame,types,catalog,seatView}:Props){
  const [picked,pick]=useState('')
  // targetOwner and targetKind only exist in the referee view.
  const live=!seatView&&unit?.targetOwner&&unit.targetKind?types.get(unit.targetKind):undefined
  const all=[...types.values()]
  // Start with the clearest counter: the first of the most damaged types that a bonus applies to.
  const countered=all.filter(b=>canTarget(spec,b)&&strike(spec,b).terms.some(t=>t.kind==='bonus'||t.kind==='class'&&t.key!=='3'&&t.key!=='4'&&t.value>0))
  const first=countered.reduce<Soldier|undefined>((a,b)=>a&&strike(spec,a).total>=strike(spec,b).total?a:b,undefined)||all[0]
  const base=picked&&types.get(picked)||live||first
  if(!base)return null
  const actual=!picked&&!!live&&!!frame.defs
  const foe=actual?{...base,...frame.defs![String(unit!.targetOwner)]?.[base.kind]}:base
  const options=Object.fromEntries([...(live?[['','当前目标 · '+live.label]]:[]),...all.map(u=>[u.kind,u.label])])
  const hit=strike(spec,foe),lift=catalog.combat.elevation,burst=spec.weapon.burst
  return <div className="versus" data-testid="versus">
    <label>伤害计算<Pick label="伤害计算目标" value={picked||(live?'':base.kind)} options={options} onChange={pick}/></label>
    {!canTarget(spec,foe)?<p>近战单位无法隔着水陆交界攻击此目标。</p>:<>
      <Terms hit={hit} types={types}/>
      <div className="infoRow total"><span>单次命中</span><b data-testid="damage">{round(hit.total)} 点</b></div>
      {hit.floored&&<small>低于 1 时按最低 1 点计算。</small>}
      {burst?.segments.some(s=>s.attack!==null)&&row('各段单发',burst.segments.map(s=>round(strike(segment(spec,s.attack),foe).total)).join(' / ')+' 点')}
      {lift&&row('高打低 / 低打高',[lift.high_multiplier,lift.low_multiplier].map(m=>round(Math.max(lift.min_damage,hit.total*m))).join(' / ')+' 点')}
      <small>{actual?'目标按当局实际护甲计算。':'目标按规则基础护甲计算。'}</small>
    </>}
  </div>
}
function Terms({hit,types}:{hit:Strike;types:Map<string,Soldier>}){
  return <>{hit.terms.map(t=>{
    const name=t.kind==='class'?className(Number(t.key),types):t.kind==='bonus'?'对'+target(t.key,types)+'额外':'攻击 − '+fieldNames[t.key]
    const text=t.kind==='bonus'?'+'+round(t.value):t.armor===null?'目标无此护甲，不计':round(t.attack)+' − '+(t.armor<0?'('+round(t.armor)+')':round(t.armor))+' = '+round(t.value)
    return <React.Fragment key={t.key}>{row(name,text)}</React.Fragment>
  })}</>
}
