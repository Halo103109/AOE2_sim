// What a map animal is and does, from the recorded rows only. Pure functions of the shown frames.
import {beastName} from './art/animals'
import type {Animals, Beast, Catalog, Frame, Origin, Point, Setup} from './model'

const acts:Record<string,string>={idle:'停留',walk:'走动',flee:'逃跑',chase:'追击',attack:'攻击',return:'返回原地',carcass:'已倒下，可采集'}
export const behaviors:Record<string,string>={herd:'可驯养',prey:'狩猎',defensive:'受击反抗',predator:'主动攻击'}
export const hostile=(b:Beast)=>b.act==='chase'||b.act==='attack'

export function describeBeast(b:Beast,owners:Record<string,string>={}){
  const own=b.behavior==='herd'&&b.act!=='carcass'?b.owner?'归属 '+(owners[b.owner]||'席位 '+b.owner):'无主':''
  return [beastName(b.species),behaviors[b.behavior]||b.behavior,acts[b.act]||b.act,own,
    b.maxHp&&b.act!=='carcass'?Math.ceil(b.hp||0)+' / '+b.maxHp+' HP':'',b.food?'食物 '+b.food:''].filter(Boolean).join(' · ')
}

/** Where the numbers come from. Demonstration values must never look like converted ones. */
export function originText(o:Origin,verified=false,releaseVerified?:boolean,openingVerified?:boolean){
  if(o.kind==='converted'){
    const relOk=releaseVerified??verified
    const openOk=openingVerified??verified
    if(verified&&relOk&&openOk&&o.release)
      return '物种参数来自已核验版本化转换档（未标定，不具备训练资格）'
    if(relOk&&!openOk&&o.release)
      return '物种参数来自已核验版本化发布档，但当前开局未核验（研究模式，未标定，不具备训练资格）'
    return '物种参数来自本机转换资料，指纹未经仓库核验'
  }
  return '物种参数为公开演示值，不是原版数值'
}

export function wildlifeDigestText(a:Pick<Animals,'provenance'|'config'|'verified'|'release_verified'|'opening_verified'>){
  const relOk=a.release_verified??a.verified
  const openOk=a.opening_verified??a.verified
  if(relOk&&a.provenance.kind==='converted'&&a.provenance.release){
    const rel=a.provenance.release
    const openTag=openOk?'开局已核验':'开局未核验'
    return 'Build '+rel.build+' · '+openTag+' · 规则 '+(a.provenance.rules_sha256||'').slice(0,12)
      +' · 发布 '+rel.release_sha256.slice(0,12)+' · 配置 '+a.config.slice(0,12)
  }
  if(a.provenance.kind==='converted'&&a.provenance.rules_sha256){
    return '规则 '+a.provenance.rules_sha256.slice(0,12)+' · 配置 '+a.config.slice(0,12)
  }
  return ''
}

export function wildlifeChoiceValue(value:Setup['wildlife'],info?:Catalog['wildlife']):'off'|'converted'|'release_only'|'illustrative'{
  if(!value)return 'off'
  if(value==='converted'||value==='release_only'||value==='illustrative')return value
  if(info?.mode==='converted'||(info?.converted?.available&&info?.converted?.verified))return 'converted'
  return 'illustrative'
}

/**
 * The earlier place of every animal of this frame, to draw the way in between.
 * Animals without a site have no number for a seat, so the closest one of the same
 * species within reach of a short walk is taken. Nothing in reach means no motion.
 */
export function trail(now:Beast[],before:Beast[]):(Point|undefined)[]{
  const named=new Map(before.filter(b=>b.id).map(b=>[b.id,b])),rest=before.filter(b=>!b.id)
  return now.map(b=>{
    if(b.id)return named.get(b.id)?.pos
    let best=1.5,pick=-1
    rest.forEach((o,i)=>{
      const d=Math.hypot(o.pos[0]-b.pos[0],o.pos[1]-b.pos[1])
      if(o.species===b.species&&d<=best){best=d;pick=i}
    })
    return pick<0?undefined:rest.splice(pick,1)[0].pos
  })
}

export function census(frame:Frame){
  const rows=new Map<string,{species:string;behavior:string;alive:number;down:number;food:number}>()
  for(const b of frame.wildlife||[]){
    const row=rows.get(b.species)||{species:b.species,behavior:b.behavior,alive:0,down:0,food:0}
    if(b.act==='carcass')row.down++;else row.alive++
    row.food+=b.food||0
    rows.set(b.species,row)
  }
  return [...rows.values()].sort((a,b)=>a.species<b.species?-1:1)
}

export function beastAt(p:Point,beasts:Beast[],t:number){
  let best=Math.max(.7,9/t),pick:Beast|undefined
  for(const b of beasts){
    const d=Math.hypot(b.pos[0]-p[0],b.pos[1]-p[1])
    if(d<=best){best=d;pick=b}
  }
  return pick
}
