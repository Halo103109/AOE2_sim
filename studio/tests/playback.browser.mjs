// History playback and exact branches in a real browser, on PUBLIC STAND-IN data.
// Starts its own disposable server. Needs aiohttp for $PYTHON and a Chromium in $STUDIO_BROWSER.
import {strict as assert} from 'node:assert'
import {spawn,execFileSync} from 'node:child_process'
import {copyFileSync,mkdtempSync,readdirSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join,resolve} from 'node:path'
import {chromium} from 'playwright-core'

const root=resolve(import.meta.dirname,'../..'),python=process.env.PYTHON||'python3'
const dir=mkdtempSync(join(tmpdir(),'studio-playback-'))
execFileSync(python,['-B','-c','import sys; from sim.tests import studio_standin as s; s.write(sys.argv[1])',dir],{cwd:root})
writeFileSync(join(dir,'p.per'),`(defrule (true) => (set-goal 1 1) (enable-timer 1 5) (disable-self))
(defrule (timer-triggered 1) => (disable-timer 1) (enable-timer 1 7) (set-goal 2 1))
(defrule (can-train villager) => (train villager))
`)
writeFileSync(join(dir,'ai.json'),JSON.stringify({p:{root:'.',entry:'p.per',label:'公开短脚本'}}))
const server=spawn(python,['-B','-m','sim.tests.studio_standin','--profiles',dir,'--data-dir',dir,
  '--ai-config',join(dir,'ai.json'),'--no-browser'],{cwd:root,stdio:['ignore','pipe','inherit']})
