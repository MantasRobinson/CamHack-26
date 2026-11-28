/* Browser integration checks. Requires playwright-core on NODE_PATH and local Chrome.
 * Run: node components/control_calendar/src/control_calendar/static/dashboard-check.cjs
 * No CU backend, ALU, Google account, or network access is required.
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const browserPath = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const origin = 'http://127.0.0.1:18973';
async function observe(page) {
  await page.evaluate(() => {
    window.captured = [];
    window.jzColumns = [];
    new MutationObserver(records => {
      for (const r of records) for (const n of r.addedNodes) {
        if (n.classList?.contains('event-line')) {
          const message = JSON.parse(n.lastChild.textContent);
          window.captured.push(message);
          if (message.type === 'decode' && message.data.mnemonic === 'JZ') {
            window.jzColumns.push({column: message.data.column, selected: document.querySelector('.cell.selected')?.dataset.col});
          }
        }
      }
    }).observe(document.getElementById('events'), {childList: true});
  });
}
async function main() {
  const browser = await chromium.launch({executablePath: browserPath, headless: true});
  const errors = [];
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
    await context.addInitScript(() => {let seed=93821;Math.random=()=>{seed=(seed*16807)%2147483647;return (seed-1)/2147483646;};});
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => {if (m.type() === 'error') errors.push(m.text());});
    const unexpected = [];
    await page.route('**/*', route => {
      if (route.request().isNavigationRequest()) return route.fulfill({contentType: 'text/html', body: html});
      unexpected.push(route.request().url());
      return route.abort();
    });
    page.on('websocket', ws => unexpected.push(ws.url()));
    await page.clock.install();
    await page.goto(origin + '/?mock=1');
    await observe(page);
    assert.equal(await page.locator('.cell').count(), 64);
    assert.equal(await page.locator('.reg-row').count(), 7);
    // Keep a real decoder-shaped fixture for the live transport checks below.
    const decoder = await page.evaluate(() => ({rom_week_start: '2001-01-01',
      rows: [...document.querySelectorAll('#decoder-body tr')].map(tr => ({opcode: tr.querySelector('.opcode').textContent, mnemonic: tr.querySelector('th').lastChild.textContent, slot: tr.querySelector('.slot').textContent})),
      columns: [{day:'2001-01-01',Z:false,N:false},{day:'2001-01-02',Z:true,N:false},{day:'2001-01-03',Z:false,N:true},{day:'2001-01-04',Z:true,N:true}],
      cells: [...document.querySelectorAll('.cell')].map(n => ({opcode:'0x'+n.dataset.opcode, col:Number(n.dataset.col),title:n.textContent,microcode:n.title.split('\n').slice(1),color:'9'}))
    }));
    for (let i = 0; i < 10; i++) {
      await page.clock.runFor(60000);
      if ((await page.locator('#state-badge').textContent()) === 'HALTED') break;
    }
    assert.equal(await page.locator('#state-badge').textContent(), 'HALTED', 'mock reaches HLT');
    assert.deepEqual(await page.locator('.tape-value').evaluateAll(ns => ns.map(n => n.firstChild.textContent)), ['0x00','0x01','0x01','0x02','0x03']);
    assert.deepEqual(await page.locator('.tape-value small').allTextContents(), ['0','1','1','2','3']);
    assert.equal(await page.locator('#retired').textContent(), '39');
    const jumps = await page.evaluate(() => window.jzColumns);
    assert.equal(jumps.length, 5);
    assert.deepEqual(jumps.map(j => j.selected), ['0','0','0','0','1']);
    assert.deepEqual(jumps.map(j => j.column.Z), [false,false,false,false,true]);
    assert.ok(Number(await page.locator('#dropped').textContent()) > 0, 'SYNC drops busy ticks');
    const timing = await page.locator('.trace-bar').evaluateAll(ns => ns.every(n => Math.abs(parseFloat(n.style.width) - Number(n.title.match(/\/ ([\d,]+) ms/)[1].replaceAll(',','')) * .032) < 1));
    assert.ok(timing, 'bar widths preserve duration');
    assert.ok(await page.locator('#events .event-line').count() <= 600);
    const increments=await page.evaluate(()=>window.captured.filter(m=>m.type==='micro'&&m.data.op==='PC_INC'&&m.data.status==='done').map(m=>m.data));
    assert.equal(increments.length,33);
    assert.ok(increments.every(m=>m.latency_ms>=200&&m.latency_ms<=600&&/^2001-\d\d-\d\d$/.test(m.occurrence_date)&&m.detail.includes('Calendar')&&!m.detail.includes('Maps')),'mock increments use Calendar at 200–600 ms');
    assert.equal(await page.locator('#pc-source').textContent(),'MOCK');
    assert.equal(await page.locator('#pc-history li').count(),8);
    assert.equal(await page.locator('#pc-latest').textContent(),'occurrence 2001-02-10 -> PC 0x09');
    if (process.env.CU_SCREENSHOTS) await page.screenshot({path:path.join(__dirname,'.qa-full.png'),fullPage:true});
    await page.locator('#reset').click();
    assert.equal(await page.locator('#retired').textContent(), '0');
    assert.equal(await page.locator('.trace-bar').count(), 0);
    assert.equal(await page.locator('.tape-value').count(), 0);
    assert.equal(await page.locator('#pc-history li').count(),0);
    await page.locator('#sync-mode').selectOption('ASYNC');
    await page.locator('#run').click();
    await page.clock.runFor(110000);
    assert.ok(Number(await page.locator('#hazards').textContent()) > 0, 'ASYNC reports hazards');
    assert.ok(await page.locator('.trace-bar.hazard').count() > 1);
    assert.ok(await page.locator('.trace-bar[data-lane="1"]').count() > 0, 'overlaps stack into lanes');
    assert.deepEqual(unexpected, [], 'mock never opens a network connection');
    await page.setViewportSize({width:1280,height:1000});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth<=1280), 'full layout fits 1280 px');
    console.log('PASS: offline fib_short, all JZ selections, duration bars, SYNC drops, ASYNC overlap lanes, reset');

    await page.setViewportSize({width:1440,height:360});
    await page.goto(origin + '/?mock=1&compact=1');
    await page.clock.runFor(1500);
    const bounds = await page.evaluate(() => ({w:document.documentElement.scrollWidth,h:document.documentElement.scrollHeight,rect:document.querySelector('.workspace').getBoundingClientRect().toJSON()}));
    assert.ok(bounds.w <= 1440 && bounds.h <= 360, JSON.stringify(bounds));
    assert.equal(await page.locator('.cell').count(), 64);
    assert.ok(await page.locator('.cell').last().isVisible());
    assert.equal(await page.locator('.lower').isVisible(), false);
    if (process.env.CU_SCREENSHOTS) await page.screenshot({path:path.join(__dirname,'.qa-compact.png')});
    assert.deepEqual(unexpected, []);
    console.log('PASS: compact layout fits 1440 × 360, all 64 cells visible');

    const live = await context.newPage();
    live.on('pageerror', e => errors.push(e.message));
    const transportErrors=[];
    live.on('console', m => {if(m.type()==='error') {
      if(m.text()==='Failed to load resource: the server responded with a status of 503 (Service Unavailable)') transportErrors.push(m.text());
      else errors.push(m.text());
    }});
    await live.clock.install();
    const health = {component:'GCAL_CU',state:'idle',sync_mode:'SYNC',clock:'manual',calendar:'fake',pc_incrementer:'calendar',subsystems:{alu:'live',memory:'mock',disk:'down',input:'mock',output:'mock'}};
    const state = {pc:'0x00',regs:{R0:'0x80',R1:'0xFF',R2:'0x05',R3:'0x01'},sp:'0x00',acc:null,flags:{Z:false,N:false,C:false,IRQ:true},ram:Array(32).fill('0x00'),program:'fib_short',retired:0,dropped_ticks:0,hazards:0,outputs:[],halted:false};
    const counts = {}, controls = [];
    await live.route('**/*', async route => {
      const req=route.request(), url = new URL(req.url());
      if (req.isNavigationRequest()) return route.fulfill({contentType:'text/html',body:html});
      counts[url.pathname]=(counts[url.pathname]||0)+1;
      let body;
      if(url.pathname==='/health') body=health;
      else if(url.pathname==='/state') body=state;
      else if(url.pathname==='/decoder') body=decoder;
      else if(url.pathname==='/programs') body=['fib','fib_short'];
      else if(url.pathname==='/control') {const payload=req.postDataJSON();controls.push(payload);if(payload.action==='run')health.state='running';health.sync_mode=payload.sync_mode;body={ok:true,health,state};}
      else return route.fulfill({status:404,body:'missing'});
      // Optional ALU is unavailable, so its panel must stay hidden.
      if(url.port==='8002') return route.fulfill({status:503,body:'offline'});
      return route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
    });
    let peer;
    await live.routeWebSocket('**/ws', ws => {peer=ws;ws.send(JSON.stringify({type:'hello',data:health,mocks:['memory','input']}));});
    await live.goto(origin + '/');
    await live.waitForFunction(() => document.querySelectorAll('.cell').length===64 && document.querySelectorAll('.reg-row').length===7);
    assert.match(await live.locator('.reg-row').first().textContent(), /R00x8010000000/);
    assert.equal(await live.locator('#alu-panel').isVisible(), false);
    assert.equal(await live.locator('#programs').inputValue(), 'fib_short');
    await live.locator('#load').click();
    await live.locator('#run').click();
    assert.deepEqual(controls[0], {action:'load',sync_mode:'SYNC',program:'fib_short'});
    assert.equal(controls[1].action,'run');
    const send = (type,data) => peer.send(JSON.stringify({type,data,mocks:['memory']}));
    assert.equal(await live.locator('#pc-source').textContent(),'LIVE');
    send('micro',{cycle_id:200,index:2,op:'PC_INC',status:'start',latency_ms:null});
    send('micro',{cycle_id:200,index:2,op:'PC_INC',status:'done',occurrence_date:'2001-02-07',latency_ms:240});
    await live.waitForFunction(()=>document.querySelector('#pc-history').children.length===1);
    assert.equal(await live.locator('#pc-latest').textContent(),'occurrence 2001-02-07 -> PC —');
    send('micro',{cycle_id:201,index:2,op:'PC_INC',status:'done',occurrence_date:'2001-02-08',latency_ms:310});
    send('retire',{cycle_id:201,pc_next:'0x07',duration_ms:1000});
    send('retire',{cycle_id:200,pc_next:'0x06',duration_ms:1000});
    await live.waitForFunction(()=>document.querySelector('#pc-history').firstChild.textContent.includes('PC 0x07'));
    assert.equal(await live.locator('#pc-latest').textContent(),'occurrence 2001-02-08 -> PC 0x07');
    assert.match(await live.locator('#pc-history li').nth(1).textContent(),/occurrence 2001-02-07 -> PC 0x06.*240 ms/);
    // Duplicate completion messages update a step without creating an extra history entry.
    send('micro',{cycle_id:201,index:2,op:'PC_INC',status:'done',occurrence_date:'2001-02-08',latency_ms:310});
    for(let i=0;i<9;i++) {
      send('micro',{cycle_id:300+i,index:0,op:'PC_INC',status:'done',occurrence_date:'2001-03-01',latency_ms:250});
      send('retire',{cycle_id:300+i,pc_next:'0xAB',duration_ms:1000});
    }
    await live.waitForFunction(()=>document.querySelector('#pc-latency').textContent.includes('cycle 308'));
    assert.equal(await live.locator('#pc-history li').count(),8);
    assert.equal(await live.locator('#pc-latest').textContent(),'occurrence 2001-03-01 -> PC 0xAB','live panel uses telemetry, never derives PC from date');
    send('control',{action:'reset',health});
    await live.waitForFunction(()=>document.querySelector('#pc-history').children.length===0);
    assert.equal(await live.locator('#pc-latest').textContent(),'Waiting for Calendar recurrence');
    send('fetch',{cycle_id:101,pc:'0x09',word:['0xA0','0x0B'],disasm:'JZ 0x0B'});
    send('decode',{cycle_id:101,opcode:'0xA',mnemonic:'JZ',column:decoder.columns[1],cell:{date:'2001-01-02',time:'13:00',title:'JZ taken'},microcode:['PC_LOAD ADDR','?MODE=0x01 DEV_WRITE disk A']});
    send('micro',{cycle_id:101,index:0,op:'PC_LOAD ADDR',status:'done',detail:'<img src=x onerror=alert(1)>',latency_ms:315});
    send('micro',{cycle_id:101,index:1,op:'?MODE=0x01 DEV_WRITE disk A',status:'skipped',detail:'Guard false',latency_ms:0});
    await live.waitForFunction(() => document.querySelectorAll('.micro-list .skipped').length===1);
    assert.equal(await live.locator('.cell.selected').getAttribute('data-col'), '1');
    assert.match(await live.locator('#choice').textContent(), /Z=1 N=0 → Tue → jump taken/);
    assert.equal(await live.locator('#micro-list img').count(), 0, 'telemetry renders as text');
    send('retire',{cycle_id:101,pc_next:'0x0B',duration_ms:3000,trace_event_id:'calendar-test',state:{...state,pc:'0x0B',retired:1,outputs:['0xFF']}});
    await live.waitForFunction(() => document.querySelector('#retired').textContent==='1');
    assert.equal(await live.locator('.tape-value small').textContent(), '255');
    for(let i=0;i<55;i++)send('tick',{cycle_id:i,article_title:'Log scroll test '+i,delta_bytes:7,accepted:true,reason:null});
    await live.waitForFunction(() => document.querySelector('#ticks').children.length===55);
    assert.ok(await live.locator('#events').evaluate(n=>n.scrollHeight-n.scrollTop-n.clientHeight<30), 'log follows newest event');
    await live.locator('#events').evaluate(n=>{n.scrollTop=0;});
    send('tick',{cycle_id:999,article_title:'Preserve manual scroll',delta_bytes:7,accepted:true,reason:null});
    await live.waitForFunction(() => document.querySelector('#ticks').children.length===56);
    assert.equal(await live.locator('#events').evaluate(n=>n.scrollTop),0, 'manual scroll pauses following');
    send('error',{code:'CALENDAR_ERROR',message:'Calendar unavailable',cycle_id:101});
    await live.waitForFunction(() => !document.querySelector('#error').hidden);
    assert.equal(await live.locator('#error-text').textContent(), 'CALENDAR_ERROR: Calendar unavailable');
    const before={...counts};peer.close();
    await live.clock.runFor(1100);
    await live.waitForFunction(() => document.querySelector('#connection').textContent==='WS CONNECTED');
    await live.waitForTimeout(50);
    for(const endpoint of ['/health','/state','/decoder','/programs'])assert.ok(counts[endpoint]>before[endpoint], endpoint+' refreshes after reconnect');
    assert.deepEqual(errors, [], 'no browser console errors');
    assert.equal(transportErrors.length,1,'unavailable optional ALU handled cleanly (one expected HTTP 503 diagnostic)');
    console.log('PASS: live contract, hello/snapshot race, commands, skipped micro-op, safe text, log scrolling, errors, reconnect refresh; optional ALU 503 stays hidden');
    const aluView=await context.newPage();let aluPeer;
    aluView.on('pageerror',e=>errors.push(e.message));
    await aluView.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url());let body;
      if(req.isNavigationRequest())return route.fulfill({contentType:'text/html',body:html});
      if(url.pathname==='/static/alu-tile.js')return route.fulfill({contentType:'application/javascript',body:'window.AluTile={mount(){window.tileMessages=[];return {onMessage(msg){window.tileMessages.push(msg)},setNumberLine(data){window.tileLine=data},destroy(){}}}};'});
      if(url.pathname==='/health')body=health;
      if(url.pathname==='/state')body=state;
      if(url.pathname==='/decoder')body=decoder;
      if(url.pathname==='/programs')body=['fib_short'];
      if(url.pathname==='/number_line')body={fixture:true};
      return route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
    });
    await aluView.routeWebSocket('ws://127.0.0.1:18973/ws',ws=>ws.send(JSON.stringify({type:'hello',data:health})));
    await aluView.routeWebSocket('ws://localhost:8002/ws',ws=>{aluPeer=ws;});
    await aluView.goto(origin+'/');
    await aluView.waitForFunction(()=>!document.querySelector('#alu-panel').hidden);
    for(const op of ['PC_INC','NOP','ADD','SUB','CMP'])for(const type of ['alu_start','alu_done'])aluPeer.send(JSON.stringify({type,data:{op,cycle_id:500}}));
    await aluView.waitForFunction(()=>window.tileMessages.length===6);
    assert.deepEqual(await aluView.evaluate(()=>window.tileMessages.map(m=>m.data.op)),['ADD','ADD','SUB','SUB','CMP','CMP']);
    aluPeer.send(JSON.stringify({type:'error',data:{code:'ALU_ERROR',message:'Route unavailable'}}));
    await aluView.waitForFunction(()=>window.tileMessages.length===7);
    assert.equal(await aluView.evaluate(()=>window.tileMessages.at(-1).type),'error','ALU faults stop in-progress animation');
    assert.deepEqual(errors,[]);
    console.log('PASS: Calendar recurrence latency, live result pairing, bounded history, reset, and ADD/SUB/CMP-only ALU animation');
    await context.close();
  } finally {await browser.close();}
}
main().catch(e => {console.error(e);process.exitCode=1;});
