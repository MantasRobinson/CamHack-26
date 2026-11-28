/* Standalone OoS-8 ALU tile. No I/O and no operand arithmetic.
 * mount(el, {compact?: boolean}) returns an instance with onMessage,
 * setNumberLine and destroy. Global methods broadcast to mounted instances.
 */
(() => {
  'use strict';
  const instances = new Set();
  let numberLine = null;
  const finite = n => typeof n === 'number' && Number.isFinite(n);
  const format = (n, digits = 0) => finite(n) ? n.toFixed(digits) : '—';
  const hex = n => n.toString(16).toUpperCase().padStart(2, '0');
  const css = `
    :host{display:block;min-width:0;color:#dce5ed;font:12px ui-monospace,SFMono-Regular,Consolas,monospace;color-scheme:dark}
    *{box-sizing:border-box}.tile{background:#0d1117;border:1px solid #293542;border-radius:7px;padding:18px;overflow:hidden;container-type:inline-size}
    .head{display:flex;align-items:center;justify-content:space-between;gap:12px}h2{font-size:15px;margin:0;letter-spacing:.5px}
    .status{color:#91a0af;font-size:11px;text-align:right}.status.busy,.amber{color:#e3b341}.status.error{color:#ff827c}.status.done{color:#72d689}
    .clocks{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-top:16px}.clock:last-child{text-align:right}
    .clock b{font-size:22px;font-weight:500;letter-spacing:2px}.clock small{display:block;color:#91a0af;font-size:10px;margin-top:4px}.offset{color:#b1bdca;margin-left:10px;font-size:11px}
    svg{display:block;width:100%;height:auto;max-height:280px}svg text{font-family:inherit}.metrics{display:flex;gap:12px 26px;align-items:flex-start;flex-wrap:wrap;border-top:1px solid #293542;padding-top:13px}
    .metric small{display:block;color:#91a0af;font-size:10px;margin-bottom:5px;letter-spacing:1px}.metric b{font-size:21px;color:#8edba1;font-weight:500}.exact{display:block;margin-top:5px;color:#b6c4d1;font-size:11px}
    .inset{flex:1;min-width:230px}.inset svg{height:75px;max-height:none}.detail{margin-top:9px;font-size:11px;color:#91a0af;line-height:1.65;overflow-wrap:anywhere}
    .leg.busy{stroke:#e3b341;stroke-dasharray:12 9;animation:alu-travel 1s linear infinite}.badge{display:inline-block;padding:3px 6px;border:1px solid currentColor;border-radius:3px;margin-left:7px}
    .notice{color:#91a0af;text-align:center;padding:55px 12px}.boundary{stroke:#91a0af;stroke-dasharray:4 5}.reading{fill:#58c9df}.compact .tile{padding:10px;height:100%}.compact .clocks{margin-top:7px}.compact .clock b{font-size:16px}.compact .clock small{font-size:9px}.compact h2{font-size:12px}.compact .metrics{padding-top:6px;gap:10px}.compact .metric b{font-size:16px}.compact .inset svg{height:51px}.compact .detail{margin-top:3px;font-size:10px;line-height:1.3}.compact .schematic{height:110px}.compact .exact{font-size:10px}.compact .metric small{font-size:9px}
    @keyframes alu-travel{to{stroke-dashoffset:-42}}@media(prefers-reduced-motion:reduce){.leg.busy{animation:none}}
    @media(max-width:550px){.tile{padding:12px}.clock b{font-size:17px}.offset{display:block;margin:3px 0 0}.metrics{gap:14px}.inset{min-width:200px}.head{align-items:flex-start}h2{font-size:13px}.status{font-size:10px}}
    @container(max-width:550px){.head{flex-direction:column;align-items:flex-start;gap:6px}.status{text-align:left;line-height:1.8;max-width:100%;overflow-wrap:anywhere}.clock b{font-size:17px}.offset{display:block;margin:3px 0 0}h2{font-size:13px}.inset{min-width:200px}}
  `;
  function mount(el, options = {}) {
    if (!(el instanceof Element)) throw new TypeError('AluTile.mount needs an element');
    const root = el.shadowRoot || el.attachShadow({mode: 'open'});
    if (el.__aluTile) el.__aluTile.destroy();
    root.replaceChildren();
    const style = document.createElement('style'); style.textContent = css; root.append(style);
    const wrap = document.createElement('div'); wrap.className = options.compact ? 'compact' : '';
    wrap.innerHTML = `<section class="tile"><div class="head"><h2>Eyre Highway number line</h2><span class="status" role="status">AWAITING OPERATION</span></div><div class="clocks"><div class="clock"><b class="west-time"></b><span class="offset west-offset"></span><small class="west-zone"></small></div><div class="clock"><b class="east-time"></b><span class="offset east-offset"></span><small class="east-zone"></small></div></div><div class="road"></div><div class="metrics"></div><div class="detail"></div></section>`;
    root.append(wrap);
    const q = selector => wrap.querySelector(selector);
    let line = numberLine, frame = null, phase = 'idle', fault = null, lastGap = '';
    const node = (tag, text, className) => {
      const n = document.createElement(tag); if (text !== undefined) n.textContent = text;
      if (className) n.className = className; return n;
    };
    function svgNode(tag, attrs = {}, text) {
      const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [key, value] of Object.entries(attrs)) n.setAttribute(key, value);
      if (text !== undefined) n.textContent = text; return n;
    }
    function clock(zone, now) {
      try {
        const parts = new Intl.DateTimeFormat('en-GB', {timeZone:zone, hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23', timeZoneName:'longOffset'}).formatToParts(now);
        const get = name => parts.find(p => p.type === name)?.value || '';
        const offset = get('timeZoneName').replace('GMT', 'UTC');
        const match = offset.match(/UTC([+−-])(\d{2}):(\d{2})/);
        const minutes = match ? (Number(match[2]) * 60 + Number(match[3])) * (match[1] === '+' ? 1 : -1) : 0;
        return {time:`${get('hour')}:${get('minute')}:${get('second')}`, offset, minutes};
      } catch { return {time:'—', offset:'Invalid time zone', minutes:null}; }
    }
    function tick() {
      const now = new Date(), zones = line?.time_zones || {W:'Australia/Eucla', E:'Australia/Adelaide'};
      const west = clock(zones.W, now), east = clock(zones.E, now);
      for (const [side, reading, zone] of [['west',west,zones.W], ['east',east,zones.E]]) {
        q('.'+side+'-time').textContent = reading.time;
        q('.'+side+'-offset').textContent = reading.offset;
        q('.'+side+'-zone').textContent = (side === 'west' ? 'W / ' : 'E / ') + zone;
      }
      let gap = 'CLOCK BOUNDARY';
      if (west.minutes !== null && east.minutes !== null) {
        const delta = east.minutes - west.minutes, absolute = Math.abs(delta);
        gap = (delta >= 0 ? '+' : '−') + Math.floor(absolute / 60) + ' h ' + (absolute % 60) + ' min';
      }
      if (gap !== lastGap) { lastGap = gap; drawRoad(); }
    }
    function endpoints() {
      if (!frame) return null;
      if (frame.alu?.origin && frame.alu?.destination) return [frame.alu.origin, frame.alu.destination];
      if (!/^0x[\da-f]{2}$/i.test(frame.data || '') || !/^0x[\da-f]{2}$/i.test(frame.data_b || '')) return null;
      return [{side:frame.op === 'ADD' ? 'W' : 'E', index:parseInt(frame.data,16)}, {side:'E',index:parseInt(frame.data_b,16)}];
    }
    function drawRoad() {
      const box = q('.road'); box.replaceChildren();
      const validPoint = p => Array.isArray(p) && p.length >= 2 && finite(p[0]) && finite(p[1]);
      if (!line || !validPoint(line.p0) || !Array.isArray(line.W) || !Array.isArray(line.E) || line.W.length < 256 || line.E.length < 256 || ![...line.W,...line.E].every(validPoint)) {
        box.append(node('div','Number line unavailable · waiting for calibration coordinates','notice')); return;
      }
      const coords = [...line.W.slice(1).reverse(), line.p0, ...line.E.slice(1)];
      const cosine = Math.cos(line.p0[0] * Math.PI / 180);
      const raw = coords.map(p => [p[1] * cosine, -p[0]]);
      const xs = raw.map(p=>p[0]), ys = raw.map(p=>p[1]);
      const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
      const scale = Math.min(920 / (maxX-minX || 1), 75 / (maxY-minY || 1));
      const project = p => [500 + (p[1]*cosine-(minX+maxX)/2)*scale, 124 + (-p[0]-(minY+maxY)/2)*scale];
      const points = coords.map(project), zero = project(line.p0);
      const width=el.getBoundingClientRect().width;
      const textScale=!options.compact && width>0 && width<800 ? Math.min(2,800/width) : 1;
      const axisX = endpoint => endpoint.index === 0 ? zero[0] : endpoint.side === 'W' ? zero[0] - endpoint.index/255*(zero[0]-40) : zero[0] + endpoint.index/255*(960-zero[0]);
      const svg = svgNode('svg',{viewBox:'0 0 1000 270',class:'schematic',role:'img','aria-label':'Road and number axis west and east of '+line.p0_name+'. Clock jump '+lastGap});
      const add = (tag,attrs,text) => { const n=svgNode(tag,attrs,text); svg.append(n); return n; };
      add('rect',{x:30,y:64,width:Math.max(0,zero[0]-30),height:110,rx:5,fill:'#193329',opacity:.55});
      add('rect',{x:zero[0],y:64,width:Math.max(0,970-zero[0]),height:110,rx:5,fill:'#263044',opacity:.65});
      add('text',{x:42,y:53,fill:'#91a0af','font-size':12},'WEST / W');
      add('text',{x:958,y:53,fill:'#91a0af','font-size':12,'text-anchor':'end'},'E / EAST');
      add('line',{x1:zero[0],x2:zero[0],y1:30,y2:239,class:'boundary'});
      add('text',{x:zero[0],y:16,fill:'#e3b341','font-size':13,'text-anchor':'middle'},lastGap);
      add('text',{x:zero[0],y:38,fill:'#91a0af','font-size':10,'text-anchor':'middle'},'CLOCK BOUNDARY');
      if(frame?.alu?.tz_warning) {
        const badgeWidth=174*textScale,badgeX=Math.max(40,Math.min(960-badgeWidth,zero[0]+14));
        add('rect',{x:badgeX,y:68,width:badgeWidth,height:30,rx:3,fill:'#302710',stroke:'#e3b341',class:'tz-warning'});
        add('text',{x:badgeX+badgeWidth/2,y:87,fill:'#e3b341','font-size':11,'text-anchor':'middle',class:'tz-warning'},'CLOCK DOMAIN CROSSING');
      }
      add('polyline',{points:points.map(p=>p.join(',')).join(' '),fill:'none',stroke:'#536575','stroke-width':5,'stroke-linejoin':'round','stroke-linecap':'round'});
      add('line',{x1:40,x2:960,y1:220,y2:220,stroke:'#536575','stroke-width':2});
      for (const side of ['W','E']) {
        for (let i=16;i<256;i+=16) {
          const x = axisX({side,index:i});
          add('line',{x1:x,x2:x,y1:216,y2:225,stroke:'#617487'});
          add('text',{x,y:side==='W'?245:260,fill:'#91a0af','font-size':10,'text-anchor':'middle'},hex(i));
        }
        const x=axisX({side,index:255});
        add('text',{x,y:201,fill:'#b8c9d6','font-size':12,'text-anchor':side==='W'?'start':'end'},side+'FF');
      }
      add('text',{x:zero[0],y:257,fill:'#dce5ed','font-size':13,'text-anchor':'middle'},'0');
      const ends = endpoints();
      if (ends && ends.every(e => ['W','E'].includes(e.side) && Number.isInteger(e.index) && e.index>=0 && e.index<=255)) {
        const [origin,destination]=ends;
        const order = e => e.side==='W' ? 255-e.index : 255+e.index;
        const from=order(origin),to=order(destination);
        const legPoints=points.slice(Math.min(from,to),Math.max(from,to)+1);
        if(from>to)legPoints.reverse();
        const color=phase==='error'?'#da3633':phase==='busy'?'#e3b341':'#2ea043';
        add('polyline',{points:legPoints.map(p=>p.join(',')).join(' '),fill:'none',stroke:color,'stroke-width':7,'stroke-linecap':'round',class:'leg '+phase});
        add('line',{x1:axisX(origin),x2:axisX(destination),y1:220,y2:220,stroke:color,'stroke-width':5,class:'leg '+phase});
        for (const [e,label,color,dy] of [[origin,'FROM','#58c9df',-21],[destination,'TO','#e3b341',26]]) {
          const position=project(line[e.side][e.index]);
          add('circle',{cx:position[0],cy:position[1],r:6,fill:color,stroke:'#0d1117','stroke-width':2});
          add('text',{x:Math.max(85,Math.min(915,position[0])),y:position[1]+dy,fill:color,'font-size':12,'text-anchor':'middle'},label+' '+e.side+hex(e.index));
          add('circle',{cx:axisX(e),cy:220,r:5,fill:color});
        }
      }
      add('circle',{cx:zero[0],cy:zero[1],r:4,fill:'#dce5ed'});
      add('text',{x:zero[0],y:186,fill:'#dce5ed','font-size':12,'text-anchor':'middle'},'P0 / '+(line.p0_name || 'Border Village'));
      if (textScale!==1) {
        for (const text of svg.querySelectorAll('text')) {
          text.setAttribute('font-size',Number(text.getAttribute('font-size'))*textScale);
        }
      }
      // Compress geometry rather than scaling the whole diagram and its labels
      // into an unreadable miniature in the short motherboard viewport.
      if (options.compact) {
        svg.setAttribute('viewBox','0 0 1000 140');
        svg.setAttribute('preserveAspectRatio','none');
        for (const child of svg.children) {
          for (const attr of ['y','y1','y2','cy']) {
            if(child.hasAttribute(attr)) child.setAttribute(attr,Number(child.getAttribute(attr))*.47+6);
          }
          if(child.hasAttribute('height')) child.setAttribute('height',Number(child.getAttribute('height'))*.47);
          if(child.hasAttribute('points')) child.setAttribute('points',child.getAttribute('points').split(' ').map(pair=>{
            const [x,y]=pair.split(',').map(Number);return x+','+(y*.47+6);
          }).join(' '));
        }
      }
      box.append(svg);
    }
    function render() {
      const status=q('.status'); status.className='status '+phase; status.replaceChildren();
      status.append(document.createTextNode(fault ? fault.code+': '+fault.message : phase==='busy' ? 'ROUTE BEING COMPUTED…' : frame ? frame.op+' / CYCLE '+frame.cycle_id : 'AWAITING OPERATION'));
      const detail=frame?.alu;
      if(detail?.stale_suspected)status.append(node('span','STALE?','badge amber'));
      if(detail?.stale_retries || detail?.desync_retries)status.append(node('span','RETRIES '+(detail.stale_retries||0)+' / '+(detail.desync_retries||0),'badge amber'));
      if(frame?.replay)status.append(node('span','REPLAY','badge'));
      const metrics=q('.metrics');metrics.replaceChildren();q('.detail').replaceChildren();
      if(detail && phase !== 'error') {
        const metric=(label,value)=>{const n=node('div',undefined,'metric');n.append(node('small',label),node('b',value));metrics.append(n);return n;};
        const distance=metric('MEASURED / A',finite(detail.distance_m_a)?format(detail.distance_m_a/1000,2)+' km':'—');
        distance.append(node('span',format(detail.distance_m_a,2)+' m'+(detail.displayed_text?' · Maps “'+detail.displayed_text+'”':''),'exact'));
        if(finite(detail.distance_m_b))distance.append(node('span','B '+format(detail.distance_m_b,2)+' m','exact'));
        metric('DECODED UNITS',format(detail.units));
        const inset=node('div',undefined,'inset');
        const unit_m=line?.unit_m;
        if(finite(unit_m) && unit_m>0 && finite(detail.residual_m)) {
          const svg=svgNode('svg',{viewBox:'0 0 300 75',role:'img','aria-label':'Endpoint acceptance band ±0.3 unit. Residual '+format(detail.residual_m,2)+' metres.'});
          const offset=detail.residual_m/unit_m,position=Math.max(20,Math.min(280,150+offset*130));
          svg.append(svgNode('text',{x:150,y:12,fill:'#91a0af','text-anchor':'middle','font-size':10},'ENDPOINT ZOOM / ±0.3 UNIT'));
          svg.append(svgNode('rect',{x:111,y:23,width:78,height:24,fill:'#2ea043',opacity:.25,rx:3}));
          svg.append(svgNode('line',{x1:20,x2:280,y1:35,y2:35,stroke:'#617487'}));
          svg.append(svgNode('line',{x1:150,x2:150,y1:19,y2:50,stroke:'#91a0af','stroke-dasharray':'3 3'}));
          svg.append(svgNode('circle',{cx:position,cy:35,r:5,fill:Math.abs(offset)<=.3?'#58c9df':'#da3633'}));
          svg.append(svgNode('text',{x:150,y:66,fill:'#b6c4d1','text-anchor':'middle','font-size':11},'RES '+format(detail.residual_m,2)+' m'+(Math.abs(offset)>1?' / OFF SCALE':'')));
          inset.append(svg);
        } else inset.append(node('span','Acceptance inset waiting for calibrated unit size','detail'));
        metrics.append(inset);
        if(frame.op==='SUB' || frame.op==='CMP') {
          const heading=detail.heading_text || 'No directional maneuver';
          const west=/\bwest\b/i.test(heading),east=/\beast\b/i.test(heading);
          q('.detail').append(node('div',heading+' · '+(west?'← west: A > B':east?'→ east: A < B':detail.units===0?'A = B':'Direction unavailable')));
        }
        q('.detail').append(node('div',(detail.roads || []).join(' → ')+(detail.backend?' · '+detail.backend.toUpperCase():'')+(frame.sync_mode?' / '+frame.sync_mode:'')));
      } else metrics.append(node('span',phase==='busy'?'Maps is measuring the route. Waiting for a distance reading.':phase==='error'?'No valid reading for this operation.':'Select operands and execute a route.','detail'));
      drawRoad();
    }
    const instance={
      onMessage(msg) {
        if(msg?.type==='alu_start'){frame=msg.data;phase='busy';fault=null;render();}
        else if(msg?.type==='alu_done'){frame=msg.data;fault=frame.error;phase=fault?'error':'done';render();}
        else if(msg?.type==='error'){fault=msg.data;phase='error';render();}
      },
      setNumberLine(data){line=data;tick();render();},
      destroy(){clearInterval(timer);observer?.disconnect();instances.delete(instance);if(el.__aluTile===instance){delete el.__aluTile;root.replaceChildren();}}
    };
    const timer=setInterval(tick,1000);
    let previousWidth=el.getBoundingClientRect().width;
    const observer=typeof ResizeObserver==='function'?new ResizeObserver(entries=>{
      const width=entries[0].contentRect.width;
      if(width!==previousWidth){previousWidth=width;drawRoad();}
    }):null;
    observer?.observe(el);
    el.__aluTile=instance;instances.add(instance);tick();render();return instance;
  }
  window.AluTile={mount,onMessage(msg){for(const tile of instances)tile.onMessage(msg);},setNumberLine(data){numberLine=data;for(const tile of instances)tile.setNumberLine(data);}};
})();
