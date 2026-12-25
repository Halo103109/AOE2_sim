// Combat panel, range and blast overlays in a real browser. Starts its own server on the
// PUBLIC STAND-IN data (sim/tests/studio_standin.py), so it proves nothing about Build 188329.
import {strict as assert} from 'node:assert'
import {execFileSync,spawn} from 'node:child_process'
import {existsSync,mkdtempSync,rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {chromium} from 'playwright-core'

const root=fileURLToPath(new URL('../..',import.meta.url)),folder=mkdtempSync(join(tmpdir(),'studio-combat-'))
const python=process.env.PYTHON||(process.platform==='win32'?'python':'python3')
const env={...process.env,PYTHONPATH:root,PYTHONIOENCODING:'utf-8'}
delete env.AOE2_PROFILE_DIR
execFileSync(python,['-B','-c','import sys;from sim.tests import studio_standin as s;s.write(sys.argv[1])',folder],{cwd:folder,env})
const server=spawn(python,['-B','-m','sim.tests.studio_standin','--profiles',folder,'--data-dir',join(folder,'data'),
  '--no-browser','--builtin-only'],{cwd:folder,env,stdio:['ignore','pipe','inherit']})
const ended=new Promise(done=>server.once('exit',done))
const executablePath=process.env.STUDIO_BROWSER||[
  'C:/Program Files/Google/Chrome/Application/chrome.exe','C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/chromium','/usr/bin/google-chrome'].find(existsSync)
let browser,p
async function shot(name){if(process.env.STUDIO_SHOTS)await p.screenshot({path:join(process.env.STUDIO_SHOTS,name+'.png')})}
try{
  const url=await new Promise((resolve,reject)=>{
    let text=''
    server.stdout.on('data',d=>{text+=d;const m=text.match(/http:\/\/127\.0\.0\.1:\d+\//);if(m)resolve(m[0])})
    ended.then(code=>reject(Error('server stopped '+code)))
  })
  browser=await chromium.launch({headless:true,executablePath})
  p=await browser.newPage({viewport:{width:1366,height:768},locale:'zh-CN'})
  p.setDefaultTimeout(8000)
  const errors=[];let msg
  p.on('pageerror',e=>errors.push(e.message))
  p.on('websocket',s=>s.on('framereceived',({payload})=>{msg=JSON.parse(payload);if(msg.type==='error')errors.push(msg.message)}))
  const wait=async test=>{
    const start=Date.now()
    while(!test()){if(errors.length||Date.now()-start>15000)throw Error('Check failed '+test+' '+errors);await p.waitForTimeout(30)}
  }
  const panel=p.getByTestId('combat'),damage=p.getByTestId('damage')
  const text=async()=>(await panel.innerText()).replace(/\s+/g,' ')
  const has=async(...parts)=>{const now=await text();for(const part of parts)assert.ok(now.includes(part),part+' in '+now)}
  const scope=async name=>assert.equal(await panel.locator('[data-scope]').getAttribute('data-scope'),name)
  const at=async([x,y])=>{
    const b=await p.getByTestId('field').boundingBox(),t=Math.min((b.width-20)/40,(b.height-20)/27)
    return {x:b.x+b.width/2+(x-20)*t,y:b.y+b.height/2+(y-13.5)*t,t}
  }
  const click=async pos=>{const c=await at(pos);await p.mouse.click(c.x,c.y);await p.mouse.move(c.x,5)}
  /** Width in map tiles of the pixels that one toggle draws. Compared inside the page: a canvas is megabytes. */
  async function drawn(title){
    const read=keep=>p.getByTestId('field').evaluate((c,keep)=>{
      const now=new Uint32Array(c.getContext('2d').getImageData(0,0,c.width,c.height).data.buffer),old=window.__pixels
      if(keep){window.__pixels=now;return 0}
      let x0=Infinity,x1=-1
      for(let i=0;i<now.length;i++)if(now[i]!==old[i]){const x=i%c.width;if(x<x0)x0=x;if(x>x1)x1=x}
      return x1<0?0:x1-x0+1
    },keep)
    const toggle=async()=>{await p.getByTitle(title,{exact:true}).click();await p.mouse.move(5,5)}
    const {t}=await at([0,0])
    await read(true);await toggle()
    const width=await read(false)
    await toggle()
    return width/t
  }
  await p.goto(url)
  await wait(()=>msg?.type==='ready')

  // Catalogue: the ram's 2 is not its damage against buildings.
  assert.match(await p.locator('[data-kind="ram"]').getAttribute('title'),/2 攻击 · 对建筑 \+125/)
  await p.locator('[data-kind="ram"]').click()
  await scope('base')
  await has('演示数据 · 内置扩展示例','近战攻击 2 点','对建筑额外 +125 点','充能攻击与闪避 未知','未配置范围伤害')
  assert.equal(await damage.innerText(),'127 点')
  await shot('combat-ram')
  await p.getByLabel('伤害计算目标').selectOption('knight')
  assert.equal(await damage.innerText(),'1 点')
  await p.locator('[data-kind="spearman"]').click()
  await has('对骑兵额外 +15 点')
  assert.equal(await damage.innerText(),'18 点')   // scout, no melee armour: 3 + 15

  // A prepared field: research on one side, a blast weapon, and an enemy inside its reach.
  const seat=(name,color,extra)=>({name,color,team:null,age:4,civ:'',techs:[],tactic:'guard',formation:'',ai:'builtin',
    strategy:'balanced',difficulty:'moderate',...extra})
  const setup={version:1,mode:'arena',seats:[seat('蓝方','#4a9bff',{civ:'maritime',techs:['fletching','forging']}),seat('红方','#ef6359',{})],
    seed:7,reverse:false,limit_s:60,victory:'last_standing',rows:Array(27).fill('.'.repeat(40)),terrain:'open',spacing:36,cap:100,stock:null,
    units:[{owner:1,kind:'elite_skirmisher',pos:[14,13]},{owner:1,kind:'knight',pos:[14,20]},
      {owner:2,kind:'tower',pos:[20,13]},{owner:2,kind:'archer',pos:[30,5]}]}
  await p.locator('input[type=file]').setInputFiles({name:'s.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(setup))})
  await p.locator('.sceneName').getByText('4 个对象').waitFor()
  await click([14,13])
  await has('圆形 · 1.8 格','全额半径 0.5 格','线性 · ×0.75 → ×0.25','仍爆炸 ×0.5')
  const near=(got,want,label)=>assert.ok(Math.abs(got-want)<.35,label+' '+got+' != '+want)
  near(await drawn('所选单位攻击范围'),2*(5+.25),'base range ring')
  near(await drawn('范围伤害圈'),2*1.8,'blast preview')
  await shot('combat-blast')

  await p.getByRole('button',{name:'开始演练',exact:true}).first().click()
  await wait(()=>msg?.status?.running&&msg.frame.units.some(u=>u.kind==='elite_skirmisher'&&u.action==='attack'))
  await p.locator('.play').click()
  await wait(()=>msg?.status&&!msg.status.running)
  assert.deepEqual(msg.frame.defs['1'].elite_skirmisher,{attack:4,reach:6})
  const own=msg.frame.units.find(u=>u.kind==='elite_skirmisher'),tower=msg.frame.units.find(u=>u.kind==='tower')
  await click(own.pos)
  await scope('live')
  await has('穿刺攻击 4 点 基础 3','射程 6 格 基础 5','箭羽 射程 +1，攻击 +1','目标按当局实际护甲计算')
  assert.equal(await p.getByLabel('伤害计算目标').inputValue(),'')
  near(await drawn('所选单位攻击范围'),2*(6+.25),'researched range ring')
  // The target alone draws no blast. Step until a shot is in the air, then until it lands.
  const mine=x=>String(x.owner)==='1'&&x.source===own.id
  const until=async(label,test)=>{
    for(let i=0;i<80&&!test();i++){
      const tick=msg.frame.tick
      await p.getByTitle('单步 · 物理拍').click()
      await wait(()=>msg?.frame?.tick>tick)
    }
    assert.ok(test(),label)
    await p.mouse.move(5,5)
  }
  const quiet=()=>!msg.frame.flights.some(mine)&&!(msg.frame.impacts||[]).some(mine)
  await until('a pause between shots',()=>quiet()&&msg.frame.units.find(u=>u.id===own.id&&u.owner==='1').aimPoint)
  await has('当前状态 目标在射程内','飞行中 无')
  assert.equal(await drawn('范围伤害圈'),0,'no blast at the target without a shot')
  const c=await at([own.pos[0]+3,own.pos[1]])
  await p.mouse.move(c.x,c.y)
  await shot('combat-preview')
  await until('a shot in the air',()=>msg.frame.flights.some(mine))
  const flight=msg.frame.flights.find(mine)
  await has('落点 · 飞行中 ['+flight.aim.map(n=>String(+n.toFixed(2))).join(', ')+']')
  near(await drawn('范围伤害圈'),2*1.8,'ring at the landing point')
  await shot('combat-flight')
  await until('the shot landed',()=>(msg.frame.impacts||[]).some(mine))
  assert.equal(msg.frame.impacts.find(mine).exploded,true)
  await has('爆炸 1.8 · ')
  await shot('combat-live')
  await click(tower.pos)
  near(await drawn('所选单位攻击范围'),2+2*8,'tower range runs from its walls')

  // One seat: its own values stay, a visible enemy shows public base values and no rings.
  await p.getByLabel('观察视角').selectOption('1')
  await wait(()=>msg.seat===1)
  assert.deepEqual(Object.keys(msg.frame.defs),['1'])
  assert.ok(!msg.frame.units.some(u=>u.kind==='archer'),'the far archer stays hidden')
  await click(own.pos)
  await scope('live')
  await click(tower.pos)
  await scope('contact')
  await has('当前视角未知')
  assert.equal(await drawn('所选单位攻击范围'),0,'no ring for a contact')
  await shot('combat-contact')
  await p.getByLabel('观察视角').selectOption('all')
  await wait(()=>msg.seat===null)
  await p.getByRole('button',{name:'暂停并保存',exact:true}).click()
  await wait(()=>!!msg.saved)
  await p.getByRole('button',{name:'返回配置',exact:true}).click()
  await wait(()=>msg.type==='ready')

  // Replays: complete values now, and an honest gap for recordings made before this field.
  let old=false
  await p.route('**/api/replays/*',async route=>{
    const response=await route.fetch()
    if(!old)return route.fulfill({response})
    const data=await response.json()
    for(const f of data.frames)delete f.defs
    return route.fulfill({response,json:data})
  })
  for(const name of ['live','legacy']){
    old=name==='legacy'
    await p.getByRole('button',{name:'回放库',exact:true}).click()
    await p.locator('.replayList button').first().click()
    await p.locator('.replayList').waitFor({state:'hidden'})   // the page behind may show the previous replay until then
    await p.getByRole('button',{name:'载入配置',exact:true}).waitFor()
    await p.getByLabel('时间轴').press('End')
    await click(own.pos)
    await scope(name)
    await has('穿刺攻击 4 点 基础 3',old?'此回放未记录':'箭羽 射程 +1，攻击 +1')
  }
  await shot('combat-legacy')

  // This stand-in has no weapon that stays silent on a miss, so its recording is edited here:
  // the same arrival once as an explosion and once as a dud. Kernel duds: tests/combat.test.mjs.
  await p.unroute('**/api/replays/*')
  let exploded=true
  await p.route('**/api/replays/*',async route=>{
    const response=await route.fetch(),data=await response.json()
    for(const f of data.frames){
      f.flights=[]
      f.impacts=[{point:[26,18],owner:1,source:own.id,kind:'elite_skirmisher',radius:1.8,result:'miss',exploded}]
    }
    return route.fulfill({response,json:data})
  })
  for(exploded of [true,false]){
    await p.getByRole('button',{name:'回放库',exact:true}).click()
    await p.locator('.replayList button').first().click()
    await p.locator('.replayList').waitFor({state:'hidden'})   // the page behind may show the previous replay until then
    await p.getByRole('button',{name:'载入配置',exact:true}).waitFor()
    await p.getByLabel('时间轴').press('End')
    await click(own.pos)
    await has(exploded?'爆炸 1.8 · 未波及':'未爆 [26, 18]')
    await shot('combat-'+(exploded?'explosion':'dud'))
    await click([36,24])   // without a selection there is no label to measure
    const width=await drawn('范围伤害圈')
    if(exploded)near(width,2*1.8,'explosion')
    else assert.ok(width>0&&width<1.6,'a dud has a marker and no ring: '+width)
  }
  assert.deepEqual(errors,[])
  console.log('OK · panel, counters, rings, blast, seat view, replay · public stand-in')
}catch(e){
  if(p){console.error((await p.locator('body').innerText().catch(()=>'')).slice(-600));await shot('combat-failure').catch(()=>{})}
  throw e
}finally{
  await browser?.close()
  server.kill();await ended
  rmSync(folder,{recursive:true,force:true})
}
