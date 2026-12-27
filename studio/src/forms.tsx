import React,{ReactNode,useEffect,useState} from 'react'
import { Plus, Minus, X, ChevronDown, Trash2, Shuffle, Dices, RotateCcw, Check, Swords, Hourglass, UsersRound, Settings2, PackagePlus } from 'lucide-react'
import {MapPreview} from './MapPreview'
import {MapShelf,Swap} from './MapShelf'
import {blockedReason,queryMaps,type MapCard} from './mapModel'
import {originText,wildlifeChoiceValue} from './animals'
import {ages,tactics,formations,Mode,Seat,Setup,Catalog,colors,seat,preset} from './model'

export function Modal({title,close,children,wide=false}:{title:string;close:()=>void;children:ReactNode;wide?:boolean}){
  useEffect(()=>{
    const f=(e:KeyboardEvent)=>{if(e.key==='Escape')close()}
    window.addEventListener('keydown',f)
    return ()=>window.removeEventListener('keydown',f)
  },[close])
  return <div className="shade" onMouseDown={e=>{if(e.target===e.currentTarget)close()}}>
    <section aria-modal="true" role="dialog" aria-label={title} className={'dialog'+(wide?' wide':'')}>
      <header><h2>{title}</h2><button className="icon" title="关闭" onClick={close}><X/></button></header>
      {children}
    </section></div>
}
export function Numeric({value,onChange,min=0,max=99999,step=1,label,arrows=false}:{value:number;onChange:(n:number)=>void;min?:number;max?:number;step?:number;label:string;arrows?:boolean}){
  const [val,write]=useState(String(value))
  useEffect(()=>write(String(value)),[value])
  const set=(n:number)=>{const next=Number.isFinite(n)?Math.min(max,Math.max(min,Math.round(n))):value;onChange(next);write(String(next))}
  return <div className={'number'+(arrows?' arrows':'')}>
    {arrows&&<button title={'减少'+label} disabled={value<=min} onClick={()=>set(value-step)}><Minus/></button>}
    <input type="number" inputMode="numeric" aria-label={label} value={val} min={min} max={max} step={step}
      onChange={e=>write(e.target.value)} onBlur={()=>set(val===''?value:Number(val))}
      onKeyDown={e=>{if(e.key==='Enter')e.currentTarget.blur()}}/>
    {arrows&&<button title={'增加'+label} disabled={value>=max} onClick={()=>set(value+step)}><Plus/></button>}
  </div>
}
export function Pick({value,options,onChange,label,disabled=false}:{value:string;options:Record<string,string>;onChange:(v:string)=>void;label:string;disabled?:boolean}){
  return <div className="pick"><select aria-label={label} disabled={disabled} value={value} onChange={e=>onChange(e.target.value)}>
    {Object.entries(options).map(([v,t])=><option value={v} key={v}>{t}</option>)}
  </select><ChevronDown size={14}/></div>
}
export const options=(items:{kind:string;label:string}[])=>Object.fromEntries(items.map(u=>[u.kind,u.label]))
const ageOptions=Object.fromEntries(ages.map((v,i)=>[i+1,v]))
const teams=Object.fromEntries([['free','独立'],...Array.from({length:32},(_,i)=>[String(i+1),'队伍 '+(i+1)])])
export function Seed({cfg,change}:{cfg:Setup;change:(s:Setup)=>void}){
  return <div className="seed"><Numeric label="随机种子" value={cfg.seed} max={2147483647} onChange={seed=>change({...cfg,seed})}/><button className="icon" title="更换种子" onClick={()=>change({...cfg,seed:Math.floor(Math.random()*10000000)})}><Dices/></button></div>
}
export function fieldSeat(cfg:Setup,index:number,patch:Partial<Seat>){
  return {...cfg,seats:cfg.seats.map((s,i)=>i===index?{...s,...patch}:s)}
}
export function withoutSeat(cfg:Setup,index:number){
  return {...cfg,seats:cfg.seats.filter((_,i)=>i!==index),
    units:cfg.units.filter(u=>u.owner!==index+1).map(u=>u.owner>index+1?{...u,owner:u.owner-1}:u)}
}
function Faction({s,onChange}:{s:Seat;onChange:(patch:Partial<Seat>)=>void}){
  return <div className="factionInput"><label style={{background:s.color}} title="阵营颜色"><input aria-label="阵营颜色" type="color" value={s.color} onChange={e=>onChange({color:e.target.value})}/></label>
    <input aria-label="阵营名称" type="text" value={s.name} maxLength={32} onChange={e=>onChange({name:e.target.value})}/></div>
}
export function ArmySettings({cfg,owner,catalog,close,apply}:{cfg:Setup;owner:number;catalog:Catalog;close:()=>void;apply:(next:Setup,n:number)=>void}){
  const [draft,change]=useState(cfg),[index,choose]=useState(owner-1)
  const s=draft.seats[index]
  function update(p:Partial<Seat>){change(fieldSeat(draft,index,p))}
  function append(){const n=draft.seats.length;change({...draft,seats:[...draft.seats,seat(n)]});choose(n)}
  return <Modal title="阵营与科技" close={close}>
    <div className="tabs armyTabs">
      {draft.seats.map((item,i)=><button className={index===i?'active':''} key={i} onClick={()=>choose(i)}><i style={{background:item.color}}/>{item.name||'玩家'}</button>)}
      <button disabled={draft.seats.length>=32} onClick={append}><Plus/>添加阵营</button>
    </div>
    <div className="pairs">
      <label>颜色与名称<Faction s={s} onChange={update}/></label>
      <label>外交关系<Pick label="队伍" value={String(s.team??'free')} options={teams} onChange={v=>update({team:v==='free'?null:+v})}/></label>
      <label>文明<Pick label="文明" value={s.civ} options={{'':'通用',...options(catalog.civs)}} onChange={civ=>update({civ})}/></label>
      <label>时代<Pick label="时代" value={String(s.age)} options={ageOptions} onChange={v=>update({age:+v})}/></label>
      <label>作战策略<Pick label="作战策略" value={s.tactic} options={tactics} onChange={tactic=>update({tactic})}/></label>
      <label>行军阵型<Pick label="行军阵型" value={s.formation} options={formations} onChange={formation=>update({formation})}/></label>
    </div>
    <h3 className="subhead">已研究科技 <small>{s.techs.length} 项</small></h3>
    <div className="checks">{catalog.techs.map(t=><label key={t.kind}>
      <input type="checkbox" checked={s.techs.includes(t.kind)} onChange={e=>update({techs:e.target.checked?[...s.techs,t.kind]:s.techs.filter(k=>k!==t.kind)})}/>{t.label}</label>)}</div>
    <footer><button className="muted danger" disabled={draft.seats.length<=2} onClick={()=>{change(withoutSeat(draft,index));choose(Math.max(0,index-1))}}><Trash2/>移除阵营及单位</button>
      <button className="primary" disabled={draft.seats.some(s=>!s.name.trim())} onClick={()=>apply(draft,index+1)}><Check/>应用设置</button></footer>
  </Modal>
}
export function FieldSettings({cfg,close,apply}:{cfg:Setup;close:()=>void;apply:(s:Setup)=>void}){
  const [draft,change]=useState(cfg)
  const [width,setW]=useState(cfg.rows[0].length),[height,setH]=useState(cfg.rows.length)
  const [terrain,setMap]=useState('keep')
  const cropped=draft.units.some(u=>u.pos[0]>=width||u.pos[1]>=height)
  function save(){
    const rows=Array.from({length:height},(_,y)=>{
      if(terrain==='keep')return (cfg.rows[y]||'').padEnd(width,'.').slice(0,width)
      return (terrain==='water'||terrain==='shore'&&y>=height*.45?'~':'.').repeat(width)
    })
    apply({...draft,rows})
  }
  return <Modal title="战场设置" close={close}>
    <div className="pairs">
      <label>宽度 · 格<Numeric value={width} min={8} max={192} label="宽度" onChange={setW}/></label>
      <label>高度 · 格<Numeric value={height} min={8} max={128} label="高度" onChange={setH}/></label>
      <label>地形<Pick label="地形" value={terrain} onChange={setMap} options={{keep:'保留现有地形',land:'平原',water:'水域',shore:'海岸'}}/></label>
      <label>胜利条件<Pick label="胜利条件" value={draft.victory} options={{last_standing:'消灭全部单位与建筑',conquest:'征服',sandbox:'沙盒 · 仅限时'}} onChange={victory=>change({...draft,victory})}/></label>
      <label>演练上限 · 秒<Numeric min={1} max={14400} label="时限" value={draft.limit_s} onChange={limit_s=>change({...draft,limit_s})}/></label>
      <label>随机种子<Seed cfg={draft} change={change}/></label>
    </div>
    <p className="hint">{cropped?'缩小地图会覆盖已有单位，请先调整单位位置。':'更换地形会保留现有部队。开局前会检查占地、碰撞和水陆限制。'}</p>
    <footer><button className="muted" onClick={close}>取消</button><button className="primary" onClick={save} disabled={cropped}><Check/>应用设置</button></footer>
  </Modal>
}
const lands={open:'开阔陆地',coast:'海岸',islands:'群岛'}
export function useMapGate(cfg:Setup,catalog:Catalog,editing:boolean){
  const key=editing?cfg.mapKey:undefined
  const [record,setCard]=useState<MapCard>()
  const [error,warnMap]=useState<{id:string;message:string}>()
  useEffect(()=>{
    setCard(undefined);warnMap(undefined)
    if(!key)return
    const task=new AbortController()
    queryMaps<MapCard>('/'+key,{signal:task.signal}).then(v=>{
      if(!task.signal.aborted)setCard(v)
    }).catch(e=>{if(!task.signal.aborted)warnMap({id:key,message:e.message})})
    return ()=>task.abort()
  },[key])
  const card=record?.id===key?record:undefined
  return {card,why:!key?'':error?.id===key?error.message:blockedReason(cfg,card,catalog)}
}

