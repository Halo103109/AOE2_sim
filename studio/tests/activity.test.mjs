import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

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
  assert.notEqual(a.look(u,undefined,8,8,2,0).phase,a.look(u,undefined,9,9,2,0).phase)
  // Default match samples are four ticks apart. Neighbours must not freeze in one pose.
  assert.equal(new Set([0,4,8,12].map(t=>a.look(u,undefined,t,t,2,0).phase.toFixed(2))).size,4)
})
test('a shot is prepared before it leaves and carried out after it',()=>{
  const phase=(u,tick,at)=>{const l=a.look(own({kind:'archer',order:'attack',...u}),undefined,tick,at,4,.5);return [l.act,l.phase]}
  const [start,mid]=[phase({act:'aim',aimIn:2},4,4),phase({act:'aim',aimIn:1},5,5)]
  assert.ok(start[0]==='aim'&&start[1]<mid[1]&&mid[1]<.5)
  assert.deepEqual(phase({act:'strike',struck:6},6,5.5),['aim',.48])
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
  assert.equal(painted('villager',{face:0,act:'idle',phase:.1}),painted('villager',{face:0,act:'idle',phase:.7}))
  const loads=['wood','food','gold','stone',undefined]
  assert.equal(new Set(loads.map(load=>painted('villager',{face:0,act:'walk',phase:.2,load}))).size,5)
  // A motion without artwork stands still. It never borrows another one.
  assert.equal(painted('knight',{act:'chop',phase:.6}),painted('knight',{}))
  for(const kind of ['swordsman','archer','knight','ram','mangonel','fire_ship','cannon_galleon','trebuchet']){
    assert.notEqual(painted(kind,{act:'strike',phase:.62}),painted(kind,{}),kind)
    assert.notEqual(painted(kind,{act:'walk',phase:.2}),painted(kind,{act:'strike',phase:.62}),kind)
  }
})
