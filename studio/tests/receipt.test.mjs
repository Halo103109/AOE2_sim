import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {build} from 'esbuild'

const output=await build({bundle:true,entryPoints:['src/connect.ts'],format:'esm',write:false,define:{'process.env.NODE_ENV':'"production"'}})
const {receipt}=await import('data:text/javascript;base64,'+Buffer.from(output.outputFiles[0].contents).toString('base64'))
const wait=ms=>new Promise(done=>setTimeout(done,ms))

test('one receipt follows the paint, and nothing is sent before it or twice',async t=>{
  const sent=[],socket={readyState:1,send:s=>sent.push(s)};let paint
  globalThis.requestAnimationFrame=f=>{paint=f;return 1}
  t.after(()=>{delete globalThis.requestAnimationFrame})
  receipt(socket,7);await wait(20);assert.deepEqual(sent,[])
  paint();await wait(20);assert.deepEqual(sent,['{"shown":7}'])
  await wait(1100);assert.equal(sent.length,1)
})
test('a hidden page has no paints and still answers, a closed socket is left alone',async t=>{
  const sent=[],socket={readyState:1,send:s=>sent.push(s)}
  globalThis.requestAnimationFrame=()=>0
  t.after(()=>{delete globalThis.requestAnimationFrame})
  receipt(socket,3);receipt({readyState:3,send:()=>assert.fail('closed')},4)
  await wait(1100);assert.deepEqual(sent,['{"shown":3}'])
})
