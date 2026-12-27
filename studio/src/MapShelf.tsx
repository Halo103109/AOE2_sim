import React,{useEffect,useRef,useState} from 'react'
import {AlertTriangle,Check,FilePlus2,FolderOpen,Map as Atlas,Search,Shuffle} from 'lucide-react'
import type {Catalog,Point,Setup} from './model'
import {MapCanvas} from './MapPreview'
import {emptyMapFilters,filterMaps,gateInfo,lotInfo,nearbyIncludes,openingWarnings,queryMaps,selectMap,
  swapControls,whaleInfo,withImports,type MapCard,type MapDetail,type MapFilters,type MapList} from './mapModel'

const labels:Record<string,string>={aoe2scenario:'场景',aoe2record:'录像开局',rms:'随机脚本'}
const order={block:0,review:1,info:2}
const supported=/\.(aoe2scenario|aoe2record|rms)$/i

export function Swap({cfg,change}:{cfg:Setup;change:(v:Setup)=>void}){
  const [a,left]=useState(0),[b,right]=useState(1)
  const pair=(x:number,update:(v:number)=>void,label:string)=>
    <select value={x} aria-label={label} onChange={e=>update(+e.target.value)}>
      {cfg.seats.map((s,i)=><option key={i} value={i}>{i+1} · {s.name}</option>)}
    </select>
  return <div className="mapSwap">{cfg.seats.length>2&&<>{pair(a,left,'换边席位甲')}{pair(b,right,'换边席位乙')}</>}
    <button className="outline" disabled={a===b} onClick={()=>change(swapControls(cfg,a,b))}><Shuffle/>交换 AI</button>
    <small>只换控制器、策略和难度，保留原席位与文明。</small>
  </div>
}

const resources={forest:'木材',berry:'浆果',gold_vein:'黄金',stone_vein:'石料'}
type Resource=keyof typeof resources
type Stock=Record<Resource,number>
type Clearing={name:string;cells:Point[]}
type Link={origin:number;target:number;exits:number;openExits:number;workers:number;openWorkers:number
  exitTrees:number|null;workerTrees:number|null}
type Access={
  landLinks:Link[]
  clearingExamples:Record<string,Point[]>
  id:string
  trainingEligible:false
  seats:Record<string,{workers:number;nearest:Record<Resource,number|null>|null
    supplyWithin15:Stock|null;blockedWithin15:Stock|null}>
}

