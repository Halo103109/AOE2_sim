import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'
import {execFileSync} from 'node:child_process'

const load=async file=>{
  const out=await build({bundle:true,entryPoints:[file],format:'esm',write:false})
  return import('data:text/javascript;base64,'+Buffer.from(out.outputFiles[0].contents).toString('base64'))
}
const [a,art]=await Promise.all([load('src/activity.ts'),load('src/art/units.ts')])
const types=new Map([['villager',{kind:'villager',label:'村民',speed:1,capacity:10}],['archer',{kind:'archer',label:'弓手',speed:1,capacity:null}],
  ['house',{kind:'house',label:'民居',speed:0,capacity:null}]])
const contact=(x,y,more={})=>({id:'c1',owner:'2',kind:'villager',group:'worker',size:0,hp:5,pos:[x,y],...more})
const own=(more={})=>({id:'u1',owner:'1',kind:'villager',group:'worker',size:0,hp:5,maxHp:25,pos:[3,3],order:'idle',...more})
const frames=(rows,step=1)=>rows.map((u,i)=>({tick:i*step,units:[u].flat().filter(Boolean),stats:[],nodes:[]}))
const at=(list,i)=>a.observe(list,i,2,types).get('2:c1')

/** Every rectangle that one sprite paints. */
function painted(kind,look,size=112){
  const calls=[]
  const ctx={fillStyle:'',save(){},restore(){},getTransform:()=>({a:1,b:0,c:0,d:1,e:0,f:0}),setTransform(){},
    fillRect(...r){calls.push([this.fillStyle,...r].join())}}
  art.drawUnit(ctx,kind,'',200,200,size,'#4a9bff',look)
  return calls.sort().join(';')
}

