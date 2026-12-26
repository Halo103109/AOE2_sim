import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const load=async file=>{
  const out=await build({bundle:true,entryPoints:[file],format:'esm',write:false})
  return import('data:text/javascript;base64,'+Buffer.from(out.outputFiles[0].contents).toString('base64'))
}
const [a,art,m,board]=await Promise.all(['src/animals.ts','src/art/animals.ts','src/model.ts','src/Board.tsx'].map(load))
const beast=(more={})=>({id:'a1',species:'deer',behavior:'prey',act:'idle',pos:[5,5],hp:6,maxHp:6,food:150,...more})

/** Every rectangle of one picture, with the marks around it. */
function painted(species,look={}){
  const calls=[],note=name=>(...r)=>calls.push([name,...r].join())
  const ctx={fillStyle:'',strokeStyle:'',save(){},restore(){},translate(){},beginPath(){},fill(){},ellipse(){},
    scale:note('scale'),stroke(){calls.push('ring '+this.strokeStyle)},strokeText(){},fillText:note('text'),
    fillRect(...r){calls.push([this.fillStyle,...r].join())}}
  art.drawBeast(ctx,species,50,50,40,look)
  return calls.join(';')
}

test('every kind of animal has its own picture and unknown ones borrow none',()=>{
  const kinds=['sheep','goat','turkey','deer','boar','wolf','jaguar','unlisted']
  assert.equal(new Set(kinds.map(k=>painted(k))).size,kinds.length)
  for(const k of kinds)assert.notEqual(painted(k),painted(k,{down:true}))
  assert.equal(art.beastName('unlisted'),'unlisted')
})
test('owner, direction and threat are visible',()=>{
  assert.match(painted('sheep',{band:'#4a9bff'}),/ring #4a9bff/)
  assert.doesNotMatch(painted('sheep'),/ring/)
  assert.match(painted('wolf',{alert:true}),/text,!/)
  assert.match(painted('wolf',{left:true}),/scale,-1,1/)
  assert.equal(painted('wolf',{stride:.7}),painted('wolf'))
  assert.notEqual(painted('wolf',{stride:.2}),painted('wolf'))
})
test('text states species, behavior, action and owner',()=>{
  assert.equal(a.describeBeast(beast({act:'flee',hp:3})),'鹿 · 狩猎 · 逃跑 · 3 / 6 HP · 食物 150')
  assert.equal(a.describeBeast(beast({act:'carcass',hp:0,food:40})),'鹿 · 狩猎 · 已倒下，可采集 · 食物 40')
  const sheep={species:'sheep',behavior:'herd',act:'idle',pos:[1,1],food:120}
  assert.equal(a.describeBeast(sheep),'羊 · 可驯养 · 停留 · 无主 · 食物 120')
  assert.equal(a.describeBeast({...sheep,owner:'2'},{2:'红方'}),'羊 · 可驯养 · 停留 · 归属 红方 · 食物 120')
  assert.equal(a.describeBeast({species:'wolf',behavior:'predator',act:'chase',pos:[1,1],hp:20,maxHp:20}),'狼 · 主动攻击 · 追击 · 20 / 20 HP')
  assert.match(a.originText({kind:'illustrative'}),/不是原版数值/)
  assert.match(a.originText({kind:'illustrative'},true),/不是原版数值/)
  assert.match(a.originText({kind:'converted'}),/未经仓库核验/)
  assert.match(a.originText({kind:'converted'},true),/未经仓库核验/)
  const verifiedOrigin={kind:'converted',build:'999113',rules_sha256:'a'.repeat(64),release:{
    schema:'ab.release.wildlife.v1',build:999113,release_sha256:'b'.repeat(64),wildlife_sha256:'c'.repeat(64),
    coverage_sha256:'d'.repeat(64),calibrated:false,training_eligible:false}}
  assert.match(a.originText(verifiedOrigin,true),/已核验版本化转换档/)
  assert.match(a.originText(verifiedOrigin,true),/不具备训练资格/)
  assert.match(a.originText(verifiedOrigin,false),/未经仓库核验/)
  assert.match(a.originText(verifiedOrigin,false,true,false),/发布档/)
  assert.match(a.originText(verifiedOrigin,false,true,false),/当前开局未核验/)
  assert.doesNotMatch(a.originText(verifiedOrigin,false,true,false),/不是原版数值/)
  assert.match(a.originText(verifiedOrigin,true,true,false),/当前开局未核验/)
  assert.match(a.wildlifeDigestText({provenance:verifiedOrigin,config:'e'.repeat(64),verified:true,release_verified:true,opening_verified:true}),/Build 999113 · 开局已核验/)
  assert.match(a.wildlifeDigestText({provenance:verifiedOrigin,config:'e'.repeat(64),verified:false,release_verified:true,opening_verified:false}),/Build 999113 · 开局未核验/)
  assert.equal(a.wildlifeDigestText({provenance:{kind:'illustrative'},config:'e'.repeat(64),verified:false}),'')
})
test('motion follows the number, or the closest of the same species, and never jumps',()=>{
  const wolf=(x,y)=>({species:'wolf',behavior:'predator',act:'chase',pos:[x,y]})
  assert.deepEqual(a.trail([beast({pos:[9,5]})],[beast()]),[[5,5]])
  assert.deepEqual(a.trail([beast({id:'a2'})],[beast()]),[undefined])
  assert.deepEqual(a.trail([wolf(1,1),wolf(1,2)],[wolf(1,2.1),wolf(1,1.2)]),[[1,1.2],[1,2.1]])
  assert.deepEqual(a.trail([wolf(1,1),{...wolf(8,8),species:'jaguar'}],[wolf(8,8)]),[undefined,undefined])
})
test('counts and picking use only the shown frame',()=>{
  const wildlife=[beast(),beast({id:'a2',act:'carcass',food:30,pos:[9,9]}),{species:'boar',behavior:'defensive',act:'idle',pos:[20,5],hp:60,maxHp:60,food:300}]
  assert.deepEqual(a.census({wildlife}),[{species:'boar',behavior:'defensive',alive:1,down:0,food:300},{species:'deer',behavior:'prey',alive:1,down:1,food:180}])
  assert.deepEqual(a.census({}),[])
  assert.equal(a.beastAt([9.2,9.1],wildlife,20),wildlife[1])
  assert.equal(a.beastAt([14,14],wildlife,20),undefined)
})
test('the option survives files, is off by default and enforces verified mode on import',()=>{
  const baseCat={units:[],techs:[],levels:[{kind:'moderate'}],strategies:[{kind:'balanced'}],scripts:[]}
  const demoOnly={...baseCat,wildlife:{available:true,verified:false,release_verified:false,opening_verified:false,mode:'illustrative',
    converted:{available:false,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false,reason:'当前规则没有已核验的版本化野生动物发布档'},
    release_only:{available:false,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false,reason:'当前规则没有已核验的版本化野生动物发布档'},
    illustrative:{available:true,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false}}}
  const releaseOnly={...baseCat,wildlife:{available:true,verified:false,release_verified:false,opening_verified:false,mode:'illustrative',
    converted:{available:false,verified:false,release_verified:true,opening_verified:false,calibrated:false,training_eligible:false,reason:'已核验野生动物发布档尚未绑定当前开局摘要，当前开局未核验',build:'999113'},
    release_only:{available:true,verified:false,release_verified:true,opening_verified:false,calibrated:false,training_eligible:false,reason:'仅发布档已核验，当前开局未核验（研究模式）',build:'999113'},
    illustrative:{available:true,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false}}}
  const withVerified={...baseCat,wildlife:{available:true,verified:true,release_verified:true,opening_verified:true,mode:'converted',
    converted:{available:true,verified:true,release_verified:true,opening_verified:true,calibrated:false,training_eligible:false,reason:'',build:'999113'},
    release_only:{available:false,verified:false,release_verified:true,opening_verified:true,calibrated:false,training_eligible:false,reason:'当前发布档已与当前开局完整核验，请使用已核验转换档模式 (converted)'},
    illustrative:{available:true,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false}}}
  const rejectedConverted={...baseCat,wildlife:{available:false,verified:false,release_verified:false,opening_verified:false,reason:'未核验发布档',
    converted:{available:false,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false,reason:'未核验发布档'},
    release_only:{available:false,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false,reason:'未核验发布档'},
    illustrative:{available:true,verified:false,release_verified:false,opening_verified:false,calibrated:false,training_eligible:false}}}
  const profiles={match:demoOnly,arena:baseCat}
  const cfg=m.preset('match')
  assert.ok(!('wildlife' in cfg))
  assert.ok(!('wildlife' in m.parseSetup(cfg,profiles)))
  assert.equal(m.parseSetup({...cfg,wildlife:true},profiles).wildlife,true)
  assert.equal(m.parseSetup({...cfg,wildlife:'illustrative'},profiles).wildlife,'illustrative')
  assert.throws(()=>m.parseSetup({...cfg,wildlife:'converted'},profiles),/已核验/)
  assert.throws(()=>m.parseSetup({...cfg,wildlife:'release_only'},profiles),/发布档/)
  assert.equal(m.parseSetup({...cfg,wildlife:'converted'},profiles,true).wildlife,'converted')
  assert.equal(m.parseSetup({...cfg,wildlife:'release_only'},profiles,true).wildlife,'release_only')
  // Release-only catalog: rejects converted, accepts explicit release_only and illustrative, legacy bool stays illustrative.
  assert.throws(()=>m.parseSetup({...cfg,wildlife:'converted'},{match:releaseOnly,arena:baseCat}),/开局未核验/)
  assert.equal(m.parseSetup({...cfg,wildlife:'release_only'},{match:releaseOnly,arena:baseCat}).wildlife,'release_only')
  assert.equal(m.parseSetup({...cfg,wildlife:true},{match:releaseOnly,arena:baseCat}).wildlife,true)
  assert.equal(m.parseSetup({...cfg,wildlife:'illustrative'},{match:releaseOnly,arena:baseCat}).wildlife,'illustrative')
  // Full verified catalog: accepts converted and illustrative, rejects release_only.
  assert.equal(m.parseSetup({...cfg,wildlife:'converted'},{match:withVerified,arena:baseCat}).wildlife,'converted')
  assert.throws(()=>m.parseSetup({...cfg,wildlife:'release_only'},{match:withVerified,arena:baseCat}),/完整核验/)
  // Rejected / broken converted: rejects true, converted, and release_only; explicit illustrative still works.
  assert.throws(()=>m.parseSetup({...cfg,wildlife:true},{match:rejectedConverted,arena:baseCat}),/未核验/)
  assert.throws(()=>m.parseSetup({...cfg,wildlife:'converted'},{match:rejectedConverted,arena:baseCat}),/未核验/)
  assert.throws(()=>m.parseSetup({...cfg,wildlife:'release_only'},{match:rejectedConverted,arena:baseCat}),/未核验/)
  assert.equal(m.parseSetup({...cfg,wildlife:'illustrative'},{match:rejectedConverted,arena:baseCat}).wildlife,'illustrative')
  for(const bad of [1,'yes','',null,{}])assert.throws(()=>m.parseSetup({...cfg,wildlife:bad},profiles))
  assert.equal(a.wildlifeChoiceValue(undefined,demoOnly.wildlife),'off')
  assert.equal(a.wildlifeChoiceValue(false,withVerified.wildlife),'off')
  assert.equal(a.wildlifeChoiceValue(true,demoOnly.wildlife),'illustrative')
  assert.equal(a.wildlifeChoiceValue(true,releaseOnly.wildlife),'illustrative')
  assert.equal(a.wildlifeChoiceValue('release_only',releaseOnly.wildlife),'release_only')
  assert.equal(a.wildlifeChoiceValue(true,withVerified.wildlife),'converted')
  assert.equal(a.wildlifeChoiceValue('illustrative',withVerified.wildlife),'illustrative')
})
test('moving wildlife food sites keep the resting land cache, index shifts invalidate it',()=>{
  const frame=(nodes,forest=[[1,1]])=>({tick:1,units:[],stats:[],nodes,forest})
  const gold=(amount=500,x=20)=>({pos:[x,12],kind:'gold',amount})
  const sheep=(x,amount=100)=>({pos:[x,8],kind:'food',amount,species:'sheep'})
  const base=frame([sheep(5),gold(500)])
  assert.equal(board.sameLand(base,frame([sheep(6.5),gold(400)])),true)
  assert.equal(board.sameLand(base,frame([sheep(6.5,25),gold(400)])),true)
  // Depleting an animal removes its node and shifts the gold node index, changing its visual seed.
  assert.equal(board.sameLand(base,frame([gold(400)])),false)
  assert.equal(board.sameLand(base,frame([sheep(5),gold(0)])),false)
  assert.equal(board.sameLand(base,frame([sheep(5),gold(500)],[[1,1],[2,1]])),false)
})
