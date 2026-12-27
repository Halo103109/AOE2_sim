import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const result=await build({bundle:true,stdin:{contents:"export * from './src/model'; export * from './src/mapModel'",
  resolveDir:process.cwd()},format:'esm',write:false})
const m=await import('data:text/javascript;base64,'+Buffer.from(result.outputFiles[0].contents).toString('base64'))
test('sea gold never turns unknown stock into zero or food',()=>{
  const w={id:2625,owner:0,resource:3,gold:1000}
  assert.equal(m.whaleInfo(w),'鲸 #2625 · 中立 · 海上黄金 1,000')
  assert.equal(m.whaleInfo({...w,gold:0}),'鲸 #2625 · 中立 · 海上黄金 0')
  assert.equal(m.whaleInfo({...w,owner:1,resource:null,gold:null}),'鲸 #2625 · P1 · 海上黄金 未知')
})
const slot=(id,civ)=>({id,civ,age:1,team:id,cap:200,stock:[200,200,100,200]})
const card={id:'9'.repeat(64),rules:'mock',blocked:false,slots:[slot(1,'celts'),slot(2,'ethiopians')]}
const catalog={rules:'mock',civs:card.slots.map(({civ})=>({kind:civ})),levels:[{kind:'moderate'}],
  strategies:[{kind:'balanced'}],scripts:[{kind:'test',label:'Test',playable:['celts']}],units:[],techs:[]}

test('opening warnings use initial villagers and stock by seat without inferring affordability',()=>{
  const empty={...card.slots[0],stock:[0,0,0,0]}
  const input={...card,issues:[],slots:[empty,card.slots[1]],workersBySeat:{1:0,2:0}}
  const before=structuredClone(input)
  const [a,b]=m.openingWarnings(input)
  assert.match(a,/P1 没有开局村民.*均为 0/)
  assert.match(b,/P2 没有开局村民.*训练村民/)
  assert.doesNotMatch(b,/均为 0/)
  assert.deepEqual(m.openingWarnings({...input,workersBySeat:{1:3,2:1}}),[])
  assert.deepEqual(m.openingWarnings({...input,workersBySeat:{1:3}}),[])
  assert.deepEqual(m.openingWarnings({...input,workersBySeat:null}),[])
  assert.deepEqual(m.openingWarnings({...input,blocked:true}),[])
  assert.deepEqual(input,before)
})

test('only the active diagnostic map gets its recorded civilization modifiers',()=>{
  const other={effects:[],research:{}}
  const base={...catalog,combat:{modifiers:{techs:{},civs:{other}}}}
  const changed={effects:[{kinds:['house'],add:{hp:55},multiply:{}}],research:{}}
  const meta={config:{mapKey:card.id},trainingEligible:false,rules:base.rules,effectiveRules:'derived',
    mapCivModifiers:{byzantines:changed},provenance:'map'}
  const live=m.panelCatalog(base,meta)
  assert.equal(live.combat.modifiers.civs.byzantines,changed)
  assert.equal(live.combat.modifiers.civs.other,other)
  assert.equal(live.provenance,'map')
  assert.deepEqual(base.combat.modifiers.civs,{other})
  assert.equal(m.panelCatalog(base),base)
  for(const delta of [{config:{}},{rules:'unknown'},{effectiveRules:base.rules},{trainingEligible:true},{mapCivModifiers:undefined}]){
    assert.equal(m.panelCatalog(base,{...meta,...delta}),base)
  }
})

test('directory dependencies keep subfolders without selecting adjacent maps or reading bytes',()=>{
  const file=webkitRelativePath=>({webkitRelativePath,arrayBuffer(){throw Error('unexpected read')}})
  const items=['r/one/includes/shared.inc','r/one/data/shared.inc','r/one/extra.DEF',
    'r/two/other.inc','r/one/../sibling.inc','r/one/.backup/private.inc','r/one/map.rms',
    'r/one/.secret.inc','r/one/code.xs','r/one/units.dat','r/one/file.txt'].map(file)
  const chosen=m.nearbyIncludes(file('r/one/map.rms'),items)
  assert.deepEqual(chosen.map(d=>d.name).sort(),['data/shared.inc','extra.DEF','includes/shared.inc'])
  assert.deepEqual(m.nearbyIncludes(file(''),items),[])
  assert.deepEqual(m.nearbyIncludes(file('r/other/script.rms'),items),[])
})