test('eight observed directions, clockwise from east',()=>{
  const steps=[[1,0],[1,1],[0,1],[-1,1],[-1,0],[-1,-1],[0,-1],[1,-1]]
  steps.forEach(([x,y],i)=>assert.equal(at(frames([contact(9,9),contact(9+x*.4,9+y*.4)]),1).face,i))
})
test('a stopped unit keeps its heading for as long as it stays in sight',()=>{
  const list=frames([contact(9,9),contact(9,8.6),...Array(300).fill(0).map(()=>contact(9,8.6))])
  assert.deepEqual(at(list,1),{face:6,moving:true})
  assert.deepEqual(at(list,300),{face:6,moving:false})
  const gone=frames([contact(9,9),contact(9,8.6),null,contact(9,8.6)])
  assert.deepEqual(at(gone,3),{face:null,moving:false})
})
test('playing, seeking and going back give the same answer and never use a later frame',()=>{
  const rows=()=>frames([contact(5,5),contact(5.4,5),contact(5.4,5),contact(5.4,5.4),contact(5,5.4)])
  const played=rows(),order=rows().map((_,i)=>at(played,i))
  const sought=rows()
  for(const i of [4,1,3,0,2])assert.deepEqual(at(sought,i),order[i])
  assert.deepEqual(order.map(s=>s.face),[null,0,0,2,4])
  const cut=rows().slice(0,2),longer=rows()
  assert.deepEqual(at(cut,1),at(longer,1))
})
test('sparse samples, teleports and recordings without a past give no heading',()=>{
  assert.deepEqual(at(frames([contact(5,5),contact(9,5)],64),1),{face:null,moving:false})
  assert.deepEqual(at(frames([contact(5,5),contact(25,5)]),1),{face:null,moving:false})
  assert.deepEqual(at(frames([contact(5,5)]),0),{face:null,moving:false})
  assert.equal(a.observe([],0,2,types).size,0)
})
test('a contact or an old recording is never shown at work',()=>{
  const still={face:null,moving:false},moving={face:3,moving:true}
  assert.equal(a.look(contact(5,5),still,4,4,2,1).act,'idle')
  assert.deepEqual([a.look(contact(5,5),moving,4,4,2,1).act,a.look(contact(5,5),moving,4,4,2,1).face],['walk',3])
  for(const order of ['gather','finish','attack']){
    assert.equal(a.look(own({order,action:'gather'}),still,4,4,2,1).act,'idle')
    assert.match(a.describe(own({order,action:'gather'}),still,types).activity,/旧记录/)
  }
  assert.equal(a.look(own({order:'attack',action:'attack',windupTicks:1}),still,4,4,2,1).act,'aim')
  assert.match(a.describe(contact(5,5),still,types).activity,/视野受限/)
  assert.equal(a.idleWorker(contact(5,5),types.get('villager')),false)
  assert.equal(a.idleWorker(own(),types.get('villager')),false)
  assert.equal(a.idleWorker(own({act:'idle'}),types.get('villager')),true)
  assert.equal(a.idleWorker(own({act:'idle',kind:'archer'}),types.get('archer')),false)
})
test('one gather order reads as four different activities',()=>{
  const say=more=>a.describe(own({order:'gather',...more}),undefined,types)
  assert.deepEqual([say({act:'walk',on:'wood'}).activity,say({act:'chop',on:'wood'}).activity,
    say({act:'return',carrying:10,cargo:'wood'}).activity,say({act:'wait'}).activity],
    ['前往采集','砍伐木材','携货返回','等待（采集尚未进行）'])
  assert.deepEqual([say({act:'chop',on:'wood'}).target,say({act:'return',carrying:10,cargo:'wood'}).cargo],['木材','木材 10'])
  // A held-up gatherer says what stops it. An unknown cause falls back to the plain text.
  assert.deepEqual(['site','depot','no_depot'].map(why=>say({act:'wait',why}).activity),
    ['等待（无路可达资源点）','等待（载货，无路可达存放点）','等待（载货，没有可用存放点）'])
  assert.equal(say({act:'wait',why:'later'}).activity,say({act:'wait'}).activity)
  assert.equal(a.describe(own({act:'build',on:'house',order:'finish'}),undefined,types).target,'民居')
  assert.equal(a.describe(own({act:'idle'}),undefined,types).activity,'闲置')
})
test('poses follow the recorded tick only',()=>{
  const u=own({act:'chop',order:'gather'})
  assert.deepEqual(a.look(u,undefined,8,8,2,0),a.look({...u},undefined,8,8,2,0))
  // Without the rows of each tick the pace is unknown: one picture of the work, and it does not run on.
  // With them see reel.test.mjs.
  assert.deepEqual(a.look(u,undefined,8,8,2,0),a.look(u,undefined,8,11.5,2,0))
  assert.equal(a.look(u,undefined,8,8,2,0).act,'chop')
})
test('a shot is prepared before it leaves and carried out after it',()=>{
  const phase=(u,tick,at)=>{const l=a.look(own({kind:'archer',order:'attack',...u}),undefined,tick,at,4,.5);return [l.act,l.phase]}
  const [start,mid]=[phase({act:'aim',aimIn:2},4,4),phase({act:'aim',aimIn:1},5,5)]
  assert.ok(start[0]==='aim'&&start[1]<mid[1]&&mid[1]<.5)
  assert.ok(phase({act:'strike',struck:6},6,6)[0]==='strike'&&phase({act:'strike',struck:6},6,6)[1]>.5)
  assert.equal(phase({act:'reload',struck:6},7,7)[0],'strike')
  assert.equal(phase({act:'reload',struck:6},9,9)[0],'idle')
  assert.equal(phase({act:'walk',struck:6},7,7)[0],'walk')
})
test('eight headings are eight pictures for every kind of unit',()=>{
  for(const kind of ['villager','swordsman','pikeman','archer','crossbowman','skirmisher','monk','scout','knight','horse_archer',
    'fishing_ship','galley','fire_ship','cannon_galleon','transport','ram','mangonel','scorpion','trebuchet','bombard','siege_tower','trade_cart','unknown_kind'])
    assert.equal(new Set([0,1,2,3,4,5,6,7].map(face=>painted(kind,{face}))).size,8,kind)
  assert.equal(painted('house',{face:0}),painted('house',{face:5}))
  assert.equal(painted('villager',{}),painted('villager',{face:1}))
})
test('a kept heading is drawn alike at every zoom, with or without the earlier frames',()=>{
  const row=(tick,more)=>({tick,units:[own({kind:'archer',...more})],stats:[],nodes:[]})
  const aimed=row(1,{act:'aim',aimIn:1,face:2,order:'attack'}),ended=row(2,{act:'idle',face:2})
  const see=(list,i)=>a.look(list[i].units[0],a.observe(list,i,2,types).get('1:u1'),2,2,2,0)
  assert.deepEqual(see([aimed,ended],1),see([ended],0))
  for(const size of [28,56,112]){
    assert.equal(new Set([0,1,2,3,4,5,6,7].map(face=>painted('archer',{face},size))).size,8,String(size))
    assert.equal(painted('archer',see([ended],0),size),painted('archer',{face:2},size))
    assert.notEqual(painted('archer',see([ended],0),size),painted('archer',{},size))
  }
})
test('a building that fires says so and keeps its picture',()=>{
  const tower=more=>own({kind:'tower',size:1,order:'attack',...more})
  assert.equal(a.describe(tower({act:'strike',struck:1}),undefined,types).activity,'开火')
  assert.equal(a.describe(tower({act:'reload',struck:1}),undefined,types).activity,'攻击间隔')
  assert.equal(a.describe(own({kind:'archer',act:'strike',struck:1}),undefined,types).activity,'攻击')
  for(const kind of ['tower','castle'])
    assert.equal(painted(kind,a.look(tower({kind,act:'strike',struck:1}),undefined,1,1,2,0)),painted(kind,{}))
})
test('activities differ on the picture and standing holds no tool',()=>{
  const acts=['idle','walk','chop','mine','farm','forage','hunt','fish','gather','build','repair','strike']
  for(const face of [0,1,2,6,7])assert.equal(new Set(acts.map(act=>painted('villager',{face,act,phase:.62}))).size,acts.length,String(face))
  // Standing breathes: two pictures, neither with a tool. Without a phase it is still.
  const calm=[0,.1,.3,.6,.9].map(phase=>painted('villager',{face:0,act:'idle',phase}))
  assert.equal(new Set(calm).size,2);assert.equal(calm[0],painted('villager',{face:0}))
  const loads=['wood','food','gold','stone',undefined]
  assert.equal(new Set(loads.map(load=>painted('villager',{face:0,act:'walk',phase:.2,load}))).size,5)
  // A motion without artwork stands still. It never borrows another one.
  assert.equal(painted('knight',{act:'chop',phase:.6}),painted('knight',{act:'idle',phase:.6}))
  for(const kind of ['swordsman','archer','knight','ram','mangonel','fire_ship','cannon_galleon','trebuchet']){
    assert.notEqual(painted(kind,{act:'strike',phase:.62}),painted(kind,{}),kind)
    assert.notEqual(painted(kind,{act:'walk',phase:.2}),painted(kind,{act:'strike',phase:.62}),kind)
  }
})

