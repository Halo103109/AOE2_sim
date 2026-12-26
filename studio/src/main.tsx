import React,{useEffect,useMemo,useRef,useState} from 'react'
import {createRoot} from 'react-dom/client'
import { Activity, ArrowLeft, BarChart3, Castle, Check, ChevronDown, CircleAlert, Crosshair, Download, Eraser, FastForward,
  Flag, FolderOpen, Gauge, History, Map as MapIcon, MousePointer2, Pause, Pencil, Play, Plus, Redo2, RotateCcw, Save, Settings2, SkipForward, Swords, Upload, X, Shield, Clock3, StepForward, GitBranch, BookOpen, ChevronRight, BookMarked, Sparkles, Anchor, Binary} from 'lucide-react'
import {Board} from './Board'
import {useStudio,readReplay,readPoints,listReplays,saveFile} from './connect'
import {useTimeline} from './playback'
import {observe} from './activity'
import {covers,moment,wind} from './reel'
import type {Reel} from './reel'
import {BranchDialog,Diagnostics,Lineage} from './History'
import {BackendPanel} from './BackendPanel'
import {activePresetLabel,hasRustChoices} from './backend'
import {Setup, Catalog, Frame, Piece, Soldier, Mode, Point, preset, uid, valid, snap, paint, teamMap, parseSetup, rates, fmtSpeed, time, Replay, Meta} from './model'
import {Palette, draftFrame} from './Palette'
import {Gallery} from './Gallery'
import {Lobby,Modal,ArmySettings,FieldSettings,Pick} from './forms'
import {Rail,SeatStats} from './Rail'
import Trends from './Trends'
import {Scripts} from './Scripts'
import './theme.css'

type Dialog='army'|'field'|'stats'|'files'|'examples'|'replays'|'help'|'gallery'|'clear'|'scripts'|'branch'|null
const examples=[
  ['pass','塔前交锋','弩兵、骑士和冲车迎战长枪兵、掷矛手与箭塔',Castle],
  ['duel','远程对射','32 名步弓手迎战 32 名掷矛手',Crosshair],
  ['choke','狭口突破','骑兵穿越狭口，正面迎战长枪兵',Shield],
  ['sea','舰队遭遇','战舰与喷火船在开阔水域交锋',Anchor],
  ['shore','岸堡封锁','岸边城堡与舰队阻击炮舰和喷火船',Flag],
  ['empty','空白战场','清空预设，手动布置新的战斗',Plus],
] as const

function Studio(){
  const [notice,notify]=useState(''),noticeTimer=useRef(0)
  function toast(s:string){notify(s);clearTimeout(noticeTimer.current);noticeTimer.current=window.setTimeout(()=>notify(''),4700)}
  const api=useStudio(toast)
  return <>{api.catalog?<Workspace api={api} profiles={api.catalog} toast={toast}/>:<div className="loader"><Castle/>正在连接本机模拟器…</div>}
    {notice&&<div role="status" className="toast"><span>{notice}</span><button onClick={()=>notify('')}><X/></button></div>}</>
}

