// The picture between two recorded pictures. Real worlds of sim/tests/studio_roster.py, saved by the
// ordinary recorder and thinned hard, then played by the page's own functions. Public synthetic data.
import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'
import {execFileSync} from 'node:child_process'

const out=await build({bundle:true,format:'esm',write:false,define:{'process.env.NODE_ENV':'"production"'},stdin:{resolveDir:'src',
  contents:"export * from './activity';export * from './reel';export * from './playback'"}})
const s=await import('data:text/javascript;base64,'+Buffer.from(out.outputFiles[0].contents).toString('base64'))
const recorded=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-B','-c',`
import json
from sim.tests import studio_standin
from sim.tests.studio_roster import quick_rules, recording
with studio_standin.pinned():
    runs = dict(pace=recording("pace", 60, rules=quick_rules(), budget=12000),
                usual=recording("pace", 60, rules=quick_rules()),
                short=recording("pace", 60, rules=quick_rules(), rows=1500),
                service=recording("service", 100, budget=12000),
                recall=recording("recall", 60), recallThin=recording("recall", 60, budget=12000),
                economy=recording("economy", 80, budget=12000))
print(json.dumps({k: {n: run[n] for n in ("ids", "events", "replay", "truth")} for k, run in runs.items()}))`],{cwd:'..',encoding:'utf8',maxBuffer:1<<28}))
const hz=2,key=(run,role)=>'1:u'+run.ids[role]
const real=(run,kind,role)=>run.events.filter(e=>e.event===kind&&(!role||e.actor===run.ids[role])).map(e=>e.tick)

/** Like the page, build the picture of a tick once and draw it many times. */
const built=new WeakMap()
function still(frames,reel,at){
  const whole=Math.floor(at+1e-9),picture=frames[s.locate(frames,at)],tick=s.covers(reel,whole)?whole:picture.tick
  const known=built.get(reel||frames)||new Map();built.set(reel||frames,known)
  if(!known.has(tick))known.set(tick,s.moment(picture,reel,tick,hz))
  return known.get(tick)
}
/** What the page draws of one unit at a cursor. */
function drawn(run,reel,role,at){
  const frame=still(run.replay.frames,reel,at)
  const u=frame.units.find(u=>u.id==='u'+run.ids[role])
  return u&&{u,frame,look:s.look(u,undefined,frame.tick,Math.max(frame.tick,at),hz,0,undefined,reel)}
}
/** Play the whole recording through the page's own cursor. Returns every paint. */
function play(run,reel,role,speed,ms=1000/60){
  const frames=run.replay.frames,end=frames[frames.length-1].tick,shown=[]
  for(let at=0;at<end;){at=Math.min(end,s.advance(frames,at,ms,hz,speed).position);const d=drawn(run,reel,role,at);if(d)shown.push({at,...d.look})}
  return shown
}
/** First paint of each run of paints in one pose. */
const starts=(shown,act)=>shown.filter((p,i)=>p.act===act&&(shown[i-1]?.act!==act||shown[i-1].phase>p.phase)).map(p=>p.at)

test('a thinned replay plays every real shot once, at its own time, at 1x and 4x',()=>{
  const run=recorded.pace,reel=s.wind(run.replay.actions)
  assert.ok(run.replay.frames.length<=3);assert.deepEqual(real(run,'fire','sentry'),[])
  for(const role of ['quick','slow','kiter','sentry'])for(const speed of [.25,1,4]){
    const fired=real(run,'fire',role),seen=starts(play(run,reel,role,speed),'strike')
    assert.equal(seen.length,fired.length,role+' '+speed)
    seen.forEach((at,i)=>assert.ok(at>=fired[i]-1e-6&&at-fired[i]<=hz*speed/60+1e-6,role+' at '+at+' fired '+fired[i]))
  }
  const quick=real(run,'fire','quick'),gaps=new Set(quick.slice(1).map((t,i)=>t-quick[i]))
  assert.deepEqual([...gaps],[4,2],'the technology halves the interval')
})
test('very fast playback skips pictures but never shows a shot that was not fired',()=>{
  const run=recorded.pace,reel=s.wind(run.replay.actions)
  for(const role of ['quick','slow','sentry'])for(const speed of [16,0]){
    const fired=real(run,'fire',role)
    for(const p of play(run,reel,role,speed))if(p.act==='strike')assert.ok(fired.some(t=>p.at>=t-1e-6&&p.at<t+1),role+' '+p.at)
  }
})
test('a jump shows what playing showed, in any order, and the density of pictures does not matter',()=>{
  const thin=recorded.pace,usual=recorded.usual,a=s.wind(thin.replay.actions),b=s.wind(usual.replay.actions)
  assert.ok(usual.replay.frames.length>thin.replay.frames.length)
  const spots=[59.9,6,7,7.2,21.5,3,0,16,17.75,33,1.5]
  for(const role of ['quick','slow','cutter','kiter'])for(const at of spots)
    assert.deepEqual(drawn(thin,a,role,at).look,drawn(usual,b,role,at).look,role+' '+at)
})
test('exactly half a second after a shot, between two samples, the next wind-up or rest is due',()=>{
  const run=recorded.usual,reel=s.wind(run.replay.actions),[first]=real(run,'fire','quick')
  assert.equal(first%4,3,'the shot falls between two pictures')
  const at=t=>drawn(run,reel,'quick',t).look
  assert.deepEqual([at(first).act,at(first).phase],['strike',.7])
  assert.equal(at(first+.9).act,'strike');assert.equal(at(first+1).act,'idle')
  const before=[first-1,first-.75,first-.5,first-.01].map(at)
  assert.ok(before.every(l=>l.act==='aim'));assert.ok(before.every((l,i)=>!i||l.phase>before[i-1].phase)&&before[3].phase<.5)
})
test('a wind-up that is broken off goes back without a blow',()=>{
  const run=recorded.pace,reel=s.wind(run.replay.actions),acts=play(run,reel,'sentry',1).map(p=>p.act)
  assert.deepEqual([...new Set(acts)],['idle','aim'].filter(a=>acts.includes(a)))
  assert.equal(drawn(run,reel,'sentry',2).u.act,'aim');assert.equal(drawn(run,reel,'sentry',3).u.act,'idle')
})
test('the axe follows the real pace, before and after the technology',()=>{
  const run=recorded.pace,reel=s.wind(run.replay.actions),[done]=run.events.filter(e=>e.item==='double_bit_axe').map(e=>e.tick)
  const strokes=(from,to)=>{let n=0,old=null;for(let at=from;at<=to;at+=.02){const {look}=drawn(run,reel,'cutter',at);assert.equal(look.act,'chop',String(at));if(old!==null)n+=(look.phase-old+1)%1;old=look.phase}return n/(to-from)}
  const before=strokes(done-20,done),after=strokes(done+1,done+4)
  assert.ok(Math.abs(before-.45)<.01&&Math.abs(after/before-1.2)<.02,before+' '+after)
})
const soldiers=new Map(),said=u=>s.describe(u,undefined,soldiers)
test('loads and orders are those of every tick, played, thinned or jumped to',()=>{
  for(const name of ['recall','recallThin','usual','pace','service']){
    const run=recorded[name],reel=s.wind(run.replay.actions),{frames}=run.replay,wrong=[]
    const check=(at,frame)=>{
      const tick=Math.floor(at+1e-9);if(!tick)return
      for(const [role,real] of Object.entries(run.truth[tick-1])){
        const u=frame.units.find(u=>u.id==='u'+run.ids[role])
        if(u&&((u.carrying||0)!==real.carrying||u.order!==real.order||u.loadTick!==undefined||u.orderTick!==undefined))wrong.push([role,tick,u.carrying,real])
      }
    }
    for(const speed of [1,4])for(let at=0,end=frames.at(-1).tick;at<end;){
      at=Math.min(end,s.advance(frames,at,1000/60,hz,speed).position);check(at,still(frames,reel,at))
    }
    // Straight to a tick, backwards, on a reel that has seen nothing else.
    for(let tick=frames.at(-1).tick;tick>0;tick--)check(tick,s.moment(frames[s.locate(frames,tick)],s.wind(run.replay.actions),tick,hz))
    assert.deepEqual(wrong,[],name)
  }
})
test('a called-off attack shows neither its order nor its target, a new target replaces the old one',()=>{
  for(const run of [recorded.recall,recorded.recallThin]){
    const reel=s.wind(run.replay.actions),at=(role,t)=>drawn(run,reel,role,t).u
    assert.deepEqual(real(run,'fire','quitter'),[])
    const aiming=at('quitter',8),off=at('quitter',9)
    assert.deepEqual([aiming.act,aiming.order,aiming.aimPoint],['aim','attack',[11,4]])
    assert.deepEqual([off.act,off.order,off.action,off.aimPoint,off.destination,off.targetKind,off.targetOwner,off.on],
      ['idle','idle','idle',undefined,undefined,undefined,undefined,undefined])
    assert.deepEqual(said(off),{activity:'闲置',target:'',cargo:'',order:''})
    // The barracks until tick 9, the house from tick 10. The row's own place, not the picture's.
    assert.deepEqual([at('turner',9).targetKind,at('turner',10).targetKind,at('turner',10).aimPoint],['barracks','house',[11,14]])
    for(let t=1;t<=60;t++)for(const role of ['quitter','turner','chaser']){
      const u=at(role,t),seen=run.truth[t-1][role].act
      assert.deepEqual([u.action,u.targetKind,u.targetOwner,!!u.aimPoint,!!u.destination],
        [seen.action,seen.targetKind,seen.targetOwner,!!seen.aimPoint,!!seen.destination],role+' '+t)
      // A place is that of this very tick, or it says which tick it is from.
      if(u.aimPoint&&u.aimTick===undefined)assert.ok(u.aimPoint.every((x,i)=>Math.abs(x-seen.aimPoint[i])<.001),role+' '+t)
      if(u.aimTick!==undefined)assert.ok(u.aimTick<t)
    }
    assert.ok([...Array(30)].some((_,i)=>at('chaser',i+10).aimTick!==undefined))
    for(const speed of [1,4])for(const role of ['quitter','turner'])
      assert.equal(starts(play(run,reel,role,speed),'strike').length,real(run,'fire',role).length,role)
  }
})
test('a held-up gatherer names its cause between the pictures, in the words of old recordings too',()=>{
  for(const [name,role,why,text] of [['recallThin','stray','site','等待（无路可达资源点）'],['economy','prisoner','depot','等待（载货，无路可达存放点）'],
    ['economy','cutter','no_depot','等待（载货，没有可用存放点）']]){
    const run=recorded[name],reel=s.wind(run.replay.actions),end=run.replay.frames.at(-1).tick,ticks=[end-1,end-2,end-7]
    for(const t of ticks){const {u}=drawn(run,reel,role,t);assert.deepEqual([u.act,u.why,said(u).activity],['wait',why,text],role+' '+t)}
    // PR #91 wrote only two words. Rows are never rewritten, so the page still reads them.
    const word=why==='no_depot'?'nodrop':'blocked',old=structuredClone(run.replay.actions)
    for(const row of old.acts)if(row[11]===why)row[11]=word
    for(const t of ticks)assert.equal(said(drawn(run,s.wind(old),role,t).u).activity,word==='nodrop'?'等待（没有可卸货的建筑）':'等待（没有可走的路）')
  }
})
test('a recording without loads, orders and targets dates what it shows and draws no old line',()=>{
  const {loads,orders,aims,...acts}=recorded.recall.replay.actions,run={...recorded.recall,replay:{...recorded.recall.replay,actions:acts}}
  assert.ok(loads.length&&orders.length&&aims.length)
  const reel=s.wind(acts),at=(role,t)=>drawn(run,reel,role,t).u,off=at('quitter',9)
  assert.deepEqual([off.act,off.aimPoint,off.destination,off.targetKind,off.orderTick],['idle',undefined,undefined,undefined,8])
  assert.deepEqual(said(off),{activity:'闲置',target:'',cargo:'',order:'攻击（第 8 拍）'})
  assert.deepEqual([at('quitter',8).orderTick,at('quitter',8).aimPoint],[undefined,[11,4]])
  for(let t=1;t<=60;t++){
    const u=at('cutter',t),{carrying}=run.truth[t-1].cutter
    // Either it is right for this tick, or the page names the tick at which it was.
    if(u.loadTick===undefined)assert.equal(u.carrying||0,carrying,String(t))
    else{assert.ok(u.loadTick<t);assert.equal(u.carrying,run.truth[u.loadTick-1].cutter.carrying);assert.match(said(u).cargo,/^木材 \d+（第 \d+ 拍）$/)}
  }
  assert.deepEqual(run.replay.frames,recorded.recall.replay.frames,'pictures of a recording are never changed')
})
test('missiles leave with the shot and arrive on their own tick',()=>{
  const run=recorded.pace,reel=s.wind(run.replay.actions),[t]=real(run,'fire','quick'),own=at=>s.moment(run.replay.frames[0],reel,at,hz)
  const mine=f=>f.flights.filter(f=>f.source==='u'+run.ids.quick)
  assert.deepEqual([mine(own(t-1)).length,mine(own(t)).length],[0,3])
  const end=[...reel.shots.values()].find(x=>x.start===t&&x.source==='u'+run.ids.quick).end
  assert.ok(end>t);assert.equal(mine(own(end)).filter(f=>f.pos[0]>f.aim[0]).length,0)
  assert.ok(own(end).arrivals.length>=1)
})
test('unloading, loading and boarding are seen once and end with their tick',()=>{
  const run=recorded.service,reel=s.wind(run.replay.actions)
  for(const [role,act,kind] of [['cog','unload','trade_delivered'],['cog','load','trade_loaded'],['cart','unload','trade_delivered'],['pilgrim','take','relic_taken'],['pilgrim','store','relic_stored']])
    for(const speed of [1,4]){
      const ticks=real(run,kind,role),paints=play(run,reel,role,speed),seen=starts(paints,act)
      assert.equal(seen.length,ticks.length,role+' '+act+' '+speed)
      for(const p of paints)if(p.act===act)assert.ok(ticks.some(t=>p.at>t-1-1e-6&&p.at<=t+1e-6),role+' '+act+' '+p.at)
    }
  const [sold]=real(run,'trade_delivered','cog'),after=drawn(run,reel,'cog',sold+1)
  assert.deepEqual([after.u.act,after.u.carrying,after.look.load],['walk',0,undefined])
  // Passengers leave the picture when they board, not with the next sample.
  const [boarded]=real(run,'boarded','rider')
  assert.ok(drawn(run,reel,'rider',boarded-1));assert.equal(drawn(run,reel,'rider',boarded),undefined)
})
test('without rows an old recording holds its pictures and says that it knows no more',()=>{
  const {actions,...old}=recorded.usual.replay,run={...recorded.usual,replay:old}
  assert.ok(actions);assert.equal(s.wind(undefined),null);assert.equal(s.covers(null,4),false)
  for(const role of ['quick','cutter']){
    const at=t=>JSON.stringify(drawn(run,null,role,t).look)
    for(const f of old.frames)if(f.tick&&f.units.find(u=>u.id==='u'+run.ids[role]).act!=='idle'&&!/wait|reload|aim/.test(f.units.find(u=>u.id==='u'+run.ids[role]).act))
      assert.equal(at(f.tick),at(f.tick+.6),role+' '+f.tick)
  }
  const paints=play(run,null,'quick',1).filter(p=>p.act==='strike')
  assert.ok(paints.every(p=>recorded.usual.replay.frames.some(f=>Math.floor(p.at/4)*4===f.tick)))
  assert.deepEqual([s.settle(old.frames,4,5,()=>false),s.settle(old.frames,8,7,()=>false),s.settle(old.frames,4,6,()=>true)],[8,4,6])
})
test('a contact runs on for one tick at most, then nobody knows',()=>{
  const u={id:'c1',owner:'2',kind:'archer',group:'archer',size:0,hp:5,pos:[1,1]},seen={face:0,moving:true},reel=s.wind(recorded.pace.replay.actions)
  const at=t=>s.look(u,seen,4,t,hz,0,1,reel)
  assert.notDeepEqual(at(4),at(4.8));assert.deepEqual(at(5),at(7.5))
  const frame={tick:4,units:[u],stats:[],nodes:[]},next=s.moment(frame,reel,6,hz)
  assert.deepEqual([next.tick,next.pictured,next.units[0]],[6,4,u])
})
test('behind the end of a full log nothing is claimed',()=>{
  const run=recorded.short,reel=s.wind(run.replay.actions),end=run.replay.actions.to
  assert.ok(s.covers(reel,end)&&!s.covers(reel,end+1))
  const frame=run.replay.frames.at(-1);assert.equal(s.moment(frame,reel,end+1,hz),frame)
})
test('live messages join, a gap stays a gap and a repeated message adds nothing',()=>{
  const reel=s.blank(),row=(t,act,...more)=>[t,1,1,act,0,null,...more]
  s.extend(reel,{from:0,to:0,base:[],acts:[row(0,'idle')],shots:[],hits:[]})
  s.extend(reel,{to:3,acts:[row(2,'aim',2,3),row(3,'strike',7)],shots:[[3,1,1,0,0,4,0,5]],shot:1,hits:[]})
  s.extend(reel,{to:5,acts:[row(4,'reload')],shots:[[5,-1]],hits:[[5,4,0,1,'arrive',0,'u1']]})
  assert.deepEqual([reel.spans,reel.units.get('1:u1').length,reel.shots.get(1).end],[[[0,5]],4,5])
  // Connected again: the message repeats the recent past.
  const again={from:0,to:6,base:[],acts:[row(0,'idle'),row(2,'aim',2,3),row(3,'strike',7),row(4,'reload'),row(6,'aim',6,7)],shot:1,
    shots:[[3,1,1,0,0,4,0,5],[5,-1]],hits:[[5,4,0,1,'arrive',0,'u1']]}
  s.extend(reel,again);s.extend(reel,again)
  assert.deepEqual([reel.spans,reel.units.get('1:u1').map(r=>r.tick),reel.hits.length,reel.shots.size],[[[0,6]],[0,2,3,4,6],1,1])
  s.extend(reel,{from:20,to:22,base:[row(20,'walk',.5,.5)],acts:[],shots:[],hits:[]})
  assert.deepEqual(reel.spans,[[0,6],[20,22]]);assert.equal(s.covers(reel,12),false)
  assert.equal(s.around(reel,'1:u1',12),null)
  s.trim(reel,21);assert.deepEqual([reel.spans,reel.units.get('1:u1').length,reel.shots.size],[[[20,22]],1,0])
})
test('loads, orders and targets join, repeat and are forgotten like the deeds',()=>{
  const reel=s.blank(),acts=[[0,1,1,'chop',0,'wood',0,.5,'wood',1]],spot=[2,1,1,'gather','wood',null,3,4]
  s.extend(reel,{from:0,to:0,base:[],acts,loads:[],orders:[[0,1,1,'gather']],aims:[]})
  s.extend(reel,{to:4,acts:[],loads:[[2,1,1,2],[4,1,1,3]],orders:[[3,1,1,'idle']],aims:[spot,[3,1,1,'idle']]})
  const count=()=>['loads','orders','aims'].map(name=>reel[name].get('1:u1').length)
  assert.deepEqual([count(),reel.size],[[2,2,2],7])
  const again={from:0,to:4,base:[],acts,loads:[[2,1,1,2],[4,1,1,3]],orders:[[0,1,1,'gather'],[3,1,1,'idle']],aims:[spot,[3,1,1,'idle']]}
  s.extend(reel,again);s.extend(reel,again);assert.deepEqual([count(),reel.size],[[2,2,2],7])
  const u={id:'u1',owner:'1',kind:'villager',group:'villager',size:0,hp:5,pos:[1,1],act:'chop',order:'gather',carrying:1,cargo:'wood',crew:0}
  const at=t=>s.moment({tick:0,units:[u],stats:[],nodes:[]},reel,t,hz).units[0]
  assert.deepEqual([1,2,3,4].map(t=>[at(t).carrying,at(t).order,at(t).aimPoint]),
    [[1,'gather',undefined],[2,'gather',[3,4]],[2,'idle',undefined],[3,'idle',undefined]])
  s.trim(reel,3);assert.deepEqual([at(4).carrying,at(4).order,at(3).carrying],[3,'idle',2])
})
