// The page's arithmetic against the engine's own functions, and the panel in every scope.
import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {execFileSync} from 'node:child_process'
import {createRequire} from 'node:module'
import {build} from 'esbuild'

const python=process.env.PYTHON||(process.platform==='win32'?'python':'python3')
const kernel=JSON.parse(execFileSync(python,['-B','-X','utf8','-m','sim.tests.studio_combat'],
  {cwd:new URL('../..',import.meta.url),encoding:'utf8',maxBuffer:2**26}))
// Short real fights: frames of the referee view beside the events and hit points of the engine.
const shots=(args=[],input)=>JSON.parse(execFileSync(python,['-B','-X','utf8','-m','sim.tests.studio_shots',...args],
  {cwd:new URL('../..',import.meta.url),encoding:'utf8',maxBuffer:2**26,input}))
const fights=shots()
async function load(entry){
  const out=await build({bundle:true,entryPoints:[entry],format:'cjs',platform:'node',write:false,jsx:'automatic',
    external:['react','react-dom'],define:{'process.env.NODE_ENV':'"production"'}})
  const module={exports:{}}
  new Function('module','exports','require',out.outputFiles[0].text)(module,module.exports,createRequire(import.meta.url))
  return module.exports
}
const m=await load('src/combat.ts'),{CombatPanel}=await load('src/CombatPanel.tsx')
const {createElement}=await import('react'),{renderToStaticMarkup}=await import('react-dom/server')
const near=(a,b,label)=>assert.ok(Math.abs(a-b)<1e-9,label+': '+a+' != '+b)

for(const [name,book] of Object.entries(kernel.books))test('strike and reach match the kernel for all pairs · '+name,()=>{
  const units=book.units,n=units.length
  assert.equal(book.damage.length,n*n)
  units.forEach((a,i)=>units.forEach((b,j)=>{
    near(m.strike(a,b).total,book.damage[i*n+j],a.kind+' > '+b.kind)
    assert.equal(m.canTarget(a,b),book.allowed[i*n+j],a.kind+' > '+b.kind)
  }))
})
test('falloff matches the kernel inside, across and beyond the radius',()=>{
  assert.ok(kernel.falloff.length>100)
  for(const {weapon,distance,factor} of kernel.falloff)near(m.falloff(weapon,distance),factor,weapon.falloff+' '+distance)
})
test('range outline agrees with kernel separation',()=>{
  for(const {a,b,dx,dy,gap} of kernel.gaps){
    // Body b touches the outline of a at exactly its separation.
    const {half,corner}=m.extent(a,gap),[p,q]=b.footprint?b.dimensions.map(v=>v/2):[0,0]
    near(Math.hypot(Math.max(0,dx-half[0]-p),Math.max(0,dy-half[1]-q))-(b.footprint?0:b.radius),corner,a.kind+' '+b.kind)
  }
})
const find=(book,kind)=>book.units.find(u=>u.kind===kind)
const reference=kernel.books.reference,classes=kernel.books.classes
test('reference ram: 2 base, +125 against buildings, 127 against no armour',()=>{
  const hit=m.strike(find(reference,'ram'),find(reference,'house'))
  assert.deepEqual(hit.terms.map(t=>[t.kind,t.attack,t.value]),[['base',2,2],['bonus',125,125]])
  assert.equal(hit.total,127)
  const spear=m.strike(find(reference,'spearman'),find(reference,'knight'))
  assert.equal(spear.total,3-2+15)
})
test('layers are base, seat changes, then the aura of one unit',()=>{
  const base=find(reference,'archer'),unit={id:'u1',owner:'1',kind:'archer',maxHp:30,aura:{reload:1.5}}
  const frame={defs:{1:{archer:{attack:6}},2:{archer:{attack:99}}}}
  const now=m.effective(base,unit,frame)
  assert.deepEqual([now.attack,now.reload,now.reach],[6,1.5,4])
  assert.equal(m.effective(base,{...unit,maxHp:undefined},frame),base)
  const old=m.effective(base,{...unit,aura:undefined,attack:7,range:5},{})
  assert.deepEqual([old.attack,old.reach,old.reload],[7,5,base.reload])
})
test('blast preview stays between minimum and maximum reach',()=>{
  const u={...find(reference,'skirmisher'),radius:.25}   // reach 4, minimum 1
  near(m.previewAim(u,[5,5],[50,5],1)[0],9.25,'far')
  near(m.previewAim(u,[5,5],[5.1,5],1)[0],6.25,'near')
  assert.deepEqual(m.previewAim(u,[5,5],[7,5],1),[7,5])
  near(m.previewAim(u,[5,5],null,-1)[0],.75,'side')
})