export function Lobby({cfg,catalog,change,start,ready,manage,gate}:{cfg:Setup;catalog:Catalog;change:(s:Setup)=>void;
  start:()=>void;ready:boolean;manage:()=>void;gate:ReturnType<typeof useMapGate>}){
  const [library,showMaps]=useState(false)
  const fixed=!!cfg.mapKey
  const {card,why}=gate
  const strategies=options(catalog.strategies),difficulties=options(catalog.levels)
  const scripts={builtin:'内置 AI',...options(catalog.scripts)}
  const civs={'':'通用',...options(catalog.civs)}
  function add(){change({...cfg,seats:[...cfg.seats,{...seat(cfg.seats.length),age:1}]})}
  const fields=['食物','木材','黄金','石料']
  const wInfo=catalog.wildlife,wConv=wInfo?.converted,wRelOnly=wInfo?.release_only,wIllus=wInfo?.illustrative
  const wMode=wildlifeChoiceValue(cfg.wildlife,wInfo)
  const canConv=!!(wConv?.available&&wConv?.verified)
  const canRelOnly=!!(wRelOnly?.available&&wRelOnly?.release_verified&&!wRelOnly?.opening_verified)
  const canDemo=wIllus?.available??wInfo?.available??false
  const canEnable=canConv||canRelOnly||canDemo
  const wOptions:Record<string,string>={}
  if(canConv)wOptions.converted='已核验版本化转换档（未标定）'
  else if(wMode==='converted')wOptions.converted='未核验 · 不可用'
  if(canRelOnly)wOptions.release_only='仅发布档已核验（开局未核验 · 研究模式）'
  else if(wMode==='release_only')wOptions.release_only='仅发布档研究模式 · 不可用'
  if(canDemo||wMode==='illustrative')wOptions.illustrative='公开演示模式（非原版数值）'
  return <section className="lobby">
    {library&&<Modal title="本机地图库" close={()=>showMaps(false)} wide>
      <MapShelf cfg={cfg} catalog={catalog} apply={v=>{change(v);showMaps(false)}}/>
    </Modal>}
    <div className="hall">
      <div className="welcome"><div><div className="kicker">SKIRMISH</div><h1>常规对局</h1>
        <p>从城镇中心起步，观察经济、升代、生产和交战。地图上的数字对应参战席位。</p></div>
        <button className="outline" onClick={()=>change(preset('match'))}><RotateCcw/>恢复默认</button>
      </div>
      <div className="panel lobbyPanel">
        <h2><UsersRound/>参战席位 <small>{cfg.seats.length} 席</small><button className="outline" onClick={manage}><PackagePlus/>外部 AI</button></h2>
        {fixed&&<Swap key={cfg.mapKey} cfg={cfg} change={change}/>}
        {cfg.seats.map((s,i)=>{
          function edit(p:Partial<Seat>){change(fieldSeat(cfg,i,p))}
          const source=card?.slots[i]
          const per=catalog.scripts.find(a=>a.kind===s.ai)
          const missing=s.ai!=='builtin'&&!per
          const readyCivs=per?.playable.length?options(catalog.civs.filter(c=>per.playable.includes(c.kind))):civs
          const needsCiv=per?.playable.length&&!per.playable.includes(s.civ)
          function pickController(ai:string){
            const list=catalog.scripts.find(a=>a.kind===ai)?.playable
            edit(!fixed&&list?.length&&!s.civ?{ai,civ:list.includes('britons')?'britons':list[0]}:
              fixed?{ai,woodScout:undefined,foodScout:undefined}:{ai})
          }
          return <section className="seatCard" key={i} style={{borderLeftColor:s.color}}>
            <div><Faction s={s} onChange={edit}/>
              <Pick disabled={fixed} label={'队伍 '+(i+1)} value={String(s.team??'free')} options={teams} onChange={v=>edit({team:v==='free'?null:+v})}/>
              <button className="icon danger" title="移除席位" disabled={fixed||cfg.seats.length<=2} onClick={()=>change(withoutSeat(cfg,i))}><Trash2/></button>
            </div>
            <div className="seatFields">
              <label>控制器<Pick label={'控制器 '+(i+1)} value={s.ai} options={missing?{...scripts,[s.ai]:'未挂载 · '+s.ai}:scripts} onChange={pickController}/></label>
              <label>文明<Pick label={'文明 '+(i+1)} value={s.civ} disabled={fixed&&(!source||!!source.civ)}
                options={fixed?(source?.civ?civs:{...readyCivs,'':'请选择文明'}):needsCiv?{[s.civ]:'请重新选择文明',...readyCivs}:readyCivs}
                onChange={civ=>edit({civ})}/></label>
              <label>难度<Pick label={'难度 '+(i+1)} value={s.difficulty} options={difficulties} onChange={difficulty=>edit({difficulty})}/></label>
              <label>起始时代<Pick disabled={fixed} label={'时代 '+(i+1)} value={String(s.age)} options={ageOptions} onChange={v=>edit({age:+v})}/></label>
              {!per&&<label>策略<Pick label={'策略 '+(i+1)} value={s.strategy} options={strategies} onChange={strategy=>edit({strategy})}/></label>}
            </div>
            <small>{needsCiv?(fixed?'该 AI 未核验此文明，请更换控制器':'当前文明的特色科技编号未核实，请另选文明'):missing?'本机未挂载此脚本，请选择可用控制器':per?'PER + XS · '+(per.approximate?'实验近似':'严格运行')+(per.gather?' · 辅助派工':'')+' · 难度传入脚本':'内置决策间隔 '+catalog.levels.find(l=>l.kind===s.difficulty)?.seconds+' 秒'}</small>
            {fixed&&source&&<small className="mapStock">人口上限 {source.cap}　{fields.map((k,i)=>k+' '+source.stock[i]).join('　')}</small>}
            {fixed&&s.ai==='builtin'&&<label className="check woodScout"
              title="前 180 秒，食物不够训练下一名村民、没有已知陆地食物且有空闲村民时，派一名侦察骑兵探路。发现敌军后让出指挥。">
              <input type="checkbox" aria-label={'开局缺食时侦察 '+(i+1)} checked={!!s.foodScout}
                onChange={e=>edit({foodScout:e.target.checked||undefined})}/>
              开局缺食时派侦察骑兵找食物 · 实验
            </label>}
            {fixed&&s.ai==='builtin'&&<label className="check woodScout"
              title="木材不足 60、已知林木耗尽且有空闲村民时，派一名待命的侦察骑兵探索。只用本席视野。">
              <input type="checkbox" aria-label={'缺木时侦察 '+(i+1)} checked={!!s.woodScout}
                onChange={e=>edit({woodScout:e.target.checked||undefined})}/>
              缺木时派侦察骑兵找树林 · 实验
            </label>}
          </section>
        })}
        {!fixed&&<button className="addSeat" disabled={cfg.seats.length>=32} onClick={add}><Plus/>添加席位</button>}
        <p className="hint">同队共享胜负，独立席位互为敌方。内置 AI 的难度只影响决策频率，实际表现取决于控制器。{catalog.scripts.length?'脚本仅列出已核验特色编号的文明。地图和资源标签用于兼容，脚本能力仍需实机验证。':'可从「外部 AI」导入本机的 PER + XS 脚本。'}</p>
      </div>
    </div>
    <aside className="panel gameOptions">
      <h2><Settings2/>对局设置<button className="outline openMaps" onClick={()=>showMaps(true)}>本机地图库</button></h2>
      {fixed&&<div className="mapSelected"><strong title={card?.name}>{card?.name||'核对地图中…'}</strong>
        <small>{card&&card.width+' × '+card.height+' · '}{cfg.mapKey?.slice(0,8)} · 仅诊断</small></div>}
      <MapPreview cfg={cfg} rules={catalog.rules}/>
      {!fixed&&<><label>地图类型<Pick label="地图类型" options={lands} value={cfg.terrain} onChange={terrain=>change({...cfg,terrain})}/></label>
      <div className="pairs">
        <label>出生间距<Numeric label="出生间距" value={cfg.spacing} min={25} max={80} onChange={spacing=>change({...cfg,spacing})}/></label>
        <label>人口上限<Numeric label="人口上限" value={cfg.cap} min={5} max={500} onChange={cap=>change({...cfg,cap})}/></label>
      </div></>}
      <label>{fixed?'对局种子 · 不改变地图':'随机种子'}<Seed cfg={cfg} change={change}/></label>
      <label>对局时限 · 秒<Numeric label="对局时限" min={1} max={14400} value={cfg.limit_s} onChange={limit_s=>change({...cfg,limit_s})}/></label>
      <label className="check"><input type="checkbox" checked={cfg.reverse} onChange={e=>change({...cfg,reverse:e.target.checked})}/>{fixed?'水平镜像地图':'镜像换边'}</label>
      {!fixed&&<>
      <label className="check"><input type="checkbox" data-testid="wildlife" checked={wMode!=='off'} disabled={wMode==='off'&&!canEnable}
        onChange={e=>{const {wildlife,...rest}=cfg;change(e.target.checked?{...rest,wildlife:canConv?'converted':'illustrative'}:rest)}}/>野生动物（独立开局）</label>
      {wMode!=='off'&&<label>野生动物来源<Pick label="野生动物来源" value={wMode} options={wOptions} disabled={Object.keys(wOptions).length<=1}
        onChange={v=>change({...cfg,wildlife:v as 'converted'|'release_only'|'illustrative'})}/></label>}
      {wMode==='converted'&&wConv?.verified&&wConv.provenance&&<div className="hint" data-testid="wildlifeHint">羊、鹿、野猪、狼分别放置，替代通用动物食物点。{originText(wConv.provenance,true,true,true)}。Build {wConv.build} · 规则 {wConv.rules_sha256?.slice(0,12)} · 发布 {wConv.release_sha256?.slice(0,12)}。行为为有界近似。</div>}
      {wMode==='converted'&&!canConv&&wConv?.reason&&<div className="hint" data-testid="wildlifeConvertedReason">完整已核验转换档不可用：{wConv.reason}</div>}
      {wMode==='release_only'&&wRelOnly?.available&&wRelOnly.provenance&&<div className="hint" data-testid="wildlifeHint">羊、鹿、野猪、狼分别放置，替代通用动物食物点。{originText(wRelOnly.provenance,false,true,false)}。Build {wRelOnly.build} · 开局未核验 · 规则 {wRelOnly.rules_sha256?.slice(0,12)} · 发布 {wRelOnly.release_sha256?.slice(0,12)}。行为为有界近似。</div>}
      {wMode==='release_only'&&!canRelOnly&&wRelOnly?.reason&&<div className="hint" data-testid="wildlifeConvertedReason">仅发布档研究模式不可用：{wRelOnly.reason}</div>}
      {wMode==='illustrative'&&<div className="hint" data-testid="wildlifeHint">羊、鹿、野猪、狼分别放置，替代通用动物食物点。{originText(wIllus?.provenance||{kind:'illustrative'},false,false,false)}。行为为有界近似，不具备训练资格。</div>}
      {wMode==='illustrative'&&wConv&&!wConv.verified&&wConv.reason&&<div className="hint" data-testid="wildlifeConvertedReason">完整已核验转换档未启用：{wConv.reason}{canRelOnly?'（可在上方显式选择「仅发布档已核验」研究模式）':''}</div>}
      {wMode==='off'&&wInfo&&!canEnable&&<div className="hint">野生动物不可用：{wInfo.reason}</div>}
      {wMode==='off'&&wInfo&&!wInfo.available&&canDemo&&wInfo.reason&&<div className="hint" data-testid="wildlifeConvertedReason">版本化转换档未启用：{wInfo.reason}（仅可选公开演示模式）</div>}
      <label className="check"><input type="checkbox" checked={cfg.stock!=null} onChange={e=>change({...cfg,stock:e.target.checked?[200,200,100,150]:null})}/>自定义初始资源</label>
      {cfg.stock&&<div className="pairs">{cfg.stock.map((v,i)=><label key={i}>{fields[i]}<Numeric label={fields[i]} value={v} onChange={n=>change({...cfg,stock:cfg.stock!.map((a,j)=>i===j?n:a)})}/></label>)}</div>}
      </>}
      {fixed&&<button className="outline" onClick={()=>change(preset('match'))}>返回生成地图</button>}
      {why&&<p role="alert" className="warn mapReason">{why}</p>}
      <div className="hint">{catalog.provenance}<br/>{fixed?'地图与动物未经标定，禁止训练':'征服胜利 · 超时记为未决'}</div>
      <button className="primary" disabled={!ready||!!why} onClick={start}><Swords/>开始对局</button>
    </aside>
  </section>
}
