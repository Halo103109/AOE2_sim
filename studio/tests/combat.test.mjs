// The page's arithmetic against the engine's own functions, and the panel in every scope.
import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {execFileSync} from 'node:child_process'
import {createRequire} from 'node:module'
import {build} from 'esbuild'

const python=process.env.PYTHON||(process.platform==='win32'?'python':'python3')
const kernel=JSON.parse(execFileSync(python,['-B','-X','utf8','-m','sim.tests.studio_combat'],
  {cwd:new URL('../..',import.meta.url),encoding:'utf8',maxBuffer:2**26}))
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
