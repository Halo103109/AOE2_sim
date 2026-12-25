// Highest speed in a real browser, on PUBLIC STAND-IN data: display modes, receipts, commands, pause, save and branch.
// Starts its own disposable server. Needs aiohttp for $PYTHON and a Chromium in $STUDIO_BROWSER. No limits in milliseconds.
import {strict as assert} from 'node:assert'
import {spawn,execFileSync} from 'node:child_process'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join,resolve} from 'node:path'
import {chromium} from 'playwright-core'

const root=resolve(import.meta.dirname,'../..'),python=process.env.PYTHON||'python3',dir=mkdtempSync(join(tmpdir(),'studio-pace-'))
execFileSync(python,['-B','-c','import sys; from sim.tests import studio_standin as s; s.write(sys.argv[1])',dir],{cwd:root})
const server=spawn(python,['-B','-m','sim.tests.studio_standin','--profiles',dir,'--data-dir',dir,'--builtin-only','--no-browser'],{cwd:root,stdio:['ignore','pipe','ignore']})
const url=await new Promise((ok,no)=>{
  let text=''
  server.stdout.on('data',d=>{text+=d;const m=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(m)ok(m[0])})
  server.on('exit',code=>no(Error('server stopped '+code)))
})
const browser=await chromium.launch({headless:true,executablePath:process.env.STUDIO_BROWSER||undefined})
try{
  const p=await browser.newPage({viewport:{width:1366,height:768},locale:'zh-CN'}),errors=[],acks=new Set()
  p.setDefaultTimeout(30000);p.on('pageerror',e=>errors.push(e.message))
  let msg={},meta,pushed=0,shown=0,ahead=0,last=0
  p.on('websocket',s=>{
    s.on('framesent',({payload})=>{const m=JSON.parse(payload);if(m.shown!==undefined)shown=m.shown;else last=m.id})
    s.on('framereceived',({payload})=>{
      const m=JSON.parse(payload)
      if(m.type==='error')errors.push(m.message)
      if(m.push){assert.equal(m.push,pushed+1);pushed=m.push;if(m.status.speed===0)ahead=Math.max(ahead,pushed-shown)}
      if(m.ack)acks.add(m.ack)
      if(m.meta)meta=m.meta
      msg=m
    })
  })
  const hit=name=>p.getByRole('button',{name,exact:true}).first().click(),mode=name=>p.getByRole('button',{name,exact:true})
  async function wait(test,what){
    const start=Date.now()
    while(!await test()){if(errors.length||Date.now()-start>60000)throw Error('Timeout: '+what+' '+errors.join(', '));await p.waitForTimeout(20)}
  }
  await p.goto(url);await wait(()=>msg.type==='ready','ready')
  await hit('常规对局');await hit('开始演练');await wait(()=>msg.status?.running,'running')
  assert.equal(await mode('尽快模拟').count(),0,'only the highest speed has a choice')
  await hit('最大');await wait(()=>msg.status.speed===0,'speed')
  assert.deepEqual([await mode('流畅显示').getAttribute('aria-pressed'),await mode('尽快模拟').getAttribute('aria-pressed')],['true','false'])
  let from=msg.frame.tick;await wait(()=>msg.frame.tick>from+60,'smooth')

  await hit('尽快模拟');await wait(async()=>msg.display==='fast'&&await mode('尽快模拟').getAttribute('aria-pressed')==='true','fast')
  from=msg.frame.tick;await wait(()=>msg.frame.tick>from+60,'fast goes on')
  if(process.env.STUDIO_SHOTS)await p.screenshot({path:join(process.env.STUDIO_SHOTS,'pace-fast.png')})
  assert.ok(ahead<=1,'at most one picture on the way: '+ahead)

  // The board shows the front exactly, whichever pictures were left out before.
  await p.keyboard.press('Space');await wait(()=>acks.has(last)&&!msg.status.running,'pause')
  const front=msg.frame.tick
  await wait(async()=>(await p.locator('.sceneFoot small').innerText()).includes('第 '+front+' 拍'),'front shown')
  await p.waitForTimeout(300);assert.equal(msg.frame.tick,front,'a paused match stands still')

  // Change speed back and forth while it runs, then step.
  await p.keyboard.press('Space');await wait(()=>msg.status.running,'on')
  for(const rate of ['1×','最大','4×']){await hit(rate);await wait(()=>acks.has(last),rate)}
  assert.equal(await mode('尽快模拟').count(),0)
  await p.keyboard.press('Space');await wait(()=>acks.has(last)&&!msg.status.running,'pause again')
  const tick=msg.frame.tick;await p.getByTitle('单步 · 物理拍').click();await wait(()=>msg.frame.tick===tick+1,'step')

  // Save, and branch from the exact front. Both keep the run as it was.
  await hit('暂停并保存');await wait(()=>msg.saved,'saved')
  const name=msg.saved,run=meta.run.id,replay=await (await p.request.get(url+'api/replays/'+name)).json()
  assert.deepEqual([replay.frames.at(-1).tick,replay.actions.to,replay.actions.complete],[tick+1,tick+1,true])
  assert.deepEqual(replay.frames.slice(0,-1).map(f=>f.tick),Array.from({length:replay.frames.length-1},(_,i)=>i*4),'the record has its own steps')
  await hit('从此处分支');await p.getByRole('dialog').getByText('第 '+(tick+1)+' 拍 · 当前画面').click()
  await wait(()=>meta.run.id!==run&&msg.frame.tick===tick+1,'branch')
  assert.deepEqual([meta.run.parent.run,meta.run.parent.replay],[run,name])
  await hit('返回配置');await wait(()=>msg.type==='ready','left')

  // Wildlife enabled at the highest speed across both display modes and seat fog.
  await p.getByTestId('wildlife').check()
  await hit('开始演练');await wait(()=>msg.status?.running&&meta?.wildlife,'wildlife running')
  await p.getByTestId('wildlifeCensus').waitFor()
  await hit('最大');await wait(()=>msg.status.speed===0,'wildlife max')
  from=msg.frame.tick;await wait(()=>msg.frame.tick>from+30,'wildlife smooth')
  await hit('尽快模拟');await wait(()=>msg.display==='fast','wildlife fast')
  from=msg.frame.tick;await wait(()=>msg.frame.tick>from+30,'wildlife fast goes on')
  await p.keyboard.press('Space');await wait(()=>acks.has(last)&&!msg.status.running,'wildlife pause')
  await p.getByLabel('观察视角',{exact:true}).selectOption('1');await wait(()=>msg.seat===1,'wildlife seat')
  await p.getByTestId('wildlifeCensus').getByText('当前视野内').waitFor()
  await p.getByLabel('观察视角',{exact:true}).selectOption('all');await wait(()=>msg.seat===null,'wildlife ref')
  assert.ok(ahead<=1,'at most one picture on the way with wildlife: '+ahead)
  await hit('返回配置');await wait(()=>msg.type==='ready','left wildlife')
  assert.deepEqual(errors,[]);console.log('OK · display modes, wildlife, receipts, pause, speeds, step, save and branch at the highest speed')
}finally{await browser.close();server.kill();rmSync(dir,{recursive:true,force:true})}
