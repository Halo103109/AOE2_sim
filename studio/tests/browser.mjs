// Run against a fresh Studio instance with an empty, temporary --data-dir.
import {strict as assert} from 'node:assert'
import {existsSync} from 'node:fs'
import {join} from 'node:path'
import {chromium} from 'playwright-core'

const url=process.env.STUDIO_TEST_URL
if(!/^http:\/\/127\.0\.0\.1:[0-9]+\/?$/.test(url||''))throw Error('Set STUDIO_TEST_URL to a disposable loopback Studio')
const executablePath=process.env.STUDIO_BROWSER||[
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/chromium','/usr/bin/google-chrome'
].find(existsSync)
const browser=await chromium.launch({headless:true,executablePath})
const p=await browser.newPage({viewport:{width:1366,height:768},locale:'zh-CN'})
const errors=[]
let msg,meta
p.on('pageerror',e=>errors.push(e.message))
p.on('websocket',socket=>socket.on('framereceived',({payload})=>{
  const data=JSON.parse(payload)
  if(data.type==='error')errors.push(data.message)
  msg=data
  if(data.meta)meta=data.meta
}))
p.setDefaultTimeout(8000)
const button=name=>p.getByRole('button',{name,exact:true}).first()
const hit=name=>button(name).click()
const label=name=>p.getByLabel(name,{exact:true})
const kind=k=>p.locator('[data-kind="'+k+'"]').click()
async function shot(name){
  if(process.env.STUDIO_SHOTS){
    await p.waitForTimeout(180)
    await p.screenshot({path:join(process.env.STUDIO_SHOTS,name+'.png')})
  }
}
async function wait(test){
  const start=Date.now()
  while(!test()){
    if(errors.length||Date.now()-start>32000)throw Error('Check failed '+test.toString()+' '+errors.join(', '))
    await p.waitForTimeout(45)
  }
}
const coords=async(x,y)=>{
  const b=await p.getByTestId('field').boundingBox()
  const t=Math.min((b.width-20)/40,(b.height-20)/27)
  return [b.x+b.width/2+(x-20)*t,b.y+b.height/2+(y-13.5)*t]
}
const place=async(x,y)=>p.mouse.click(...await coords(x,y))
const stamp=async(n)=>{
  await label('放置数量').fill(String(n))
  await label('放置数量').press('Enter')
}
const run=async mode=>{
  await hit('开始演练')
  await wait(()=>msg?.status?.running&&meta?.config.mode===mode&&msg.status.tick>1)
  assert.equal(meta.rules,catalog[mode].rules)
  assert.equal(meta.mechanics,catalog[mode].mechanics)
  assert.match(meta.provenance,/联合转换档/)
}
const stop=async()=>{
  await p.locator('.play').click()
  await wait(()=>msg?.status&&!msg.status.running)
}
const leave=async()=>{
  await hit('返回配置')
  await wait(()=>msg.type==='ready')
}
let catalog
try{
  const previous=await (await p.request.get(new URL('/api/replays',url).href)).json()
  assert.deepEqual(previous,[],'Use a test server with an empty --data-dir')
  await p.goto(url)
  await wait(()=>!!msg)
  assert.equal(msg.type,'ready','Do not replace an active session')
  catalog=await (await p.request.get(new URL('/api/catalog',url).href)).json()
  assert.equal(catalog.match.rules,catalog.arena.rules)
  for(const profile of Object.values(catalog)){
    assert.equal(profile.units.length,143)
    assert.equal(profile.civs.length,56)
    assert.equal(profile.units.find(u=>u.kind==='fishing_ship').hp,50)
    assert.equal(profile.units.find(u=>u.kind==='tower').cost[1],35)
  }
  await p.getByTestId('field').waitFor()
  await shot('arena')
  await kind('skirmisher')
  const details=p.locator('details.reference')
  await details.getByText('90%',{exact:true}).waitFor()
  await details.getByText('26 秒',{exact:true}).waitFor()
  await shot('unit')
  await p.keyboard.press('Escape')
  await hit('场景预设')
  await p.locator('.example').filter({hasText:'空白战场'}).click()
  await stamp(4)
  await kind('archer')
  await place(7,12)
  await hit('红方')
  await kind('skirmisher')
  await place(30,13)
  await p.locator('.sceneName').getByText('8 个对象').waitFor()
  await p.keyboard.press('Control+z')
  await p.locator('.sceneName').getByText('4 个对象').waitFor()
  await p.keyboard.press('Control+y')
  await p.locator('.sceneName').getByText('8 个对象').waitFor()
  await p.getByTitle('阵营与科技',{exact:true}).first().click()
  await label('队伍').selectOption('1')
  await hit('添加阵营')
  await label('队伍').selectOption('1')
  await hit('应用设置')
  await stamp(1)
  await kind('knight')
  await place(12,21)
  await hit('2×')
  await run('arena')
  assert.deepEqual(meta.config.seats.map(s=>s.team),[1,null,1])
  assert.equal(meta.config.units.length,9)
  assert.equal(msg.status.speed,2)
  await stop()
  const tick=msg.frame.tick
  await p.getByTitle('单步 · 物理拍').click()
  await wait(()=>msg.frame.tick===tick+1)
  await hit('干预演练')
  await stamp(1)
  await kind('knight')
  await place(15,4)
  await wait(()=>msg.status.edits===1)
  await p.mouse.click(...await coords(15,4),{button:'right'})
  const added=msg.frame.units.find(u=>u.owner==='1'&&u.kind==='knight')
  assert.ok(added)
  await p.mouse.move(...await coords(...added.pos))
  await p.mouse.down()
  await p.mouse.move(...await coords(20,5),{steps:8})
  await p.mouse.up()
  await wait(()=>msg.status.edits===2)
  const moved=msg.frame.units.find(u=>u.owner==='1'&&u.id===added.id)
  assert.ok(Math.abs(moved.pos[0]-20)<=.25)
  await hit('完成干预')
  await hit('暂停并保存')
  await wait(()=>!!msg.saved)
  const file=msg.saved
  await leave()
  await hit('回放库')
  await p.locator('.replayList button').first().click()
  await button('载入配置').waitFor()
  await label('时间轴').press('End')
  const replay=await (await p.request.get(new URL('/api/replays/'+file,url).href)).json()
  assert.deepEqual(replay.summary.interventions.map(v=>v.change.op),['add','move'])
  assert.equal(replay.frames.at(-1).tick,tick+1)
  assert.equal(replay.frames.at(-1).units.length,10)
  await hit('载入配置')
  await hit('场景预设')
  await p.locator('.example').filter({hasText:'岸堡封锁'}).click()
  await shot('shore')
  await hit('16×')
  await run('arena')
  await wait(()=>msg.status.tick>=96)
  assert.equal(msg.status.speed,16)
  await stop()
  await hit('数据统计')
  await p.getByRole('dialog').waitFor()
  await shot('statistics')
  await p.keyboard.press('Escape')
  await leave()
  await hit('常规对局')
  await hit('添加席位')
  for(const [i,n] of [1,1,2].entries())await label('队伍 '+(i+1)).selectOption(String(n))
  await label('文明 1').selectOption('britons')
  await label('难度 2').selectOption('extreme')
  const preview=p.waitForResponse(r=>r.url().endsWith('/api/preview')&&r.request().postDataJSON()?.terrain==='coast')
  await label('地图类型').selectOption('coast')
  const map=await (await preview).json()
  assert.equal(map.spawns.length,3)
  assert.equal(map.rules,catalog.match.rules)
  await label('出生位置预览').waitFor()
  await shot('lobby')
  await run('match')
  assert.equal(meta.config.seats[0].civ,'britons')
  assert.equal(meta.config.terrain,'coast')
  assert.deepEqual(meta.rows,map.rows)
  assert.deepEqual(msg.frame.units.filter(u=>u.kind==='town_center').map(u=>[u.owner,u.pos]),map.spawns)
  assert.deepEqual(meta.periods,{1:6,2:2,3:6})
  await wait(()=>msg.frame.tick>=48)
  await shot('match')
  await stop()
  assert.equal(msg.frame.stats.length,3)
  console.log('OK · manual 2v1 + edits + replay + shoreline + 2v1 economy ·',meta.rules.slice(0,12))
  await leave()
  assert.equal((await (await p.request.get(new URL('/api/replays',url).href)).json()).length,3)
  if(catalog.match.scripts.some(s=>s.kind==='net075')&&catalog.match.scripts.some(s=>s.kind==='core060')){
    await hit('恢复默认')
    await label('控制器 1').selectOption('core060')
    assert.equal(await label('文明 1').inputValue(),'britons')
    assert.equal(await label('文明 1').locator('option[value="italians"]').count(),0)
    assert.equal(await label('文明 2').locator('option[value="italians"]').count(),1)
    await label('控制器 2').selectOption('net075')
    await label('文明 2').selectOption('franks')
    await label('难度 2').selectOption('extreme')
    await label('出生位置预览').waitFor()
    await shot('packages')
    await hit('开始演练')
    await wait(()=>msg?.status?.running&&msg.frame.tick>=4)
    assert.equal(meta.scripts[1].label,'AB-Core 0.6.0')
    assert.equal(meta.scripts[2].label,'AB-NetK 0.7.5')
    assert.ok(meta.scripts[2].defines.includes('difficulty-extreme'))
    assert.ok(meta.scripts[2].approximate&&meta.scripts[2].gather)
    await stop()
    assert.equal(msg.status.error,'')
    assert.ok(msg.frame.stats.every(s=>s.issued>0))
    console.log('OK · verified script packages with civ bindings ·',msg.frame.tick,'ticks')
    await leave()
  }
  assert.deepEqual(errors,[])
}catch(e){
  console.error(errors, (await p.locator('body').innerText()).slice(-375))
  await shot('failure')
  throw e
}finally{
  await browser.close()
}
