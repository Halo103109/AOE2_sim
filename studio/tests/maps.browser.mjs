// Opt-in browser test against a disposable Studio with a local, legal DE recording.
// The default expectations use aoc-mgz's de-62.0 opening and a registered Immortal.
import assert from 'node:assert/strict'
import {existsSync,mkdirSync} from 'node:fs'
import {basename,join} from 'node:path'
import {chromium} from 'playwright-core'

const url=process.env.STUDIO_TEST_URL, sample=process.env.AOE2_MAP_SAMPLE
const dir=process.env.AOE2_MAP_SHOTS, ai=process.env.AOE2_MAP_AI||'immortal'
if(!/^http:\/\/127\.0\.0\.1:\d+\/?$/.test(url||'')||!sample)throw Error('Set STUDIO_TEST_URL and AOE2_MAP_SAMPLE')
const executablePath=process.env.STUDIO_BROWSER||[
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/chromium','/usr/bin/google-chrome'
].find(existsSync)
const browser=await chromium.launch({headless:true,executablePath})
const p=await browser.newPage({viewport:{width:1480,height:970},locale:'zh-CN'})
p.setDefaultTimeout(22000)
const errors=[]
const importTimes=[]
let msg,meta
p.on('pageerror',e=>errors.push(e.message))
p.on('websocket',socket=>socket.on('framereceived',({payload})=>{
  const data=JSON.parse(payload)
  if(data.type==='error')errors.push(data.message)
  msg=data
  if(data.meta)meta=data.meta
}))
const label=name=>p.getByLabel(name,{exact:true})
const button=name=>p.getByRole('button',{name,exact:true}).first()
const hit=name=>button(name).click()
async function wait(test){
  const start=Date.now()
  while(!test()){
    if(errors.length||Date.now()-start>42000)throw Error('Check failed '+test.toString()+' '+errors.join(', '))
    await p.waitForTimeout(75)
  }
}
// Hold a real response, leaving the server free to import an actual file.
async function holdListing(){
  const endpoint=new URL('/api/maps',url).href
  let release,ready=false
  const held=new Promise(resolve=>{release=resolve})
  await p.route(endpoint,async route=>{
    try{
      const response=await route.fetch({timeout:90000})
      assert.ok(response.ok())
      ready=true
      await held
      await route.fulfill({response})
    }catch(e){errors.push(String(e))}
  })
  return {
    ready:()=>wait(()=>ready),
    async send(){
      const done=p.waitForResponse(r=>r.url()===endpoint)
      release()
      await (await done).finished()
      await p.unroute(endpoint)
      await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))))
    },
  }
}
async function swapOnSameMap(){
  const canvas=label('出生位置预览')
  await canvas.waitFor()
  await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))))
  const before=await canvas.evaluate(node=>node.toDataURL())
  // A controller change debounces /api/preview. Waiting on the old canvas
  // alone can capture the loading placeholder while the new request runs.
  const pending=p.waitForResponse(r=>r.url().endsWith('/api/preview')&&r.request().method()==='POST')
  await hit('交换 AI')
  const response=await pending
  assert.ok(response.ok())
  await response.finished()
  await canvas.waitFor()
  await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))))
  const after=await canvas.evaluate(node=>node.toDataURL())
  assert.ok(before.length>256&&after===before,'换边改变了出生位置预览')
}

