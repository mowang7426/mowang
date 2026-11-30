import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

// Isolated UI fixtures only, never seeded into a generated page or a real D1.
class Element {
  constructor(){this.textContent='';this.children=[];this.hidden=false;this.attributes={};this.style={};this.dataset={};this.classes=new Set();this.classList={toggle:(key,value)=>{if(value)this.classes.add(key);else this.classes.delete(key);}};}
  setAttribute(k,v){this.attributes[k]=v;}
  append(...children){this.children.push(...children);}
  replaceChildren(...children){this.children=children;}
  focus(){this.focused=true;}
}
function ui(fetcher=async()=>{throw Error('offline');}){
  const els=new Map(); const el=id=>{if(!els.has(id))els.set(id,new Element());return els.get(id);};
  const body=new Element();body.dataset={sha:'invalid',packageKey:'invalid'};
  const document={body,querySelector:s=>el(s.slice(1)),getElementById:el,createElement:()=>new Element()};
  const context=vm.createContext({document,fetch:fetcher,AbortController,setTimeout,clearTimeout,getComputedStyle:()=>({getPropertyValue:()=>body.classes.has('dark')?'#101117':'#f4f5f9'})});
  vm.runInContext(readFileSync(new URL('../detail-assets/detail.js',import.meta.url),'utf8'),context);
  return {context,el,body,eval:(code)=>vm.runInContext(code,context)};
}
function sample(){return {available:true,timezone:'UTC',total:2,today:1,week:2,days:Array.from({length:7},(_,i)=>({day:'2026-11-'+String(24+i),requests:i>=5?1:0}))};}

test('unavailable initial UI uses dashes, not invented zero or sample counts',()=>{
  const u=ui();assert.equal(u.el('stat-total').textContent,'—');assert.match(u.el('stats-status').textContent,/不可用/);assert.equal(u.el('download-chart').children.length,0);
});
test('tabs set ARIA, panel visibility, and keyboard focus',()=>{
  const u=ui();u.el('tab-log').onclick();assert.equal(u.el('desc').hidden,true);assert.equal(u.el('log').hidden,false);assert.equal(u.el('tab-log').attributes['aria-selected'],'true');
  let prevented=false;u.el('tab-log').onkeydown({key:'Home',preventDefault(){prevented=true;}});assert.equal(u.el('desc').hidden,false);assert.equal(u.el('tab-desc').focused,true);assert.ok(prevented);
});
test('manual appearance toggles light and dark',()=>{
  const u=ui();u.el('theme').onclick();assert.ok(u.body.classes.has('dark'));u.el('theme').onclick();assert.ok(u.body.classes.has('light'));assert.equal(u.body.classes.has('dark'),false);
});
test('successful real-shaped fixture renders exact counts and seven bars',()=>{
  const u=ui();u.context.data=sample();u.eval('renderStats(validateStats(data))');assert.equal(u.el('stat-total').textContent,'2');assert.equal(u.el('stat-today').textContent,'1');assert.equal(u.el('download-chart').children.length,7);assert.match(u.el('stats-status').textContent,/真实 Worker/);
});
test('genuine successful empty database can render zeros',()=>{
  const u=ui();const v=sample();v.total=0;v.week=0;v.today=0;v.days.forEach(d=>d.requests=0);u.context.data=v;u.eval('renderStats(validateStats(data))');assert.equal(u.el('stat-total').textContent,'0');
});
test('read failure throws; downgrade clears previous successful values',async()=>{
  const u=ui(async()=>({ok:false,status:503}));await assert.rejects(u.eval("readStats('/api/stats/test.json')"));u.context.data=sample();u.eval('renderStats(data); unavailable()');assert.equal(u.el('stat-total').textContent,'—');assert.equal(u.el('download-chart').children.length,0);
});
test('read is cookie-free, no-referrer, and validates before rendering',async()=>{
  let options;const u=ui(async(url,o)=>{options=o;return {ok:true,json:async()=>sample()};});const value=await u.eval("readStats('/api/stats/test.json')");assert.equal(value.total,2);assert.equal(options.credentials,'omit');assert.equal(options.referrerPolicy,'no-referrer');
});
test('rejects unavailable, fractional, negative, timezone, and inconsistent fixtures',()=>{
  const bad=[{available:false},{timezone:'Asia/Shanghai'},{total:-1},{total:1.2},{total:1},{today:2},{week:3},{days:[]},{days:sample().days.map((d,i)=>({...d,day:i?'2026-11-24':d.day}))},{days:sample().days.map((d,i)=>({...d,day:i===6?'2026-02-31':d.day}))}];
  for(const change of bad){const u=ui();u.context.data={...sample(),...change};assert.throws(()=>u.eval('validateStats(data)'));}
});
test('source has no download simulation, event injection, or external tracking',()=>{
  const s=readFileSync(new URL('../detail-assets/detail.js',import.meta.url),'utf8');assert.doesNotMatch(s,/Math\.random|sendBeacon|document\.cookie|localStorage|fingerprint|\.innerHTML|\+\+.*stat/);
});
