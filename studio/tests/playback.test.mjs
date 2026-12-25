import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const output=await build({bundle:true,entryPoints:['src/playback.ts'],format:'esm',write:false,define:{'process.env.NODE_ENV':'"production"'}})
const p=await import('data:text/javascript;base64,'+Buffer.from(output.outputFiles[0].contents).toString('base64'))
const at=(...ticks)=>ticks.map(tick=>({tick,units:[]}))
const live=(tick,extra={})=>({seat:null,frame:{tick,units:[],stats:[]},meta:{run:{id:'a',parent:null}},...extra})

test('a cursor is a tick, so trimming the oldest frames never shows another moment',()=>{
  const frames=at(0,4,8,20)
  assert.deepEqual([-1,0,3,4,19,20,99].map(t=>p.locate(frames,t)),[0,0,0,1,2,3,3])
  assert.equal(frames.slice(1)[p.locate(frames.slice(1),8)].tick,8)
  assert.equal(p.locate(at(8,20),4),0)
})
test('every speed follows wall time and sparse samples are held, not invented',()=>{
  const frames=at(0,4,8,12,16,400)
  for(const speed of [.25,.5,1,2,4,8,16]){
    let position=0,index=0
    for(let i=0;i<10;i++)({position,index}=p.advance(frames,position,50,2,speed))
    assert.ok(Math.abs(position-speed)<1e-9)
    assert.equal(index,p.locate(frames,position))
  }
})
test('maximum speed shows a new recorded frame on every paint and still reaches the front',()=>{
  const frames=at(...Array.from({length:50},(_,i)=>i*600))
  let state={position:0,index:0,done:false},seen=[]
  while(!state.done){state=p.advance(frames,state.position,16,2,0);seen.push(state.index)}
  assert.deepEqual(seen,Array.from({length:49},(_,i)=>i+1))
})
test('a stalled tab does not jump and a backwards clock does not rewind',()=>{
  const frames=at(...Array.from({length:500},(_,i)=>i))
  assert.equal(p.advance(frames,0,60000,4,1).position,1)
  assert.equal(p.advance(frames,7,-5,4,1).position,7)
})
test('history survives a reconnect but never mixes runs, branches or views',()=>{
  let frames=[],old=null
  const push=next=>{frames=p.remember(frames,old,next);old=next;return frames.map(f=>f.tick)}
  push(live(0));push(live(2));push(live(2))
  assert.deepEqual(push(live(5)),[0,2,5])
  assert.deepEqual(push(live(5)),[0,2,5])                      // sync after a reconnect
  assert.deepEqual(push(live(5,{seat:2})),[5])
  assert.deepEqual(push(live(6,{seat:2})),[5,6])
  assert.deepEqual(push(live(2,{seat:2,meta:{run:{id:'b',parent:{run:'a'}}}})),[2])
  assert.deepEqual(push(live(1,{seat:2,meta:{run:{id:'b',parent:{run:'a'}}}})),[1])
})
test('only exact points are offered, the closest ones on both sides',()=>{
  assert.deepEqual(p.nearby([0,32,64,96,128],64),[64])
  assert.deepEqual(p.nearby([0,32,64,96,128],70),[32,64,96,128])
  assert.deepEqual(p.nearby([0,32],5),[0,32])
  assert.deepEqual(p.nearby([],5),[])
})
test('diagnosis separates an old picture from a front without activity',()=>{
  const unit=x=>({owner:'1',id:'u1',pos:[x,1],hp:5,order:'move'})
  const stats=[{owner:'1',defeated:false,decisions:3,issued:4,rejected:0,last:{tick:6,orders:1}}]
  const frames=[1,2,3,3,3].map((x,i)=>({tick:i*2,units:[unit(x)],stats}))
  const state={...live(8),frame:frames[4],status:{running:true,speed:4,error:'',result:null},actual:3.9,
    meta:{run:{id:'a',parent:null},hz:2,scripts:{},periods:{1:6}}}
  const d=p.diagnose(state,frames,frames[1],'历史画面',true)
  assert.deepEqual([d.shownTick,d.frontTick,d.unchangedTicks,d.running],[2,8,4,true])
  assert.deepEqual([d.seats[0].decisions,d.seats[0].lastDecisionTick,d.seats[0].controller],[3,6,'builtin'])
})