function AccessTable({card,example,highlight}:{
  card:MapDetail;example?:Clearing;highlight:(route?:Clearing)=>void
}){
  const [source,select]=useState<Resource>('forest')
  const [data,setData]=useState<Access>()
  const [error,report]=useState('')
  const [busy,loading]=useState(false)
  const fetchAccess=async()=>{
    if(data||busy)return
    report('');loading(true)
    try{
      const result=await queryMaps<Access>('/'+card.id+'/access')
      if(result.id!==card.id||result.trainingEligible!==false)throw Error('所选地图与返回结果不一致')
      setData(result)
    }catch(e){
      report(e instanceof Error?e.message:'无法计算资源可达性')
    }finally{loading(false)}
  }
  const pretty=(n:number)=>n.toLocaleString('zh-CN')
  const status=busy?<p role="status">正在检查开局通路…</p>:
    error?<p role="alert">{error} <button className="outline" onClick={fetchAccess}>重试</button></p>:null
  const needed=(n:number|null,starts:number)=>starts?n===null?'仅砍树不通':pretty(n):'—'
  return <>
  <details className="mapAccess" onToggle={e=>{if(e.currentTarget.open)void fetchAccess()}}>
    <summary>比较各席可达资源</summary>
    {status}
    {data&&<>
      <div className="accessChoice" role="group" aria-label="比较资源">
        {(Object.keys(resources) as Resource[]).map(k=>
          <button key={k} className="outline" aria-pressed={source===k} onClick={()=>select(k)}>{resources[k]}</button>)}
      </div>
      <p>统计出生点半径 15 格内的{resources[source]}。至少一名开局村民能走到采集范围就算可达。</p>
      <div className="accessScroll">
        <table aria-label="开局资源对比"><thead><tr>
          <th>席位</th><th>村民</th><th>附近总量</th><th>可达</th><th>受阻</th><th>最近可达点</th>
        </tr></thead><tbody>{card.slots.map(({id})=>{
          const row=data.seats[id]
          const count=row.supplyWithin15?.[source],blocked=row.blockedWithin15?.[source]
          const nearest=row.nearest?.[source]
          return <tr key={id}><th scope="row">P{id}</th><td>{row.workers}</td>
            {count==null||blocked==null?<td colSpan={4}>无在场村民，无法测量</td>:<>
              <td>{pretty(count+blocked)}</td><td className="accessFree">{pretty(count)}</td>
              <td className={blocked?'accessBlocked':''}>{pretty(blocked)}</td>
              <td>{nearest==null?'全图无可达点':nearest.toFixed(2)+' 格'}</td>
            </>}
          </tr>
        })}</tbody></table>
      </div>
      <p>最近可达点按全图直线距离计算。已计入建筑、林线和浅滩。未计入探索、拥堵、砍出新路或送回仓库。</p>
    </>}
  </details>
  <details className="mapAccess" onToggle={e=>{
    if(e.currentTarget.open)void fetchAccess()
    else if(example)highlight()
  }}>
    <summary>检查基地间陆路与林线</summary>
    {status}
    {data&&<>
      <p>从首座基地 4 格内的可走格或开局村民所在格出发，检查能否走到目标基地 3 格内。每个方向单独统计。</p>
      <div className="accessScroll">
        <table aria-label="基地间陆路"><thead><tr>
          <th>方向</th><th>可通起点 / 候选格</th><th>最少清树格</th><th>可通村民 / 在场</th><th>村民最少清树格</th>
        </tr></thead><tbody>{data.landLinks.map(t=>{
          const id=t.origin+'-'+t.target
          const path=data.clearingExamples[id]
          const name='P'+t.origin+' → P'+t.target
          return <tr key={id}>
            <th scope="row">{name}</th>
            <td className={t.openExits?'accessFree':'accessBlocked'}>{t.openExits} / {t.exits}</td>
            <td>{path?.length?<button className="outline" aria-label={name+' 标出树格'}
              aria-pressed={example?.name===name} onClick={()=>highlight(example?.name===name?undefined:{name,cells:path})}>
              {pretty(path.length)} 格 · {example?.name===name?'隐藏':'定位'}
            </button>:needed(t.exitTrees,t.exits)}</td>
            <td className={!t.workers?'':t.openWorkers?'accessFree':'accessBlocked'}>{t.workers?t.openWorkers+' / '+t.workers:'无村民'}</td>
            <td>{needed(t.workerTrees,t.workers)}</td>
          </tr>
        })}</tbody></table>
      </div>
      <p>0 表示至少一个起点已通。定位只标出从候选格出发的一组最少清树格，地图不变。忽略单位拥堵、工作时间和探索。此结果只供开局检查。</p>
    </>}
  </details>
  </>
}

function Locator({name,count,at,change,unit="座"}:{
  name:string;count:number;at:number;change:(n:number)=>void;unit?:string
}){
  return <div className="mapLayer">
    <label className="check"><input type="checkbox" aria-label={'定位'+name}
      checked={at>=0} onChange={e=>change(e.target.checked?0:-1)}/>定位{name}</label>
    {at>=0?<><span>{at+1} / {count}</span>
      {count>1&&<>
        <button className="outline" aria-label={'上一个'+name} onClick={()=>change((at+count-1)%count)}>‹</button>
        <button className="outline" aria-label={'下一个'+name} onClick={()=>change((at+1)%count)}>›</button>
      </>}
    </>:<span>共 {count.toLocaleString('zh-CN')} {unit}</span>}
  </div>
}