async function shot(name){
  if(!dir)return
  mkdirSync(dir,{recursive:true})
  await p.screenshot({path:join(dir,'map-'+name+'.png')})
}
async function importFile(file,{generated=true,seed=null,dependency=null,baseTerrain=false,amounts=null,positions=null,editorOrder=false}={}){
  await label('选择地图文件').setInputFiles(file)
  if(baseTerrain)await label('可定制地形').selectOption('base')
  if(amounts){
    assert.equal(await label('场景储量').inputValue(),'')
    await label('场景储量').selectOption(amounts)
  }
  if(seed!==null)await label('地图种子').fill(String(seed))
  if(/\.rms$/i.test(file)){
    assert.equal(await label('对象登记顺序').inputValue(),'default')
    if(editorOrder)await label('对象登记顺序').selectOption('editor')
  }
  if(positions){
    await label('生成人数').selectOption('4')
    await label('生成队伍').fill('1,2,1,2')
    await label('固定队伍位置').selectOption(positions)
    await shot('positions-'+positions)
  }
  if(dependency){
    await label('生成人数').selectOption('4')
    await label('生成队伍').fill('2,2,4,4')
    await label('脚本依赖').setInputFiles(dependency)
  }
  // Include the isolated binary reader and the first projection in the timeout.
  const imported=p.waitForResponse(r=>r.url().includes('/api/maps/import?'),{timeout:90000})
  const start=performance.now()
  await hit('导入并预览')
  const res=await imported
  importTimes.push(Math.round(performance.now()-start))
  assert.ok(res.ok(),'Import failed with '+res.status())
  // When re-importing the same filename with a new interpretation the old
  // heading can still be present until the selection is committed.
  await p.locator('.mapImport').waitFor({state:'detached'})
  await p.getByRole('heading',{name:basename(file),exact:true}).waitFor()
  if(generated)await label('本机地图预览').waitFor()
  else await p.getByText(/未生成地图。/).waitFor()
  const key=await label('本机地图').inputValue()
  return await (await p.request.get(url+'api/maps/'+key)).json()
}
async function checkSupplies(scene,source){
  const plain=await importFile(scene)
  assert.equal(plain.source.resourceRecord,undefined)
  assert.equal(plain.supply.wood,171100)
  await p.getByText('储量为估计值',{exact:true}).waitFor()
  const fixed=await importFile(scene,{amounts:source.id})
  assert.notEqual(fixed.id,plain.id)
  assert.equal(fixed.blocked,false)
  assert.equal(fixed.trainingEligible,false)
  assert.equal(fixed.source.sha256,plain.source.sha256)
  const match=fixed.source.resourceRecord
  assert.equal(match.mapKey,source.id)
  assert.equal(match.sha256,source.source.sha256)
  assert.equal(match.matched,1817)
  assert.equal(match.different,10)
  assert.deepEqual(fixed.supply,source.supply)
  assert.ok(!fixed.issues.some(i=>i.code.startsWith('assume_')))
  assert.ok(fixed.issues.some(i=>i.code==='resource_record'))
  assert.equal(await p.getByText('储量为估计值',{exact:true}).count(),0)
  const note=p.getByTestId('paired-amounts')
  await note.waitFor()
  assert.equal(await note.getAttribute('title'),source.id)
  assert.match(await note.innerText(),/1,817 处，10 处/)
  await p.getByText('木材 171,110',{exact:true}).waitFor()
  await p.getByText('查看储量差异与录像摘要',{exact:true}).click()
  await p.getByText(/对象 351 × 10\s+100 → 101/).waitFor()
  await shot('paired')
  return fixed
}
try{
  // Wait for the application handshake below. A full document load can
  // also depend on deferred artwork on a cold, busy diagnostic machine.
  assert.deepEqual(await (await p.request.get(url+'api/replays',{timeout:60000})).json(),[],'Use an empty test directory')
  await p.goto(url,{waitUntil:'domcontentloaded',timeout:60000})
  await p.getByText('本机已连接',{exact:true}).waitFor()
  await hit('常规对局')
  const rms=process.env.AOE2_MAP_RMS
  const listing=rms?await holdListing():null
  await hit('本机地图库')
  await p.keyboard.press('Space')
  assert.equal(await p.getByRole('dialog').count(),1)
  if(listing){
    await listing.ready()
    const doc=await importFile(rms,{seed:-2083294466})
    await listing.send()
    const current=label('本机地图')
    assert.equal(await current.count(),1)
    assert.equal(await current.inputValue(),doc.id)
    assert.equal(await current.locator('option').evaluateAll((items,id)=>
      items.filter(item=>item.value===id).length,doc.id),1)
    assert.equal(doc.source.seed,-2083294466)
    assert.equal(doc.source.generated,true)
    assert.ok(doc.issues.some(i=>i.code==='no_workers'))
    if(!doc.blocked){
      const missing=doc.slots.filter(s=>doc.workersBySeat[s.id]===0)
      assert.ok(missing.length)
      const lines=await p.getByTestId('opening-workers').allTextContents()
      for(const s of missing)assert.ok(lines.some(line=>line.includes('P'+s.id)))
    }
    assert.equal(await button('使用这张地图').isDisabled(),true)
    await shot('rms')
  }
  const unsupported=process.env.AOE2_MAP_UNSUPPORTED
  if(unsupported){
    const doc=await importFile(unsupported,{generated:false})
    assert.ok(doc.blocked)
    assert.equal(doc.preview,null)
    assert.equal(await label('本机地图预览').count(),0)
    assert.ok(await button('使用这张地图').isDisabled())
    await shot('unsupported')
  }
  const blocked=process.env.AOE2_MAP_BLOCKED
  if(blocked){
    const doc=await importFile(blocked)
    assert.ok(doc.blocked)
    assert.ok(await button('使用这张地图').isDisabled())
    if(doc.preview.terrainLayers?.length>1){
      assert.equal(await label('定位附加层').isChecked(),false)
      await label('定位附加层').check()
      await hit('下一格附加层')
      await p.locator('.mapLayer').getByText('2 / '+doc.preview.terrainLayers.length).waitFor()
      await hit('上一格附加层')
      await label('定位附加层').uncheck()
    }
    await shot('blocked')
  }
  if(process.env.AOE2_MAP_DE_STUDY){
    const root=process.env.AOE2_MAP_DE_STUDY
    const empty=join(root,'scenarios','RMSTEST_k7-owned_1002_n2-brit.aoe2scenario')
    const full=join(root,'scenarios','RMSTEST_ob9-starts_1000_n2-brit.aoe2scenario')
    const sampleScript=join(root,'probes','k7-owned.rms')
    if([empty,full,sampleScript].every(path=>existsSync(path))){
      const warning=p.getByTestId('opening-workers')
      for(const [file,count,kind] of [[empty,0,'empty'],[full,3,'workers'],[sampleScript,0,'stock']]){
        const doc=await importFile(file,kind==='stock'?{seed:1002}:{})
        assert.ok(!doc.blocked&&!doc.trainingEligible)
        assert.deepEqual(doc.workersBySeat,{'1':count,'2':count})
        assert.deepEqual(doc.slots.map(s=>s.stock),[1,2].map(()=>kind==='stock'?[200,200,100,150]:[0,0,0,0]))
        assert.equal(await warning.count(),count?0:1)
        if(!count){
          const line=await warning.innerText()
          assert.ok(line.includes('P1、P2')&&line.includes(kind==='stock'?'生产命令':'库存均为 0'))
          await warning.scrollIntoViewIfNeeded()
        }
        await shot('opening-'+kind)
      }
    }
    const original=join(root,'probes','u1-actor.rms')
    if(existsSync(original)){
      const plain=await importFile(original,{seed:1002})
      const grouped=await importFile(original,{seed:1002,editorOrder:true})
      assert.ok(!plain.blocked&&!grouped.blocked&&!grouped.trainingEligible)
      assert.equal(plain.source.registrationOrder,undefined)
      assert.equal(grouped.source.registrationOrder,'editor.v1')
      assert.notEqual(grouped.id,plain.id)
      assert.deepEqual(grouped.supply,plain.supply)
      assert.deepEqual(grouped.slots,plain.slots)
      assert.deepEqual(grouped.preview.terrainIds,plain.preview.terrainIds)
      assert.deepEqual(grouped.preview.spawns,plain.preview.spawns)
      assert.notDeepEqual(grouped.preview.units,plain.preview.units)
      await p.getByTestId('editor-order').scrollIntoViewIfNeeded()
      await shot('editor-order')
      await label('本机地图').selectOption(plain.id)
      await p.getByTestId('editor-order').waitFor({state:'detached'})
      assert.equal((await importFile(original,{seed:1002})).id,plain.id)
    }
    const shuffle=join(root,'probes','p4-players.rms')
    if(existsSync(shuffle)){
      const off=await importFile(shuffle,{seed:1000,positions:'off'})
      const on=await importFile(shuffle,{seed:1000,positions:'on'})
      assert.equal(off.source.teamPositions,false)
      assert.equal(on.source.teamPositions,true)
      assert.deepEqual(on.slots.map(s=>s.team),[1,2,1,2])
      assert.deepEqual(off.slots,on.slots)
      assert.ok(off.blocked&&on.blocked&&!on.trainingEligible&&!off.trainingEligible)
      assert.notDeepEqual(off.preview.terrainIds,on.preview.terrainIds)
      await label('选择地图文件').setInputFiles(shuffle)
      await label('生成人数').selectOption('2')
      await hit('取消')
    }
    for(const seed of [1009,1010]){
      const map=await importFile(join(root,'scenarios','RMSTEST_ck-b1-villroute_'+seed+'_n2-brit.aoe2scenario'))
      assert.ok(!map.blocked&&!map.trainingEligible)
      const load=p.waitForResponse(r=>r.url().endsWith('/'+map.id+'/access'))
      await p.getByText('检查基地间陆路与林线',{exact:true}).click()
      const links=await (await load).json()
      const rows=label('基地间陆路').locator('tbody tr')
      await rows.first().waitFor()
      assert.equal(await rows.count(),2)
      assert.equal(links.landLinks.length,2)
      assert.ok(!('clearingExamples' in map.preview))
      for(const [i,r] of links.landLinks.entries()){
        const heading='P'+r.origin+' → P'+r.target
        const values=await rows.nth(i).locator('td').allTextContents()
        if(seed===1009){
          assert.deepEqual(values,['0 / 36','15 格 · 定位','0 / 3','15'])
          const cells=links.clearingExamples[r.origin+'-'+r.target]
          assert.equal(cells.length,15)
          const canvas=label('本机地图预览')
          const count=()=>canvas.evaluate((el,cells)=>{
            const ctx=el.getContext('2d')
            return cells.filter(([x,y])=>{
              const [a,b,c]=ctx.getImageData(Math.floor((x+.5)*el.width/120),Math.floor((y+.5)*el.height/120),1,1).data
              return a===229&&b===20&&c===93
            }).length
          },cells)
          assert.equal(await count(),0)
          await hit(heading+' 标出树格')
          const summary=p.getByTestId('clearing-summary')
          await summary.waitFor()
          assert.ok((await summary.innerText()).includes(heading))
          for(let n=0;n<55&&await count()!==15;n++)await p.waitForTimeout(50)
          assert.equal(await count(),15)
          await summary.scrollIntoViewIfNeeded()
          await shot('clearing-'+r.origin)
          await hit('隐藏树格')
          await summary.waitFor({state:'detached'})
          for(let n=0;n<55&&await count()!==0;n++)await p.waitForTimeout(50)
          assert.equal(await count(),0)
        }else{
          assert.deepEqual(values,['36 / 36','0','3 / 3','0'])
          assert.deepEqual(links.clearingExamples,{})
        }
      }
      await rows.last().scrollIntoViewIfNeeded()
      await shot('exits-'+seed)
      await p.getByText('检查基地间陆路与林线',{exact:true}).click()
    }
    for(const file of [join(root,'scenarios','RMSTEST_c9-foundation_1004_n2-brit.aoe2scenario'),
                       join(root,'probes','c9-foundation.rms')]){
      const rms=file.endsWith('.rms')
      const card=await importFile(file,rms?{seed:1004}:{})
      const lots=card.preview.neutralBuildings
      assert.ok(card.blocked&&!card.trainingEligible)
      assert.ok(await button('使用这张地图').isDisabled())
      assert.equal(lots.length,5)
      assert.equal(lots.filter(o=>o.id===70).length,3)
      assert.equal(lots.filter(o=>o.id===12).length,2)
      assert.equal(card.preview.units.length,12)
      assert.ok(lots.every(o=>o.capture===(rms?null:1)))
      await label('定位中立建筑').check()
      const info=p.getByTestId('neutral-lot')
      for(const [i,lot]of lots.entries()){
        if(i)await hit('下一个中立建筑')
        const name=(lot.id===70?'中立房屋':'中立兵营')+' #'+lot.id
        const value=name+' · '+lot.size.join(' × ')+' · 俘获标记 '+(rms?'未知':'1')+' · ('+lot.pos.join(', ')+')'
        await p.getByText(value,{exact:true}).waitFor()
        assert.equal(await info.innerText(),value)
      }
      await hit('下一个中立建筑')
      await hit('上一个中立建筑')
      await info.scrollIntoViewIfNeeded()
      await shot(rms?'neutral-rms':'neutral-scene')
      await label('定位中立建筑').uncheck()
    }
    for(const file of [join(root,'scenarios','RMSTEST_cm-w5-actorarea_1013_n2-brit.aoe2scenario'),
                       join(root,'probes','cm-w5-actorarea.rms')]){
      const rms=file.endsWith('.rms')
      const wallMap=await importFile(file,rms?{seed:1013}:{})
      if(rms)assert.equal(wallMap.source.wallEnclosurePreview,1)
      assert.ok(wallMap.blocked&&!wallMap.trainingEligible)
      assert.ok(await button('使用这张地图').isDisabled())
      const gates=wallMap.preview.gates
      assert.equal(gates.length,8)
      assert.equal(wallMap.preview.units.filter(u=>u[1]==='wall').length,120)
      await label('定位城门').check()
      const info=p.getByTestId('gate-marker')
      for(const [index,g]of gates.entries()){
        if(index)await hit('下一个城门')
        const span=g.id===64?'4 × 1':'1 × 4'
        const value='P'+g.owner+' 城门 #'+g.id+' · 墙间 '+span+' · 通行未知 · ('+g.pos.join(', ')+')'
        await p.getByText(value,{exact:true}).waitFor()
        assert.equal(await info.innerText(),value)
      }
      await hit('下一个城门')
      await hit('上一个城门')
      await info.scrollIntoViewIfNeeded()
      await shot(rms?'gates-rms':'gates')
      await label('定位城门').uncheck()
    }
  }
  const legacy=process.env.AOE2_MAP_SAMPLES
  if(legacy){
    for(const [file,n,wood] of [['de-63.0.aoe2record',23,1331900],['de-66.6.aoe2record',5,718800]]){
      if(!existsSync(join(legacy,file)))continue
      const card=await importFile(join(legacy,file))
      assert.equal(card.supply.wood,wood)
      assert.ok(card.blocked&&!card.trainingEligible)
      assert.ok(await button('使用这张地图').isDisabled())
      const gates=card.preview.gates
      assert.equal(gates.length,n)
      await label('定位城门').check()
      const info=p.getByTestId('gate-marker')
      for(const [i,g]of gates.entries()){
        if(i)await hit('下一个城门')
        const text=g.id===64?'4 × 1 · 端部 #81 × 2':'1 × 4 · 端部 #95 × 2'
        const value='P'+g.owner+' 城门 #'+g.id+' · 墙间 '+text+' · 通行未知 · ('+g.pos.join(', ')+')'
        await p.getByText(value,{exact:true}).waitFor()
        assert.equal(await info.innerText(),value)
      }
      await info.scrollIntoViewIfNeeded()
      await shot(n===23?'gates-23':'gates-5')
      await label('定位城门').uncheck()
    }
  }
  const recent=process.env.AOE2_MAP_RECENT
  if(recent){
    for(const [name,count] of [['1v1-RM-sample',10],['deletions-sample',9],['de-68.0',10]]){
      const file=join(recent,name+'.aoe2record')
      if(!existsSync(file))continue
      const sea=await importFile(file)
      assert.ok(sea.blocked&&!sea.trainingEligible)
      assert.ok(await button('使用这张地图').isDisabled())
      assert.deepEqual(sea.offshoreGold,{whales:count,unknown:0,knownGold:count*1000,includedInSupply:false})
      assert.equal(sea.preview.whales.length,count)
      assert.equal(sea.supply.gold,sea.preview.sites.reduce((a,[s,n])=>s==='gold_vein'?a+n:a,0))
      await label('定位鲸').check()
      const info=p.getByTestId('whale-marker')
      const text=w=>'鲸 #2625 · 中立 · 海上黄金 1,000 · ('+w.pos.join(', ')+')'
      for(const [i,w]of sea.preview.whales.entries()){
        if(i)await hit('下一个鲸')
        assert.equal(w.resource,3)
        assert.equal(w.gold,1000)
        await p.getByText(text(w),{exact:true}).waitFor()
        assert.equal(await info.innerText(),text(w))
      }
      await hit('下一个鲸')
      await p.getByText(text(sea.preview.whales[0]),{exact:true}).waitFor()
      await hit('上一个鲸')
      await p.getByText(text(sea.preview.whales.at(-1)),{exact:true}).waitFor()
      await info.scrollIntoViewIfNeeded()
      await shot('whales-'+name)
      await label('定位鲸').uncheck()
    }
  }
  if(process.env.AOE2_MAP_SOURCES){
    await label('扫描地图目录').setInputFiles(process.env.AOE2_MAP_SOURCES)
    await label('候选地图').waitFor()
    const count=await label('候选地图').locator('option').count()
    assert.ok(count>=2)
    await hit('取消')
  }
  const doc=await importFile(sample)
  assert.equal(doc.blocked,false)
  assert.equal(doc.trainingEligible,false)
  if(process.env.AOE2_MAP_EDITOR_PAIR){
    // The optional file is a paired export of the default de-62.0 opening.
    await checkSupplies(process.env.AOE2_MAP_EDITOR_PAIR,doc)
    await label('本机地图').selectOption(doc.id)
    await p.getByRole('heading',{name:basename(sample),exact:true}).waitFor()
    await label('本机地图预览').waitFor()
  }
  const search=label('搜索本机地图')
  const shelf=label('本机地图')
  const consent=p.locator('.mapFoot input')
  await consent.check()
  await search.fill(doc.id.slice(0,10).toUpperCase())
  await label('收藏状态').selectOption('ready')
  await label('收藏格式').selectOption('aoe2record')
  await label('收藏席位数').selectOption(String(doc.players))
  assert.equal(await shelf.locator('option').count(),1)
  assert.equal(await shelf.inputValue(),doc.id)
  assert.equal(await consent.isChecked(),false)
  assert.ok(await button('使用这张地图').isDisabled())
  await shot('filter')
  await consent.check()
  await label('收藏状态').selectOption('blocked')
  assert.ok(await shelf.isDisabled())
  assert.equal(await label('本机地图预览').count(),0)
  assert.equal(await button('使用这张地图').count(),0)
  await search.fill('[.*')
  assert.ok(await shelf.isDisabled())
  await hit('清除筛选')
  assert.equal(await shelf.inputValue(),doc.id)
  assert.ok(!(await consent.isChecked()))
  assert.ok(await button('使用这张地图').isDisabled())
  if(await shelf.locator('option').count()>1){
    const previous=await shelf.locator('option').evaluateAll(el=>el.map(e=>e.value))
    const other=previous.find(id=>id!==doc.id)
    await search.fill(other)
    assert.equal(await shelf.inputValue(),'')
    assert.equal(await label('本机地图预览').count(),0)
    assert.equal(await button('使用这张地图').count(),0)
    await shelf.selectOption(other)
    await hit('清除筛选')
    await shelf.selectOption(doc.id)
    await p.getByRole('heading',{name:basename(sample),exact:true}).waitFor()
    assert.ok(!(await consent.isChecked()))
  }
  for(const width of [800,960,1152]){
    await p.setViewportSize({width,height:960})
    assert.equal(await p.locator('.mapFilters,.mapSelect').evaluateAll(nodes=>
      nodes.some(e=>e.scrollWidth>e.clientWidth+1)),false)
    if(width===800)await shot('filter-compact')
  }
  await p.setViewportSize({width:1480,height:970})
  await p.getByText('比较各席可达资源',{exact:true}).click()
  const access=label('开局资源对比')
  await access.waitFor()
  assert.equal(await access.locator('tbody tr').count(),doc.players)
  for(const resource of ['浆果','黄金','石料','木材']){
    await hit(resource)
    assert.equal(await button(resource).getAttribute('aria-pressed'),'true')
    for(const row of await access.locator('tbody tr').all()){
      const cells=await row.locator('td').allTextContents()
      if(cells[0]==='0'){
        assert.match(cells[1],/无法测量/)
      }else{
        const [sum,free,blocked]=cells.slice(1,4).map(s=>Number(s.replaceAll(',','')))
        assert.equal(free+blocked,sum)
      }
    }
  }
  await access.scrollIntoViewIfNeeded()
  await shot('access')
  await p.getByText('比较各席可达资源',{exact:true}).click()
  const resize=await label('本机地图预览').boundingBox()
  assert.ok(Math.abs(resize.width/resize.height-doc.width/doc.height)<.005)
  assert.ok(await button('使用这张地图').isDisabled())
  await p.locator('.mapIssues summary').click()
  await p.locator('.mapFoot input').check()
  await shot('library')
  await hit('使用这张地图')
  await label('控制器 1').selectOption(ai)
  await label('出生位置预览').waitFor()
  assert.equal(await label('文明 1').isDisabled(),true)
  assert.equal(await label('文明 1').inputValue(),doc.slots[0].civ)
  assert.equal(await label('队伍 1').isDisabled(),true)
  assert.equal(await label('地图类型').count(),0)
  await shot('lobby')
  await hit('开始对局')
  await wait(()=>msg?.status?.running&&msg.status.tick>=2)
  const start=meta.initial
  assert.equal(meta.config.mapKey,doc.id)
  assert.equal(meta.trainingEligible,false)
  assert.equal(meta.rows.length,doc.height)
  assert.equal(meta.heights.length,doc.height)
  assert.ok(meta.scripts['1'])
  await hit('8×')
  await wait(()=>msg.status.tick>=36)
  await p.locator('.play').click()
  await wait(()=>!msg.status.running)
  await shot('match')
  const all=msg.frame.nodes.length
  const totalTrees=msg.frame.forest.length
  await label('观察视角').selectOption('1')
  await wait(()=>msg.seat===1)
  let hiddenRelief=0
  for(const [y,row] of msg.frame.explored.entries()){
    for(let x=0;x<row.length;x++){
      if(row[x]==='1'){
        assert.equal(meta.rows[y][x],doc.preview.rows[y][x])
        assert.equal(meta.heights[y][x],doc.preview.heights[y][x])
      }else{
        if(doc.preview.heights[y][x]||doc.preview.rows[y][x]!=='.')hiddenRelief++
        assert.equal(meta.rows[y][x],'.')
        assert.equal(meta.heights[y][x],0)
      }
    }
  }
  assert.ok(hiddenRelief>0)
  assert.ok(msg.frame.nodes.length<all)
  assert.ok(totalTrees>0&&msg.frame.forest.length<totalTrees)
  const seenTrees=msg.frame.forest.length
  assert.equal(msg.frame.explored.length,doc.height)
  assert.ok(msg.frame.explored.every(row=>row.length===doc.width))
  const discovered=msg.frame.explored.join('').split('1').length-1
  assert.ok(discovered>0&&discovered<doc.width*doc.height)
  assert.ok(!msg.frame.units.some(u=>u.owner==='2'))
  const seen=msg.frame.nodes.length
  const hidden=await p.request.get(url+'api/maps/'+doc.id)
  assert.equal(hidden.status(),400)
  assert.equal((await p.request.get(url+'api/maps/'+doc.id+'/access')).status(),400)
  await shot('fog')
  await label('观察视角').selectOption('all')
  await wait(()=>msg.seat===null)
  assert.deepEqual(meta.rows,doc.preview.rows)
  assert.deepEqual(meta.heights,doc.preview.heights)
  await hit('暂停并保存')
  await wait(()=>!!msg.saved)
  const name=msg.saved,tick=msg.status.tick
  await hit('返回配置')
  await wait(()=>msg.type==='ready')
  await hit('回放库')
  await p.locator('.replayList button').first().click()
  await button('载入配置').waitFor()
  await label('时间轴').press('End')
  await hit('从此处分支')
  await p.getByRole('dialog').waitFor()
  await shot('replay')
  await p.locator('.examples .example').filter({hasText:'当前画面'}).click()
  await wait(()=>meta?.run?.parent?.replay===name&&msg.status.tick===tick)
  assert.equal(meta.config.mapKey,doc.id)
  await p.locator('.play').click()
  await wait(()=>msg.status.tick>=tick+4)
  await hit('返回配置')
  await wait(()=>msg.type==='ready')
  await swapOnSameMap()
  assert.equal(await label('控制器 2').inputValue(),ai)
  assert.equal(await label('控制器 1').inputValue(),'builtin')
  assert.equal(await label('文明 1').inputValue(),doc.slots[0].civ)
  assert.equal(await label('文明 2').inputValue(),doc.slots[1].civ)
  await label('出生位置预览').waitFor()
  await shot('swap')
  await hit('开始对局')
  await wait(()=>msg?.status?.running&&msg.status.tick>=4)
  assert.equal(meta.initial,start)
  assert.equal(meta.config.mapKey,doc.id)
  assert.ok(meta.scripts['2'])
  await hit('返回配置')
  await wait(()=>msg.type==='ready')
  let communityId=null
  const community=process.env.AOE2_MAP_FULL_RMS
  if(community){
    await hit('本机地图库')
    const record=await importFile(community,{seed:771})
    communityId=record.id
    assert.equal(record.source.generated,true)
    assert.equal(record.source.deSeedParity,'not_verified')
    assert.equal(record.blocked,false)
    assert.equal(record.counts.units,10)
    assert.ok(record.counts.trees>1000)
    assert.equal(record.preview.units.filter(u=>u[1]==='villager').length,6)
    assert.ok(record.preview.rows.some(r=>r.includes('#')))
    assert.ok(record.issues.some(i=>i.code==='rms_cliffs'))
    await p.locator('.mapFoot input').check()
    await shot('community')
    await hit('使用这张地图')
    for(let i=1;i<=2;i++){
      await label('控制器 '+i).selectOption(i===1?ai:'builtin')
      await label('文明 '+i).selectOption(i===1?'celts':'ethiopians')
    }
    await label('出生位置预览').waitFor()
    assert.equal(await label('缺木时侦察 1').count(),0)
    assert.equal(await label('缺木时侦察 2').isChecked(),false)
    assert.equal(await label('开局缺食时侦察 1').count(),0)
    assert.equal(await label('开局缺食时侦察 2').isChecked(),false)
    await label('开局缺食时侦察 2').check()
    await label('缺木时侦察 2').check()
    await hit('开始对局')
    await wait(()=>meta?.config?.mapKey===record.id&&msg.status.tick>=4)
    assert.equal(meta.trainingEligible,false)
    assert.ok(meta.scripts['1'])
    assert.equal(meta.config.seats[1].woodScout,true)
    assert.equal(meta.config.seats[1].foodScout,true)
    const fromRms=meta.initial
    await hit('返回配置')
    await wait(()=>msg.type==='ready')
    await swapOnSameMap()
    assert.equal(await label('控制器 2').inputValue(),ai)
    assert.equal(await label('缺木时侦察 1').isChecked(),true)
    assert.equal(await label('开局缺食时侦察 1').isChecked(),true)
    assert.equal(await label('开局缺食时侦察 2').count(),0)
    assert.equal(await label('缺木时侦察 2').count(),0)
    await label('出生位置预览').waitFor()
    await shot('scouting')
    await hit('开始对局')
    await wait(()=>meta?.config?.mapKey===record.id&&msg?.status?.running&&msg.status.tick>=4)
    assert.equal(meta.initial,fromRms)
    assert.ok(meta.scripts['2'])
    assert.equal(meta.config.seats[0].woodScout,true)
    assert.equal(meta.config.seats[1].woodScout,undefined)
    assert.equal(meta.config.seats[0].foodScout,true)
    assert.equal(meta.config.seats[1].foodScout,undefined)
    await hit('返回配置')
    await wait(()=>msg.type==='ready')
  }
  const template=process.env.AOE2_MAP_TEMPLATE
  if(template){
    await hit('本机地图库')
    await label('扫描地图目录').setInputFiles(template)
    await p.locator('.mapIncludes summary').click()
    assert.equal(await label('grove.inc').isChecked(),false)
    await label('grove.inc').check()
    await hit('导入并预览')
    await p.locator('.mapImport').waitFor({state:'detached'})
    await p.getByRole('heading',{name:'groves.rms',exact:true}).waitFor()
    const selected=await label('本机地图').inputValue()
    const chosen=await (await p.request.get(url+'api/maps/'+selected)).json()
    assert.deepEqual(Object.keys(chosen.source.dependencies),['grove.inc'])
    assert.equal(chosen.source.generated,true)
    const record=await importFile(join(template,'groves.rms'),{seed:771,dependency:join(template,'grove.inc')})
    assert.equal(record.blocked,false)
    assert.deepEqual(record.slots.map(p=>p.team),[2,2,4,4])
    await p.locator('.mapFoot input').check()
    await hit('使用这张地图')
    assert.ok(await button('开始对局').isDisabled())
    assert.ok(await button('开始演练').isDisabled())
    await p.keyboard.press('Space')
    assert.ok(await button('开始对局').isVisible())
    for(let i=1;i<=4;i++){
      await label('控制器 '+i).selectOption('builtin')
      await label('文明 '+i).selectOption(i%2?'celts':'ethiopians')
    }
    await label('出生位置预览').waitFor()
    await shot('teams')
    await hit('开始对局')
    await wait(()=>meta?.config?.mapKey===record.id&&msg?.status?.tick>=2)
    assert.deepEqual(meta.config.seats.map(s=>s.team),[2,2,4,4])
    await hit('返回配置')
    await wait(()=>msg.type==='ready')
  }
  let ocean=null
  const editor=process.env.AOE2_MAP_EDITOR
  if(editor){
    // Public editor output (Black Sea__s000). No terrain mod or scripts are loaded.
    await hit('本机地图库')
    const strict=await importFile(editor)
    assert.ok(strict.blocked)
    assert.ok(strict.issues.some(i=>i.code==='terrain_97'&&i.level==='block'))
    assert.ok(await button('使用这张地图').isDisabled())
    await shot('coast-strict')
    const scene=await importFile(editor,{baseTerrain:true})
    assert.notEqual(scene.id,strict.id)
    assert.ok(scene.source.baseTerrain)
    assert.equal(scene.blocked,false)
    assert.equal(scene.trainingEligible,false)
    assert.equal(scene.players,8)
    assert.deepEqual(scene.preview.terrainIds,strict.preview.terrainIds)
    assert.deepEqual(scene.preview.terrainLayers,[[24,11,32]])
    assert.deepEqual(scene.preview.terrainLayers,strict.preview.terrainLayers)
    assert.ok(scene.issues.some(i=>i.code==='layer_32'&&i.count===1))
    await p.getByText('储量为估计值',{exact:true}).waitFor()
    assert.equal(scene.counts.trees,6362)
    assert.equal(scene.counts.nodes,6953)
    assert.equal(scene.counts.units,40)
    assert.ok(scene.issues.some(i=>i.code==='large_forest'))
    assert.ok(scene.issues.some(i=>i.code==='base_terrain_97'&&i.level==='review'))
    // A previous consent must not be remembered on file selection.
    await label('选择地图文件').setInputFiles(editor)
    assert.equal(await label('可定制地形').inputValue(),'strict')
    await hit('取消')
    const bounds=await label('本机地图预览').boundingBox()
    assert.ok(Math.abs(bounds.width/bounds.height-scene.width/scene.height)<.005)
    await p.locator('.mapFoot input').check()
    assert.equal(await label('定位附加层').isChecked(),false)
    await label('定位附加层').check()
    await p.locator('.mapLayer').getByText('#32 · (24, 11)',{exact:true}).waitFor()
    const [tx,ty]=scene.preview.terrainLayers[0]
    const box=await label('本机地图预览').boundingBox()
    // At 396px / 240 cells, truncating the cursor by a pixel can select the previous row.
    const pixel=(start,length,cell,n)=>Math.round(start+length*(cell+.5)/n)-start+.1
    await label('本机地图预览').hover({position:{
      x:pixel(box.x,box.width,tx,scene.width),y:pixel(box.y,box.height,ty,scene.height)
    }})
    await p.locator('.mapReadout').filter({hasText:'附加层 #32'}).waitFor()
    await shot('coast')
    await hit('使用这张地图')
    for(let i=1;i<=8;i++){
      const key=i===1?ai:'builtin'
      if(await label('控制器 '+i).inputValue()!==key)await label('控制器 '+i).selectOption(key)
      assert.equal(await label('文明 '+i).inputValue(),scene.slots[i-1].civ)
    }
    await label('出生位置预览').waitFor()
    await hit('开始对局')
    await wait(()=>meta?.config?.mapKey===scene.id&&msg?.status?.running&&msg.status.tick>=2)
    assert.equal(meta.trainingEligible,false)
    assert.ok(meta.scripts['1'])
    assert.deepEqual(meta.rows,scene.preview.rows)
    assert.deepEqual(meta.heights,scene.preview.heights)
    const initial=meta.initial
    await p.locator('.play').click()
    await wait(()=>!msg.status.running)
    const full=msg.frame.nodes.length
    const forest=msg.frame.forest.length
    await shot('coast-live')
    await label('观察视角').selectOption('1')
    await wait(()=>msg.seat===1)
    const known=msg.frame.nodes.length
    assert.ok(known<full&&msg.frame.forest.length<forest)
    for(const stream of [meta,msg.frame]){
      assert.equal(stream.terrainLayers,undefined)
      assert.equal(stream.terrainIds,undefined)
    }
    let hidden=0
    for(const [y,row] of msg.frame.explored.entries()){
      for(let x=0;x<row.length;x++){
        const explored=row[x]==='1'
        if(!explored&&scene.preview.rows[y][x]!=='.')hidden++
        assert.equal(meta.rows[y][x],explored?scene.preview.rows[y][x]:'.')
        assert.equal(meta.heights[y][x],explored?scene.preview.heights[y][x]:0)
      }
    }
    assert.ok(hidden>0)
    await shot('coast-fog')
    await hit('暂停并保存')
    await wait(()=>!!msg.saved)
    const saved=msg.saved,point=msg.status.tick
    await hit('返回配置')
    await wait(()=>msg.type==='ready')
    await label('换边席位甲').selectOption('0')
    await label('换边席位乙').selectOption('7')
    await swapOnSameMap()
    assert.equal(await label('控制器 8').inputValue(),ai)
    assert.equal(await label('控制器 1').inputValue(),'builtin')
    await label('出生位置预览').waitFor()
    await shot('coast-swap')
    await hit('开始对局')
    await wait(()=>meta?.config?.mapKey===scene.id&&msg?.status?.running&&msg.status.tick>=2)
    assert.ok(meta.scripts['8'])
    assert.equal(meta.initial,initial)
    await hit('返回配置')
    await wait(()=>msg.type==='ready')
    ocean={id:scene.id,initial,full,known,hidden,forest,saved,point,swapped:true}
  }
  assert.deepEqual(errors,[])
  console.log(JSON.stringify({map:doc.id,initial:start,all,seen,totalTrees,seenTrees,discovered,hiddenRelief,name,tick,swapped:true,branch:true,communityId,ocean,importTimes,errors}))
}catch(e){
  await shot('failure')
  console.error('errors',errors,'page',(await p.locator('body').innerText()).slice(-850))
  throw e
}finally{
  await browser.close()
}
