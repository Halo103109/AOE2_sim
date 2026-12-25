// Cached drawings have exactly the pixels of the direct ones: units in every scale, and the resting map layer.
// Needs only a Chromium in $STUDIO_BROWSER.
import {strict as assert} from 'node:assert'
import {resolve} from 'node:path'
import {build} from 'esbuild'
import {chromium} from 'playwright-core'

const entry=`import React from 'react';import {createRoot} from 'react-dom/client';import {flushSync} from 'react-dom'
import {Board} from './Board';import {drawUnit} from './art/units';Object.assign(window,{React,createRoot,flushSync,Board,drawUnit})`
const out=await build({stdin:{contents:entry,resolveDir:resolve(import.meta.dirname,'../src'),loader:'ts'},bundle:true,write:false,
  format:'iife',define:{'process.env.NODE_ENV':'"production"'}})
const browser=await chromium.launch({headless:true,executablePath:process.env.STUDIO_BROWSER||undefined})
try{
  const p=await browser.newPage({viewport:{width:1000,height:700}}),errors=[];p.on('pageerror',e=>errors.push(e.message))
  await p.setContent('<style>.board,.board canvas{width:900px;height:600px}</style><body></body>')
  await p.addScriptTag({content:out.outputFiles[0].text})
  const units=await p.evaluate(()=>{
    let cases=0;const different=[]
    for(const kind of ['archer','knight','villager','ram','galley','castle','tower','monk'])for(const face of [0,3,5])
      for(const act of ['walk','strike'])for(const [size,dpi] of [[21.3,1],[33,1],[47.7,1.5],[86,2]])for(const alpha of [1,.65]){
        const shot=()=>{
          const c=document.createElement('canvas');c.width=c.height=400
          const x=c.getContext('2d',{willReadFrequently:true});x.fillStyle='#5a7a45';x.fillRect(0,0,400,400);x.setTransform(dpi,0,0,dpi,0,0);x.globalAlpha=alpha
          drawUnit(x,kind,'',200.3/dpi,260.7/dpi,size,'#4a9bff',{face,act,phase:.35});return x.getImageData(0,0,400,400).data
        }
        const direct=shot();shot();const copy=shot();cases++
        if(direct.some((v,i)=>v!==copy[i]))different.push([kind,face,act,size,dpi,alpha].join())
      }
    return {cases,different}
  })
  assert.deepEqual(units.different,[]);assert.equal(units.cases,384)

  const land=await p.evaluate(()=>{
    const unit=(id,x)=>({id:'u'+id,owner:'1',kind:'tower',group:'building',pos:[x,9],hp:9,maxHp:9,size:1,finished:true,face:0,act:'idle'})
    const frame=(tick,x,wood,gold)=>({tick,units:[unit(1,x)],stats:[],forest:Array.from({length:wood},(_,i)=>[i%30,Math.floor(i/30)]),
      nodes:[{pos:[20,12],kind:'gold',amount:gold}]})
    const el=document.createElement('div');document.body.append(el)
    const none=()=>{},root=createRoot(el),rows=n=>Array(20).fill('.'.repeat(30)).map((r,i)=>i===n?'~'.repeat(30):r)
    const show=(f,ground=rows(17),more={})=>{
      flushSync(()=>root.render(React.createElement(Board,{rows:ground,seed:7,colors:{1:'#4a9bff'},types:new Map(),frame:f,hz:4,speed:1,playing:false,fog:false,
        interactive:false,selection:[],brush:null,mark:null,owner:1,count:1,select:none,cancel:none,place:none,move:none,paint:none,error:none,resetId:'a',
        label:'',status:'',inEditor:false,follow:false,clock:()=>null,exact:false,...more})))
      return el.querySelector('canvas').toDataURL()
    }
    const first=show(frame(1,8,40,500))                     // painted directly
    const kept=show(frame(2,8,40,400))                      // the layer is made and copied
    const again=show(frame(3,8,40,300))                     // copied
    const moved=show(frame(4,14,40,300)),back=show(frame(5,8,40,300))
    const felled=show(frame(6,8,39,300)),empty=show(frame(7,8,39,0)),grown=show(frame(8,8,40,300))
    const flooded=show(frame(9,8,40,300),rows(3))
    return {same:[kept,again,back,grown].map(v=>v===first),changed:[moved!==first,felled!==first,empty!==felled,flooded!==first]}
  })
  assert.deepEqual(land,{same:[true,true,true,true],changed:[true,true,true,true]})
  assert.deepEqual(errors,[]);console.log('ok',units.cases,'unit drawings and the map layer')
}finally{await browser.close()}
