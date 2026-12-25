import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const output=await build({bundle:true,entryPoints:['src/imports.ts'],format:'esm',write:false})
const m=await import('data:text/javascript;base64,'+Buffer.from(output.outputFiles[0].contents).toString('base64'))
const file=(path,size=1)=>({name:path.split('/').at(-1),size,webkitRelativePath:path})
test('only script files of a folder are sent, in the order of the header',()=>{
  const {files,head}=m.plan('folder',[file('AI v1/a.per',3),file('AI v1/art.png',9),file('AI v1/xs/b.XS',4),file('AI v1/._a.per')])
  assert.deepEqual(files.map(f=>f.name),['a.per','b.XS'])
  assert.ok(head.endsWith('\n'))
  assert.deepEqual(JSON.parse(head),{kind:'folder',name:'AI v1',ignored:2,files:[['AI v1/a.per',3],['AI v1/xs/b.XS',4]]})
  assert.deepEqual(JSON.parse(m.plan('zip',[{name:'x.zip',size:5}]).head).files,[['x.zip',5]])
  assert.throws(()=>m.plan('folder',[file('AI/readme.txt')]),/没有 PER/)
  assert.throws(()=>m.plan('zip',[{name:'x.zip',size:m.limits.bytes+1}]),/64 MB/)
  assert.throws(()=>m.plan('folder',Array.from({length:m.limits.files+1},(_,i)=>file('AI/'+i+'.per'))),/超过/)
})
test('a check needs every choice and never fills one in',()=>{
  const all={entry:'a.per',per_root:'',xs_root:'',scope:'any',mode:'strict',labor:'none'}
  assert.deepEqual(m.request('t',all),{token:'t',entry:'a.per',per_root:'',xs_root:'',require_civ:false,civ:'',approximate:false,gather:false})
  assert.equal(m.request('t',{...all,scope:'civ:britons'}).civ,'britons')
  assert.equal(m.request('t',{...all,scope:'numbered'}).require_civ,true)
  for(const gap of [{entry:''},{xs_root:null},{scope:''},{mode:''},{labor:''}])assert.equal(m.request('t',{...all,...gap}),undefined)
  assert.equal(m.request('t',m.blank),undefined)
})
