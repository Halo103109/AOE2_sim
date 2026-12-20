(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const data = JSON.parse($('record').textContent);
  $('record').remove();
  let frames = data.frames, chapters = [], activeChapter = -2;
  const map = $('map'), W = data.terrain[0].length, H = data.terrain.length;
  const names = {
    villager:'村民', scout:'斥候', knight:'骑士', militia:'民兵', spearman:'长矛兵', pikeman:'长枪兵',
    archer:'弓箭手', crossbowman:'弩手', skirmisher:'掷矛手', elite_skirmisher:'精锐掷矛手',
    ram:'冲车', galley:'战船', fire_ship:'喷火船', cannon_galleon:'炮舰', fishing_ship:'渔船',
    transport:'运输船', town_center:'城镇中心', castle:'城堡', house:'民居', farm:'农田', mill:'磨坊',
    dock:'船坞', lumber_camp:'伐木场', mining_camp:'采矿场', stable:'马厩', barracks:'兵营',
    range:'靶场', workshop:'攻城武器厂', smith:'铁匠铺', market:'市场', tower:'箭塔', wall:'城墙',
    wood:'木材', gold:'黄金', stone:'石料', food:'食物',
    idle:'待命', attack:'攻击', assault:'攻击移动', move:'移动', guard:'原地防守',
    gather:'采集', build:'建造', finish:'施工', board:'登乘', train:'训练', research:'研究',
    feudal:'封建时代', castle_age:'城堡时代', imperial:'帝王时代', forging:'锻造', fletching:'箭羽'
  };
  const translate = key => Object.hasOwn(names, key) ? names[key] : key;
  const palette = ['#ffd17d','#74d7f5','#fc9687','#cea4ff','#b8f08e','#ff9ed6','#92e6cf','#ffad72'];
  const resources = {food:'#ff9d86', wood:'#9bda9f', gold:'#f6cf72', stone:'#b3c8de'};
  const orders = ['food','wood','gold','stone'];
  const count = obj => Object.values(obj).reduce((a,b) => a+b, 0);
  const tally = obj => Object.entries(obj).map(([key,n]) => translate(key)+' × '+n).join('、');
  const title = owner => '席位 '+owner;
  const color = owner => {
    const index = Number(BigInt(owner) % 8n);
    if (BigInt(owner) <= 8n) return palette[(index+7)%8];
    return 'hsl('+String(BigInt(owner)*137n%360n)+' 72% 73%)';
  };
  const node = (tag, text='', cls='') => {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    return el;
  };
  const svg = (tag, attrs={}) => {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k,v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    return el;
  };
  const line = (left,right) => {
    const el = node('div','','line');
    el.append(left,right);
    return el;
  };
  function badge(owner) {
    const el = node('span','','item'), dot = node('span','','dot');
    dot.style.backgroundColor = color(owner);
    el.append(dot, title(owner));
    return el;
  }
  const heights = (() => {
    if (!Array.isArray(data.heights) || data.heights.length !== H) return null;
    let peak = 0;
    const grid = [];
    for (let y=0;y<H;y++) {
      const row = data.heights[y];
      if (!Array.isArray(row) || row.length !== W) return null;
      const parsed = new Array(W);
      for (let x=0;x<W;x++) {
        const v = row[x];
        if (!Number.isInteger(v) || v < 0) return null;
        parsed[x] = v;
        if (v > peak) peak = v;
      }
      grid.push(parsed);
    }
    return peak > 0 ? {grid, peak} : null;
  })();
  const features = {heights: !!heights, shallow: false, cliff: false};
  const elevationTone = level => {
    const stops = [['#d8df96', .2], ['#e4cf7f', .36], ['#efc074', .5], ['#f4b06c', .62]];
    const idx = heights && heights.peak > stops.length
      ? Math.min(stops.length-1, Math.floor((level-1)*stops.length/heights.peak))
      : Math.min(level-1, stops.length-1);
    return stops[idx];
  };
  const elevationGradient = peak => {
    const bands = ['#507056', '#6d8763', '#879366', '#a09866', '#b49866'];
    const total = Math.min(peak, 4) + 1;
    const stops = [];
    for (let i=0;i<total;i++) {
      stops.push(bands[i]+' '+Math.round(i*100/total)+'% '+Math.round((i+1)*100/total)+'%');
    }
    return 'linear-gradient(90deg,'+stops.join(',')+')';
  };
  function swatch(cls, label, tip, bg='') {
    const el = node('span', '', 'item'), box = node('span', '', 'swatch '+cls);
    if (bg) box.style.background = bg;
    el.title = tip;
    el.append(box, label);
    return el;
  }
  function forestCells(view) {
    const raw = view.forest;
    if (!Array.isArray(raw) || !raw.length) return [];
    const seen = new Set(), cells = [];
    for (const item of raw) {
      if (!Array.isArray(item) || item.length !== 2) continue;
      const x = item[0], y = item[1];
      if (!Number.isInteger(x) || !Number.isInteger(y) || x < 0 || x >= W || y < 0 || y >= H) continue;
      const key = y*W+x;
      if (seen.has(key)) continue;
      seen.add(key);
      cells.push([x, y, key]);
    }
    return cells;
  }
  function terrain() {
    for (const id of ['squares','area','cover','veil','fogMask']) {
      for (const [key,v] of Object.entries({x:0,y:0,width:W,height:H})) $(id).setAttribute(key,v);
    }
    const base = $('ground'), tiles = data.terrain, cell = (x,y) => tiles[y] && tiles[y][x];
    base.append(svg('rect',{width:W,height:H,fill:'url(#land)'}));
    if (heights) {
      const levels = new Set();
      for (let y=0;y<H;y++) for (let x=0;x<W;x++) {
        if (cell(x,y)==='.' && heights.grid[y][x]>0) levels.add(heights.grid[y][x]);
      }
      for (const lv of [...levels].sort((a,b)=>a-b)) {
        let path = '';
        for (let y=0;y<H;y++) {
          for (let x=0;x<W;) {
            if (cell(x,y)!=='.' || heights.grid[y][x]!==lv) { x++; continue; }
            const left=x;
            while (x<W && cell(x,y)==='.' && heights.grid[y][x]===lv) x++;
            path+='M'+left+' '+y+'H'+x+'v1H'+left+'Z';
          }
        }
        const [fill, opacity] = elevationTone(lv);
        if (path) base.append(svg('path',{d:path,fill,opacity,'data-elevation':lv}));
      }
      let hiEdge='', loEdge='';
      for (let y=0;y<H;y++) for (let x=0;x<W;x++) {
        const h = heights.grid[y][x];
        if (!h) continue;
        if (y>0 && h>heights.grid[y-1][x]) hiEdge+='M'+x+' '+y+'h1';
        if (x>0 && h>heights.grid[y][x-1]) hiEdge+='M'+x+' '+y+'v1';
        if (y+1<H && h>heights.grid[y+1][x]) loEdge+='M'+x+' '+(y+1)+'h1';
        if (x+1<W && h>heights.grid[y][x+1]) loEdge+='M'+(x+1)+' '+y+'v1';
      }
      if (hiEdge) base.append(svg('path',{d:hiEdge,stroke:'#f3edc4','stroke-width':.1,opacity:.55,fill:'none'}));
      if (loEdge) base.append(svg('path',{d:loEdge,stroke:'#192a22','stroke-width':.13,opacity:.62,fill:'none'}));
    }
    let edge='', fleck='', fordSeam='', cliffEdge='';
    for (const key of ['~','=','#']) {
      let path = '';
      for (let y=0;y<H;y++) {
        for (let x=0;x<W;) {
          if (cell(x,y)!==key) { x++; continue; }
          const left=x;
          while (x<W && cell(x,y)===key) x++;
          path+='M'+left+' '+y+'H'+x+'v1H'+left+'Z';
        }
      }
      if (!path) continue;
      if (key==='~') {
        base.append(svg('path',{d:path,fill:'url(#water)'}),svg('path',{d:path,fill:'url(#waves)'}));
      } else if (key==='=') {
        features.shallow = true;
        base.append(svg('path',{d:path,fill:'url(#shallow)','data-terrain':'shallow'}),
                    svg('path',{d:path,fill:'url(#ford)'}));
      } else {
        features.cliff = true;
        base.append(svg('path',{d:path,fill:'url(#rock)','data-terrain':'cliff'}));
      }
    }
    for (let y=0;y<H;y++) for (let x=0;x<W;x++) {
      const tile = cell(x,y);
      if (tile==='.') {
        if ((x*31+y*17+x*y*7)%11===3) fleck+='M'+(x+.35)+' '+(y+.6)+'l-.06-.13m.14.15.08-.2';
        if (cell(x,y-1)==='~') edge+='M'+x+' '+y+'h1';
        if (cell(x,y+1)==='~') edge+='M'+x+' '+(y+1)+'h1';
        if (cell(x-1,y)==='~') edge+='M'+x+' '+y+'v1';
        if (cell(x+1,y)==='~') edge+='M'+(x+1)+' '+y+'v1';
      } else if (tile==='=') {
        if (cell(x,y-1)==='~') fordSeam+='M'+x+' '+y+'h1';
        if (cell(x,y+1)==='~') fordSeam+='M'+x+' '+(y+1)+'h1';
        if (cell(x-1,y)==='~') fordSeam+='M'+x+' '+y+'v1';
        if (cell(x+1,y)==='~') fordSeam+='M'+(x+1)+' '+y+'v1';
      } else if (tile==='#') {
        if (cell(x,y-1)!=='#') cliffEdge+='M'+x+' '+y+'h1';
        if (cell(x,y+1)!=='#') cliffEdge+='M'+x+' '+(y+1)+'h1';
        if (cell(x-1,y)!=='#') cliffEdge+='M'+x+' '+y+'v1';
        if (cell(x+1,y)!=='#') cliffEdge+='M'+(x+1)+' '+y+'v1';
      }
    }
    if (fleck) base.append(svg('path',{d:fleck,stroke:'#213d30','stroke-width':.05,opacity:.47,fill:'none'}));
    if (fordSeam) base.append(svg('path',{d:fordSeam,stroke:'#c4ece6','stroke-width':.08,'stroke-dasharray':'.22 .14',opacity:.55,fill:'none'}));
    if (cliffEdge) base.append(svg('path',{d:cliffEdge,stroke:'#161f1e','stroke-width':.12,opacity:.82,fill:'none'}));
    if (edge) base.append(svg('path',{d:edge,stroke:'#d5ba7e','stroke-width':.17,opacity:.95,fill:'none'}));
  }

  let cursor=0, selected='', objects=[], timer=null, playing=false, zoom=1, cx=W/2, cy=H/2;
  const clamp = (n,lower,upper) => Math.min(upper,Math.max(lower,n));
  const fmt = tick => {
    const value = tick/data.hz;
    const sec = Math.floor(value%60);
    const fraction = value%1 ? '.'+String(Math.floor(value%1*100)).padStart(2,'0') : '';
    return String(Math.floor(value/60)).padStart(2,'0')+':'+String(sec).padStart(2,'0')+fraction;
  };
  const point = p => p.map(n => Number(n.toFixed(1))).join(', ');
  const symbol = {
    food:'M-.35 0a.35.35 0 1 0 .7 0 .35.35 0 1 0-.7 0 M0-.28l.1-.2',
    wood:'M0-.51 .37.17 .12.17 .12.4H-.12V.17H-.37Z',
    stone:'M-.43.14-.28-.25 .18-.37 .43.05 .25.33H-.24Z',
    gold:'M-.46.24-.28-.23 .22-.33 .47.19 .28.3-.27.33Z',
    cavalry:'M0-.52 .49 0 0 .52-.49 0Z',
    archer:'M-.48.33 0-.51 .48.33 0 .15Z',
    ship:'M-.56-.14H-.04V-.49L.34-.14H.56L.28.29H-.31Z',
    siege:'M-.5-.35H.5V.35H-.5Z',
    worker:'M0-.43 .42-.12 .26.34H-.26L-.42-.12Z'
  };
  function token(u) {
    const nodeType = u.amount!==undefined, fill = nodeType ? resources[u.kind] : color(u.owner);
    const active = selected===u.id, radius = u.size ? u.size*.5 : .44;
    const factor = u.size ? 1 : clamp(Math.max(W,H)/(52*zoom),1,1.65);
    const group = svg('g',{'data-item':u.id,transform:'translate('+u.pos.join(' ')+') scale('+factor+')'});
    const accessible = svg('title');
    accessible.textContent=(u.owner ? title(u.owner)+' · ' : '')+translate(u.kind)+'  ('+point(u.pos)+')';
    group.append(accessible);
    const outline = {fill,stroke:'#132023','stroke-width':.085,'stroke-linejoin':'round'};
    if (u.size) {
      const side = radius-.055;
      group.append(svg('rect',{x:-side,y:-side,width:2*side,height:2*side,rx:.13,...outline,
                              opacity:u.finished ? 1 : .54,'stroke-dasharray':u.finished ? 'none':'.2 .12'}));
      const icon = svg('text',{'font-size':Math.min(1.15, u.size*.58),'font-weight':700,
                               'text-anchor':'middle',y:Math.min(.4,u.size*.2),fill:'#20302e'});
      icon.textContent=u.kind==='castle'?'堡':u.kind==='town_center'?'镇':translate(u.kind).slice(0,1);
      group.append(icon);
    } else {
      const type = nodeType ? u.kind : (u.kind==='villager' ? 'worker' : u.group);
      const path = Object.hasOwn(symbol,type) ? symbol[type] : '';
      group.append(path ? svg('path',{d:path,...outline}) : svg('circle',{r:.405,...outline}));
    }
    if (u.maxHp && u.hp<u.maxHp) {
      const y=-radius-.25, width=Math.max(.9, radius*1.7);
      group.append(svg('rect',{x:-width/2,y,width,height:.135,fill:'#1d2929'}),
                   svg('rect',{x:-width/2,y,width:width*clamp(u.hp/u.maxHp,0,1),height:.135,fill:'#90efa3'}));
    }
    if (active) {
      const r = radius+.22;
      group.append(svg('rect',{x:-r,y:-r,width:r*2,height:r*2,rx:u.size ? .12 : r,
                   stroke:'#fff9d6','stroke-width':.093,fill:'none'}));
    }
    return group;
  }

  function viewport() {
    const w=W/zoom,h=H/zoom;
    cx=clamp(cx,w/2,W-w/2);
    cy=clamp(cy,h/2,H-h/2);
    map.setAttribute('viewBox',[cx-w/2,cy-h/2,w,h].join(' '));
    map.classList.toggle('zoomed',zoom>1);
    $('out').disabled=zoom<=1;
    $('in').disabled=zoom>=6;
    $('fit').textContent=zoom===1?'全图':zoom.toFixed(1)+'×';
  }

  function drawForest(cells) {
    const layer = $('forest');
    layer.replaceChildren();
    if (!cells.length) return;
    const lookup = new Set(cells.map(c => c[2]));
    let fillPath = '', rimPath = '';
    for (const [x, y] of cells) {
      fillPath += 'M'+x+' '+y+'h1v1h-1Z';
      if (y === 0 || !lookup.has((y-1)*W+x)) rimPath += 'M'+x+' '+y+'h1';
      if (y === H-1 || !lookup.has((y+1)*W+x)) rimPath += 'M'+x+' '+(y+1)+'h1';
      if (x === 0 || !lookup.has(y*W+x-1)) rimPath += 'M'+x+' '+y+'v1';
      if (x === W-1 || !lookup.has(y*W+x+1)) rimPath += 'M'+(x+1)+' '+y+'v1';
    }
    layer.append(
      svg('path', {d:fillPath, fill:'url(#canopy)', 'data-layer':'forest'}),
      svg('path', {d:rimPath, stroke:'#8ad488', 'stroke-width':.085, opacity:.68, fill:'none'})
    );
  }

  function draw(view, forest) {
    drawForest(forest);
    $('squares').setAttribute('opacity',$('grid').checked ? 1 : 0);
    $('veil').setAttribute('visibility',$('view').value==='ref' ? 'hidden':'visible');
    $('windows').replaceChildren();
    $('sensors').replaceChildren();
    for (const u of view.units) {
      if (u.sight===undefined) continue;
      const attrs = {cx:u.pos[0],cy:u.pos[1],r:u.sight};
      if ($('view').value!=='ref') $('windows').append(svg('circle',{...attrs,fill:'black'}));
      if ($('sight').checked && selected===u.id) {
        $('sensors').append(svg('circle',{...attrs,fill:'none',stroke:color(u.owner),
          'stroke-width':.065,'stroke-dasharray':'.24 .17',opacity:.92}));
      }
    }
    const sorted = objects.slice().sort((a,b) => {
      const rank=x=>x.id===selected?3:x.amount!==undefined?0:x.size?1:2;
      return rank(a)-rank(b);
    });
    $('pieces').replaceChildren(...sorted.map(token));
  }

  function showDetails(u) {
    const details = $('details');
    details.replaceChildren();
    if (!u) {
      details.append(node('p','当前视角没有可见对象','empty'));
      return;
    }
    let posText = '('+point(u.pos)+')';
    if (heights) {
      const gx = clamp(Math.floor(u.pos[0]),0,W-1), gy = clamp(Math.floor(u.pos[1]),0,H-1);
      posText += ' · 高程 '+heights.grid[gy][gx];
    }
    const location=node('span',posText,'number small');
    if (u.amount!==undefined) {
      details.append(line(node('strong','余量 '+u.amount),location),node('p','资源点 · 当前可见','note'));
      return;
    }
    const hp = node('span',String(u.hp)+(u.maxHp?' / '+u.maxHp:'')+' HP','number');
    details.append(line(badge(u.owner),hp));
    if (u.maxHp) {
      const bar=node('div','','hp'), fill=node('span');
      fill.style.width=(100*clamp(u.hp/u.maxHp,0,1))+'%';
      fill.style.backgroundColor=color(u.owner);
      bar.append(fill);
      details.append(bar);
    }
    let info = u.finished ? (u.order?translate(u.order):'可见接触') : '施工中';
    if (u.crew) info+=' · 驻留 '+u.crew;
    if (u.carrying) info+=' · '+translate(u.cargo)+' '+u.carrying;
    details.append(line(node('span',info,'small'),location));
    if (u.queue?.length) details.append(node('p','排队中 · '+u.queue.map(translate).join(' → '),'note'));
  }

  function showStats(view) {
    const panels=[];
    for (const player of view.stats) {
      const panel=node('div','','player');
      panel.dataset.owner=player.owner;
      const label=badge(player.owner);
      if (player.team!==null) label.append(node('span','队 '+player.team,'small'));
      panel.append(line(label,node('span',
        (['','黑暗时代','封建时代','城堡时代','帝王时代'][player.age] || '时代 '+player.age)+
        '  ·  人口 '+player.pop+(player.cap?' / '+player.cap:''),'small')));
      const stock=node('div','','stock');
      player.stock.forEach((v,i)=>{
        const tile=node('span'), kind=orders[i], icon=node('i',['食','木','金','石'][i]);
        icon.style.color=resources[kind];
        tile.title=translate(kind);
        tile.append(icon,String(v));
        stock.append(tile);
      });
      const roster=Object.create(null);
      for (const u of view.units) {
        if (u.owner===player.owner && !u.size) roster[u.kind]=(roster[u.kind]||0)+1;
      }
      if (data.mode!=='arena' || player.stock.some(n=>n)) panel.append(stock);
      if (count(roster)) panel.append(node('p','在场 · '+tally(roster),'note roster'));
      const counters=node('div','','counters');
      for(const [label,field] of [['训练','trained'],['排队','pending'],['损失','lost']]) {
        const block=node('div',label);
        block.dataset.metric=field;
        block.append(node('b',count(player[field])));
        block.title=tally(player[field])||'无';
        counters.append(block);
      }
      panel.append(counters);
      if (count(player.pending)) panel.append(node('p','队列 · '+tally(player.pending),'note'));
      if (count(player.lost)) panel.append(node('p','损失 · '+tally(player.lost),'note'));
      if (player.techs.length) panel.append(node('p','科技 · '+player.techs.map(translate).join('、'),'note'));
      panels.push(panel);
    }
    $('stats').replaceChildren(...panels);
  }

  function timeline(tick) {
    const id=$('view').value, ref=id==='ref', rail=$('markers');
    // Exact event frames belong to the referee. Do not reveal their timing in a seat.
    frames=data.frames.filter(f=>Object.hasOwn(f.views,id));
    cursor=0;
    while (cursor+1<frames.length && frames[cursor+1].tick<=tick) cursor++;
    chapters=[];
    activeChapter=-2;
    rail.replaceChildren();
    rail.scrollLeft=0;
    $('eventNote').textContent='';
    if (ref && data.markers?.length) {
      const indexes=new Map(frames.map((f,i)=>[f.tick,i]));
      for (const mark of data.markers) {
        const button=node('button'), index=indexes.get(mark.tick);
        button.append(node('span',fmt(mark.tick)),mark.label);
        button.onclick=()=>{ if ($('view').value==='ref') jump(index); };
        rail.append(button);
        chapters.push({index,button,note:mark.note||mark.label});
      }
    }
    $('events').hidden=!chapters.length;
    $('time').max=frames.length-1;
    $('time').disabled=$('play').disabled=frames.length===1;
    $('duration').textContent=fmt(frames[frames.length-1].tick);
    const stride=data.interval*data.every;
    const extra=ref && frames.some((f,i)=>i>0 && i<frames.length-1 &&
      f.tick-frames[i-1].tick!==stride*data.hz);
    $('source').textContent=data.hz+' Hz · '+stride+' s / 帧'+(extra?' + 关键帧':'')+' · '+data.rules.slice(0,10);
  }

  function syncChapters() {
    let index=-1;
    while (index+1<chapters.length && chapters[index+1].index<=cursor) index++;
    $('older').disabled=index<0 || (index===0 && chapters[index].index===cursor);
    $('newer').disabled=index+1>=chapters.length;
    if (index===activeChapter) return;
    if (activeChapter>=0) chapters[activeChapter].button.removeAttribute('aria-current');
    activeChapter=index;
    if (index<0) {
      $('eventNote').textContent=chapters.length?'选择事件，暂停并跳到对应时刻。':'';
      return;
    }
    const {button,note}=chapters[index], rail=$('markers');
    button.setAttribute('aria-current','step');
    $('eventNote').textContent=note;
    const bounds=rail.getBoundingClientRect(), target=button.getBoundingClientRect();
    if (target.left<bounds.left || target.right>bounds.right) {
      rail.scrollLeft+=target.left-bounds.left-(bounds.width-target.width)/2;
    }
  }

  function update() {
    const frame=frames[cursor], view=frame.views[$('view').value];
    objects=[...view.units,...view.nodes];
    const unit=objects.find(u=>u.id===selected) || objects[0];
    selected=unit?.id||'';
    const entries=objects.map(u=>{
      const titleText = (u.owner ? title(u.owner)+' · ' : '资源 · ')+translate(u.kind);
      return new Option(titleText+'  ('+point(u.pos)+')',u.id);
    });
    $('entity').replaceChildren(...entries);
    $('entity').disabled=!objects.length;
    $('entity').value=selected;
    $('time').value=cursor;
    $('time').setAttribute('aria-valuetext',fmt(frame.tick));
    $('clock').value=fmt(frame.tick);
    $('prev').disabled=cursor===0;
    $('next').disabled=cursor===frames.length-1;
    $('index').textContent='采样 '+(cursor+1)+' / '+frames.length;
    $('counts').replaceChildren();
    for (const [key,n] of [['部队',view.units.filter(u=>!u.size).length],
                           ['建筑',view.units.filter(u=>u.size).length],['资源点',view.nodes.length]]) {
      const label=node('span');
      label.append(node('b',n),key);
      $('counts').append(label);
    }
    const ref=$('view').value==='ref';
    const forest=forestCells(view);
    $('scope').textContent=ref?'全场 · 累计':'仅本席 · 累计';
    const owners=new Set(view.stats.map(x=>x.owner));
    for(const u of view.units) owners.add(u.owner);
    const mapLegend=[];
    if (features.heights) {
      mapLegend.push(swatch('elevation','地势 0–'+heights.peak,
        '地势分层：0（平地）至 '+heights.peak+'（高地）',elevationGradient(heights.peak)));
    }
    if (features.shallow) {
      mapLegend.push(swatch('shallow','浅滩','浅滩（=）：陆海单位均可通行，不可建造'));
    }
    if (features.cliff) {
      mapLegend.push(swatch('cliff','悬崖','悬崖（#）：不可通行障碍'));
    }
    if (forest.length) {
      mapLegend.push(swatch('forest','树木阻挡 '+forest.length,
        ref ? '当前帧动态树木阻挡格（共 '+forest.length+' 格）'
            : '本席已知树木阻挡记忆格（共 '+forest.length+' 格，视野外为暗色）'));
    }
    const end=cursor===frames.length-1 ? ({timeout:'达到时限',win:'胜负已定',draw:'平局',sample:'采样结束'}[ref?data.stop:'sample']||'已结束') : '';
    const key=node('span',(end ? end+' · ' : '')+(ref?'全场信息':'仅当前可见'),'key');
    $('legend').replaceChildren(...[...owners].map(badge),...mapLegend,key);
    $('hint').textContent=zoom===1?'点选单位或资源':'拖动平移 · 全图复位';
    viewport();
    draw(view,forest);
    showDetails(unit);
    showStats(view);
    syncChapters();
  }

  function pause() {
    clearTimeout(timer);
    playing=false;
    $('play').setAttribute('aria-label','播放');
    $('playIcon').setAttribute('d','M5 3 17 10 5 17Z');
  }
  function jump(n) {
    pause();
    cursor=clamp(n,0,frames.length-1);
    update();
  }
  function schedule() {
    clearTimeout(timer);
    if (!playing || cursor===frames.length-1) return pause();
    const span=frames[cursor+1].tick-frames[cursor].tick;
    timer=setTimeout(()=>{
      cursor++;
      update();
      schedule();
    },Math.max(20,1000*span/data.hz/Number($('speed').value)));
  }
  function toggle() {
    if (playing) return pause();
    if (cursor===frames.length-1) jump(0);
    if (frames.length===1) return;
    playing=true;
    $('play').setAttribute('aria-label','暂停');
    $('playIcon').setAttribute('d','M4 3H8V17H4Z M12 3H16V17H12Z');
    schedule();
  }
  function focus(id) {
    selected=id;
    if (zoom>1) {
      const obj=objects.find(u=>u.id===id);
      if (obj) [cx,cy]=obj.pos;
    }
    update();
  }
  function setZoom(z) {
    zoom=clamp(z,1,6);
    focus(selected);
  }
  function localPoint(e) {
    const p=map.createSVGPoint();
    p.x=e.clientX;
    p.y=e.clientY;
    return p.matrixTransform(map.getScreenCTM().inverse());
  }

  let drag=null;
  map.addEventListener('pointerdown',e=>{
    const start=localPoint(e);
    drag={id:e.pointerId,start,original:e.target.closest('[data-item]')?.dataset.item,moved:false};
    map.setPointerCapture(e.pointerId);
  });
  map.addEventListener('pointermove',e=>{
    if (!drag || drag.id!==e.pointerId || zoom===1) return;
    const now=localPoint(e);
    if (!drag.moved && Math.hypot(drag.start.x-now.x,drag.start.y-now.y)<.15) return;
    drag.moved=true;
    map.classList.add('dragging');
    cx+=drag.start.x-now.x;
    cy+=drag.start.y-now.y;
    viewport();
  });
  map.addEventListener('pointerup',e=>{
    if (!drag || drag.id!==e.pointerId) return;
    if (!drag.moved && drag.original) focus(drag.original);
    drag=null;
    map.classList.remove('dragging');
  });
  map.addEventListener('pointercancel',()=>{drag=null;map.classList.remove('dragging')});
  $('in').onclick=()=>setZoom(zoom*1.5);
  $('out').onclick=()=>setZoom(zoom/1.5);
  $('fit').onclick=()=>setZoom(1);
  $('entity').onchange=e=>focus(e.target.value);
  $('view').onchange=()=>{
    pause();
    drag=null;
    map.classList.remove('dragging');
    selected='';
    zoom=1;
    cx=W/2;cy=H/2;
    $('stats').scrollTop=0;
    $('legend').scrollLeft=0;
    timeline(frames[cursor].tick);
    update();
  };
  $('time').oninput=e=>jump(Number(e.target.value));
  $('prev').onclick=()=>jump(cursor-1);
  $('next').onclick=()=>jump(cursor+1);
  $('older').onclick=()=>{
    const last=chapters[activeChapter];
    const target=last?.index===cursor ? chapters[activeChapter-1] : last;
    if (target) jump(target.index);
  };
  $('newer').onclick=()=>{
    const target=chapters[activeChapter+1];
    if (target) jump(target.index);
  };
  $('play').onclick=toggle;
  $('speed').onchange=schedule;
  $('grid').onchange=update;
  $('sight').onchange=update;
  document.addEventListener('keydown',e=>{
    if (e.target.closest('input, button, select') || e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.key==='ArrowLeft') jump(cursor-1);
    else if (e.key==='ArrowRight') jump(cursor+1);
    else if (e.key===' ') toggle();
    else return;
    e.preventDefault();
  });

  const views=Object.keys(frames[0].views);
  if (views.includes('ref')) $('view').add(new Option('裁判视角','ref'));
  for(const id of views) if(id!=='ref') $('view').add(new Option(title(id),id));
  $('view').disabled=views.length===1;
  $('mode').textContent={match:'常规对局',scenario:'自定场景',arena:'竞技场'}[data.mode];
  $('terrain').textContent=W+' × '+H;
  $('notice').textContent='离线模拟 · 未经实机校准 · '+(views.includes('ref')?'文件含裁判信息':'文件仅含指定席位视图');
  terrain();
  timeline(frames[0].tick);
  update();
})();
