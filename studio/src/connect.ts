import {useEffect,useRef,useState} from 'react'
import {Catalog, Frame, Live, NativeCatalog, Replay} from './model'
import {remember} from './playback'
import {blank,extend,trim} from './reel'
import type {Reel} from './reel'

type Request = {resolve:(data:Live|null)=>void;reject:(err:Error)=>void;timeout:number}
async function request<T>(path:string):Promise<T>{
  const res=await fetch(path,{cache:'no-store'})
  if(!res.ok)throw Error('读取失败 · '+res.status)
  return res.json()
}
export const listReplays=()=>request<string[]>('/api/replays')
export const readPoints=(name:string)=>request<{points:number[];reason:string}>('/api/points/'+encodeURIComponent(name))
export const readReplay=(name:string)=>request<Replay>('/api/replays/'+encodeURIComponent(name))

/**
 * Tell the server that a picture is painted. It waits for that at high speeds, and after a few pictures
 * at ordinary ones, so nothing piles up. A hidden page does not paint and answers once a second.
 */
export function receipt(socket:Pick<WebSocket,'readyState'|'send'>,n:number){
  let done=false
  const send=()=>{
    if(done)return
    done=true;clearTimeout(timer)
    if(socket.readyState===1)socket.send('{"shown":'+n+'}')
  }
  const timer=setTimeout(send,1000)
  requestAnimationFrame(()=>setTimeout(send))
}

export function useStudio(alert:(msg:string)=>void){
  const [catalog,setCatalog]=useState<{match:Catalog;arena:Catalog}>()
  const [native,setNative]=useState<NativeCatalog>()
  const [live,setLive]=useState<Live|null>(null), [ready,setReady]=useState(false)
  const reload=()=>request<{match:Catalog;arena:Catalog}>('/api/catalog').then(c=>{setCatalog(c);if(c.match.native)setNative(c.match.native)})
  const history=useRef<Frame[]>([]),reel=useRef<Reel>(blank()),ws=useRef<WebSocket>(), state=useRef<Live|null>(null)
  const limit=useRef(0)
  const tasks=useRef(new Map<number,Request>()), seq=useRef(0)
  useEffect(()=>{
    let closed=false, retry=0, failed=0
    function connect(){
      if(closed)return
      const socket=ws.current=new WebSocket('ws://'+location.host+'/control')
      socket.onopen=()=>socket.send('{"shown":0}')
      socket.onmessage=(event)=>{
        const msg=JSON.parse(event.data)
        const pending=tasks.current.get(msg.ack)
        if(pending){clearTimeout(pending.timeout);tasks.current.delete(msg.ack)}
        if(msg.type==='error'){
          if(pending)pending.reject(Error(msg.message))
          else alert(msg.message)
          return
        }
        failed=0;setReady(true)
        if(msg.push)receipt(socket,msg.push)
        if(msg.type==='ready'){
          if(msg.backend)setNative(msg.backend)
          history.current=[];reel.current=blank();setLive(null);state.current=null;pending?.resolve(null)
        }else if(msg.type==='state'){
          const old=state.current
          const next:Live={...old,...msg,meta:msg.meta||old?.meta}
          if(!next.meta)return
          const kept=remember(history.current,old,next)
          // The deeds share the fate of the pictures: another run or view starts both anew.
          if(kept!==history.current)reel.current=blank()
          history.current=kept
          if(next.actions)extend(reel.current,next.actions)
          if(reel.current.size>(limit.current||4000)){trim(reel.current,kept[0].tick);limit.current=Math.max(4000,reel.current.size*1.5)}
          state.current=next;setLive(next);pending?.resolve(next)
        }
      }
      socket.onclose=()=>{
        if(closed)return
        setReady(false)
        for(const t of tasks.current.values()){clearTimeout(t.timeout);t.reject(Error('控制连接已中断'))}
        tasks.current.clear()
        if(++failed===2)alert('正在重连本机服务，请确认没有另一个控制页面。')
        retry=window.setTimeout(connect,Math.min(5000,1000+failed*500))
      }
    }
    request<{match:Catalog;arena:Catalog}>('/api/catalog').then(c=>{if(!closed){setCatalog(c);if(c.match.native)setNative(c.match.native);connect()}}).catch(e=>alert(e.message))
    return ()=>{closed=true;clearTimeout(retry);ws.current?.close()}
  },[])
  function send(op:string,data:Record<string,unknown>={}):Promise<Live|null>{
    return new Promise((resolve,reject)=>{
      const socket=ws.current
      if(!socket||socket.readyState!==WebSocket.OPEN||!ready)return reject(Error('请等待本机服务连接'))
      const id=++seq.current
      const timeout=window.setTimeout(()=>{tasks.current.delete(id);reject(Error('服务仍在处理，请稍候'))},60000)
      tasks.current.set(id,{resolve,reject,timeout})
      socket.send(JSON.stringify({id,op,...data}))
    })
  }
  return {live,latest:state,ready,catalog,native,history,reel,send,reload}
}

export function saveFile(value:unknown, filename:string){
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}))
  const a=document.createElement('a')
  a.href=url;a.download=filename;a.click()
  window.setTimeout(()=>URL.revokeObjectURL(url),5000)
}
