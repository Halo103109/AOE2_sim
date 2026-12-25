// Headings and activities in a real browser, on a fixed PUBLIC STAND-IN scene
// (sim/tests/studio_activity.py). Needs aiohttp for $PYTHON and a Chromium in $STUDIO_BROWSER.
import {strict as assert} from 'node:assert'
import {spawn,execFileSync} from 'node:child_process'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join,resolve} from 'node:path'
import {chromium} from 'playwright-core'

const root=resolve(import.meta.dirname,'../..'),python=process.env.PYTHON||'python3'
const dir=mkdtempSync(join(tmpdir(),'studio-activity-'))
execFileSync(python,['-B','-c','import sys; from sim.tests import studio_standin as s; s.write(sys.argv[1])',dir],{cwd:root})
const server=spawn(python,['-B','-m','sim.tests.studio_activity','--profiles',dir,'--data-dir',dir,'--builtin-only','--no-browser'],
  {cwd:root,stdio:['ignore','pipe','inherit']})
const started=Date.now(),step=name=>console.log(((Date.now()-started)/1000).toFixed(1)+'s '+name)
let browser
try{
  const url=await new Promise((ok,no)=>{
    let text=''
    server.stdout.on('data',d=>{text+=d;const m=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(m)ok(m[0])})
    server.on('exit',code=>no(Error('server stopped '+code)))
  })
  browser=await chromium.launch({headless:true,executablePath:process.env.STUDIO_BROWSER||undefined})
  const p=await browser.newPage({viewport:{width:1366,height:768},locale:'zh-CN'}),errors=[],frames=new Map()
  p.setDefaultTimeout(20000)
  await p.addInitScript(()=>{const Real=WebSocket;window.WebSocket=class extends Real{constructor(...a){super(...a);window.lastSocket=this}}})
  p.on('pageerror',e=>errors.push(e.message))
  let msg,hz
  p.on('websocket',s=>s.on('framereceived',({payload})=>{
    msg=JSON.parse(payload);if(msg.type==='error')errors.push(msg.message);if(msg.meta)hz=msg.meta.hz
    if(msg.frame)frames.set((msg.seat??'all')+':'+msg.frame.tick,msg.frame)
  }))
  async function wait(test,what){
    const start=Date.now()
    while(!await test()){
      if(errors.length||Date.now()-start>30000)throw Error('Timeout: '+what+' '+errors.join(', '))
      await p.waitForTimeout(20)
    }
  }
  const hit=name=>p.getByRole('button',{name,exact:true}).first().click()
  const field=p.getByTestId('field'),bar=p.getByLabel('时间轴',{exact:true})
  const shown=async()=>+(await p.locator('.sceneFoot small').innerText()).match(/第 (\d+) 拍/)[1]
  const shot=async name=>{if(process.env.STUDIO_SHOTS)await p.screenshot({path:join(process.env.STUDIO_SHOTS,'activity-'+name+'.png')})}
  const place=async([x,y])=>{
    const b=await field.boundingBox(),t=Math.min((b.width-20)/44,(b.height-20)/26)
    return {b,t,x:b.width/2+(x-22)*t,y:b.height/2+(y-13)*t}
  }
  /** The displayed pixels around a map position. */
  const pixels=async pos=>{
    const {t,x,y}=await place(pos)
    return field.evaluate((c,[x,y,t])=>{
      const k=c.width/c.clientWidth,d=c.getContext('2d').getImageData((x-t*.9)*k,(y-t*1.3)*k,t*1.8*k,t*1.6*k).data
      let n=2166136261
      for(const v of d)n=Math.imul(n^v,16777619)>>>0
      return n
    },[x,y,t])
  }
  const click=async pos=>{const {b,x,y}=await place(pos);await p.mouse.click(b.x+x,b.y+y);await p.mouse.move(b.x+b.width/2,3)}
  const facts=async()=>Object.fromEntries((await p.locator('.inspected .infoRow').allInnerTexts()).map(r=>r.split('\n').map(s=>s.trim())))
  const unit=(kind,pos,frame=msg.frame)=>frame.units.filter(u=>u.kind===kind).sort((a,b)=>
    Math.hypot(a.pos[0]-pos[0],a.pos[1]-pos[1])-Math.hypot(b.pos[0]-pos[0],b.pos[1]-pos[1]))[0]
  const byId=(owner,id,frame=msg.frame)=>frame.units.find(u=>u.owner===owner&&u.id===id)
  /** Select, read the panel and clear the selection again. */
  async function read(u){
    await click(u.pos);await p.locator('.inspected').waitFor()
    const out=await facts()
    await p.getByTitle('取消选择',{exact:true}).click()
    return out
  }
  const idle=()=>!msg.status.running
  const pause=async()=>{await p.locator('.play').click();await wait(idle,'pause');await wait(async()=>await shown()===msg.frame.tick,'front')}
  async function forward(){const now=msg.frame.tick;await p.getByTitle('单步 · 物理拍').click();await wait(()=>msg.frame.tick===now+1,'tick');await wait(async()=>await shown()===now+1,'shown')}
  async function seek(tick){
    const max=+await bar.getAttribute('max')
    let lo=0,hi=max
    while(lo<=hi){
      const mid=(lo+hi)>>1
      await bar.evaluate((el,v)=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,v);el.dispatchEvent(new Event('input',{bubbles:true}))},String(mid))
      await p.waitForTimeout(40)
      const now=await shown()
      if(now===tick)return
      if(now<tick)lo=mid+1;else hi=mid-1
    }
    throw Error('tick '+tick+' was not recorded')
  }

  await p.goto(url);await wait(()=>msg?.type==='ready','ready')
  await hit('0.25×') // slow enough to pause in time on a busy machine
  await p.locator('input[type=file]').setInputFiles({name:'scene.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({
    version:1,mode:'match',seed:620062,reverse:false,limit_s:1200,victory:'conquest',terrain:'open',spacing:36,cap:100,stock:null,rows:Array(26).fill('.'.repeat(44)),units:[],
    seats:[['甲','#4a9bff'],['乙','#ef6359']].map(([name,color])=>({name,color,team:null,age:1,civ:'',techs:[],tactic:'charge',formation:'',ai:'builtin',strategy:'balanced',difficulty:'moderate'}))}))})
  await p.getByText('已载入场景').waitFor();await hit('开始演练')
  await wait(()=>msg.frame,'match');await pause()
  assert.ok(msg.frame.tick<=4,'paused at '+msg.frame.tick)
  while(msg.frame.tick<4)await forward()

  // The same order, or none, but four different facts.
  const start=msg.frame
  const cutter=unit('villager',[12.5,12.5]),idler=unit('villager',[13.5,6.5]),near=unit('villager',[20.5,6.2]),far=unit('villager',[20.5,12])
  const enemy=unit('villager',[34.3,8.5]),archer=unit('archer',[30,6])
  assert.deepEqual([cutter.act,cutter.face,cutter.order],['walk',1,'gather'])
  assert.deepEqual([(await read(cutter)).实际活动,(await read(idler)).实际活动,(await read(near)).实际活动,(await read(far)).实际活动],
    ['前往采集','闲置','建造','前往建造'])
  assert.equal((await read(near)).目标,'民居')
  // Its order ended at tick 1, before the shot and without a step: it still looks south.
  const sentry=unit('archer',[8,20]),tower=unit('tower',[14,20])
  assert.deepEqual([sentry.act,sentry.order,sentry.face],['idle','idle',2])
  const southward=await pixels(sentry.pos)
  await shot('start');step('one order, different facts')

  // Paused pictures stand still. Every single tick of walking is another picture.
  const still=await pixels(cutter.pos)
  await p.waitForTimeout(400);assert.equal(await pixels(cutter.pos),still)
  assert.equal(await pixels(idler.pos),await pixels(idler.pos))
  const rest=await pixels(idler.pos)

  // Seat 1 sees the enemy woodcutter at work, but only the referee knows that it is work.
  const label=p.getByLabel('观察视角')
  const view=async seat=>{await label.selectOption(seat===null?'all':String(seat));await wait(()=>msg.seat===seat,'view')}
  assert.equal(byId('2',enemy.id).act,'chop')
  await view(1)
  const spy=unit('villager',enemy.pos)
  assert.deepEqual([spy.owner,'order' in spy,'act' in spy,'cargo' in spy],['2',false,false,false])
  assert.equal((await read(spy)).实际活动,'未知（视野受限）')
  // The board varies each tree by its place in the list of visible resources: wait until all are in sight.
  while(msg.frame.nodes.length<3){assert.ok(msg.frame.tick<20);await forward()}
  await hit('1×')
  const base=await pixels(spy.pos),contact=new Set(),ticks=new Set();await p.locator('.play').click()
  for(let i=0;i<40&&ticks.size<5;i++){
    assert.deepEqual(byId('2',spy.id).pos,spy.pos)
    contact.add(await pixels(spy.pos));ticks.add(msg.frame.tick);await p.waitForTimeout(60)
  }
  await pause()
  assert.ok(ticks.size>=4);assert.deepEqual([...contact],[base],'a contact without an order swings nothing')
  await shot('contact')
  await view(null);assert.equal(byId('2',enemy.id).act,'chop')
  for(const [key,f] of frames)if(key.startsWith('1:'))for(const u of f.units)if(u.owner==='2')
    for(const k of ['act','face','on','struck','aimIn','order','cargo'])assert.ok(!(k in u),key+' '+k)
  step('a contact stays unknown')

  await hit('2×');await p.locator('.play').click()
  await wait(()=>byId('1',cutter.id).act==='chop'&&msg.frame.tick>=20,'chopping')
  await hit('1×') // a busy machine samples slowly: do not let the tree trip end meanwhile
  // While match time runs, the axe moves. The idle villager only breathes: two pictures, one of them the first.
  const swings=new Set(),rests=new Map(),tree=byId('1',cutter.id).pos
  for(let i=0;i<16&&msg.frame.tick<45;i++){swings.add(await pixels(tree));rests.set(await pixels(idler.pos),msg.frame.tick);await p.waitForTimeout(60)}
  assert.ok(swings.size>=4,'axe '+swings.size)
  const beside=[...frames.values()].flatMap(f=>f.units.filter(u=>u.id!==idler.id&&!u.size&&Math.hypot(u.pos[0]-idler.pos[0],u.pos[1]-idler.pos[1])<2.5).map(u=>f.tick+' '+u.kind+' '+u.act+' '+u.pos))
  assert.ok(rests.size<=2&&(rests.size<2||rests.has(rest)),'idle villager at ticks '+[...rests.values()]+', beside it: '+beside.slice(0,6).join(' | '))
  await pause()
  while(msg.frame.tick%4)await forward()
  const cut=msg.frame.tick,chop=byId('1',cutter.id),picture=await pixels(chop.pos)
  assert.equal(chop.act,'chop')
  assert.deepEqual([(await read(chop)).实际活动,(await read(chop)).目标],['砍伐木材','木材'])
  await p.waitForTimeout(300);assert.equal(await pixels(chop.pos),picture)
  await shot('chop');step('chopping moves only with match time')

  // Carrying is short. Let it pass and look it up in the recording.
  await hit('4×');await p.locator('.play').click()
  await wait(()=>byId('1',cutter.id).act==='unload'||[...frames].some(([k,f])=>k.startsWith('all:')&&byId('1',cutter.id,f).act==='return')&&byId('1',cutter.id).act!=='return','home')
  await pause()
  const homeward=[...frames.values()].filter(f=>byId('1',cutter.id,f)?.act==='return')
  assert.ok(homeward.length>2);const middle=homeward[homeward.length>>1]
  await seek(middle.tick)
  const back=await read(byId('1',cutter.id,middle))
  assert.deepEqual([back.实际活动,back.携带,back.当前命令],['携货返回','木材 10','采集'])
  assert.equal(byId('1',cutter.id,middle).face,5)
  await shot('return');step('carrying home')

  // It breathes, and how far depends on the tick: within one breath there are two pictures, one of them the first.
  assert.ok(hz>0);const calm=new Set(),breath=[...frames].filter(([k,f])=>k.startsWith('all:')&&f.tick<=cut).map(([,f])=>f).sort((a,b)=>b.tick-a.tick)
  for(const f of breath){
    if(f.tick<cut-3*hz||calm.has(southward))break
    assert.deepEqual([byId('1',sentry.id,f).act,byId('1',sentry.id,f).face],['idle',2])
    await seek(f.tick);calm.add(await pixels(sentry.pos))
  }
  assert.ok(calm.size<=2&&calm.has(southward),'pictures of the idle archer: '+calm.size);step('a cancelled aim keeps its heading')
  const volley=[...frames].filter(([k,f])=>k.startsWith('all:')&&f.tick>=cut&&byId('1',tower.id,f).act==='strike').map(([,f])=>f)
  assert.ok(volley.length);await seek(volley[0].tick)
  assert.equal((await read(tower)).实际活动,'开火');step('the tower fires')

  // Back to a recorded tick: the same picture as when it was live, then playback and pause.
  await seek(cut);assert.equal(await pixels(chop.pos),picture)
  await p.evaluate(()=>window.lastSocket.close());await p.getByText('正在重连').waitFor();await p.getByText('本机已连接').waitFor()
  await wait(async()=>await shown()===cut,'same moment');assert.equal(await pixels(chop.pos),picture)
  await hit('1×');await p.locator('.play').click()
  const replayed=new Set()
  for(let i=0;i<14;i++){replayed.add(await pixels(chop.pos));await p.waitForTimeout(60)}
  assert.ok(replayed.size>=4,'playback '+replayed.size)
  await p.locator('.play').click();await p.waitForTimeout(100)
  const held=await shown(),frozen=await pixels(chop.pos)
  await p.waitForTimeout(300);assert.equal(await pixels(chop.pos),frozen)
  await seek(cut);await seek(held);assert.equal(await pixels(chop.pos),frozen)
  step('seek, reconnect, playback and pause agree')

  // The saved replay shows the same picture at the same tick.
  await hit('暂停并保存');await wait(()=>msg.saved,'saved')
  await hit('返回配置');await hit('回放库');await p.locator('.replayList button').first().click()
  await wait(async()=>(await p.locator('.mapTitle').innerText()).includes('回放'),'replay')
  await seek(cut);await p.mouse.move(700,3);await p.waitForTimeout(100)
  assert.equal(await pixels(chop.pos),picture)
  assert.equal((await read(chop)).实际活动,'砍伐木材')
  await shot('replay')
  assert.ok(start.tick===4&&archer);assert.deepEqual(errors,[])
  step('OK · headings, activities, pause, seek, speeds, seats and replay')
}finally{
  await browser?.close();server.removeAllListeners('exit');server.kill()
  await new Promise(done=>server.exitCode!==null||server.signalCode?done():server.on('exit',done))
  rmSync(dir,{recursive:true,force:true})
}
