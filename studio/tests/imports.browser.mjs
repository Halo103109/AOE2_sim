// Import self-written scripts through the real page. Starts its own service on PUBLIC STAND-IN data
// in a temporary folder, so this proves nothing about Build 188329 or a third-party package.
import {strict as assert} from 'node:assert'
import {execFileSync,spawn} from 'node:child_process'
import {existsSync,mkdirSync,mkdtempSync,readFileSync,rmSync,writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {dirname,join,resolve} from 'node:path'
import {chromium} from 'playwright-core'

const root=resolve(import.meta.dirname,'../..'),python=process.env.STUDIO_PYTHON||(process.platform==='win32'?'py':'python3')
const work=mkdtempSync(join(tmpdir(),'studio-imports-'))
const env={...process.env,PYTHONPATH:root,PYTHONIOENCODING:'utf-8'}
delete env.AOE2_STUDIO_AI
function put(base,files){
  for(const [name,text] of Object.entries(files)){
    const path=join(work,base,name)
    mkdirSync(dirname(path),{recursive:true});writeFileSync(path,text)
  }
  return join(work,base)
}
const simple='(defrule (true) => (set-goal 1 1))\n'
const demo=put('Demo v0.1b',{'ai/Demo.ai':'','ai/Demo.per':'(load "Demo/econ")\n(include "demo.xs")\n(defrule (true) => (xs-script-call "Decide") (disable-self))\n',
  'ai/Demo/econ.per':'(defrule (can-train villager) => (train villager))\n','xs/demo.xs':'void Decide(){ xsSetGoal(7, 3); }\n','readme.txt':'not sent'})
const two=put('two',{'one.per':simple,'two.per':simple+'(defrule (goal 1 5) => (no-such-action 1))\n'})
const alone=put('alone',{'alone.per':'(load "gone")\n'+simple})
execFileSync(python,['-c',`import sys,zipfile
from pathlib import Path
from sim.tests import studio_standin
studio_standin.write(sys.argv[1])
with zipfile.ZipFile(sys.argv[1]+'/Pair 2.0.zip','w') as z:
    for p in Path(sys.argv[2]).iterdir(): z.write(p,p.name)
with zipfile.ZipFile(sys.argv[1]+'/evil.zip','w') as z: z.writestr('../a.per','x')`,work,two],{env})

let service
async function start(){
  service=spawn(python,['-B','-m','sim.tests.studio_standin','--profiles',work,'--data-dir',work,'--no-browser'],{cwd:work,env})
  let log=''
  service.stderr.on('data',d=>log+=d)
  return new Promise((ok,fail)=>{
    service.on('exit',()=>fail(Error(log)))
    service.stdout.on('data',d=>{const m=/http:\/\/127\.0\.0\.1:\d+\//.exec(d);if(m)ok(m[0])})
  })
}
const stop=()=>new Promise(done=>{service.removeAllListeners('exit');service.on('exit',done);service.kill()})
const executablePath=process.env.STUDIO_BROWSER||['C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe','/usr/bin/chromium','/usr/bin/google-chrome'].find(existsSync)
const browser=await chromium.launch({headless:true,executablePath})
const p=await browser.newPage({viewport:{width:1366,height:900},locale:'zh-CN'})
p.setDefaultTimeout(15000)
const errors=[]
p.on('pageerror',e=>errors.push(e.message))
p.on('request',r=>{if(!/^(http:\/\/127\.0\.0\.1:|data:|blob:)/.test(r.url()))errors.push('external request '+r.url())})
const button=name=>p.getByRole('button',{name,exact:true}).first()
const field=name=>p.getByLabel(name,{exact:true})
const shot=async name=>{if(process.env.STUDIO_SHOTS){await p.waitForTimeout(400);await p.screenshot({path:join(process.env.STUDIO_SHOTS,name+'.png')})}}
const controllers=async()=>field('控制器 1').locator('option').allTextContents()
async function choose(scope='any',mode='strict',labor='none'){
  await field('适用文明').selectOption(scope);await field('近似操作').selectOption(mode);await field('辅助派工').selectOption(labor)
}
async function verify(status){
  await button('检查兼容性').click()
  await p.locator(`[data-testid=import-report][data-status=${status}]`).waitFor()
}
const alert=text=>p.getByRole('alert').filter({hasText:text}).waitFor()
async function manager(url){
  if(url)await p.goto(url)
  await button('常规对局').click();await button('外部 AI').click()
  await p.locator('.importPick').waitFor()
}
try{
  await manager(await start())
  // Folder: everything is found, but the four decisions stay with the user.
  await field('AI 文件夹').setInputFiles(demo)
  await button('登记到控制器列表').waitFor()
  assert.equal(await field('入口脚本').inputValue(),'ai/Demo.per')
  assert.deepEqual([await field('脚本名称').inputValue(),await field('脚本版本').inputValue()],['Demo','0.1b'])
  assert.ok(await button('检查兼容性').isDisabled())
  await p.getByText('忽略 1 个其他文件').waitFor()
  await choose()
  assert.ok(await button('登记到控制器列表').isDisabled())
  await verify('ok');await shot('import-check')
  await field('近似操作').selectOption('approximate')  // Any change withdraws the finished check.
  assert.equal(await p.getByTestId('import-report').count(),0)
  await verify('ok')
  await button('登记到控制器列表').click()
  await p.locator('.scriptRow').filter({hasText:'0.1b'}).waitFor()
  assert.match(await p.locator('.scriptRow').innerText(),/实验近似/)

  // ZIP with two entries, and a gap that must be accepted.
  await field('AI 压缩包').setInputFiles(join(work,'Pair 2.0.zip'))
  await button('登记到控制器列表').waitFor()
  assert.equal(await field('入口脚本').inputValue(),'')
  await choose()
  assert.ok(await button('检查兼容性').isDisabled())
  await field('入口脚本').selectOption('two.per')
  await verify('limited')
  assert.ok(await button('登记到控制器列表').isDisabled())
  await p.getByText('我已了解以上缺口').click();await shot('import-limited')
  await field('脚本名称').fill('demo');await field('脚本版本').fill('0.1B')
  await button('登记到控制器列表').click()
  await alert('已有同名控制器')
  await field('脚本名称').fill('Pair');await field('脚本版本').fill('2.0')
  await button('登记到控制器列表').click()
  await p.locator('.scriptRow').nth(1).waitFor()

  // Refusals leave the list alone.
  await field('AI 压缩包').setInputFiles(join(work,'evil.zip'))
  await alert('不安全')
  await field('AI 入口文件').setInputFiles(join(alone,'alone.per'))
  await p.getByText('请改选整个文件夹或 ZIP').waitFor()
  await choose();await verify('blocked')
  assert.ok(await button('登记到控制器列表').isDisabled())
  await button('重新选择').click()
  assert.equal(await p.locator('.scriptRow').count(),2)
  await shot('import-list')
  await p.keyboard.press('Escape')
  assert.deepEqual(await controllers(),['内置 AI','Demo 0.1b','Pair 2.0'])

  // The new controller plays without a restart.
  await field('控制器 1').selectOption({label:'Demo 0.1b'})
  await button('开始对局').click()
  await p.locator('.play[title^="暂停"]').waitFor()
  await p.waitForTimeout(1500)
  assert.equal(await p.locator('.errorBar').count(),0)
  await p.locator('.play').click();await button('返回配置').click()
  await button('外部 AI').waitFor()

  // Restart, then replace and delete.
  await stop();await manager(await start())
  assert.deepEqual(await p.locator('.scriptRow b').allTextContents(),['Demo','Pair'])
  const key=await p.locator('.scriptRow').first().getAttribute('data-key')
  await p.locator('.scriptRow').first().getByRole('button',{name:'替换'}).click()
  await field('AI 文件夹').setInputFiles(two)
  await field('入口脚本').selectOption('one.per')
  await field('脚本版本').fill('0.2');await choose();await verify('ok')
  await button('确认替换').click()
  await p.locator('.scriptRow').filter({hasText:'0.2'}).waitFor()
  assert.equal(await p.locator('.scriptRow').first().getAttribute('data-key'),key)
  const pair=p.locator('.scriptRow').nth(1)
  await pair.getByRole('button',{name:'删除'}).click();await pair.getByRole('button',{name:'确认删除'}).click()
  await pair.waitFor({state:'detached'})
  await p.keyboard.press('Escape')
  assert.deepEqual(await controllers(),['内置 AI','Demo 0.2'])
  assert.match(readFileSync(join(demo,'ai/Demo.per'),'utf8'),/^\(load "Demo\/econ"\)/)
  assert.deepEqual(errors,[])
  console.log('OK · folder + multi-entry ZIP + refusals + match + restart + replace + delete (public stand-in)')
}catch(e){
  console.error(errors,(await p.locator('body').innerText()).slice(-600));await shot('import-failure');throw e
}finally{
  await browser.close();await stop();rmSync(work,{recursive:true,force:true})
}