// ---- the whole roster. Types, groups and deeds are those that the server sends for the public rules.
const roster=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-B','-c',`
import json
from sim.rules import Rules
from sim.studio.repertoire import deeds
rules=Rules.load('sim/standard.json')
acts=deeds(rules,json.load(open('sim/combined.json'))['systems'])
print(json.dumps([dict(kind=k,group=rules.types[k].group,deeds=acts[k]) for k in sorted(acts)]))`],{cwd:'..',encoding:'utf8'}))
const phases=[.05,.15,.25,.35,.45,.55,.65,.75,.85,.95]
test('every type stands, moves and does each of its deeds in eight headings',()=>{
  assert.ok(roster.length>=24)
  for(const {kind,deeds} of roster)for(let face=0;face<8;face++){
    const film=act=>new Set(phases.map(phase=>painted(kind,{face,act,phase}))),stand=film('idle')
    assert.ok(stand.size>=2&&stand.size<=4,kind+' stands '+face+': '+stand.size)
    assert.ok(film('walk').size>=4,kind+' walks '+face)
    for(const act of deeds){
      const film_=film(act)
      assert.ok(film_.size>=2,kind+' '+act+' '+face)
      assert.ok([...film_].some(p=>!stand.has(p)),kind+' '+act+' is not standing, '+face)
    }
    if(deeds.includes('strike'))assert.notEqual(painted(kind,{face,act:'aim',phase:.45}),painted(kind,{face,act:'strike',phase:a.look(own({act:'strike',struck:6}),undefined,6,6,4,0).phase}),kind+' aim is not a hit '+face)
  }
})
test('a deed that a type does not have is never drawn',()=>{
  const all=[...new Set(roster.flatMap(u=>u.deeds)),'convert','pack']
  for(const {kind,deeds} of roster)for(const act of all)if(!deeds.includes(act)&&act!=='strike'&&!(kind==='villager'||kind==='monk'))
    assert.equal(painted(kind,{act,phase:0}),painted(kind,{phase:0}),kind+' '+act)
})
test('known loads are drawn, unknown ones are not claimed',()=>{
  for(const [kind,load] of [['trade_cart','gold'],['trade_ship','gold'],['transport','crew'],['fishing_ship','food'],['monk','relic'],['villager','relic']])
    for(const face of [0,1,2,7])assert.notEqual(painted(kind,{face,load}),painted(kind,{face}),kind+' '+face)
  assert.equal(painted('knight',{load:'gold'}),painted('knight',{}))
  assert.equal(a.look(own({act:'idle',kind:'transport',crew:3}),undefined,1,1,2,0).load,'crew')
  assert.equal(a.look(contact(5,5),{face:0,moving:false},1,1,2,0).load,undefined)
})
test('stand-ins say so, and a gunner on foot is no cannon',()=>{
  const basis=(kind,group='')=>art.artwork(kind,group)
  assert.deepEqual(basis('archer'),{model:'archer',basis:'own'})
  assert.deepEqual(basis('arbalester'),{model:'crossbowman',basis:'shared'})
  assert.deepEqual(basis('hand_cannoneer'),{model:'crossbowman',basis:'shared'})
  assert.deepEqual(basis('bombard_cannon'),{model:'bombard',basis:'shared'})
  assert.deepEqual(basis('zz_rider','cavalry'),{model:'knight',basis:'group'})
  assert.deepEqual(basis('zz_thing'),{model:'soldier',basis:'neutral'})
  for(const {kind,group} of roster)assert.equal(basis(kind,group).basis,'own',kind)
})
test('waiting names its reason, contacts keep still, the dead fade with match time',()=>{
  const say=more=>a.describe(own({order:'gather',act:'wait',carrying:10,cargo:'wood',...more}),undefined,types).activity
  assert.deepEqual([say({why:'nodrop'}),say({why:'blocked'}),say({})],['等待（没有可卸货的建筑）','等待（没有可走的路）','等待（采集尚未进行）'])
  const resting=t=>a.look(own({act:'wait',order:'gather'}),undefined,t,t,2,0)
  assert.equal(resting(3).act,'idle');assert.notEqual(resting(3).phase,resting(4).phase)
  assert.equal(a.look(contact(5,5),{face:2,moving:false},9,9,2,0).phase,undefined)
  assert.deepEqual([a.fading({tick:4},4,2),a.fading({tick:4},5,2),a.fading({tick:4},6,2)],[0,.5,1])
  const step=speed=>{const at=t=>a.look(own({act:'walk',speed}),undefined,t,t,2,0).phase;return (at(1)-at(0)+1)%1}
  assert.ok(step(.5)<step(1),'a slow unit takes slower steps')
})