function Workspace({api,profiles,toast}:{api:ReturnType<typeof useStudio>;profiles:{match:Catalog;arena:Catalog};toast:(v:string)=>void}){
  const {ready,send,live,latest,history,native}=api
  const arenaTypes=useMemo(()=>new Map(profiles.arena.units.map(u=>[u.kind,u])),[profiles])
  const matchTypes=useMemo(()=>new Map(profiles.match.units.map(u=>[u.kind,u])),[profiles])
  const [arena,setArena]=useState(()=>{const d=preset('arena','pass',arenaTypes);return d.units.every(u=>arenaTypes.has(u.kind))?d:preset('arena','empty')})
  const [lobby,setLobby]=useState(()=>preset('match'))
  const [mode,chooseMode]=useState<Mode>('arena'),[dialog,show]=useState<Dialog>(null),[busy,setBusy]=useState(false)
  const [owner,setOwner]=useState(1),[brush,arm]=useState<Soldier|null>(null),[mark,terrain]=useState<string|null>(null)
  const [selection,select]=useState<string[]>([]),[count,countChange]=useState(1),[follow,track]=useState(false)
  const past=useRef<Setup[]>([]),future=useRef<Setup[]>([])
  const importRef=useRef<HTMLInputElement>(null)
  const [manipulate,edit]=useState(false),[speed,rate]=useState(1)
  const [replays,files]=useState<string[]>([])
  const [record,open]=useState<Replay&{name:string;points:number[];reason:string;reel:Reel|null}|null>(null)
  const nativeInfo=native||profiles.match.native
  const selectedBackend=nativeInfo?.selected||'python'
  function selectBackend(id:string){
    if(busy||!ready||live)return
    void req('backend',{backend:id})
  }
  const meta=record?.meta||live?.meta
  const cfg=meta?.config||(mode==='arena'?arena:lobby)
  const editing=!meta, standard=cfg.mode==='match', closed=!!live?.status.result||!!live?.status.error
  const isDraft=editing&&!standard
  // Rules and modules of the match on screen, or of the mode that is being set up.
  const catalog=profiles[cfg.mode]
  const types=standard?matchTypes:arenaTypes
  const ghost=useMemo(()=>draftFrame(arena,arenaTypes),[arena,arenaTypes])
  const frames=record?.frames||history.current
  const pace=record?speed:live?.status.speed??speed,hz=meta?.hz??4
  // One cursor over recorded frames. The simulator only runs at the live front.
  const reel=record?record.reel:api.reel.current
  const line=useTimeline({id:record?record.name:meta?.run?.id||'draft',frames,start:record?record.frames[0].tick:null,
    hz,speed:pace,known:tick=>covers(reel,tick),front:()=>{if(live&&!record&&!closed)run(true)}})
  const replaying=!!record||!line.live
  const playing=line.on||!replaying&&!!live?.status.running
  const picture=(replaying?frames[line.index]:live?.frame)||live?.frame||ghost
  // Between two pictures the recorded deeds of the tick are shown on the last one.
  const frame=useMemo(()=>replaying?moment(picture,reel,line.tick,hz):picture,[picture,reel,replaying,line.tick,hz])
  const at=replaying?line.index:frames.length-1
  // Only frames up to the shown one. The draft is not a recorded frame and has no past.
  const seen=useMemo(()=>frames[at]===picture?observe(frames,at,hz,types):undefined,[picture,frames,at,hz,types])
  const timed=isDraft||!meta||covers(reel,frame.tick)
  const seats=cfg.seats
  const colors=useMemo(()=>teamMap(seats,'color'),[seats]),names=useMemo(()=>teamMap(seats,'name'),[seats])
  const selected=frame.units.filter(u=>selection.includes(uid(u)))
  const pausedEdit=!!live&&!closed&&!playing&&manipulate&&line.live&&live.seat===null
  const allowed=isDraft||pausedEdit
  const points=record?record.points:live?.points||[]
  const manual=!!(record?.summary.interventions.length||live?.status.edits)
  function clear(){select([]);arm(null);terrain(null);track(false)}
  function setPanel(n:number){clear();setOwner(n)}
  function setKeys(keys:string[]){arm(null);terrain(null);select(keys);track(false)}
  function setBrush(s:Soldier|null){clear();arm(s)}
  function change(c:Setup){
    if(c.mode==='match')return setLobby(c)
    past.current=[...past.current.slice(-59),arena];future.current=[];setArena(c)
  }
  function historyMove(redo=false){
    const from=redo?future:past,to=redo?past:future
    const next=from.current.pop()
    if(next){to.current.push(arena);setOwner(1);setArena(next);clear()}
  }
  function resetForm(c:Setup){
    clear();setOwner(1);countChange(1);chooseMode(c.mode)
    if(c.mode==='arena'){change(c)}else setLobby(c)
    show(null);edit(false)
  }
  async function req(op:string,data:Record<string,unknown>={}){
    try{return await send(op,data)}catch(e){toast((e as Error).message);return undefined}
  }
  async function begin(config:Setup=cfg){
    if(busy||!ready)return
    if(config.mode==='arena'){
      const invalid=valid(config.units,[],config.rows,types)
      if(invalid)return toast(invalid)
      const i=config.seats.findIndex((s,i)=>!config.units.some(u=>u.owner===i+1))
      if(i>=0)return toast('请先为 '+config.seats[i].name+' 放置单位')
    }
    setBusy(true)
    try{
      if(live&&!live.saved&&(live.frame.tick>0||live.status.edits)&&await req('save')===undefined)return
      const backendArg=hasRustChoices(nativeInfo)?{backend:selectedBackend}:{}
      const state=await req('load',{config,speed:pace,...backendArg})
      if(!state)return
      clear();show(null);open(null);edit(false);setOwner(1)
      await req('play')
    }finally{setBusy(false)}
  }
  function scrub(tick:number){
    if(!record&&wanted())run(false)
    line.seek(tick);clear();edit(false)
  }
  // Commands are answered in order. Until then a second click acts on the intended state, not the old one.
  const intent=useRef<{on:boolean}|null>(null)
  const wanted=()=>intent.current?.on??!!latest.current?.status.running
  function run(on:boolean){
    const mine=intent.current={on}
    void req(on?'play':'pause').finally(()=>{if(intent.current===mine)intent.current=null})
  }
  function toggle(){
    if(editing)return void begin()
    if(line.on)return line.hold()
    clear();edit(false)
    // A finished run or replay starts over from its record. Only 重新演练 starts another match.
    if(record||closed)return line.play(line.index===frames.length-1?frames[0].tick:line.tick)
    if(!line.live)return line.play()
    run(!wanted())
  }
  function toBranch(){
    if(line.on)line.hold()
    else if(!replaying&&wanted())run(false)
    clear();edit(false);show('branch')
  }
  async function branch(tick:number){
    if(busy)return
    setBusy(true)
    try{
      const backendArg=record&&hasRustChoices(nativeInfo)?{backend:selectedBackend}:{}
      const next=await req('branch',record?{replay:record.name,tick,speed:pace,...backendArg}:{tick})
      if(!next)return
      clear();open(null);edit(false);show(null);setOwner(1)
      toast('已从 '+time(tick/hz)+' 创建分支，原对局保留在回放库')
    }finally{setBusy(false)}
  }
  function setSpeed(n:number){rate(n);if(live)void req('speed',{speed:n})}
  function step(decision=false){
    if(replaying)return line.seek(line.tick+1)
    if(live&&!playing&&!closed)void req(decision?'decision':'tick')
  }
  async function leave(){
    if(busy)return
    setBusy(true)
    try{
      if(live){
        if(!live.saved&&(live.frame.tick>0||live.status.edits)&&await req('save')===undefined)return
        if(await req('clear')===undefined)return
      }
      open(null);resetForm(cfg)
    }finally{setBusy(false)}
  }

  function deploy(pieces:Piece[]){
    if(isDraft){
      if(arena.units.length+pieces.length>1500)return toast('最多部署 1500 个对象')
      change({...arena,units:[...arena.units,...pieces]})
    }else if(pausedEdit&&pieces.length){
      void req('edit',{change:{op:'add',owner,kind:pieces[0].kind,points:pieces.map(u=>u.pos)}})
    }
  }
  function move(keys:string[],[dx,dy]:Point){
    const items=frame.units.filter(u=>keys.includes(uid(u)))
    function shifted(u:{kind:string;pos:Point}){return snap([u.pos[0]+dx,u.pos[1]+dy],types.get(u.kind)!)}
    if(isDraft){
      const indices=new Set(items.map(u=>+u.id))
      change({...arena,units:arena.units.map((u,i)=>indices.has(i)?{...u,pos:shifted(u)}:u)})
    }else if(pausedEdit)void req('edit',{change:{op:'move',units:items.map(u=>({owner:+u.owner,id:Number(u.id.slice(1)),pos:shifted(u)}))}})
  }
  function patch(changes:Partial<Piece>){
    if(!isDraft)return
    const keys=new Set(selected.map(u=>+u.id))
    const units=arena.units.map((u,i)=>keys.has(i)?{...u,...changes}:u)
    change({...arena,units});select([...keys].map(k=>units[k].owner+':'+k))
  }
  function remove(){
    if(!isDraft||!selection.length)return
    const keys=new Set(selected.map(u=>+u.id))
    change({...arena,units:arena.units.filter((_,i)=>!keys.has(i))});clear()
  }
  function duplicate(){
    if(!isDraft||!selected.length)return
    if(arena.units.length+selected.length>1500)return toast('最多部署 1500 个对象')
    for(let offset=1;offset<Math.max(arena.rows.length,arena.rows[0].length);offset++){
      for(const [dx,dy] of [[offset,0],[-offset,0],[0,offset],[0,-offset]]){
        const extra=selected.map(u=>({...arena.units[+u.id],pos:[u.pos[0]+dx,u.pos[1]+dy] as Point}))
        if(!valid(extra,arena.units,arena.rows,types)){
          deploy(extra);select(extra.map((u,i)=>u.owner+':'+(arena.units.length+i)));return
        }
      }
    }
    toast('附近没有足够的空位')
  }
  function paintCells(cells:Point[]){
    if(!isDraft||!mark)return
    change({...arena,rows:paint(arena.rows,cells,mark)})
  }
  async function library(){
    if(live)return
    show('replays')
    try{files(await listReplays())}catch(e){toast((e as Error).message)}
  }
  async function inspect(name:string){
    setBusy(true)
    try{
      const [data,exact]=await Promise.all([readReplay(name),readPoints(name)])
      if(data.schema!=='sim.studio.v1'||!data.frames.length)throw Error('回放文件格式无效')
      const profile=profiles[data.meta.config.mode]
      if(!profile||data.meta.rules!==profile.rules||data.meta.mechanics!==profile.mechanics)
        throw Error('此回放没有使用当前核验的转换档和配套机制')
      parseSetup(data.meta.config,profiles,true)
      clear();setOwner(1);edit(false);show(null);open({...data,...exact,name,reel:wind(data.actions)})
    }catch(e){toast((e as Error).message)}finally{setBusy(false)}
  }
  async function loadFile(file:File){
    if(file.size>1024*1024)return toast('请导入小于 1 MB 的场景文件')
    try{resetForm(parseSetup(JSON.parse(await file.text()),profiles));toast('已载入场景')}
    catch(e){toast((e as Error).message)}
  }
  useEffect(()=>{
    function key(e:KeyboardEvent){
      const el=e.target as HTMLElement
      // The timeline keeps focus after a drag. Space must still start playback there.
      if(dialog||e.repeat||el?.matches?.('input:not([type=range]),textarea,select'))return
      if(e.key==='Escape'){clear();edit(false);if(!record)line.leave()}
      else if(e.code==='Space'){e.preventDefault();if(el?.tagName==='BUTTON')el.blur();toggle()}
      else if(e.key==='Delete'||e.key==='Backspace')remove()
      else if(e.ctrlKey||e.metaKey){
        if(e.key==='d'){e.preventDefault();duplicate()}
        else if(isDraft&&['z','y'].includes(e.key)){e.preventDefault();historyMove(e.key==='y'||e.shiftKey)}
      }
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  })
  const state=live?.status
  const result=record?line.index===record.frames.length-1?record.summary.status.result:null:state?.result
  const resultText=result?.status==='win'?result.winners.map(k=>names[k]).join('、')+' 获胜':result?.status==='draw'?'平局':'达到时限 · 未决'
  const badge=line.on?'回放中':record?'回放 · 暂停':replaying?'历史画面 · 暂停':isDraft?'部署':closed?'实时 · 已结束':playing?'实时推演':pausedEdit?'人工干预':'实时 · 暂停'
  const title=isDraft?cfg.rows[0].length+' × '+cfg.rows.length:time(frame.tick/hz)
  const bodyLeft=pausedEdit||isDraft?<Palette cfg={cfg} types={standard?matchTypes:arenaTypes} owner={owner} choose={setPanel} settings={()=>show('army')} brush={brush} arm={setBrush} mark={mark}
    terrain={t=>{clear();terrain(t===mark?null:t)}} count={count} setCount={countChange} live={pausedEdit}/>:meta&&<aside className="panel watch">
      <div className="panelTitle"><h2><Crosshair/>观战</h2><button className="icon" title="统计" onClick={()=>show('stats')}><BarChart3/></button></div>
      <div className="panelScroll">
        {live&&<Pick label="观察视角" value={String(live.seat??'all')} options={{all:'全图视角',...names}}
          onChange={v=>{clear();line.leave();void req('view',{seat:v==='all'?null:+v})}}/>}
        <h3 className="subhead">参战阵营</h3>
        {frame.stats.map(row=><button key={row.owner} className="factionSummary" style={{'--team':colors[row.owner]} as React.CSSProperties}
            onClick={()=>setKeys(frame.units.filter(u=>u.owner===row.owner).map(uid))}>
          <div><Shield size={19} fill={colors[row.owner]}/><b>{names[row.owner]}</b><span>{row.defeated?'出局':row.team?'队伍 '+row.team:'独立'}</span></div>
          <div><span>兵力</span><b>{row.forces}</b><span>战损</span><b>{row.fallen}</b></div>
          <div className="meter"><div style={{width:(row.forces*100/Math.max(1,row.fallen+row.forces))+'%',background:colors[row.owner]}}/></div>
        </button>)}
        <h3 className="subhead">演练信息</h3>
        <div className="infoRow"><span>规则包</span><b>{meta.provenance||meta.label}</b></div>
        <div className="infoRow"><span>随机种子</span><b>{cfg.seed}</b></div>
        <div className="infoRow"><span>物理频率</span><b>{meta.hz} Hz</b></div>
        <div className="infoRow"><span>干预记录</span><b>{record?.summary.interventions.length??state?.edits??0} 次</b></div>
        <BackendPanel live={record?null:live} record={record}/>
        <Lineage meta={meta}/>
        {manual&&<p className="warn">本场含人工操作</p>}
        {live&&<>
          {!closed&&!playing&&line.live&&!live.seat&&<button className="outline full" onClick={()=>{clear();edit(true)}}><Pencil/>干预演练</button>}
          <button className="outline full" disabled={!ready||!!live.saved} onClick={()=>void req('save')}><Save/>{live.saved?'已保存回放':'暂停并保存'}</button>
          {live.saveError&&<p className="warn">{live.saveError}</p>}
          {playing&&<p className="hint">暂停后可在全图视角增援或移动部队。</p>}
          <Diagnostics live={live} frames={frames} shown={frame} source={badge} connected={ready}/>
        </>}
      </div>
    </aside>
  return <div className="app">
    <header className="topbar">
      <div className="brand"><div className="crest"><Castle/></div><span>AOE2 <b>SIM</b><small>STUDIO</small></span></div>
      {editing?<nav>
        <button aria-pressed={mode==='arena'} onClick={()=>{chooseMode('arena');clear()}}><Swords/>自由布兵</button>
        <button aria-pressed={mode==='match'} onClick={()=>{chooseMode('match');clear()}}><Castle/>常规对局</button>
        <button onClick={()=>void library()}><History/>回放库</button>
      </nav>:<nav><button onClick={()=>void leave()} disabled={busy}><ArrowLeft/>{record?'载入配置':'返回配置'}</button>
        {record&&<button onClick={()=>void library()}><History/>回放库</button>}
        <button onClick={()=>show('stats')}><BarChart3/>数据统计</button>
      </nav>}
      <div className="end">
        <span className={'connection '+(ready?'ok':'')}><i/>{ready?'本机已连接':'正在重连'}</span>
        <button className="icon" title="操作说明" onClick={()=>show('help')}><BookOpen/></button>
        <input type="file" hidden accept=".json,application/json" ref={importRef} onChange={e=>{if(e.target.files?.length)void loadFile(e.target.files[0]);e.target.value=''}}/>
        {editing&&<button className="outline openFile" onClick={()=>importRef.current?.click()}><FolderOpen/>载入</button>}
        <button className="outline" title="保存场景" onClick={()=>saveFile(cfg,'aoe2-'+cfg.mode+'-'+cfg.seed+'.json')}><Download/><span>保存场景</span></button>
        {editing&&<button className="primary launch" disabled={busy||!ready} onClick={()=>void begin()}><Play fill="currentColor"/>{busy?'正在加载…':'开始演练'}</button>}
      </div>
    </header>
    {standard&&editing?<Lobby cfg={lobby} catalog={profiles.match} change={change} start={()=>void begin()} ready={ready&&!busy} manage={()=>show('scripts')}
      native={nativeInfo} selectedBackend={selectedBackend} onSelectBackend={selectBackend}/>:<>
      <div className="content">
        {bodyLeft}
        <main className="central">
          <div className="sceneHead">
            <div className="sceneName">
             {isDraft?<button className="scenePick" onClick={()=>show('examples')}><MapIcon/>场景预设<ChevronDown/></button>:
             <span><Swords/>{standard?'常规对局':'自由布兵'} {record?'· 回放':''}</span>}
             <div className="vertical"/>
             <span className="sourceTag" title={(meta?.label||catalog.label)+' · '+(meta?.rules||catalog.rules)}>{meta?.provenance||catalog.provenance}</span>
             <span>{frame.units.length} 个对象</span>
             {manual&&<small className="warn">已干预</small>}
            </div>
            <div className="row">
             {isDraft?<><button title="地图与规则" onClick={()=>show('field')}><Settings2/>战场设置</button>
               <button title="清空全部单位" disabled={!cfg.units.length} onClick={()=>show('clear')}><Eraser/>清空</button></>:
               <>{pausedEdit&&<button className="accent" onClick={()=>{clear();edit(false)}}><Check/>完成干预</button>}
               {live&&!record&&replaying&&<button className="accent" onClick={line.leave}>返回实时</button>}
               <button className="branch" disabled={busy||!ready} title="从完整保存的状态开始新的对局，原对局不变" onClick={toBranch}><GitBranch/>从此处分支</button>
               {live&&<button disabled={busy} onClick={()=>void begin()}><RotateCcw/>重新演练</button>}</>}
            </div>
          </div>
          <Board rows={meta?.rows||cfg.rows} seed={cfg.seed} types={types} colors={colors} frame={frame} selection={selection} select={setKeys}
            brush={allowed?brush:null} mark={mark} interactive={allowed} inEditor={isDraft} count={count} owner={owner}
            cancel={clear} place={deploy} move={move} paint={paintCells} error={toast} playing={playing} exact={replaying} seen={seen} reel={reel} clock={line.clock} speed={pace} hz={hz}
            calm={live?.display==='fast'&&!pace&&!replaying} fog={!!live?.seat} names={names} label={title} status={badge} resetId={meta?.run?.id||meta?.initial||'draft'} follow={follow}
            undo={past.current.length?()=>historyMove():undefined} redo={future.current.length?()=>historyMove(true):undefined}/>
          {state?.error?<div className="errorBar"><CircleAlert/>{state.error}</div>:result&&(record||line.live)?<div className="resultBar"><Flag/>{resultText}<button onClick={()=>show('stats')}>查看统计 <ChevronRight/></button></div>:null}
          <div className="sceneFoot">
            {allowed?<><MousePointer2/><span>{brush?'点击地图部署 · 右键结束':mark?'拖动绘制地形 · 右键结束':'拖动框选 · 滚轮缩放 · Alt 拖动平移'}</span><small>{isDraft?'Ctrl + D 复制 · Del 删除':'本次修改会被记录'}</small></>:<>
              <Clock3/><span>{time(frame.tick/hz)} / {time((meta?.limit||0)/hz)}</span>
              <input type="range" aria-label="时间轴" min={frames[0]?.tick??0} max={Math.max((frames[0]?.tick??0)+1,frames[frames.length-1]?.tick??1)} value={line.tick} onChange={e=>scrub(+e.target.value)} disabled={frames.length<=1}/>
              <small>第 {frame.tick} 拍{points.includes(frame.tick)?' · 可精确恢复':''}{picture.tick!==frame.tick?' · 位置与数值取自第 '+picture.tick+' 拍':''}</small>
              {!timed&&<span className="warn" title="这段记录没有保存逐拍动作事件。只显示采样时刻的状态，两次采样之间的出手和作业节奏无法还原。">动作时序未记录</span>}
            </>}
          </div>
        </main>
        <Rail cfg={cfg} frame={frame} seen={seen} catalog={profiles[cfg.mode]} types={types} selected={selected} brush={allowed?brush:null} field={()=>show('field')}
          manage={()=>show('army')} clear={clear} setOwner={setPanel} owner={owner} onSelect={setKeys} patch={patch} copy={duplicate}
          remove={remove} editing={isDraft} meta={meta} follow={follow} toggleFollow={()=>track(!follow)} stats={()=>show('stats')} seatView={!!live?.seat&&!record}
          native={nativeInfo} selectedBackend={selectedBackend} backendBusy={busy||!ready||!!live} onSelectBackend={selectBackend}/>
      </div>
      <footer className="bar">
        <div className="transport">
          <button className="play" title={playing?'暂停 · Space':editing?'开始 · Space':replaying?'从此处回放 · Space':closed?'从头回放 · Space':'继续推演 · Space'} disabled={busy||!record&&line.live&&!ready} onClick={toggle}>
            {playing?<Pause fill="currentColor"/>:closed&&line.live&&!record?<RotateCcw/>:<Play fill="currentColor"/>}
          </button>
          <button title="单步 · 物理拍" disabled={editing||playing||(record?line.index===frames.length-1:line.live&&closed)} onClick={()=>step()}><StepForward/></button>
          <button title="下一决策点" disabled={editing||playing||replaying||closed} onClick={()=>step(true)}><SkipForward/></button>
          <b className="clock">{time(frame.tick/hz)}</b>
        </div>
        <div className="rateGroup"><Gauge/><span>倍速</span><div className="rateButtons">{rates.map(r=><button key={r} aria-pressed={pace===r} onClick={()=>setSpeed(r)}>{fmtSpeed(r)}</button>)}</div>
          {live&&!record&&!pace&&<div className="rateButtons" role="group" aria-label="最大倍速的显示方式" title="只改变画面刷新，不改变模拟、决策、录制和恢复点。流畅显示每秒最多 25 张画面，尽快模拟每秒最多 4 张">
            {([['smooth','流畅显示'],['fast','尽快模拟']] as const).map(([k,name])=><button key={k} aria-pressed={(live.display||'smooth')===k} onClick={()=>void req('display',{display:k})}>{name}</button>)}</div>}</div>
        <div className="rateEnd">
         {live&&playing&&!replaying?<><i className="dot on"/><span title="对局时间与真实时间之比，按实际推进的拍数计算，不是画面帧率">实际</span> <b>{live.actual?live.actual+'×':'测量中'}</b></>:replaying?<span>{line.on?'按 '+fmtSpeed(pace)+' 回放':'历史画面'}{live&&!record?' · 前沿 '+time(live.frame.tick/hz):''}</span>:isDraft?<><span className="key">Space</span>开始 / 暂停</>:<span>{state?.result?'演练结束':'已暂停'}</span>}
        </div>
      </footer>
    </>}
    {dialog==='army'&&<ArmySettings cfg={cfg} owner={owner} catalog={catalog} close={()=>show(null)} apply={(c,n)=>{change(c);setPanel(n);show(null)}}/>}
    {dialog==='field'&&<FieldSettings cfg={cfg} close={()=>show(null)} apply={resetForm}/>}
    {dialog==='clear'&&<Modal title="清空部队与建筑？" close={()=>show(null)}>
      <p>保留地形和阵营配置。清空后可用 Ctrl + Z 撤销。</p>
      <footer><button className="outline" onClick={()=>show(null)}>取消</button><button className="primary" onClick={()=>resetForm({...cfg,units:[]})}>清空对象</button></footer></Modal>}
    {dialog==='examples'&&<Modal title="选择演练场景" close={()=>show(null)}>
      <div className="examples">{examples.map(([key,name,desc,Icon])=>{
        const opt=preset('arena',key,types),ok=opt.units.every(u=>types.has(u.kind))
        return <button className="example" key={key} disabled={!ok} onClick={()=>resetForm(opt)}><Icon/><span><b>{name}</b><small>{ok?desc:'当前规则缺少所需兵种'}</small></span><ChevronRight/></button>
      })}</div>
    </Modal>}
    {dialog==='stats'&&meta&&<Modal title="战局统计" close={()=>show(null)} wide>
      <Trends samples={frames.map(f=>({tick:f.tick,stats:f.stats}))} hz={hz} colors={colors} names={names}
        onSeek={(tick:number)=>{scrub(tick);show(null)}}/>
      <p className="hint">{record?'按存档采样帧显示走势。':'显示当前视角最近的观测。完整走势请在回放库查看。'}{manual?' 本场含人工干预。':''}</p>
    </Modal>}
    {dialog==='scripts'&&<Scripts catalog={profiles.match} reload={api.reload} toast={toast} close={()=>show(null)}/>}
    {dialog==='branch'&&meta&&<BranchDialog tick={frame.tick} hz={hz} busy={busy||!ready} saved={!!record} close={()=>show(null)} start={t=>void branch(t)}
      backendLabel={record?activePresetLabel(nativeInfo,selectedBackend):(live?.meta.backend?.label||live?.backend?.label)}
      points={live&&!record&&line.live&&!playing&&!closed&&!live.pointsError?[...new Set([...points,frame.tick])]:points}
      reason={record?record.reason:live?.pointsError||''}/>}
    {dialog==='help'&&<Modal title="演练指南" close={()=>show(null)}>
      <div className="guide"><p><b>自由布兵</b>　选阵营，再点兵种和地图。框选部队后可以拖动、修改属性、复制或删除。用阵营设置调整队伍、科技和阵型。</p>
      <p><b>操控</b>　空格开始或暂停。滚轮缩放，Alt 拖动平移。右键或 Esc 取消放置。Ctrl + D 复制，Ctrl + Z 撤销，Ctrl + Y 重做。</p>
      <p><b>倍速</b>　「实际」是对局时间与真实时间之比，不是画面帧率。单位多时，模拟本身可能达不到所选倍速。选「最大」后可在「流畅显示」和「尽快模拟」之间切换：只改变画面刷新，每一拍、每次决策和录制都不变。</p>
      <p><b>临场调整</b>　暂停时选择全图视角，点击「干预演练」。增援和移动会写入回放记录。拖动时间轴查看历史后，继续会按所选倍速回放已记录的画面，播到前沿再接着推演。「返回实时」直接回到前沿。</p>
      <p><b>从此处分支</b>　用当时完整保存的世界和 AI 状态另开一局。只有画面的时刻会列出邻近的精确恢复点。原对局和回放不变。</p>
      <p><b>常规对局</b>　内置策略通过决策间隔调整难度。挂载的 PER 脚本接收各自的难度条件。所有 AI 只读取本席视野。</p>
      <p><b>单位动作</b>　动作来自每拍实际执行的结果，出手、作业快慢和卸货等都按真实发生的拍显示：走路、砍树、采矿、建造、携货和攻击各不相同，空手站立表示没有作业。小字 z 标出闲置的村民。敌方单位只按看得见的位移显示走动，其余活动未知。<button className="outline" onClick={()=>show('gallery')}>查看全部单位动作</button></p>
      <p><b>数据</b>　两个模式共用同一套联合转换档。点选兵种可查看基础攻击、克制加成、范围和逐项伤害计算，开战后点选单位查看科技和文明生效后的属性。地图左下角可切换攻击范围和范围伤害圈。</p>
      <p><b>记录</b>　「保存场景」导出开局配置。完整对局结束或返回配置时写入本机回放库。保存回放会包含全图信息。</p></div>
      <div className="infoCard">{profiles[cfg.mode].provenance} · {profiles[cfg.mode].units.length} 个对象类型 · {profiles[cfg.mode].rules.slice(0,12)}<br/>模拟器用于实验，结果仍需实机校准。</div>
    </Modal>}
    {dialog==='gallery'&&<Modal title="单位动作一览" close={()=>show(null)} wide><Gallery catalog={catalog} mode={cfg.mode} color={cfg.seats[owner-1]?.color||'#4a9bff'}/></Modal>}
    {dialog==='replays'&&<Modal title="本机回放库" close={()=>show(null)}>
      <p className="hint">最近 100 场演练，按保存时间排列。打开后可以回放、查看统计或重新载入开局配置。</p>
      <div className="replayList">{replays.length?replays.map(name=><button className="example" key={name} disabled={busy} onClick={()=>void inspect(name)}>
        <History/><span><b>{replayDate(name)}</b><small>{name}</small></span><Play/></button>):<p className="empty">还没有保存的演练</p>}</div>
    </Modal>}
  </div>
}

function replayDate(name:string){
  const t=name.replace(/^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d).*$/,'$1-$2-$3T$4:$5:$6Z')
  return new Date(t).toLocaleString('zh-CN',{hour12:false})
}

createRoot(document.getElementById('root')!).render(<Studio/>)