const panel=(book,kind,props={})=>{
  const types=new Map(book.units.map(u=>[u.kind,u]))
  const catalog={units:book.units,techs:[{kind:'forging',label:'锻造'}],civs:[{kind:'cavalry',label:'骑兵'}],rules:'a'.repeat(64),mechanics:'b'.repeat(64),
    provenance:'来源',combat:book.combat}
  return renderToStaticMarkup(createElement(CombatPanel,{spec:types.get(kind),frame:{tick:0,units:[],stats:[],nodes:[]},types,catalog,
    seat:{civ:'',techs:[]},editing:true,seatView:false,...props})).replace(/<option.*?<\/option>/g,'').replace(/<[^>]+>/g,'|').replace(/\|+/g,'|')
}
test('panel states base, bonus, total, demo data and unknown fields',()=>{
  const text=panel(reference,'ram')
  for(const part of ['近战攻击|2 点','对建筑额外|+125 点','单次命中|127 点','演示数据 · 内置参考参数','未经实机校准','攻击间隔|5 秒',
    '未配置范围伤害','充能攻击与闪避|未知'])assert.ok(text.includes(part),part+' in '+text)
})
test('panel lists paired classes, skipped classes and negative armour',()=>{
  const text=panel(classes,'lancer')
  for(const part of ['近战 (4)|4','类别 8 · 骑手|22','类别 11 · ','当前机制','4 − 2 = 2','22 − (-3) = 25','目标无此护甲，不计','单次命中|27 点'])
    assert.ok(text.includes(part),part+' in '+text)
})
test('panel separates live, contact and old replay knowledge',()=>{
  const stats=[{owner:'1',techs:['forging']}]
  const unit={id:'u1',owner:'1',kind:'knight',maxHp:100,attack:11,range:.45,armor:2,shield:2,speed:1.35}
  const standard=kernel.books.standard,frame={tick:1,units:[],nodes:[],stats,defs:{1:{knight:{attack:11}}}}
  const live=panel(standard,'knight',{editing:false,unit,frame})
  for(const part of ['本席当局实际值','11 点| 基础 10|','锻造|攻击 +1'])assert.ok(live.includes(part),part+' in '+live)
  const contact=panel(standard,'knight',{editing:false,seatView:true,unit:{id:'c1',owner:'1',kind:'knight',hp:100},frame})
  assert.ok(contact.includes('当前视角未知')&&contact.includes('10 点')&&!contact.includes('锻造')&&!contact.includes('11 点'),contact)
  const old=panel(standard,'knight',{editing:false,unit,frame:{...frame,defs:undefined}})
  assert.ok(old.includes('此回放未记录')&&old.includes('11 点')&&!old.includes('锻造'),old)
})
test('panel describes blast, burst and elevation as configured',()=>{
  const blast=panel(kernel.books.match,'mangonel')
  for(const part of ['圆形 · 1.5 格','全额半径|0.4 格','线性 · ×1 → ×0.2','波及本席与盟友','高打低 ×1.15'])assert.ok(blast.includes(part),part+' in '+blast)
  const burst=panel(kernel.books.bursts,'archer')
  for(const part of ['3 段 · 不中断','固定 14 点','synthetic demo','各段单发'])assert.ok(burst.includes(part),part+' in '+burst)
})

