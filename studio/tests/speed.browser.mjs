// Short layered speed measurement in a real browser, on PUBLIC STAND-IN data. It reports, it has no time limits
// to fail on: numbers from another machine, or from a busy one, mean nothing on their own.
//   PYTHON=... STUDIO_BROWSER=... node tests/speed.browser.mjs [--root DIR] [--seconds 4] [--scenes small,large,per] [--speeds 1,4,16,0] [--fast]
// --root measures another checkout with the same script, for a comparison before and after a change.
import {spawn,execFileSync} from 'node:child_process'
import {mkdtempSync,readFileSync,readdirSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join,resolve} from 'node:path'
import {chromium} from 'playwright-core'

const arg=(name,value)=>{const i=process.argv.indexOf('--'+name);return i<0?value:process.argv[i+1]}
const root=resolve(arg('root',resolve(import.meta.dirname,'../..'))),python=process.env.PYTHON||'python3'
const seconds=+arg('seconds',4),speeds=arg('speeds','1,4,16,0').split(',').map(Number),fast=process.argv.includes('--fast')
const dir=mkdtempSync(join(tmpdir(),'studio-speed-'))

const seat=(i,more={})=>({name:['蓝方','红方'][i],color:['#4a9bff','#ef6359'][i],team:null,age:4,civ:'',techs:[],tactic:'charge',
  formation:'',ai:'builtin',strategy:'balanced',difficulty:'moderate',...more})
const setup=more=>({version:1,seed:771,reverse:false,limit_s:300,terrain:'open',spacing:36,cap:100,stock:null,...more})
function arena(n){
  const cols=Math.max(4,Math.floor(Math.sqrt(n))),units=[]
  for(const [owner,kind,x] of [[1,'archer',4],[2,'skirmisher',34]])
    for(let i=0;i<n;i++)units.push({owner,kind,pos:[+(x+1.2*(i%cols)).toFixed(2),+(3+1.4*Math.floor(i/cols)).toFixed(2)]})
  return setup({mode:'arena',victory:'last_standing',rows:Array(40).fill('.'.repeat(60)),units,seats:[seat(0),seat(1)]})
}
const scenes={small:arena(16),large:arena(64),huge:arena(200),
  per:setup({mode:'match',victory:'conquest',limit_s:1800,rows:Array(8).fill('.'.repeat(8)),units:[],
    seats:[seat(0,{age:1,ai:'p'}),seat(1,{age:1,difficulty:'extreme'})]})}

execFileSync(python,['-B','-c','import sys; from sim.tests import studio_standin as s; s.write(sys.argv[1])',dir],{cwd:root})
writeFileSync(join(dir,'p.per'),`(defrule (true) => (set-goal 1 1) (enable-timer 1 5) (disable-self))
(defrule (timer-triggered 1) => (disable-timer 1) (enable-timer 1 7) (set-goal 2 1))
(defrule (can-train villager) => (train villager))
`)
writeFileSync(join(dir,'ai.json'),JSON.stringify({p:{root:'.',entry:'p.per',label:'公开短脚本'}}))
const server=spawn(python,['-B','-m','sim.tests.studio_standin','--profiles',dir,'--data-dir',dir,
  '--ai-config',join(dir,'ai.json'),'--no-browser'],{cwd:root,stdio:['ignore','pipe','ignore']})
const url=await new Promise((ok,no)=>{
  let text=''
  server.stdout.on('data',d=>{text+=d;const m=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(m)ok(m[0])})
  server.on('exit',code=>no(Error('server stopped '+code)))
})
const browser=await chromium.launch({headless:true,executablePath:process.env.STUDIO_BROWSER||undefined,args:(process.env.STUDIO_ARGS||"").split(" ").filter(Boolean)})

/** CPU seconds and resident MB of a process and its children, where /proc has them. */
function usage(pid){
  try{
    const rows=readdirSync('/proc').filter(n=>/^\d+$/.test(n)).flatMap(n=>{
      try{const s=readFileSync('/proc/'+n+'/stat','utf8'),f=s.slice(s.lastIndexOf(')')+2).split(' ');return [[+n,+f[1],(+f[11]+ +f[12])/100,+f[21]/256]]}catch{return []}
    })
    const own=new Set([pid]);for(let i=0;i<4;i++)for(const [n,parent] of rows)if(own.has(parent))own.add(n)
    return rows.filter(([n])=>own.has(n)).reduce(([a,b],[,,c,m])=>[a+c,b+m],[0,0])
  }catch{return [NaN,NaN]}
}
const quantile=(list,q)=>{const s=[...list].sort((a,b)=>a-b);return s.length?s[Math.min(s.length-1,Math.floor(s.length*q))]:NaN}
const n=(v,d=1)=>Number.isFinite(v)?+v.toFixed(d):null

