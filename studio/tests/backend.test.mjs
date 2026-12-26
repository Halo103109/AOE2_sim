import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const output=await build({bundle:true,entryPoints:['src/backend.ts'],format:'esm',write:false})
const b=await import('data:text/javascript;base64,'+Buffer.from(output.outputFiles[0].contents).toString('base64'))

const matchedLib={
  sourceStatus:'matched',abi:1,sha256:'a'.repeat(64),crate:'0.1.1',profile:'release',
  target:'x86_64-linux',source:'0123456789abcdef',expectedSource:'0123456789abcdef',
  compiler:'1.85.0',problems:[]
}

test('selectablePresets hides Rust choices unless a verified source-matched library is active',()=>{
  assert.deepEqual(b.selectablePresets(undefined),[])
  assert.equal(b.hasRustChoices(undefined),false)
  const unconfigured={
    available:false,default:'python',selected:'python',reason:'未配置',
    library:{...matchedLib,sourceStatus:'unconfigured',sha256:null,source:null},
    presets:[{id:'python',label:'纯 Python（默认）',modules:[]}],modules:[]
  }
  assert.deepEqual(b.selectablePresets(unconfigured),[])
  assert.equal(b.hasRustChoices(unconfigured),false)

  const stale={
    available:true,default:'python',selected:'python',reason:'',
    library:{...matchedLib,sourceStatus:'mismatch',problems:['the library was built from different Rust sources']},
    presets:[{id:'python',label:'纯 Python（默认）',modules:[]},{id:'all',label:'Rust · 全部六组',modules:['core','command','combat','research','economy','ai']}],
    modules:[]
  }
  assert.deepEqual(b.selectablePresets(stale),[])
  assert.equal(b.hasRustChoices(stale),false)
  assert.equal(b.sourceStatusLabel(stale.library),'源码版本不匹配')

  const valid={
    available:true,default:'python',selected:'core+combat',reason:'',
    library:matchedLib,
    presets:[
      {id:'python',label:'纯 Python（默认）',modules:[]},
      {id:'core+combat',label:'Rust · core + combat',modules:['core','combat']},
    ],
    modules:[]
  }
  assert.equal(b.hasRustChoices(valid),true)
  assert.equal(b.selectablePresets(valid).length,2)
  assert.equal(b.activePresetLabel(valid,'core+combat'),'Rust · core + combat')
  assert.equal(b.activePresetLabel(valid,'missing'),'纯 Python（默认）')
})

test('resolveBackendView keeps legacy replays compatible and separates replay vs live records',()=>{
  const legacyReplay={schema:'sim.studio.v1',meta:{},frames:[],sampleTicks:1,created:'',summary:{interventions:[],status:{},checksum:''}}
  assert.equal(b.resolveBackendView(null,legacyReplay).origin,'legacy')
  assert.equal(b.sourceStatusLabel(null),'未记录')

  const report={
    preset:'core',label:'Rust · core',requested:['core'],enabled:['core'],called:['core'],
    activeBackend:'rust',library:matchedLib,
    modules:{
      core:{enabled:true,called:true,backend:'rust',status:'active_with_fallback',label:'核心',
        calls:{visible:4,route:0},completed:{visible:4,route:0},fallback:{straight_short:2},
        callsTotal:4,completedTotal:4,fallbackTotal:2,reason:'部分回退'}
    }
  }
  const replayWithBackend={...legacyReplay,meta:{backend:report},summary:{...legacyReplay.summary,backend:report}}
  const view=b.resolveBackendView(null,replayWithBackend)
  assert.equal(view.origin,'replay')
  assert.equal(view.report.preset,'core')
  assert.equal(b.moduleStatusLabel(report.modules.core),'Rust · 含 Python 回退')
  assert.equal(b.summarizeCounts(report.modules.core.calls),'visible 4')
  assert.equal(b.summarizeCounts({a:0,b:0}),'0')
})
