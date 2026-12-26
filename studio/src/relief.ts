/** Shade the original grid from the NW. Elevations are display data, never extra obstacles. */
export function relief(c:CanvasRenderingContext2D,z:number[][]|undefined,t:number){
  if(!z?.length)return
  c.save()
  const base=Math.min(...z.map(r=>Math.min(...r)))
  for(let j=0;j<z.length;j++){
    for(let i=0;i<z[j].length;i++){
      const here=z[j][i], left=z[j][i-1]??here, right=z[j][i+1]??here
      const north=z[j-1]?.[i]??here,south=z[j+1]?.[i]??here
      const shade=Math.max(-.32,Math.min(.3,(right-left+south-north)*.09+(here-base)*.023))
      if(shade){
        c.globalAlpha=Math.abs(shade)
        c.fillStyle=shade>0?'#f8eaa9':'#0d2131'
        c.fillRect(i*t,j*t,t,t)
      }
    }
  }
  c.restore()
}
