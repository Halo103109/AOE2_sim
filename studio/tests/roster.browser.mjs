// Every mobile type of the public rules on real worlds (sim/tests/studio_roster.py), in a real browser.
// `node tests/roster.browser.mjs [parade fight economy service pace recall gallery]`: parts may run side by side.
// Needs aiohttp for $PYTHON and a Chromium in $STUDIO_BROWSER. PUBLIC STAND-IN data only.
import {strict as assert} from 'node:assert'
import {spawn,execFileSync} from 'node:child_process'
import {mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join,resolve} from 'node:path'
import {chromium} from 'playwright-core'

const SEEDS={parade:730001,fight:730002,economy:730003,service:730004,pace:730005,recall:730006}
const parts=process.argv.slice(2).length?process.argv.slice(2):[...Object.keys(SEEDS),'gallery']
const root=resolve(import.meta.dirname,'../..'),python=process.env.PYTHON||'python3'
const dir=mkdtempSync(join(tmpdir(),'studio-roster-'))
execFileSync(python,['-B','-c','import sys; from sim.tests import studio_standin as s; s.write(sys.argv[1])',dir],{cwd:root})
const server=spawn(python,['-B','-m','sim.tests.studio_roster','--profiles',dir,'--data-dir',dir,'--builtin-only','--no-browser'],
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
  const p=await browser.newPage({viewport:{width:1600,height:900},locale:'zh-CN'}),errors=[]
  p.setDefaultTimeout(20000)
  let msg={},frames=new Map()
  p.on('pageerror',e=>errors.push(e.message))
  p.on('websocket',s=>s.on('framereceived',({payload})=>{
    // A message carries what changed. Keep the last of each part.
    const next=JSON.parse(payload);if(next.type==='error')errors.push(next.message)
    msg={...msg,...next};if(next.frame)frames.set(next.frame.tick,next.frame)
  }))
  async function wait(test,what){
    const start=Date.now()
    while(!await test()){
      if(errors.length||Date.now()-start>40000)throw Error('Timeout: '+what+' '+errors.join(', '))
      await p.waitForTimeout(15)
    }
  }
  const hit=name=>p.getByRole('button',{name,exact:true}).first().click()
  const field=p.getByTestId('field'),bar=p.getByLabel('时间轴',{exact:true}),play=()=>p.locator('.play').click()
  const shown=async()=>+(await p.locator('.sceneFoot small').innerText()).match(/第 (\d+) 拍/)[1]
  const shot=async name=>{if(process.env.STUDIO_SHOTS)await p.screenshot({path:join(process.env.STUDIO_SHOTS,'roster-'+name+'.png')})}
  const place=async([x,y])=>{
    const b=await field.boundingBox(),w=msg.meta.rows[0].length,h=msg.meta.rows.length,t=Math.min((b.width-20)/w,(b.height-20)/h)
    return {b,t,x:b.width/2+(x-w/2)*t,y:b.height/2+(y-h/2)*t}
  }
  /**
   * Hashes of the pixels around each unit, `ms` long inside the page. Each round reads the canvas once,
   * so all its hashes belong to one paint. Returns the rounds.
   */
  async function sample(units,ms=0){
    const spots=[];for(const u of units){const {x,y,t}=await place(u.pos);spots.push({x,y,r:Math.max(9,t)})}
    return field.evaluate(async(c,{spots,ms})=>{
      const k=c.width/c.clientWidth,out=[],end=performance.now()+ms
      do{
        const w=c.width,all=new Uint32Array(c.getContext('2d').getImageData(0,0,w,c.height).data.buffer)
        out.push(spots.map(({x,y,r})=>{
          let n=2166136261
          for(let j=Math.max(0,(y-r*1.3)*k|0);j<Math.min(c.height,(y+r*.5)*k|0);j++)
            for(let i=Math.max(0,(x-r)*k|0);i<Math.min(w,(x+r)*k|0);i++)n=Math.imul(n^all[j*w+i],16777619)>>>0
          return n
        }))
        await new Promise(done=>setTimeout(done,40))
      }while(performance.now()<end)
      return out
    },{spots,ms})
  }
  const pixels=async units=>(await sample(units))[0]
  const of=(kind,near,frame=msg.frame)=>frame.units.filter(u=>u.kind===kind&&u.maxHp).sort((a,b)=>
    Math.hypot(a.pos[0]-near[0],a.pos[1]-near[1])-Math.hypot(b.pos[0]-near[0],b.pos[1]-near[1]))[0]
  const later=(u,tick)=>frames.get(tick)?.units.find(v=>v.id===u.id&&v.owner===u.owner)
  async function seek(tick){
    let lo=0,hi=+await bar.getAttribute('max')
    while(lo<=hi){
      const mid=(lo+hi)>>1
      await bar.evaluate((el,v)=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,v);el.dispatchEvent(new Event('input',{bubbles:true}))},String(mid))
      await p.waitForTimeout(35)
      const now=await shown()
      if(now===tick)return
      if(now<tick)lo=mid+1;else hi=mid-1
    }
    throw Error('tick '+tick+' was not recorded')
  }
  async function read(u){
    const {b,x,y}=await place(u.pos)
    await p.mouse.click(b.x+x,b.y+y);await p.mouse.move(b.x+b.width/2,3);await p.locator('.inspected').waitFor()
    const out=Object.fromEntries((await p.locator('.inspected .infoRow').allInnerTexts()).map(r=>r.split('\n').map(s=>s.trim())))
    await p.getByTitle('取消选择',{exact:true}).click()
    return out
  }
  /** Distinct pictures of units that stay where they are, while the match or a recording plays. */
  async function watch(units,ms){
    const rounds=await sample(units,ms);assert.ok(rounds.length>=12,'only '+rounds.length+' samples')
    return units.map((_,i)=>new Set(rounds.map(r=>r[i])).size)
  }
  async function open(name){
    frames=new Map();msg={}
    await hit('自由布兵')      // the lobby of the other mode has no speeds
    await hit('0.25×')
    await p.locator('input[type=file]').setInputFiles({name:'scene.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({
      version:1,mode:'match',seed:SEEDS[name],reverse:false,limit_s:1200,victory:'conquest',terrain:'open',spacing:36,cap:100,stock:null,rows:Array(26).fill('.'.repeat(44)),units:[],
      seats:[['甲','#4a9bff'],['乙','#ef6359']].map(([name,color])=>({name,color,team:null,age:1,civ:'',techs:[],tactic:'charge',formation:'',ai:'builtin',strategy:'balanced',difficulty:'moderate'}))}))})
    await p.getByText('已载入场景').waitFor();await hit('开始演练');await wait(()=>msg.frame&&msg.status&&msg.meta,'match')
  }
  const pause=async()=>{if(msg.status.running)await play();await wait(()=>!msg.status.running,'pause');await wait(async()=>await shown()===msg.frame.tick,'front')}
  /** Play on until a tick. Eight ticks a second at most, so that every tick is recorded. */
  async function until(tick,rate='4×'){await hit(rate);if(!msg.status.running)await play();await wait(()=>msg.frame.tick>=tick,'tick '+tick);await pause()}
  const close=async()=>{await hit('返回配置');await p.getByText('开始演练').first().waitFor()}

  await p.goto(url);await wait(()=>msg.type==='ready','ready')

  if(parts.includes('parade')){
    await open('parade')
    await wait(()=>msg.frame.tick>=1,'standing')
    const units=msg.frame.units.filter(u=>!u.size)
    assert.equal(units.length,24);assert.ok(units.every(u=>u.act==='idle'))
    // Eight ticks of standing at a quarter of the speed are sixteen seconds.
    // Half a breath of 2.6 s takes 5.2 s here, wherever in it the watching starts.
    const idle=await watch(units,5600);assert.ok(msg.frame.tick<=8)
    assert.deepEqual(units.filter((_,i)=>idle[i]<2).map(u=>u.kind),[],'everybody breathes')
    assert.ok(Math.max(...idle)<=5,'and does nothing else: '+idle)
    await pause()
    const held=await pixels(units);await p.waitForTimeout(400);assert.deepEqual(await pixels(units),held,'a pause holds every picture')
    await shot('parade-idle');step('24 types stand')
    await until(34)
    for(const u of units)for(let face=0;face<8;face++)
      assert.deepEqual([later(u,9+3*face).act,later(u,9+3*face).face],['walk',face],u.kind)
    // A walking unit changes with each tick, and comes back to the same picture after a jump.
    await seek(13);const moving=units.map(u=>later(u,13)),there=await pixels(moving)
    await shot('parade-walk');await seek(30);await seek(13);assert.deepEqual(await pixels(moving),there,'seek')
    await close();step('24 types walk in eight headings')
  }
  if(parts.includes('fight')){
    await open('fight');await until(50)
    const mine=msg.frame.units.filter(u=>u.owner==='1'),wrong=[]
    assert.equal(mine.length,19)
    for(const u of mine){
      const blows=[...frames.values()].filter(f=>f.tick>1&&later(u,f.tick).act==='strike').map(f=>f.tick)
      assert.ok(blows.length,u.kind);assert.equal(later(u,50).act,'idle')
      // Same place and heading, struck and at rest: another picture.
      const t=blows.filter(t=>later(u,t).pos.join()===later(u,50).pos.join()).pop()
      await seek(t);const [blow]=await pixels([later(u,t)])
      if(u.kind==='archer'||u.kind==='galley')assert.equal((await read(later(u,t))).实际活动,'攻击')
      await seek(50);const [rest]=await pixels([later(u,50)])
      if(blow===rest)wrong.push(u.kind)
    }
    assert.deepEqual(wrong,[]);await seek(18);await shot('fight')
    await close();step('19 types strike and stop')
  }
  if(parts.includes('economy')){
    await open('economy');await until(76)
    const workers=[['villager',[9.5,9.6]],['villager',[47.5,6.5]]].map(([k,at])=>of(k,at))
    assert.deepEqual([(await read(workers[0])).实际活动,(await read(workers[0])).携带],['等待（载货，没有可用存放点）','木材 10'])
    assert.equal((await read(workers[1])).实际活动,'等待（载货，无路可达存放点）')
    await shot('economy-full')
    // Full and stuck: two breathing pictures, no axe. The same man cut wood here before.
    await seek(66);await hit('1×');await play();const waiting=await watch(workers,2200);await play()
    assert.ok(Math.max(...waiting)<=2,'waiting '+waiting)
    const busy={forager:[28.5,9.5],hunter:[35.5,9.5],miner:[28.5,19.5],quarrier:[36.5,19.5],angler:[40.5,29.5],mender:[38.5,24.5]}
    const at=frames.get(24).units.filter(u=>u.owner==='2'&&u.kind==='villager')
    const near=Object.values(busy).map(([x,y])=>at.slice().sort((a,b)=>Math.hypot(a.pos[0]-x,a.pos[1]-y)-Math.hypot(b.pos[0]-x,b.pos[1]-y))[0])
    assert.deepEqual(near.map(u=>u.act),['forage','hunt','mine','mine','fish','repair'])
    near.push(of('fishing_ship',[40,36],frames.get(24)));assert.equal(near[6].act,'fish')
    await seek(20);await play();const work=await watch(near,2600);await play()
    assert.ok(Math.min(...work)>=3,'working '+work);await shot('economy-work')
    await p.locator('.accent',{hasText:'返回实时'}).click();await until(196)
    const cutter=workers[0],acts=[...frames.values()].sort((a,b)=>a.tick-b.tick).map(f=>later(cutter,f.tick).act).filter((v,i,l)=>v!==l[i-1])
    assert.equal(acts.slice(acts.indexOf('chop')).slice(0,6).join(),'chop,wait,return,unload,walk,chop')
    await close();step('work, full, stuck, unloaded, back to work')
  }
  if(parts.includes('service')){
    await open('service');await until(56)
    const check=async(kind,near,tick,activity,cargo)=>{
      const u=of(kind,near,frames.get(tick));await seek(tick);const facts=await read(u)
      assert.deepEqual([facts.实际活动,facts.携带],[activity,cargo],kind+' '+tick)
    }
    const when=(kind,act)=>[...frames.values()].sort((a,b)=>a.tick-b.tick).find(f=>f.units.some(u=>u.kind===kind&&u.act===act)).tick
    const spot=(kind,act)=>frames.get(when(kind,act)).units.find(u=>u.kind===kind&&u.act===act).pos
    for(const [kind,act,label,cargo] of [['trade_cart','load','装上货物',true],['trade_cart','return','携货返回',true],['trade_cart','unload','卸下物资',false],
      ['trade_ship','load','装上货物',true],['transport','board','接乘员上船',false],['transport','land','放乘员下船',false],
      ['monk','heal','治疗',false],['monk','take','拾取圣物','圣物 1'],['monk','store','安放圣物',false]]){
      const tick=when(kind,act),u=of(kind,spot(kind,act),frames.get(tick))
      await check(kind,u.pos,tick,label,cargo===true?'黄金 '+u.carrying:cargo||undefined);await shot('service-'+kind+'-'+act)
    }
    await close();step('trade, passengers, healing and a relic')
  }
  if(parts.includes('pace')){
    // An ordinary match, saved with its ordinary picture every fourth tick and played from the file.
    await open('pace');await until(60)
    const role=(kind,y,owner='1')=>frames.get(0).units.find(u=>u.owner===owner&&u.kind===kind&&Math.abs(u.pos[1]-y)<.1)
    const quick=role('archer',4),sentry=role('archer',14),slow=role('mangonel',9)
    const at=(rows,u,act)=>rows.filter(r=>'u'+r[1]===u.id&&r[3]===act).map(r=>r[0])
    await hit('暂停并保存');await wait(()=>msg.saved,'saved');const name=msg.saved
    const replay=await p.evaluate(n=>fetch('/api/replays/'+n).then(r=>r.json()),name)
    assert.deepEqual(replay.frames.slice(0,4).map(f=>f.tick),[0,4,8,12])
    const fired=at(replay.actions.acts,quick,'strike'),stones=at(replay.actions.acts,slow,'strike')
    assert.ok(fired.length>10&&stones.length>=4);assert.deepEqual(at(replay.actions.acts,sentry,'strike'),[])
    const between=fired.filter(t=>t%4);assert.ok(between.length>=fired.length/2,'most shots fall between two pictures')
    step('a match with shots between its pictures is saved')
    await hit('返回配置')
    const view=async()=>{await hit('回放库');await p.locator('.replayList button').first().click();await wait(async()=>(await p.locator('.mapTitle').innerText()).includes('回放'),'replay')}
    await view();assert.equal(await p.getByText('动作时序未记录').count(),0)
    // A jump to a tick without a picture stops there and tells what happened.
    await seek(between[1]);assert.equal((await read(quick)).实际活动,'攻击')
    assert.match(await p.locator('.sceneFoot').innerText(),/位置与数值取自第 \d+ 拍/)
    await shot('pace');const blow=(await pixels([quick]))[0]
    await seek(between[1]+1);assert.notEqual((await pixels([quick]))[0],blow);assert.equal((await read(quick)).实际活动,'攻击间隔')
    await seek(between[1]);assert.equal((await pixels([quick]))[0],blow)
    await p.getByTitle('单步 · 物理拍').click();assert.equal(await shown(),between[1]+1,'a step is one tick')
    step('jumps between the pictures')
    for(const rate of ['1×','4×']){
      await seek(0);await hit(rate);await play()
      // Which shots were on the screen, and did the cancelled one ever leave?
      const seen=await field.evaluate(async(c,ms)=>{
        const out=new Set(),end=performance.now()+ms,small=document.querySelector('.sceneFoot small')
        while(performance.now()<end){out.add(+small.innerText.match(/第 (\d+) 拍/)[1]);await new Promise(requestAnimationFrame)}
        return [...out]
      },rate==='1×'?11000:3500)
      await play();const last=Math.max(...seen),due=fired.filter(t=>t<last)
      assert.ok(due.length>=4,rate+' reached '+last)
      const missed=due.filter(t=>!seen.includes(t));assert.ok(missed.length<=due.length*(rate==='1×'?0:.4),rate+' missed '+missed)
    }
    const leave=async()=>{await hit('载入配置');await hit('自由布兵');await p.getByText('开始演练').first().waitFor()}
    await leave()
    // The same file without its rows, as older versions wrote it.
    await p.route('**/api/replays/*',async r=>{const res=await r.fetch(),{actions,...old}=await res.json();await r.fulfill({response:res,json:old})})
    await view();await p.getByText('动作时序未记录').waitFor();await seek(4)
    await p.getByTitle('单步 · 物理拍').click();assert.equal(await shown(),8,'without rows a step is one picture')
    await p.unroute('**/api/replays/*');await leave();step('a saved match plays its shots between the pictures')
  }
  if(parts.includes('recall')){
    // An attack that was called off between two pictures, another that changed its target, and a load.
    await open('recall');await until(60)
    const role=(kind,y)=>frames.get(0).units.find(u=>u.owner==='1'&&u.kind===kind&&Math.abs(u.pos[1]-y)<.1)
    const quitter=role('archer',4),turner=role('archer',12),cutter=role('villager',27),wood=new Map([...frames].map(([t,f])=>[t,later(cutter,t).carrying]))
    // A busy machine may join two ticks in one message. What was seen live is the truth for the replay.
    const heard=[40,39,38,37,35,33,31,30,29,27,25,23,21,18,17,14].filter(t=>wood.has(t)),unpictured=heard.filter(t=>t%4)
    assert.ok(unpictured.length>=8&&new Set(unpictured.map(t=>wood.get(t))).size>=3,'ticks without a picture were seen live')
    await hit('暂停并保存');await wait(()=>msg.saved,'saved');await hit('返回配置')
    const view=async()=>{await hit('回放库');await p.locator('.replayList button').first().click();await wait(async()=>(await p.locator('.mapTitle').innerText()).includes('回放'),'replay')}
    const pick=async u=>{const {b,x,y}=await place(u.pos);await p.mouse.click(b.x+x,b.y+y);await p.mouse.move(b.x+b.width/2,3);await p.locator('.inspected').waitFor()}
    const facts=async()=>Object.fromEntries((await p.locator('.inspected .infoRow').allInnerTexts()).map(r=>r.split('\n').map(s=>s.trim())))
    /** Pixels of the dashed line from a unit to its target, half way: buildings cover the box at its end. */
    const line=async(u,to)=>{const {x,y}=await place(u.pos.map((v,i)=>(v+to[i])/2));await p.waitForTimeout(60);return field.evaluate((c,{x,y})=>{
      const k=c.width/c.clientWidth,d=c.getContext('2d').getImageData((x-9)*k|0,(y-9)*k|0,18*k|0,18*k|0).data;let n=0
      for(let i=0;i<d.length;i+=4)n+=+(d[i]>215&&d[i+1]>195&&d[i+2]>130&&d[i+2]<190)
      return n},{x,y})}
    const home=[11,4],barn=[10.5,9.5],shed=[11,14]
    /** Jump, then select: a jump on the timeline drops the selection. */
    const go=async(t,u)=>{const x=p.getByTitle('取消选择',{exact:true});if(await x.count())await x.click();await seek(t);await pick(u);return facts()}
    await view();let now=await go(8,quitter);await shot('recall-aim')
    assert.deepEqual([now.实际活动,now.当前命令],['准备攻击','攻击']);assert.ok(await line(quitter,home)>5)
    for(const from of [8,60]){
      await seek(from);now=await go(9,quitter);await shot('recall-'+from)
      assert.deepEqual([now.实际活动,now.当前命令,now.目标],['闲置',undefined,undefined]);assert.equal(await line(quitter,home),0,'no line is left')
    }
    // Selected at tick 8 and stepped on, the line goes with the tick as well.
    await go(8,quitter);await p.getByTitle('单步 · 物理拍').click();assert.equal(await shown(),9);assert.equal(await line(quitter,home),0)
    await go(9,turner);assert.ok(await line(turner,barn)>5);await go(10,turner);assert.equal(await line(turner,barn),0);assert.ok(await line(turner,shed)>5)
    for(const t of heard)assert.equal((await go(t,cutter)).携带,wood.get(t)?'木材 '+wood.get(t):undefined,'wood at '+t)
    const leave=async()=>{await hit('载入配置');await hit('自由布兵');await p.getByText('开始演练').first().waitFor()}
    await leave()
    // A file from before these rows: the old order is dated and has no line.
    await p.route('**/api/replays/*',async r=>{const res=await r.fetch(),old=await res.json();for(const k of ['loads','orders','aims'])delete old.actions[k];await r.fulfill({response:res,json:old})})
    await view();now=await go(9,quitter)
    assert.deepEqual([now.实际活动,now.当前命令],['闲置','攻击（第 8 拍）']);assert.equal(await line(quitter,home),0)
    await p.unroute('**/api/replays/*');await leave();step('orders, targets and loads between the pictures')
  }
  if(parts.includes('gallery')){
    const rows=p.locator('.gallery section')
    const captions=async kind=>(await p.locator('.gallery [data-kind='+kind+'] .poses span').allInnerTexts()).join()
    const show=async mode=>{
      await hit(mode);await p.getByTitle('操作说明',{exact:true}).click();await hit('查看全部单位动作');await rows.first().waitFor()
      assert.equal(await rows.count(),24);assert.ok((await p.locator('.hint[data-mode]').innerText()).startsWith(mode))
    }
    await show('常规对局')
    assert.equal(await captions('monk'),'待机,移动,治疗')
    for(const kind of ['trade_cart','trade_ship'])assert.equal(await captions(kind),'待机,移动,装上货物,卸下物资')
    for(const word of ['采集浆果','宰取肉食','捕鱼','维修'])assert.ok((await captions('villager')).includes(word),word)
    await p.getByTitle('关闭',{exact:true}).click()
    // The modules of free placement give a monk and a trader nothing to do.
    await show('自由布兵')
    assert.equal(await captions('archer'),'待机,移动,攻击')
    for(const kind of ['monk','trade_cart','trade_ship'])assert.equal(await captions(kind),'待机,移动')
    for(const word of ['采集浆果','宰取肉食','维修'])assert.ok(!(await captions('villager')).includes(word),word)
    await p.getByLabel('朝向',{exact:true}).selectOption('0')
    const canvas=p.locator('.gallery canvas').first(),seen=new Set()
    await wait(async()=>seen.add(await canvas.evaluate(c=>c.toDataURL())).size>=6,'moving samples');await shot('gallery')
    await p.getByTitle('关闭',{exact:true}).click();assert.equal(await rows.count(),0);step('gallery')
  }
  assert.deepEqual(errors,[]);step('OK · '+parts.join(', '))
}finally{
  await browser?.close();server.removeAllListeners('exit');server.kill()
  await new Promise(done=>server.exitCode!==null||server.signalCode?done():server.on('exit',done))
  rmSync(dir,{recursive:true,force:true})
}
