import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const output=await build({bundle:true,entryPoints:['src/model.ts'],format:'esm',write:false})
const m=await import('data:text/javascript;base64,'+Buffer.from(output.outputFiles[0].contents).toString('base64'))
const tower={kind:'tower',footprint:1,medium:'land',dimensions:[1,1]}
const archer={kind:'archer',footprint:0,medium:'land',radius:.25}
const ship={...archer,kind:'galley',medium:'water'}
const cat={units:[tower,archer,ship],techs:[],levels:[{kind:'moderate'}],strategies:[{kind:'balanced'}],scripts:[]}
const profiles={match:cat,arena:cat}
const specs=new Map(cat.units.map(u=>[u.kind,u]))
const blank=m.preset('arena','empty')
test('import must not install unrenderable values or replace an unknown script',()=>{
  for(const mode of ['arena','match']){
    const cfg=m.preset(mode,'empty')
    assert.deepEqual(m.parseSetup(JSON.parse(JSON.stringify(cfg)),profiles),cfg)
    for(const patch of [{rows:[null]},{stock:{}},{seed:-1},{cap:0},{seats:[{},{}]},{terrain:'missing'},
      {units:[{kind:'archer',pos:[false,4],owner:2}]},{units:[{kind:'deleted',pos:[5,5],owner:2}]}]){
      assert.throws(()=>m.parseSetup({...cfg,...patch},profiles))
    }
  }
  const cfg=m.preset('match')
  cfg.seats[0].ai='unavailable'
  assert.throws(()=>m.parseSetup(cfg,profiles),/未挂载/)
  assert.equal(m.parseSetup(cfg,profiles,true).seats[0].ai,'unavailable')
})
test('odd and even buildings snap by footprint, not by owner',()=>{
  assert.deepEqual(m.snap([10,12],tower),[10.5,12.5])
  assert.deepEqual(m.snap([10.25,12.25],{...tower,dimensions:[4,4]}),[10,12])
  const cfg=m.preset('arena','pass',specs)
  assert.deepEqual(cfg.units.at(-1).pos,[35.5,13.5])
})
test('terrain and collision checks apply to entire deployment',()=>{
  const row={owner:1,kind:'archer',pos:[6,5]}
  const group=m.stamp([12,12],archer,20).map(pos=>({...row,pos}))
  assert.equal(m.valid(group,[row],blank.rows,specs),'')
  assert.match(m.valid([...group,row],[row],blank.rows,specs),/留出空间/)
  assert.ok(m.valid([{...row,kind:'galley'}],[],blank.rows,specs))
  const water=m.paint(blank.rows,[[6,5]],'~')
  assert.equal(blank.rows[5][6],'.')
  assert.equal(m.valid([{...row,kind:'galley'}],[],water,specs),'')
  assert.ok(m.valid([row],[],water,specs))
})