test('swap keeps owners, civilizations, resources and orientation with the map',()=>{
  const old=m.preset('match')
  Object.assign(old.seats[0],{name:'A',ai:'test',strategy:'rush',difficulty:'hard'})
  const opening=m.selectMap(old,card)
  const swapped=m.swapControls(opening,0,1)
  assert.equal(swapped.mapKey,card.id)
  assert.equal(swapped.seats[1].ai,'test')
  assert.equal(swapped.seats[1].strategy,'rush')
  assert.equal(swapped.seats[1].difficulty,'hard')
  assert.equal(swapped.seats[0].name,'A')
  assert.equal(swapped.seats[0].color,opening.seats[0].color)
  assert.equal(swapped.seats[0].civ,'celts')
  assert.equal(swapped.seats[0].team,1)
  assert.equal(swapped.reverse,opening.reverse)
  assert.equal(m.blockedReason(opening,card,catalog),'')
  assert.match(m.blockedReason(swapped,card,catalog),/席位 2.*Test/)
  assert.deepEqual(m.swapControls(swapped,0,1),opening)
  assert.throws(()=>m.selectMap(old,{...card,blocked:true}),/只能预览/)
})

test('wood scouting is opt-in and follows the built-in controller across seats',()=>{
  const old=m.preset('match')
  old.seats[0].ai='test'
  const start=m.selectMap(old,card)
  assert.equal(start.seats[1].woodScout,undefined)
  assert.equal(start.seats[1].foodScout,undefined)
  start.seats[1].woodScout=true
  start.seats[1].foodScout=true
  const swapped=m.swapControls(start,0,1)
  assert.equal(swapped.seats[0].woodScout,true)
  assert.equal(swapped.seats[1].woodScout,undefined)
  assert.equal(swapped.seats[0].foodScout,true)
  assert.equal(swapped.seats[1].foodScout,undefined)
  assert.equal(m.selectMap(start,card).seats[1].foodScout,true)
  assert.deepEqual(m.swapControls(swapped,0,1),start)
  const cfg=m.requestConfig(start)
  assert.equal(m.parseSetup(cfg,{match:catalog},true).seats[1].woodScout,true)
  assert.equal(m.parseSetup(cfg,{match:catalog},true).seats[1].foodScout,true)
  cfg.seats[0].foodScout=true
  assert.throws(()=>m.parseSetup(cfg,{match:catalog},true))
  assert.match(m.blockedReason(start,card,catalog),/外部 AI/)
  delete cfg.seats[0].foodScout
  cfg.seats[0].woodScout=true
  assert.throws(()=>m.parseSetup(cfg,{match:catalog},true))
  assert.match(m.blockedReason(start,card,catalog),/外部 AI/)
})

test('map content and unreviewed imports never override the server opening',()=>{
  const old=m.preset('match')
  old.wildlife='illustrative'
  old.stock=[500,500,500,500]
  const cfg=m.selectMap(old,card)
  const wire=m.requestConfig(cfg)
  assert.deepEqual(Object.keys(wire).sort(),['limit_s','mapKey','mapReview','mode','reverse','seats','seed','version'])
  assert.equal(m.parseSetup(wire,{match:catalog}).mapReview,false)
  const cli={...wire,seats:card.slots.map(({team,civ,age})=>({team,civ,age}))}
  const loaded=m.parseSetup(cli,{match:catalog},true)
  assert.equal(loaded.mapReview,true)
  assert.equal(loaded.seats[1].ai,'builtin')
  assert.match(m.blockedReason({...loaded,mapReview:false},card,catalog),/确认/)
  assert.match(m.blockedReason({...loaded,seats:[...loaded.seats,{...loaded.seats[0]}]},card,catalog),/席位数/)
  assert.match(m.blockedReason(loaded,{...card,rules:'another'},catalog),/当前规则/)
  assert.throws(()=>m.parseSetup({...cli,mapKey:'../test'},{match:catalog}))
  assert.throws(()=>m.parseSetup({...cli,wildlife:true},{match:catalog}))
  assert.equal(m.requestConfig(old),old)
})

test('RMS without original civilizations needs an explicit choice for each seat',()=>{
  const rms={...card,slots:[slot(1,''),slot(2,'')]}
  const cfg=m.selectMap(m.preset('match'),rms)
  assert.match(m.blockedReason(cfg,rms,catalog),/席位 1.*文明/)
  cfg.seats[0].civ='celts'
  assert.match(m.blockedReason(cfg,rms,catalog),/席位 2.*文明/)
  cfg.seats[1].civ='ethiopians'
  assert.equal(m.blockedReason(cfg,rms,catalog),'')
  const reviewed=m.selectMap({...cfg,reverse:true,mapReview:false},rms)
  assert.equal(reviewed.reverse,true)
  assert.deepEqual(reviewed.seats.map(s=>s.civ),['celts','ethiopians'])
  cfg.seats[1].team=1
  assert.match(m.blockedReason(cfg,rms,catalog),/不符/)
})