const began=Date.now(),log=what=>{if(process.env.STUDIO_TRACE)console.error(((Date.now()-began)/1000).toFixed(1),what)}
try{
  const p=await browser.newPage({viewport:{width:1366,height:768},locale:'zh-CN'})
  p.setDefaultTimeout(20000)
  await p.addInitScript(()=>{
    const m=window.speedLog={frames:[],paints:[],parse:0,tasks:[],draw:0,open:new Map(),answers:[]},parse=JSON.parse,Real=WebSocket
    JSON.parse=(text,f)=>{const t=performance.now(),v=parse(text,f);if(v?.type==='state'){m.parse+=performance.now()-t;m.frames.push([t,v.frame.tick,text.length,v.actual,v.status.running])}return v}
    window.WebSocket=class extends Real{
      send(text){const v=parse(text);if(v.id)m.open.set(v.id,[v.op,performance.now()]);super.send(text)}
      constructor(...a){super(...a);m.socket=this;this.addEventListener('message',e=>{const k=/"ack":(\d+)/.exec(e.data);if(k&&m.open.has(+k[1])){const [op,t]=m.open.get(+k[1]);m.open.delete(+k[1]);m.answers.push([op,performance.now()-t])}})}
    }
    const raf=requestAnimationFrame.bind(window)
    window.requestAnimationFrame=f=>raf(t=>{const a=performance.now();f(t);m.draw+=performance.now()-a})
    const tick=t=>{m.paints.push(t);raf(tick)};raf(tick)
    new PerformanceObserver(l=>{for(const e of l.getEntries())m.tasks.push(e.duration)}).observe({type:'longtask'})
  })
  const hit=name=>p.getByRole('button',{name,exact:true}).first().click()
  await p.goto(url)
  await p.getByText('本机已连接').waitFor()
  for(const name of arg('scenes','small,large,per').split(',')){
    const file=join(dir,name+'.json');writeFileSync(file,JSON.stringify(scenes[name]))
    for(const speed of speeds){
      await p.locator('input[type=file][accept*=json]').first().setInputFiles(file)
      await p.getByText('已载入场景').waitFor();log('loaded')
      if(name!=='per')await hit(speed?speed+'×':'最大')   // the lobby has no speed buttons
      await hit('开始演练');await p.getByTitle(/^暂停/).waitFor()
      await hit(speed?speed+'×':'最大')
      if(fast&&!speed)await p.getByRole('button',{name:'尽快模拟'}).click()
      await p.waitForTimeout(300);log('playing')
      const cpu=[usage(server.pid),usage(process.pid)]
      await p.evaluate(()=>{const m=window.speedLog;Object.assign(m,{frames:[],paints:[],parse:0,tasks:[],draw:0,answers:[],from:performance.now()})})
      // Every 400 ms one command that changes nothing, and one button that only the page answers.
      const until=Date.now()+seconds*1000,paint=[]
      while(Date.now()<until&&await p.locator('.play[title^="暂停"]').count()){
        paint.push(await p.evaluate(()=>new Promise(done=>{
          const m=window.speedLog;m.socket.send(JSON.stringify({id:m.next=(m.next||2**40)+1,op:'view',seat:null}))
          const t=performance.now();document.querySelector('button[title="网格"]').click()
          requestAnimationFrame(()=>setTimeout(()=>done(performance.now()-t)))
        })))
        await p.waitForTimeout(Math.max(0,Math.min(400,until-Date.now())))
      }
      const m=await p.evaluate(()=>{const m=window.speedLog;return {...m,open:0,wall:performance.now()-m.from,heap:performance.memory?.usedJSHeapSize/1048576}})
      const after=[usage(server.pid),usage(process.pid)],wall=m.wall/1000
      const live=m.frames.filter(f=>f[4]),gaps=live.slice(1).map((f,i)=>f[0]-live[i][0]),beats=m.paints.slice(1).map((t,i)=>t-m.paints[i])
      const span=live.length>1?(live.at(-1)[0]-live[0][0])/1000:NaN
      const answers=m.answers.filter(([op])=>op==='view').map(([,t])=>t)
      console.log(JSON.stringify({scene:name,speed:speed||'max',
        gameRate:n(live.length>1?(live.at(-1)[1]-live[0][1])/(name==='per'?2:4)/span:NaN,2),shown:live.at(-1)?.[3],
        statesPerS:n(live.length/wall),stateGapP95:n(quantile(gaps,.95),0),stateGapMax:n(Math.max(0,...gaps),0),
        paintsPerS:n(m.paints.length/wall),paintGapP95:n(quantile(beats,.95),0),
        answerP50:n(quantile(answers,.5),0),answerP95:n(quantile(answers,.95),0),clickToPaintP95:n(quantile(paint,.95),0),
        kbPerState:n(quantile(live.map(f=>f[2]),.5)/1024,0),parseMs:n(m.parse/Math.max(1,m.frames.length),2),drawMs:n(m.draw/Math.max(1,m.paints.length),2),
        longTasks:m.tasks.length,serverCpu:n((after[0][0]-cpu[0][0])/wall,2),browserCpu:n((after[1][0]-cpu[1][0]-after[0][0]+cpu[0][0])/wall,2),
        serverMb:n(after[0][1],0),heapMb:n(m.heap,0)}))
      log('measured');await hit('返回配置');await p.getByRole('button',{name:'开始演练'}).first().waitFor();log('left')
    }
  }
}finally{
  await browser.close();server.kill();rmSync(dir,{recursive:true,force:true})
}
