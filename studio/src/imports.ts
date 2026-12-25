// Requests of the external AI manager. Files are sent to the loopback service only.
export type Roots = {per_root:string; per_roots:string[]; xs_root:string|null; xs_roots:string[]; missing:string[]}
export type Selection = {
  token:string; kind:string; source:string; digest:string; origin:string|null; files:number; size:number; ignored:number
  label:string; version:string; entry:string|null; likely:string[]; others:string[]; roots:Record<string,Roots>
}
export type Level = {kind:string; label:string; status:'ok'|'empty'|'error'; rules:number; message:string}
export type Report = {
  id:string; status:'ok'|'limited'|'blocked'; levels:Level[]; civ:string; missing:string[]; approximations:string[]
  gaps:{operation:string;reason:string;count:number;source:string}[]; gap_count:number; rules:string; provenance:string
}
export type Package = {
  key:string; label:string; version:string; managed:boolean; source:string; entry:string; digest:string|null
  origin:string|null; civ:string; require_civ:boolean; approximate:boolean; gather:boolean; status:string; error:string
}
export type Listing = {enabled:boolean; reason:string; packages:Package[]; civ_numbers:boolean; provenance:string}
export class Taken extends Error { constructor(message:string,public key:string|null,public label:string){super(message)} }

type Picked = {name:string; size:number; webkitRelativePath?:string}
export const limits={files:2048,bytes:64*1024*1024}
// Same filter as sim/studio/imports.py. Other files of a folder never leave the page.
const script=/\.(per2?|xs|ai)$/i

export function plan<T extends Picked>(kind:'folder'|'zip'|'file',list:T[]){
  const path=(f:T)=>f.webkitRelativePath||f.name
  const files=kind==='folder'?list.filter(f=>script.test(f.name)&&!f.name.startsWith('._')):list
  if(!files.length)throw Error('所选文件夹里没有 PER 脚本')
  if(files.length>limits.files)throw Error('脚本文件超过 '+limits.files+' 个，请只选择 AI 所在的文件夹')
  if(files.reduce((n,f)=>n+f.size,0)>limits.bytes)throw Error('所选内容超过 64 MB')
  const name=kind==='folder'?path(files[0]).split('/')[0]:files[0].name
  return {files,head:JSON.stringify({kind,name,ignored:list.length-files.length,files:files.map(f=>[path(f),f.size])})+'\n'}
}

export type Choice = {entry:string; per_root:string; xs_root:string|null; scope:string; mode:string; labor:string}
export const blank:Choice={entry:'',per_root:'',xs_root:null,scope:'',mode:'',labor:''}
/** Undefined until everything is chosen. Nothing is decided on the user's behalf. */
export function request(token:string,c:Choice){
  if(!c.entry||c.xs_root===null||!c.scope||!c.mode||!c.labor)return undefined
  return {token,entry:c.entry,per_root:c.per_root,xs_root:c.xs_root,require_civ:c.scope==='numbered',
    civ:c.scope.startsWith('civ:')?c.scope.slice(4):'',approximate:c.mode==='approximate',gather:c.labor==='gather'}
}

async function call<T>(path:string,init?:RequestInit):Promise<T>{
  const res=await fetch('/api/ai'+path,{cache:'no-store',...init})
  const data=await res.json().catch(()=>null)
  if(res.ok)return data
  if(res.status===409&&data?.conflict)throw new Taken(data.message,data.conflict.key,data.conflict.label)
  throw Error(data?.message||'本机服务拒绝了请求 · '+res.status)
}
const post=<T,>(path:string,body:unknown)=>call<T>(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
export const list=()=>call<Listing>('')
export const select=(kind:'folder'|'zip'|'file',picked:File[],signal:AbortSignal)=>{
  const {files,head}=plan(kind,picked)
  return call<Selection>('/select',{method:'POST',body:new Blob([head,...files]),signal})
}
export const roots=(token:string,entry:string)=>post<Roots>('/roots',{token,entry})
export const check=(body:unknown)=>post<Report>('/check',body)
export const commit=(body:unknown)=>post<{key:string}>('/commit',body)
export const remove=(key:string)=>post<unknown>('/remove',{key})
export const cancel=(token:string)=>post<unknown>('/cancel',{token}).catch(()=>{})