function Details({card,cfg,catalog}:{card:MapDetail;cfg:Setup;catalog:Catalog}){
  const figure=useRef<HTMLDivElement>(null)
  const [example,show]=useState<Clearing>()
  const highlight=(route?:Clearing)=>{
    show(route)
    if(route){
      setPin({kind:'',index:-1})
      figure.current?.scrollIntoView({block:'nearest'})
    }
  }
  const [pin,setPin]=useState({kind:'',index:-1})
  const {counts:n,supply:s,source}=card
  const selected=(kind:string)=>pin.kind===kind?pin.index:-1
  const change=(kind:string)=>(index:number)=>{show(undefined);setPin({kind,index})}
  const index=selected('layer'),locate=change('layer')
  const layers=card.preview?.terrainLayers||[],focus=layers[index]
  const lots=card.preview?.neutralBuildings||[],lot=lots[selected('lot')]
  const gates=card.preview?.gates||[],gate=gates[selected('gate')]
  const whales=card.preview?.whales||[],whale=whales[selected('whale')],sea=card.offshoreGold
  const estimates=card.issues.some(i=>i.code.startsWith('assume_'))
  if(!card.preview)return <div className="mapMissing"><h3>{card.name}</h3>
    <p>RMS · {source.parsed?'已解析，生成受阻':'未完全解析'} · {source.blocks} 个代码块 · 种子 {source.seed}</p>
    <p>未生成地图。{source.placementFailure?'当前布局无法完成对象投放。请查看下方原因。':'请核对下列指令和依赖，补齐后重新导入。'}</p></div>
  const names=card.slots.map(p=>'P'+p.id+' '+(catalog.civs.find(c=>c.kind===p.civ)?.label||p.civ||'待选')).join('　')
  return <div className="mapFocus">
    <div className="mapFigure" ref={figure}>
      <MapCanvas land={card.preview} seats={cfg.seats} inspect estimates={estimates} cut={example?.cells}
          focus={whale?whale.pos:lot?lot.pos:gate?gate.pos:focus?[focus[0]+.5,focus[1]+.5]:undefined}/>
      {example&&<div className="mapLayer" data-testid="clearing-summary">
        <span>{example.name} · 玫红色标出 {example.cells.length} 个树格</span>
        <button className="outline" onClick={()=>show(undefined)}>隐藏树格</button>
      </div>}
    </div>
    <div className="mapText">
      <div className="mapEyebrow">{labels[source.format]}　{source.build?'Build '+source.build:source.version}</div>
      <h3 title={card.name}>{card.name}</h3>
      <div className="mapSize">{card.width} × {card.height}　{card.players} 席　高程 {card.levels.join('–')}</div>
      <p>{names}</p>
      {source.baseTerrain&&<p className="mapCaution">可定制地形按基础通行解释，未加载地形模组。</p>}
      {source.resourceRecord&&<div className="mapAmountDiff">
        <p data-testid="paired-amounts" title={source.resourceRecord.mapKey}>
          储量取自录像 {source.resourceRecord.mapKey.slice(0,8)} · Build {source.resourceRecord.build}<br/>
          逐点配对 {source.resourceRecord.matched.toLocaleString('zh-CN')} 处，{source.resourceRecord.different} 处与估值不同或原先未知
        </p>
        <details>
          <summary>查看储量差异与录像摘要</summary>
          {source.resourceRecord.changes.map((line,i)=><p key={i}>
            对象 {line.id} × {line.count}　{line.estimate??'未知'} → {line.measured}
          </p>)}
          <p>录像 SHA-256　{source.resourceRecord.sha256}</p>
        </details>
      </div>}
      {source.format==='rms'&&<p>已解析 {source.blocks} 个代码块 · 同种子原版一致性未验证</p>}
      {openingWarnings(card).map(line=><p key={line} className="mapCaution" data-testid="opening-workers">{line}</p>)}
      <div className="mapNumbers">
        <span>单位与建筑 <b>{n.units}</b></span><span>资源点 <b>{n.nodes}</b></span>
        <span>阻挡树 <b>{n.trees}</b></span><span>动物来源 <b>{n.animals}</b></span>
        <span>水域 <b>{n.water}</b></span><span>浅滩与岸线 <b>{n.fords}</b></span>
      </div>
      <div className="mapLegend">
        {estimates&&<span>储量为估计值</span>}
        {Object.entries({food:'食物',wood:'木材',gold:'黄金',stone:'石料'}).map(([k,t])=>
          <span key={k}><i className={k}/>{t} {(s[k]||0).toLocaleString('zh-CN')}</span>)}
        <span><i className="relic"/>遗迹 {n.relics}</span>
      </div>
      <p>编号代表出生点，菱形代表遗迹。动物图标只标来源，实际行为未标定。</p>
      {sea&&whales.length>0&&<>
        <p className="mapCaution" data-testid="sea-stock">蓝环标出鲸，金色圆心表示有储量记录。
          已知海上黄金 {sea.knownGold?.toLocaleString('zh-CN')??'未知'}{sea.unknown>0?'，另有 '+sea.unknown+' 处储量未知':''}。
          未计入上方资源，尚不能采集。</p>
        <Locator name="鲸" unit="头" count={whales.length} at={selected('whale')} change={change('whale')}/>
        {whale&&<p data-testid="whale-marker">{whaleInfo(whale)} · ({whale.pos.join(', ')})</p>}
      </>}
      {lots.length>0&&<>
        <p className="mapCaution">斜线方框为另计的中立建筑，只显示占地。归属和俘获尚未模拟，不能开局。</p>
        <Locator name="中立建筑" count={lots.length} at={selected('lot')} change={change('lot')}/>
        {lot&&<p data-testid="neutral-lot">{lotInfo(lot)} · ({lot.pos.join(', ')})</p>}
      </>}
      {gates.length>0&&<>
        <p className="mapCaution">城门另计。青色长条表示同一席位的石墙缺口，圆点只标中心。通行未核验，不能开局。</p>
        <Locator name="城门" count={gates.length} at={selected('gate')} change={change('gate')}/>
        {gate&&<p data-testid="gate-marker">{gateInfo(gate)} · ({gate.pos.join(', ')})</p>}
      </>}
      {layers.length>0&&<div className="mapLayer">
        <label className="check"><input type="checkbox" aria-label="定位附加层"
          checked={!!focus} onChange={e=>locate(e.target.checked?0:-1)}/>定位附加层</label>
        {focus?<><span>#{focus[2]} · ({focus[0]}, {focus[1]})</span>
          {layers.length>1&&<><button className="outline" aria-label="上一格附加层"
            onClick={()=>locate((index+layers.length-1)%layers.length)}>‹</button>
            <span>{index+1} / {layers.length}</span>
            <button className="outline" aria-label="下一格附加层"
              onClick={()=>locate((index+1)%layers.length)}>›</button></>}
        </>:<span>{layers.length.toLocaleString('zh-CN')} 格 · 悬停可查看编号</span>}
      </div>}
      <p className="mapId" title={card.id}>地图指纹　{card.id.slice(0,16)}</p>
      {source.seed!=null&&<p>地图种子　{source.seed}
        {source.teamPositions!=null&&(source.teamPositions?' · 固定队伍位置开':' · 固定队伍位置关')}</p>}
      {source.registrationOrder==='editor.v1'&&<p className="mapCaution" data-testid="editor-order">
        按编辑器样本登记 · 试验。对象编号和 AI 决策可能变化，尚未核对原局顺序。</p>}
      <details><summary>版本与开局库存</summary>
        <p>PER　{card.tags.filter(Boolean).join(' · ')}</p>
        {card.slots.map(p=><p key={p.id}>P{p.id}　{p.team?'队伍 '+p.team:'独立'} · 人口 {p.cap}
          {card.workersBySeat?.[p.id]!=null&&<> · 开局村民 {card.workersBySeat[p.id]}</>}
          <br/>食 / 木 / 金 / 石　{p.stock.join(' / ')}</p>)}
        <p>源文件 SHA-256<br/>{source.sha256}</p>
        <p>规则 SHA-256<br/>{card.rules}</p>
        <p>地图 SHA-256<br/>{card.id}</p>
      </details>
    </div>
    {!card.blocked&&<AccessTable card={card} example={example} highlight={highlight}/>}
  </div>
}