test('neutral preview inspects the whole footprint and keeps unobserved capture unknown',()=>{
  const lots=[{id:12,ref:3,pos:[10.5,10.5],size:[3,3],capture:1},
    {id:70,ref:4,pos:[13,11],size:[2,2],capture:null}]
  assert.equal(m.lotAt(lots,9,9),lots[0])
  assert.equal(m.lotAt(lots,11,11),lots[0])
  assert.equal(m.lotAt(lots,12,11),lots[1])
  assert.equal(m.lotAt(lots,13,10),lots[1])
  for(const [x,y] of [[9,8],[8,9],[12,9],[14,10],[10,12]])assert.equal(m.lotAt(lots,x,y),undefined)
  assert.equal(m.lotAt(undefined,1,1),undefined)
  assert.equal(m.lotInfo(lots[0]),'中立兵营 #12 · 3 × 3 · 俘获标记 1')
  assert.equal(m.lotInfo(lots[1]),'中立房屋 #70 · 2 × 2 · 俘获标记 未知')
  assert.match(m.lotInfo({...lots[1],capture:0}),/俘获标记 0$/)
})

test('gate inspection spans only measured gaps and preserves ownership',()=>{
  const gates=[{id:64,owner:2,pos:[40,20.5],size:[4,1]},
    {id:88,owner:1,pos:[9.5,12],size:[1,4]},
    {id:64,owner:1,pos:[18,20.5],size:null}]
  for(let n=0;n<4;n++){
    assert.equal(m.lotAt(gates,38+n,20),gates[0])
    assert.equal(m.lotAt(gates,9,10+n),gates[1])
  }
  for(const [x,y]of [[38,19],[42,20],[9,14],[10,12],[17,20],[19,20]])assert.equal(m.lotAt(gates,x,y),undefined)
  assert.equal(m.lotAt(gates,18,20),gates[2])
  assert.equal(m.gateInfo(gates[0]),'P2 城门 #64 · 墙间 4 × 1 · 通行未知')
  assert.equal(m.gateInfo(gates[2]),'P1 城门 #64 · 跨度未知 · 通行未知')
})

test('an older listing cannot remove or supersede maps imported while it was loading',()=>{
  const before={...card,id:'a',name:'first'}, other={...card,id:'b',name:'second'}
  const latest={...other,name:'updated'}, third={...card,id:'c',name:'third'}
  const snapshot={maps:[before,other],errors:[{id:'c',message:'stale'},{id:'d',message:'unknown'}]}
  const initial=structuredClone(snapshot)
  const empty={maps:[],errors:[]}
  assert.equal(m.withImports(snapshot,[]),snapshot)
  const first=m.withImports(empty,[latest])
  const next=m.withImports(first,[third])
  assert.deepEqual(m.withImports(empty,next.maps),next)
  const result=m.withImports(snapshot,next.maps)
  assert.deepEqual(result.maps,[third,latest,before])
  assert.deepEqual(result.errors,[snapshot.errors[1]])
  assert.deepEqual(m.withImports(result,[third]),result)
  assert.deepEqual(snapshot,initial)
})

test('two copies of one script can be filtered by registration order',()=>{
  const first={name:'starts.rms',source:{format:'rms',seed:7},id:'a'.repeat(64)}
  const next={...first,id:'b'.repeat(64),source:{...first.source,registrationOrder:'editor.v1'}}
  const list=[first,next]
  for(const text of ['编辑器顺序','editor.v1','starts.rms 7 编辑器顺序']){
    assert.deepEqual(m.filterMaps(list,{...m.emptyMapFilters,text}),[next])
  }
  assert.deepEqual(m.filterMaps(list,{...m.emptyMapFilters,text:'starts.rms'}),list)
})
test('local map filters separate previews, unavailable layouts and ready seats without sorting',()=>{
  const make=(id,name,format,players,blocked,extra={})=>({id:id.repeat(64),name,players,blocked,
    source:{format,sha256:'bca'.repeat(21)+'b',...extra}})
  const files=[
    make('a','斜坡 (西).aoe2scenario','aoe2scenario',4,true),
    make('b','old game.aoe2record','aoe2record',2,false,{build:188329,seed:-1204}),
    make('c','Oasis.rms','rms',2,true,{generated:false,seed:28}),
    make('d','oasis.rms','rms',4,false,{generated:true,seed:771})]
  const old=structuredClone(files)
  const names=opts=>m.filterMaps(files,{...m.emptyMapFilters,...opts}).map(x=>x.id[0]).join('')
  assert.equal(names({}),'abcd')
  assert.equal(names({status:'ready'}),'bd')
  assert.equal(names({status:'blocked'}),'a')
  assert.equal(names({status:'missing'}),'c')
  assert.equal(names({text:'  OASIS.RMS    771  ',players:'4',format:'rms',status:'ready'}),'d')
  assert.equal(names({text:'[.*'}),'')
  assert.equal(names({text:'(西)'}),'a')
  assert.equal(names({text:'版本 188329 -1204'}),'b')
  assert.equal(names({text:'OAsis',players:'2',status:'ready'}),'')
  assert.equal(names({text:'A'.repeat(7)}),'a')
  assert.equal(names({text:'bcabca'}),'abcd')
  assert.equal(names({text:'bcab'}),'')
  assert.equal(names({text:'   ',format:'aoe2record'}),'b')
  assert.deepEqual(files,old)
})