const field=name=>{
  const f=fights[name],types=new Map(f.units.map(u=>[u.kind,u]))
  const marks=(frame,{cursor=null,editing=false,selection=[f.attacker]}={})=>m.marks(frame,types,selection,cursor,editing)
  const me=frame=>frame.units.find(u=>u.owner+':'+u.id===f.attacker)
  const spec=frame=>m.effective(types.get(me(frame).kind),me(frame),frame)
  const html=(frame,props={})=>panel({units:f.units,combat:f.combat},me(frame).kind,{editing:false,unit:me(frame),frame,...props})
  return {...f,types,marks,me,spec,html,frames:f.steps.map(s=>s.frame)}
}
const states=list=>list.map(x=>x.state)
test('panel follows the weapon that research really gave the seat',()=>{
  const f=field('researched'),stats=[{owner:'1',techs:['powder']}]
  assert.equal(f.types.get('gun').weapon.missile,null)
  const live=f.html({...f.frames[0],stats})
  for(const part of ['弹速|3 格/秒','由 powder 启用| 基础 无','弹道|落地，只在落点结算','机制配置 · 本兵种条目'])assert.ok(live.includes(part),part+' in '+live)
  assert.ok(!live.includes('按目标是否离开落点判定')&&!live.includes('出手即结算'),live)
  const base=field('instant').html(field('instant').frames[0])
  assert.ok(base.includes('投射物|无，出手即结算')&&!base.includes('落地，只在落点结算'),base)
  const beam=field('disarmed'),none=beam.html({...beam.frames[0],stats:[{owner:'1',techs:['beam']}]})
  assert.ok(none.includes('无，出手即结算| 基础 8 格/秒 · beam')&&!none.includes('弹道|'),none)
  assert.ok(field('default').html(field('default').frames[0]).includes('机制配置 · 默认条目'))
})
test('a recording with the new speed but no weapon says unknown',()=>{
  const f=field('researched'),text=f.html({...f.frames[0],defs:{1:{gun:{projectile:3}}}})
  assert.ok(text.includes('弹道|未知')&&!text.includes('按目标是否离开落点判定'),text)
})
test('chasing, backing off or out of reach is never drawn as a shot',()=>{
  for(const [name,words] of [['pursuit','追赶目标，当前不开火'],['retreat','目标过近，当前不开火'],['fixed','目标在射程外，当前不开火']]){
    const f=field(name)
    for(const {frame,fires,gap} of f.steps){
      assert.equal(fires,false)
      assert.ok(f.me(frame).aimPoint)
      assert.deepEqual(f.marks(frame),[],name)
      const text=f.html(frame)
      for(const part of ['当前状态|'+words,'飞行中|无'])assert.ok(text.includes(part),part+' in '+text)
      const [x,y]=f.me(frame).aimPoint,[a,b]=f.me(frame).pos
      assert.ok(Math.abs(m.separation(f.spec(frame),f.types.get('dummy'),[x-a,y-b])-gap)<1e-4)
    }
  }
})
test('a cursor preview stays a preview, with or without a target',()=>{
  const f=field('pursuit'),frame=f.frames[0],[only,...rest]=f.marks(frame,{cursor:[5,10]})
  assert.deepEqual([only.state,only.at,rest.length],['preview',[5,10],0])
  assert.notDeepEqual(only.at,f.me(frame).aimPoint)
  assert.deepEqual(states(f.marks(frame,{editing:true})),['preview'])
  assert.deepEqual(f.marks(frame,{cursor:[5,10],selection:[]}),[])
  // A foreign contact has no range, so nothing about it is previewed.
  assert.deepEqual(m.marks({...frame,units:[{id:'c1',owner:'1',kind:'chaser',pos:[4,10],hp:9}]},f.types,['1:c1'],[5,10],false),[])
})
test('a shot in the air lands at its own scattered aim, not at the target',()=>{
  const f=field('dud')
  const launch=f.steps.flatMap(s=>s.events).find(e=>e.event==='launch'),flying=f.frames.filter(v=>v.flights.length)
  assert.ok(flying.length>1)
  for(const frame of flying){
    const [mark,...rest]=f.marks(frame)
    assert.deepEqual([mark.state,mark.at,mark.from,mark.radius,rest.length],['landing',launch.aim,launch.origin,1,0])
    assert.ok(Math.hypot(mark.at[0]-f.me(frame).aimPoint[0],mark.at[1]-f.me(frame).aimPoint[1])>1)
    assert.deepEqual(f.marks(frame,{selection:[]}),[])
    const text=f.html(frame),spot='['+launch.aim.map(n=>m.round(+n.toFixed(2))).join(', ')+']'
    assert.ok(text.includes('落点 · 飞行中|'+spot),spot+' in '+text)
    assert.ok(!f.html(frame,{seatView:true}).includes('实际射击'))
  }
  assert.match(field('default').marks(field('default').frames[1])[0].label,/弹道终点/)
})
test('only a real explosion gets a blast ring, and lost hit points agree',()=>{
  for(const [name,state,hurt] of [['dud','dud',0],['legacy_dud','dud',0],['empty','blast',0],['stray','blast',1],
    ['researched','blast',1],['instant','blast',1],['legacy','blast',2],['melee','blast',2]]){
    const f=field(name),landed=f.steps.filter(s=>s.frame.impacts?.length)
    assert.equal(landed.length,1,name)
    const [{frame,lost}]=landed,[mark]=f.marks(frame)
    assert.deepEqual([mark.state,mark.radius,Object.keys(lost).length],[state,state==='dud'?0:1,hurt],name)
    assert.deepEqual(mark.at,frame.impacts[0].point)
    assert.ok(f.html(frame).includes(state==='dud'?'未爆|[':'爆炸 1 · '),name)
    // Everyone's explosions are visible, but only the selected unit's are named.
    assert.deepEqual(f.marks(frame,{selection:[]}).map(x=>[x.state,x.chosen]),[[state,false]])
  }
})
test('older recordings: hits exploded, a miss stays undecided',()=>{
  const old=(result,radius=1)=>m.marks({tick:1,units:[],stats:[],nodes:[],impacts:[{point:[5,5],owner:1,result,radius}],
    flights:[{pos:[1,1],aim:[2,2],owner:1}]},new Map(),['1:u1'],null,false).map(x=>[x.state,x.radius])
  assert.deepEqual([old('hit'),old('indirect'),old('miss'),old('hit',0)],[[['blast',1]],[['blast',1]],[['unsure',0]],[]])
})
test('preview around bodies obeys the engine range in every direction',()=>{
  const types=new Map(fights.dud.units.map(u=>[u.kind,u])),rows=[],free=[]
  for(const kind of ['fort','post','shy','chaser'])for(let i=0;i<72;i++)for(const far of [0,.4,1.05,2.6,3.1,4.5,7,30]){
    const u=types.get(kind),angle=i*Math.PI/36+(i%2)*1e-3,from=[10,10]
    const cursor=[from[0]+far*Math.cos(angle),from[1]+far*Math.sin(angle)]
    const aim=m.previewAim(u,from,cursor,1)
    rows.push([kind,...from,aim[0]-from[0],aim[1]-from[1]]);free.push([cursor,aim,from])
  }
  const verdicts=shots(['--aims'],JSON.stringify(rows)),raw=shots(['--aims'],JSON.stringify(rows.map((r,i)=>
    [r[0],...free[i][2],free[i][0][0]-10,free[i][0][1]-10])))
  let kept=0,pushed=0,pulled=0
  verdicts.forEach((v,i)=>{
    const u=types.get(rows[i][0]),[cursor,aim]=free[i],label=JSON.stringify(rows[i])
    assert.ok(v.fires,label+' gap '+v.gap)
    near(m.separation(u,undefined,rows[i].slice(3)),v.gap,label)
    if(raw[i].fires){kept++;assert.deepEqual(aim,cursor,label)}
    else if(raw[i].gap<u.minimum){pushed++;near(v.gap,u.minimum,label)}
    else{pulled++;near(v.gap,u.reach,label)}
  })
  assert.ok(kept>300&&pushed>300&&pulled>300,[kept,pushed,pulled].join())
})
test('the reviewed 6 x 2 case moves out to the real minimum',()=>{
  const fort=fights.dud.units.find(u=>u.kind==='fort')
  assert.deepEqual(m.previewAim(fort,[10,10],[13.1,10],1),[15,10])
  assert.deepEqual(m.previewAim(fort,[10,10],[10,11.1],1),[10,13])
  assert.deepEqual(m.previewAim(fort,[10,10],[10,13.5],1),[10,13.5])
  assert.deepEqual(m.previewAim(fort,[10,10],[30,10],1),[20,10])
  assert.deepEqual(m.previewAim(fort,[10,10],null,-1),[0,10])
})