async function encoded(file:File){
  const bytes=new Uint8Array(await file.arrayBuffer())
  let raw=''
  for(let i=0;i<bytes.length;i+=16384)raw+=String.fromCharCode(...bytes.subarray(i,i+16384))
  return btoa(raw)
}

export function MapShelf({cfg,catalog,apply}:{cfg:Setup;catalog:Catalog;apply:(s:Setup)=>void}){
  const [list,setList]=useState<MapList>({maps:[],errors:[]})
  const [selected,choose]=useState(cfg.mapKey||'')
  const [card,setCard]=useState<MapDetail>()
  const [error,warn]=useState(''),[busy,setBusy]=useState(false)
  const [files,scan]=useState<File[]>([]),[index,pick]=useState(0),[deps,include]=useState<File[]>([])
  const [candidates,remember]=useState<File[]>([])
  const [size,resize]=useState(120),[players,slots]=useState(2),[seed,roll]=useState(cfg.seed)
  const [teams,arrange]=useState('')
  const [fixedTeams,setFixedTeams]=useState(true)
  const [editorOrder,setEditorOrder]=useState(false)
  const [baseTerrain,setBaseTerrain]=useState(false)
  const [amounts,setAmounts]=useState('')
  const recordings=list.maps.filter(m=>m.source.format==='aoe2record'&&!m.blocked)
  const donor=recordings.find(m=>m.id===amounts)
  const [accepted,ack]=useState(false)
  const [filters,setFilters]=useState(emptyMapFilters)
  const filter=(changes:Partial<MapFilters>)=>{
    setFilters(old=>({...old,...changes}))
    ack(false)
  }
  const filtering=!!(filters.text.trim()||filters.format||filters.players||filters.status)
  const seatCounts=Array.from(new Set(list.maps.map(m=>m.players))).sort((a,b)=>a-b)
  const matches=filtering?filterMaps(list.maps,filters):list.maps
  // Do not auto-pick or request a new map when the current preview is hidden.
  const visible=!filtering||matches.some(m=>m.id===selected)
  const folder=useRef<HTMLInputElement>(null)
  useEffect(()=>{
    folder.current?.setAttribute('webkitdirectory','')
    const task=new AbortController()
    queryMaps<MapList>('',{signal:task.signal}).then(value=>{
      if(task.signal.aborted)return
      setList(old=>withImports(value,old.maps))
      choose(old=>old||value.maps[0]?.id||'')
    }).catch(e=>{if(!task.signal.aborted)warn(e.message)})
    return ()=>task.abort()
  },[])
  useEffect(()=>{
    if(!selected)return
    const task=new AbortController()
    ack(false);setCard(undefined)
    queryMaps<MapDetail>('/'+selected,{signal:task.signal}).then(value=>{
      if(!task.signal.aborted)setCard(value)
    }).catch(e=>{if(!task.signal.aborted)warn(e.message)})
    return ()=>task.abort()
  },[selected])
  const file=files[index]
  const rms=file&&/\.rms$/i.test(file.name)
  const scenario=file&&/\.aoe2scenario$/i.test(file.name)
  const options=React.useMemo(()=>rms?nearbyIncludes(file,candidates):[],[rms,file,candidates])
  function clearFiles(){
    scan([]);include([]);remember([]);setBaseTerrain(false);setAmounts('');setEditorOrder(false)
  }
  function stage(input:HTMLInputElement){
    const all=Array.from(input.files||[])
    const found=all.filter(f=>supported.test(f.name))
    remember(found.length?all.filter(f=>/\.(inc|def)$/i.test(f.name)):[])
    warn(found.length?'':'没有找到可识别的地图文件')
    scan(found);pick(0);include([]);setBaseTerrain(false);setAmounts('');setEditorOrder(false);input.value='';ack(false)
  }
  async function add(){
    warn('');setBusy(true);ack(false)
    try{
      if(file.size>64*1024**2)throw Error('所选文件超过 64 MiB')
      const q=new URLSearchParams({name:file.name})
      if(scenario&&baseTerrain)q.set('baseTerrain','1')
      if(scenario&&amounts)q.set('amountsFrom',amounts)
      let body:BodyInit=file
      if(rms){
        q.set('players',String(players));q.set('size',String(size));q.set('seed',String(seed))
        q.set('teamPositions',fixedTeams?'1':'0')
        if(editorOrder)q.set('editorOrder','1')
        if(teams.trim())q.set('teams',teams.trim().replaceAll('，',','))
        if(deps.length>64)throw Error('最多选择 64 个依赖')
        if(file.size+deps.reduce((n,f)=>n+f.size,0)>2*1024**2)throw Error('脚本及依赖不得超过 2 MiB')
        if(deps.length){
          q.set('bundle','1')
          const names:Record<string,string>=Object.create(null)
          for(const item of [file,...deps]){
            const name=options.find(x=>x.file===item)?.name||item.name
            if(name in names)throw Error('依赖重名，请扫描脚本所在目录并按相对路径选择')
            names[name]=await encoded(item)
          }
          body=JSON.stringify(names)
        }
      }
      const item=await queryMaps<MapCard>('/import?'+q,{method:'POST',body})
      setList(old=>withImports(old,[item]))
      filter(emptyMapFilters);choose(item.id);clearFiles()
    }catch(e){warn((e as Error).message)}
    finally{setBusy(false)}
  }
  return <>
    <div className="mapToolbar">
      <label><FilePlus2/>选择文件<input type="file" aria-label="选择地图文件" disabled={busy}
        accept=".aoe2scenario,.aoe2record,.rms" onChange={e=>stage(e.currentTarget)}/></label>
      <label><FolderOpen/>扫描目录<input type="file" ref={folder} aria-label="扫描地图目录" disabled={busy}
        multiple onChange={e=>stage(e.currentTarget)}/></label>
      <small>只读取选中的文件，数据留在本机。</small>
    </div>
    {file&&<div className="mapImport">
      <label>候选文件 · {files.length}<select aria-label="候选地图" value={index} disabled={busy} title={file.webkitRelativePath||file.name}
        onChange={e=>{pick(+e.target.value);include([]);setBaseTerrain(false);setAmounts('');setEditorOrder(false)}}>
        {files.map((f,i)=><option key={i} value={i}>{f.webkitRelativePath||f.name}</option>)}</select></label>
      {scenario&&<label>可定制地形<select aria-label="可定制地形" value={baseTerrain?'base':'strict'}
        disabled={busy} onChange={e=>setBaseTerrain(e.target.value==='base')}>
        <option value="strict">遇到时只预览</option>
        <option value="base">按基础通行解释（无地形模组）</option>
      </select></label>}
      {scenario&&<label className="mapQuantitySource">场景储量<select aria-label="场景储量" value={amounts}
        title={donor?.name} disabled={busy} onChange={e=>{setAmounts(e.target.value);warn('')}}>
        <option value="">使用估值，缺失时提示</option>
        {!recordings.length&&<option value="none" disabled>先导入同图开局录像才能配对</option>}
        {recordings.map(m=><option key={m.id} value={m.id}>
          {m.id.slice(0,8)} · {m.name} · {m.width}×{m.height} · {m.source.build}
        </option>)}
      </select></label>}
      {rms&&<>
        <label>尺寸<select aria-label="生成尺寸" value={size} onChange={e=>resize(+e.target.value)}>
          {[80,100,120,144,168,200,220,240,252].map(n=><option key={n}>{n}</option>)}</select></label>
        <label>人数<select aria-label="生成人数" value={players} onChange={e=>{slots(+e.target.value);arrange('')}}>
          {[2,3,4,5,6,7,8].map(n=><option key={n}>{n}</option>)}</select></label>
        <label>地图种子<input type="number" aria-label="地图种子" value={seed} min={-2147483648} max={2147483647}
          onChange={e=>roll(+e.target.value)}/></label>
        <label>队伍 · 空白为独立<input type="text" aria-label="生成队伍" value={teams} maxLength={40}
          placeholder={players===4?'1,1,2,2':'0 表示独立'} onChange={e=>arrange(e.target.value)}/></label>
        <label title="对应编辑器 Team Positions。仅改变出生位置的抽取，不改同盟关系。">固定队伍位置
          <select aria-label="固定队伍位置" value={fixedTeams?'on':'off'} disabled={busy}
            onChange={e=>setFixedTeams(e.target.value==='on')}>
            <option value="on">开启</option><option value="off">关闭</option>
          </select></label>
        <label title="完成投放后按席位登记，地形树排在同席脚本对象之后。可能影响编号和 AI 决策。">对象登记顺序
          <select aria-label="对象登记顺序" value={editorOrder?'editor':'default'} disabled={busy}
            onChange={e=>setEditorOrder(e.target.value==='editor')}>
            <option value="default">按生成顺序</option><option value="editor">按编辑器样本（试验）</option>
          </select></label>
        <label className="mapDeps">附加依赖 · {deps.length}<input type="file" multiple aria-label="脚本依赖"
          disabled={busy} onChange={e=>{include(Array.from(e.target.files||[]));e.target.value=''}}/></label>
      </>}
      <button disabled={busy} className="outline" onClick={add}>{busy?'正在解析…':'导入并预览'}</button>
      <button disabled={busy} onClick={clearFiles}>取消</button>
      {!!options.length&&<details className="mapIncludes" key={index}>
        <summary>目录中的依赖 · {options.length} 个候选</summary>
        <small>只读取勾选的文件。路径相对于当前 RMS，子目录名会保留。</small>
        <div>{options.map(({name,file:f})=><label className="check" key={name}>
          <input type="checkbox" checked={deps.includes(f)} disabled={busy||deps.length>=64&&!deps.includes(f)}
            onChange={e=>include(e.target.checked?[...deps,f]:deps.filter(x=>x!==f))}/>{name}
        </label>)}</div>
      </details>}
      {scenario&&<small className="mapDepsHint">{donor?<><strong className="mapSourceName">
        {donor.name} · {donor.width}×{donor.height} · Build {donor.source.build}</strong>
        按主地形、高程、活动席位、城镇中心和全部资源位置配对。仅替换储量，匹配失败会中止导入。</>:
        '场景通常未记录储量。可先导入同一场景的开局录像，在此选择对应录像。'}</small>}
      {rms&&!options.length&&<small className="mapDepsHint">带子目录的依赖请用「扫描目录」，再勾选文件。</small>}
    </div>}
    {!!list.maps.length&&<>
      <div className="mapFilters" role="group" aria-label="筛选本机收藏">
        <label className="mapSearch"><Search aria-hidden="true"/>
          <input type="search" aria-label="搜索本机地图" placeholder="文件名、种子、版本或指纹" autoComplete="off"
            value={filters.text} disabled={busy} onChange={e=>filter({text:e.target.value})}/>
        </label>
        <select aria-label="收藏格式" value={filters.format} disabled={busy} onChange={e=>filter({format:e.target.value})}>
          <option value="">全部格式</option>
          {Object.entries(labels).map(([value,name])=><option key={value} value={value}>{name}</option>)}
        </select>
        <select aria-label="收藏席位数" value={filters.players} disabled={busy} onChange={e=>filter({players:e.target.value})}>
          <option value="">不限席位</option>
          {seatCounts.map(n=><option key={n} value={n}>{n} 席</option>)}
        </select>
        <select aria-label="收藏状态" value={filters.status} disabled={busy} onChange={e=>filter({status:e.target.value})}>
          <option value="">全部状态</option>
          <option value="ready">可开诊断局</option>
          <option value="blocked">仅预览</option>
          <option value="missing">未生成</option>
        </select>
        <button className="outline" disabled={busy||!filtering} onClick={()=>filter(emptyMapFilters)}>清除筛选</button>
      </div>
      <div className="mapSelect"><label aria-live="polite">本机收藏 · {filtering?matches.length+' / ':''}{list.maps.length}</label>
      <select value={visible?selected:''} aria-label="本机地图" disabled={busy||!matches.length}
        onChange={e=>{ack(false);choose(e.target.value);warn('')}}>
        {!visible&&<option value="" disabled>{matches.length?'选择地图并预览':'没有符合条件的地图'}</option>}
        {matches.map(m=><option key={m.id} value={m.id}>{m.name}　{m.width}×{m.height} · {m.players} 席
          {m.source.seed!=null?' · 种子 '+m.source.seed:''}{m.source.teamPositions===false?' · 固定队伍位置关':''}{m.source.baseTerrain?' · 基础通行':''}
          {m.source.registrationOrder==='editor.v1'?' · 编辑器顺序':''}
          {m.source.resourceRecord?' · 录像储量':''}
          {m.source.generated===false?' · 未生成':m.blocked?' · 仅预览':''}　{m.id.slice(0,7)}</option>)}
      </select></div>
    </>}
    {error&&<p className="mapError" role="alert">{error}
      {file&&visible&&card&&card.id===selected&&<>。未导入，预览仍为「{card.name}」。</>}</p>}
    {list.errors.map(e=><p className="warn" key={e.id}>{e.id.slice(0,8)} · {e.message}</p>)}
    {!visible?<div className="emptyShelf"><Atlas/><h3>{matches.length?'选择一张地图预览':'没有符合条件的地图'}</h3>
      <p>{matches.length?'从上方列表选择，确认开局信息后再使用。':'可换一个关键词或清除筛选。'}</p></div>:card&&card.id===selected?<>
      <Details key={card.id} card={card} cfg={cfg} catalog={catalog}/>
      <details className="mapIssues" key={'issues-'+card.id} open={card.blocked}>
        <summary>{card.blocked?'不能开局 · 查看原因':'开局差异与对象清单'}　{card.issues.length} 项</summary>
        {card.issues.slice().sort((a,b)=>order[a.level]-order[b.level]).map((i,k)=>
          <p key={k} data-level={i.level}>{i.level==='block'?'阻塞':i.level==='review'?'待核对':'说明'} · {i.message} × {i.count}
            {i.examples.length>0&&<small>{i.examples.map(x=>JSON.stringify(x)).join('　')}</small>}</p>)}
      </details>
      <footer className="mapFoot">
        {card.blocked?<span className="warn"><AlertTriangle/>有未支持项，不能开局</span>:
          <label className="check"><input type="checkbox" checked={accepted} onChange={e=>ack(e.target.checked)}/>
            已知开局存在近似，仅用于本机诊断，不用于训练</label>}
        <button className="primary" disabled={busy||card.blocked||!accepted||!!file}
          onClick={()=>apply(selectMap(cfg,card))}><Check/>使用这张地图</button>
      </footer>
    </>:!error&&<div className="emptyShelf"><Atlas/><h3>{selected?'读取地图中…':'导入第一张本机地图'}</h3>
      <p>选择 .aoe2scenario 场景、.aoe2record 录像或 .rms 脚本。<br/>
        录像只提取初始布局。脚本按支持清单生成，未知指令会被报告。</p></div>}
  </>
}
