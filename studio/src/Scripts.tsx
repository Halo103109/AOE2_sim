import React,{useEffect,useRef,useState} from 'react'
import {ArrowLeft,Check,ChevronDown,CircleAlert,FileCode2,FolderOpen,FolderArchive,Replace,ShieldCheck,Trash2} from 'lucide-react'
import {Modal} from './forms'
import {Catalog} from './model'
import * as ai from './imports'
import './scripts.css'

const short=(digest:string|null)=>digest?digest.slice(0,12):'文件夹，未固定'
const verdict={ok:'可以登记',limited:'可以登记，但有已知缺口',blocked:'不能登记'}

function Select({label,value,onChange,children}:{label:string;value:string;onChange:(v:string)=>void;children:React.ReactNode}){
  return <label>{label}<div className="pick"><select aria-label={label} value={value} onChange={e=>onChange(e.target.value)}>{children}</select><ChevronDown size={14}/></div></label>
}

export function Scripts({catalog,reload,toast,close}:{catalog:Catalog;reload:()=>Promise<void>;toast:(s:string)=>void;close:()=>void}){
  const [listing,setListing]=useState<ai.Listing>(),[error,fail]=useState(''),[busy,setBusy]=useState('')
  const [stage,setStage]=useState<ai.Selection|null>(null),[choice,setChoice]=useState(ai.blank)
  const [roots,setRoots]=useState<ai.Roots|null>(null),[report,setReport]=useState<ai.Report|null>(null)
  const [label,setLabel]=useState(''),[version,setVersion]=useState(''),[accept,setAccept]=useState(false)
  const [replacing,setReplacing]=useState<ai.Package|null>(null),[taken,setTaken]=useState<ai.Taken|null>(null)
  const [removing,setRemoving]=useState('')
  const folder=useRef<HTMLInputElement>(null),zip=useRef<HTMLInputElement>(null),file=useRef<HTMLInputElement>(null)
  const token=useRef(''),open=useRef(true),upload=useRef<AbortController>()
  const civs=Object.fromEntries(catalog.civs.map(c=>[c.kind,c.label]))
  const refresh=()=>ai.list().then(v=>{if(open.current)setListing(v)})
  useEffect(()=>{
    open.current=true
    refresh().catch(e=>fail(e.message))
    // Leaving the dialog cancels the import. Nothing has been saved at that point.
    return ()=>{open.current=false;upload.current?.abort();if(token.current)void ai.cancel(token.current)}
  },[])
  async function run(name:string,task:()=>Promise<void>){
    if(busy)return
    setBusy(name);fail('');setTaken(null)
    try{await task()}catch(e){
      if(!open.current||(e as Error).name==='AbortError')return
      if(e instanceof ai.Taken)setTaken(e)
      fail((e as Error).message)
    }finally{if(open.current)setBusy('')}
  }
  function back(){
    if(token.current)void ai.cancel(token.current)
    token.current='';setStage(null);setReport(null);setReplacing(null);setTaken(null);fail('')
  }
  function edit(patch:Partial<ai.Choice>){setChoice(c=>({...c,...patch}));setReport(null);setAccept(false);fail('')}
  function useRoots(entry:string,r:ai.Roots|null){setRoots(r);edit({entry,per_root:r?.per_root??'',xs_root:r?r.xs_root:null})}
  function pick(kind:'folder'|'zip'|'file',input:HTMLInputElement){
    const files=[...input.files||[]]
    input.value=''
    if(files.length)void run('select',async()=>{
      upload.current=new AbortController()
      const next=await ai.select(kind,files,upload.current.signal)
      if(!open.current)return void ai.cancel(next.token)
      token.current=next.token
      setStage(next);setReport(null);setAccept(false);setChoice(ai.blank)
      setLabel(replacing?.label??next.label);setVersion(next.version)
      useRoots(next.entry??'',next.entry?next.roots[next.entry]??null:null)
    })
  }
  const chooseEntry=(entry:string)=>{
    useRoots(entry,null)
    if(entry&&stage)void run('roots',async()=>useRoots(entry,stage.roots[entry]??await ai.roots(stage.token,entry)))
  }
  const body=stage?ai.request(stage.token,choice):undefined
  const inspect=()=>run('check',async()=>{const r=await ai.check(body);if(open.current)setReport(r)})
  const save=(target=replacing)=>run('commit',async()=>{
    await ai.commit({token:stage!.token,check:report!.id,label,version,replace:target?.key??null,accept})
    token.current=''
    await Promise.all([reload(),refresh()])
    toast((target?'已替换 ':'已登记 ')+(label+' '+version).trim()+'，可在席位的控制器中选择')
    if(open.current)back()
  })
  const drop=(p:ai.Package)=>run('remove',async()=>{
    await ai.remove(p.key);setRemoving('')
    await Promise.all([reload(),refresh()])
    toast('已删除导入副本，原文件未改动')
  })
  const owner=taken?.key?listing?.packages.find(p=>p.key===taken.key):undefined
  const inputs=<>
    <input ref={folder} type="file" hidden multiple aria-label="AI 文件夹" {...{webkitdirectory:''}} onChange={e=>pick('folder',e.target)}/>
    <input ref={zip} type="file" hidden accept=".zip" aria-label="AI 压缩包" onChange={e=>pick('zip',e.target)}/>
    <input ref={file} type="file" hidden accept=".per,.per2" aria-label="AI 入口文件" onChange={e=>pick('file',e.target)}/>
  </>
  const warning=error&&<div className="importError" role="alert"><CircleAlert/><span>{error}</span>
    {owner&&report&&<button className="outline" disabled={!!busy} onClick={()=>void save(owner)}><Replace/>替换现有「{taken!.label}」</button>}</div>

  if(!stage)return <Modal title="外部 AI" close={close} wide>
    {inputs}
    <p className="hint">选择本机上你有权使用的 PER + XS 脚本。Studio 只在本机保存一份脚本副本，不修改原文件，也不上传到网络。</p>
    {listing&&!listing.enabled&&<div className="importError" role="alert"><CircleAlert/><span>{listing.reason}</span></div>}
    {replacing&&<p className="warn">为「{(replacing.label+' '+replacing.version).trim()}」选择新的内容。登记前不会改动现有版本。 <button onClick={()=>setReplacing(null)}>取消替换</button></p>}
    <div className="importPick">
      <button className="outline" disabled={!!busy||!listing?.enabled} onClick={()=>folder.current?.click()}><FolderOpen/>选择文件夹</button>
      <button className="outline" disabled={!!busy||!listing?.enabled} onClick={()=>zip.current?.click()}><FolderArchive/>选择 ZIP</button>
      <button className="outline" disabled={!!busy||!listing?.enabled} onClick={()=>file.current?.click()}><FileCode2/>选择入口 PER</button>
      {busy==='select'&&<><span role="status">正在读取…</span><button onClick={()=>upload.current?.abort()}>取消</button></>}
    </div>
    {warning}
    <h3 className="subhead">已挂载脚本 <small>{listing?.packages.length??0} 个</small></h3>
    <div className="scriptRows">{listing?.packages.map(p=><div className="scriptRow" key={p.key} data-key={p.key}>
      <div><b>{p.label}</b> <span>{p.managed?p.version||'未注明版本':'手写清单'}</span>
        <small>{p.entry} · 摘要 <code title={p.digest??''}>{short(p.digest)}</code> · {p.civ?'仅 '+(civs[p.civ]??p.civ):p.require_civ?'仅已核验文明':'任意文明'} · {p.approximate?'实验近似':'严格运行'} · {p.gather?'辅助派工':'无辅助派工'}{p.status==='limited'?' · 有已知缺口':''}</small>
        {p.error&&<small className="warn">不可用：{p.error}</small>}</div>
      {p.managed&&(removing===p.key?<><button className="danger" disabled={!!busy} onClick={()=>void drop(p)}><Trash2/>确认删除</button><button onClick={()=>setRemoving('')}>保留</button></>:<>
        <button disabled={!!busy||!listing.enabled} onClick={()=>{setReplacing(p);fail('')}}><Replace/>替换</button>
        <button className="danger" disabled={!!busy||!listing.enabled} onClick={()=>setRemoving(p.key)}><Trash2/>删除</button></>)}
    </div>)}{listing&&!listing.packages.length&&<p className="empty">还没有外部脚本</p>}</div>
  </Modal>

  return <Modal title={replacing?'替换外部 AI':'导入外部 AI'} close={close} wide>
    <div className="infoCard importSource"><b>{stage.source}</b> · {stage.files} 个脚本，{Math.ceil(stage.size/1024)} KB{stage.ignored?'，忽略 '+stage.ignored+' 个其他文件':''}
      <br/>脚本摘要 <code title={stage.digest}>{short(stage.digest)}</code>{stage.origin&&<> · 原 ZIP 摘要 <code title={stage.origin}>{short(stage.origin)}</code></>}
      {replacing&&<><br/>将替换「{(replacing.label+' '+replacing.version).trim()}」{short(replacing.digest)}</>}</div>
    <div className="pairs">
      <Select label="入口脚本" value={choice.entry} onChange={chooseEntry}>
        <option value="">{stage.likely.length>1?'有 '+stage.likely.length+' 个可能入口，请选择':'请选择'}</option>
        {!!stage.likely.length&&<optgroup label="可能的入口">{stage.likely.map(k=><option key={k}>{k}</option>)}</optgroup>}
        {!!stage.others.length&&<optgroup label="其他 PER">{stage.others.map(k=><option key={k}>{k}</option>)}</optgroup>}
      </Select>
      <Select label="适用文明" value={choice.scope} onChange={scope=>edit({scope})}>
        <option value="">请选择</option><option value="any">任意文明，含通用</option>
        <option value="numbered" disabled={!listing?.civ_numbers}>仅已核验特色编号的文明{listing?.civ_numbers?'':'（缺少 civilizations.json）'}</option>
        <optgroup label="固定一个文明">{catalog.civs.map(c=><option key={c.kind} value={'civ:'+c.kind}>{c.label}</option>)}</optgroup>
      </Select>
      <Select label="近似操作" value={choice.mode} onChange={mode=>edit({mode})}>
        <option value="">请选择</option><option value="strict">严格运行，遇到近似即停止</option><option value="approximate">允许实验近似</option>
      </Select>
      <Select label="辅助派工" value={choice.labor} onChange={labor=>edit({labor})}>
        <option value="">请选择</option><option value="none">不启用</option><option value="gather">由模拟器辅助分配空闲村民</option>
      </Select>
      {roots&&roots.per_roots.length>1&&<Select label="PER 根目录" value={choice.per_root} onChange={per_root=>edit({per_root})}>
        {roots.per_roots.map(r=><option key={r} value={r}>{r||'（包根目录）'}</option>)}</Select>}
      {roots&&roots.xs_roots.length>1&&<Select label="XS 根目录" value={choice.xs_root??'?'} onChange={v=>edit({xs_root:v==='?'?null:v})}>
        <option value="?">请选择</option>{roots.xs_roots.map(r=><option key={r} value={r}>{r||'（包根目录）'}</option>)}</Select>}
      <label>名称<input type="text" aria-label="脚本名称" maxLength={32} value={label} onChange={e=>setLabel(e.target.value)}/></label>
      <label>版本<input type="text" aria-label="脚本版本" maxLength={16} placeholder="未注明" value={version} onChange={e=>setVersion(e.target.value)}/></label>
    </div>
    {!!roots?.missing.length&&<p className="warn">未找到依赖：{roots.missing.slice(0,8).join('、')}{roots.missing.length>8?' 等':''}{stage.kind==='file'?'。请改选整个文件夹或 ZIP。':''}</p>}
    {report&&<div className={'importReport '+report.status} data-testid="import-report" data-status={report.status}>
      <h3>{verdict[report.status]}</h3>
      <div className="levels">{report.levels.map(l=><span key={l.kind} className={l.status} title={l.message}>{l.label} {l.status==='ok'?l.rules+' 条':l.status==='empty'?'无规则':'失败'}</span>)}</div>
      {[...new Set(report.levels.filter(l=>l.status==='error').map(l=>l.message))].slice(0,3).map(m=><p className="warn" key={m}>{m}</p>)}
      {!!report.missing.length&&<p>部分条件分支引用了不存在的文件：{report.missing.slice(0,8).join('、')}</p>}
      {!!report.gap_count&&<details><summary>{report.gap_count} 类操作未支持，执行到时会停止对局</summary>
        {report.gaps.map(g=><small key={g.operation+g.reason}>{g.operation} · {g.reason} · {g.count} 处 · {g.source}</small>)}</details>}
      {!!report.approximations.length&&<p>首次扫描用到 {report.approximations.length} 类近似操作。</p>}
      <small>在两席开阔陆地、低资源条件下逐难度载入并运行首次扫描，数据为 {report.provenance}。不代表整局可用或与实机一致。</small>
      {report.status==='limited'&&<label className="check"><input type="checkbox" checked={accept} onChange={e=>setAccept(e.target.checked)}/>我已了解以上缺口</label>}
    </div>}
    {warning}
    <footer><button className="muted" disabled={busy==='commit'} onClick={back}><ArrowLeft/>重新选择</button><div className="importActions">
      <button className="outline" disabled={!!busy||!body} onClick={()=>void inspect()}><ShieldCheck/>{busy==='check'?'正在检查…':'检查兼容性'}</button>
      <button className="primary" disabled={!!busy||!report||report.status==='blocked'||report.status==='limited'&&!accept||!label.trim()} onClick={()=>void save()}><Check/>{replacing?'确认替换':'登记到控制器列表'}</button>
    </div></footer>
  </Modal>
}