const url=await new Promise((ok,no)=>{
  let text=''
  server.stdout.on('data',d=>{text+=d;const m=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(m)ok(m[0])})
  server.on('exit',code=>no(Error('server stopped '+code)))
})
const browser=await chromium.launch({headless:true,executablePath:process.env.STUDIO_BROWSER||undefined})
const errors=[],sent=[],frames=new Map(),acks=new Set()
let msg,meta
const started=Date.now(),step=name=>console.log(((Date.now()-started)/1000).toFixed(1)+'s '+name)
let p
/** What the page looked like. Each part has its own limit, because a stalled page answers nothing. */
async function report(){
  const limit=(job,ms=5000)=>Promise.race([job.catch(e=>e.message.split('\n')[0]),new Promise(done=>setTimeout(done,ms,'no answer in '+ms+' ms'))])
  console.error('front',msg?.frame?.tick,'running',msg?.status?.running,
    '\npaint after ms:',await limit(p.evaluate(()=>{const t=performance.now();return new Promise(ok=>requestAnimationFrame(()=>ok(Math.round(performance.now()-t))))})),
    '\npage:',String(await limit(p.locator('.central').innerText({timeout:4000}))).replace(/\s+/g,' ').slice(0,400))
  if(process.env.STUDIO_SHOTS)await limit(p.screenshot({path:join(process.env.STUDIO_SHOTS,'playback-failure.png')}),8000)
}
try{
  p=await browser.newPage({viewport:{width:1366,height:768},locale:'zh-CN'})
  p.setDefaultTimeout(20000)
  await p.addInitScript(()=>{const Real=WebSocket;window.WebSocket=class extends Real{constructor(...a){super(...a);window.lastSocket=this}}})
  p.on('pageerror',e=>errors.push(e.message))
  p.on('websocket',s=>{
    // Receipts for painted pictures are no commands.
    s.on('framesent',({payload})=>{const m=JSON.parse(payload);if(m.op)sent.push(m)})
    s.on('framereceived',({payload})=>{
      msg=JSON.parse(payload)
      if(msg.ack)acks.add(msg.ack)
      if(msg.type==='error')errors.push(msg.message)
      if(msg.meta){if(meta?.run.id!==msg.meta.run.id)frames.clear();meta=msg.meta}
      if(msg.frame)frames.set(msg.frame.tick,msg.frame)
    })
  })
  const button=name=>p.getByRole('button',{name,exact:true}).first(),hit=name=>button(name).click()
  const label=name=>p.getByLabel(name,{exact:true}),bar=label('时间轴')
  const badge=()=>p.locator('.mapTitle').innerText(),ops=()=>sent.map(m=>m.op)
  const shown=async()=>+(await p.locator('.sceneFoot small').innerText()).match(/第 (\d+) 拍/)[1]
  const drag=n=>bar.evaluate((el,v)=>{
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,v);el.dispatchEvent(new Event('input',{bubbles:true}));el.focus()
  },String(n))
  const max=async()=>+await bar.getAttribute('max')
  async function wait(test,what){
    const start=Date.now()
    while(!await test()){
      if(errors.length||Date.now()-start>40000)throw Error('Timeout: '+what+' '+errors.join(', '))
      await p.waitForTimeout(25)
    }
  }
  const shot=async name=>{if(process.env.STUDIO_SHOTS)await p.screenshot({path:join(process.env.STUDIO_SHOTS,name+'.png')})}
  // The seat panel must belong to the displayed frame, not to the live front.
  async function consistent(){
    // Between two pictures the deeds of every tick are known, but the numbers are those of the last picture, and say so.
    const tick=await shown(),named=(await p.locator('.sceneFoot small').innerText()).match(/取自第 (\d+) 拍/)
    const frame=frames.get(named?+named[1]:tick)
    assert.ok(frame,'only received frames are shown')
    assert.equal(frame.tick,Math.max(...[...frames.keys()].filter(t=>t<=tick)),'the last picture before the tick')
    const forces=await p.locator('.seatStats .quick').first().innerText()
    assert.match(forces,new RegExp('战力\\s*'+frame.stats[0].forces))
    const details=p.locator('.seatStats details').first()
    if(await details.getAttribute('open')===null)await details.locator('summary').click()
    assert.match(await details.innerText(),new RegExp('累计决策\\s*'+frame.stats[0].decisions+'\\s'))
    const mm=s=>String(Math.floor(s)).padStart(2,'0'),sec=tick/meta.hz
    assert.equal(await p.locator('.clock').innerText(),mm(sec/60)+':'+mm(sec%60))
  }

  await p.goto(url);await wait(()=>msg?.type==='ready','ready')
  await hit('常规对局')
  await label('控制器 1').selectOption('p')
  await label('难度 2').selectOption('extreme')
  await hit('开始演练');await wait(()=>msg.status?.running,'running')
  await hit('4×');await wait(()=>msg.frame.tick>=60,'60 ticks')
  await hit('最大');await wait(()=>msg.frame.tick>=240,'240 ticks')
  await p.keyboard.press('Space');await wait(()=>!msg.status.running,'paused')
  assert.ok(new Set([...frames.values()].map(f=>JSON.stringify(f.units.map(u=>u.pos)))).size>10,'units move')
  assert.ok(msg.frame.stats.every(s=>s.decisions>5&&s.last.tick>msg.frame.tick-10),'every controller keeps deciding')

  step('live run')
  // Drag back, continue with Space while the slider has focus.
  const front=msg.frame.tick
  await drag(10);const begin=await shown()
  assert.ok(begin<front);assert.match(await badge(),/历史画面/);await consistent();await shot('history')
  let mark=sent.length
  await p.keyboard.press('Space');await wait(async()=>await shown()>begin+4,'playback')
  assert.match(await badge(),/回放中/)
  await p.keyboard.press('Space');const held=await shown()
  await p.waitForTimeout(400);assert.equal(await shown(),held);await consistent()
  assert.deepEqual(ops().slice(mark),[],'playback does not call the simulator')
  await p.getByTitle('单步 · 物理拍').click();assert.ok(await shown()>held);await consistent()

  // The same with a real pointer: press the thumb, move, release, then Space.
  const box=await bar.boundingBox(),y=box.y+box.height/2,x=part=>box.x+box.width*part
  const thumb=async()=>8+(box.width-16)*+await bar.inputValue()/await max()
  await p.mouse.move(box.x+await thumb(),y);await p.mouse.down()
  await p.mouse.move(x(.7),y,{steps:6});const far=await shown()
  await p.mouse.move(x(.3),y,{steps:6});await p.mouse.up()
  const near=await shown();assert.ok(near<far&&near>0,'the pointer moves the cursor: '+far+' to '+near);await consistent()
  await p.keyboard.press('Space');await wait(async()=>await shown()>near+2,'playback after a pointer drag')
  await p.keyboard.press('Space');assert.match(await badge(),/历史画面/)
  assert.deepEqual(ops().slice(mark),[],'dragging does not call the simulator');assert.equal(msg.frame.tick,front)

  step('history playback')
  // Rate changes only affect pacing of recorded frames.
  for(const rate of ['0.25×','16×','1×']){
    await drag(5);await hit(rate);await wait(()=>msg.status.speed===parseFloat(rate),'rate')
    const from=await shown(),t=Date.now()
    await p.locator('.play').click();await p.waitForTimeout(rate==='16×'?500:1500);await p.locator('.play').click()
    const ran=(await shown()-from)/meta.hz,limit=(Date.now()-t)/1000*parseFloat(rate)
    assert.ok(ran<=limit+.6,'not faster than '+rate);assert.ok(ran>=limit*.4-.6,rate+' advances '+ran+' of '+limit)
    assert.equal(msg.frame.tick,front)
  }
  step('rates')
  // Maximum speed reaches the front and continues the real run once.
  await hit('最大');await wait(()=>msg.status.speed===0,'max');await drag(0);await hit('4×');await wait(()=>msg.status.speed===4,'4x')
  await hit('最大');await wait(()=>msg.status.speed===0,'max');mark=sent.length
  await p.locator('.play').click();await wait(()=>msg.status.running&&msg.frame.tick>front,'front')
  assert.deepEqual(ops().slice(mark),['play']);assert.match(await badge(),/实时推演/)
  await hit('2×');await p.locator('.play').click();await wait(()=>!msg.status.running,'paused again');await consistent()

  step('front')
  // Fast clicks end in the state that an even or odd count means.
  for(const n of [6,5]){
    const before=msg.status.running
    for(let i=0;i<n;i++)await p.keyboard.press('Space')
    const last=sent.at(-1)
    assert.equal(last.op,(n%2?!before:before)?'play':'pause')
    await wait(()=>acks.has(last.id),'clicks');assert.equal(msg.status.running,last.op==='play')
  }
  step('fast clicks')
  // Scrubbing a running match pauses it; continuing at once plays the record.
  await hit('4×');await wait(()=>msg.status.speed===4,'4x again')
  await drag(8);await p.keyboard.press('Space')
  assert.match(await badge(),/回放中/);await wait(()=>!msg.status.running,'the run pauses')
  assert.match(await badge(),/回放中/);assert.equal(sent.at(-1).op,'pause')

  step('scrub while running')
  // A reconnect keeps the record and the exact front.
  await hit('暂停 · Space').catch(()=>p.locator('.play').click())
  const size=await max(),kept=await shown(),tick=msg.frame.tick
  msg=null;await p.evaluate(()=>window.lastSocket.close())
  await wait(()=>msg?.meta,'reconnected')
  assert.deepEqual([await max(),await shown(),msg.frame.tick],[size,kept,tick])
  await hit('返回实时');assert.equal(await shown(),tick);assert.match(await badge(),/实时 · 暂停/)

  step('reconnect')
  // Another view has its own record, then the referee view returns.
  await label('观察视角').selectOption('2');await wait(()=>msg.seat===2,'view')
  assert.equal(await shown(),tick);await label('观察视角').selectOption('all');await wait(()=>msg.seat===null,'referee')
  await p.locator('summary',{hasText:'运行诊断'}).click()
  await p.locator('details.reference').getByText('实时前沿',{exact:true}).waitFor()   // the toggle event renders it later
  assert.match(await p.locator('details.reference',{hasText:'运行诊断'}).innerText(),new RegExp('实时前沿\\s*[\\d:]+ · '+tick+' 拍 · 未推进'))
  await shot('diagnostics')

  step('views and diagnostics')
  // Branch: a picture is refused, exact neighbours are offered, the original stays.
  for(let i=0;i<3;i++){await p.getByTitle('单步 · 物理拍').click();await wait(()=>msg.frame.tick===tick+i+1,'step')}
  // The view was changed, so its record starts at the front of that moment.
  await drag(tick+1);const picture=await shown();assert.ok(!msg.points.includes(picture))
  const parent=meta.run.id;await hit('从此处分支')
  await p.getByText('只有画面记录，不能精确恢复').waitFor();await shot('branch')
  const target=msg.points.filter(t=>t<picture).at(-1)??msg.points.find(t=>t>picture)
  await p.getByRole('dialog').getByText('第 '+target+' 拍',{exact:false}).last().click()
  await wait(()=>msg.meta&&meta.run.id!==parent&&msg.frame.tick===target,'branch')
  assert.deepEqual([meta.run.parent.run,meta.run.parent.tick,msg.status.running],[parent,target,false])
  const original=meta.run.parent.replay
  const read=async()=>(await (await p.request.get(url+'api/replays/'+original)).body()).toString()
  const bytes=await read();assert.equal(JSON.parse(bytes).frames.at(-1).tick,tick+3)
  await p.getByText('分支自').waitFor();await p.locator('.play').click()
  await wait(()=>msg.frame.tick>target+10,'branch runs');await p.locator('.play').click();await wait(()=>!msg.status.running,'stop')
  assert.ok(msg.frame.stats.every(s=>s.decisions>0));await hit('返回配置');await wait(()=>msg.type==='ready','left')
  assert.equal(await read(),bytes)

  step('branch')
  // The saved original plays to its end without a new match, then continues exactly from its end.
  await hit('回放库');await p.locator('.replayList button',{hasText:original}).click();await button('载入配置').waitFor()
  mark=sent.length;await hit('最大');await p.locator('.play').click()
  await wait(async()=>await shown()===tick+3&&/回放 · 暂停/.test(await badge()),'replay end')
  await p.keyboard.press('Space');await wait(async()=>/回放中/.test(await badge())||await shown()===tick+3,'again')
  await wait(async()=>/回放 · 暂停/.test(await badge()),'replay end again')
  assert.deepEqual(ops().slice(mark),[]);await hit('从此处分支')
  await p.getByRole('dialog').getByText('第 '+(tick+3)+' 拍 · 当前画面').click()
  await wait(()=>msg.type==='state'&&msg.frame.tick===tick+3,'resumed');assert.equal(meta.run.parent.replay,original)
  await hit('返回配置');await wait(()=>msg.type==='ready','left again')

  // Another complete recording under the original's name: it plays, but offers no branch.
  const store=join(dir,readdirSync(dir,{recursive:true}).find(f=>f.endsWith(original))),keep=join(dir,'original')
  const other=readdirSync(join(store,'..')).find(f=>f.endsWith('.json.gz')&&f!==original)
  copyFileSync(store,keep);copyFileSync(join(store,'..',other),store)
  await hit('回放库');await p.locator('.replayList button',{hasText:original}).click();await button('载入配置').waitFor()
  mark=sent.length;assert.equal(await p.locator('.sceneFoot small',{hasText:'可精确恢复'}).count(),0)
  await hit('从此处分支');await p.getByRole('dialog').getByText('回放文件与恢复点不配对',{exact:false}).waitFor();await shot('unpaired')
  assert.equal(await p.getByRole('dialog').locator('button.example').count(),0)
  await p.keyboard.press('Escape');if(await p.getByRole('dialog').count())await p.getByRole('dialog').getByRole('button').first().click()
  assert.deepEqual(ops().slice(mark),[]);copyFileSync(keep,store)
  await hit('载入配置')

  step('saved replay')
  // A finished battle replays its record. Neither the end nor repeated Space starts another one.
  await hit('自由布兵');await p.getByRole('button',{name:'载入',exact:true}).waitFor()
  await p.locator('input[type=file]').setInputFiles({name:'short.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({
    version:1,mode:'arena',seed:3,reverse:false,limit_s:6,victory:'last_standing',terrain:'open',spacing:36,cap:100,stock:null,
    rows:Array(18).fill('.'.repeat(30)),units:[[1,'archer',9],[2,'knight',22]].map(([owner,kind,x])=>({owner,kind,pos:[x,9]})),
    seats:['甲','乙'].map(name=>({name,color:'#4a9bff',team:null,age:4,civ:'',techs:[],tactic:'charge',formation:'',ai:'builtin',strategy:'balanced',difficulty:'moderate'}))}))})
  await p.getByText('已载入场景').waitFor();await hit('16×');await hit('开始演练')
  await wait(()=>msg.status?.result,'finished');const end=msg.frame.tick;mark=sent.length
  await drag(0);await p.locator('.play').click();await wait(async()=>await shown()===end&&/已结束/.test(await badge()),'end')
  for(let i=0;i<3;i++)await p.keyboard.press('Space')
  await p.waitForTimeout(500);assert.deepEqual(ops().slice(mark),[]);assert.equal(msg.frame.tick,end)
  assert.deepEqual(errors,[])
  console.log('OK · history playback, rates, front, reconnect, views, branches and finished replay')
}catch(e){
  console.error(e.message,errors,sent.slice(-6));if(p)await report();throw e
}finally{
  await browser.close();server.removeAllListeners('exit');server.kill()
  await new Promise(done=>server.exitCode!==null||server.signalCode?done():server.on('exit',done))
  rmSync(dir,{recursive:true,force:true})
}
