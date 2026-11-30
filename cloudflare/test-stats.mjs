import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFileSync} from 'node:fs';
import {countResponse,increment,summary,statsAPI,utcDay,daysEnding} from './stats.mjs';
import worker from './worker.mjs';
const A='a'.repeat(64), B='b'.repeat(64), C='c'.repeat(64), NOW=new Date('2026-11-30T00:00:01Z');
const migration=readFileSync(new URL('./migrations/0001_download_daily.sql',import.meta.url),'utf8');
class D1 {
 constructor(){this.db=new DatabaseSync(':memory:');this.db.exec(migration);this.bindings=[];this.queries=[];}
 prepare(sql){this.queries.push(sql);return {bind:(...values)=>{this.bindings.push(values);return {run:async()=>({success:true,...this.db.prepare(sql).run(...values)}),all:async()=>({success:true,results:this.db.prepare(sql).all(...values)})};}};}
 rows(){return this.db.prepare('SELECT * FROM download_daily ORDER BY sha, day').all();}
}
function context(){const tasks=[];return {waitUntil:p=>tasks.push(p),flush:()=>Promise.all(tasks)};}
function r2({missing=false,changed=false,mapping}={}){
 const body=Buffer.from('0123456789');
 const meta={size:body.length,etag:'etag',httpEtag:'"etag"',uploaded:new Date('2026-11-29T10:00:00Z'),writeHttpMetadata:()=>{}};
 return {head:async key=>missing?null:meta,get:async(key,options)=>{
  if(key.includes('/packages/')) return mapping?{json:async()=>mapping}:null;
  if(missing)return null;if(changed)return {};
  const range=options?.range;return {body:range?body.subarray(range.offset,range.offset+range.length):body};
 }};
}
function environment(options={}){return {STATS_ENABLED:'true',STATS_DB:new D1(),REPO:r2(options)};}
async function fetchWorker(path='/debs/'+A+'.deb',opts={},env=environment()){
 const ctx=context();const request=new Request('https://preview.invalid'+path,opts);const response=await worker.fetch(request,env,ctx);await ctx.flush();return {response,env};
}

test('migration is idempotent, empty and rejects malformed identities',()=>{
 const d=new D1();d.db.exec(migration);assert.equal(d.rows().length,0);
 assert.throws(()=>d.db.prepare('INSERT INTO download_daily VALUES(?,?,?)').run('not-sha','2026-11-30',1));
 assert.throws(()=>d.db.prepare('INSERT INTO download_daily VALUES(?,?,?)').run(A,'not-day',1));
 assert.throws(()=>d.db.prepare('INSERT INTO download_daily VALUES(?,?,?)').run(A,'2026-11-30',-1));
});
test('UTC boundary is independent of local Asia/Shanghai date',()=>{
 assert.equal(utcDay(new Date('2026-11-30T00:01:00+08:00')),'2026-11-29');
 assert.deepEqual(daysEnding(NOW),['2026-11-24','2026-11-25','2026-11-26','2026-11-27','2026-11-28','2026-11-29','2026-11-30']);
});
test('one daily row upsert, no identifiers or event history',async()=>{
 const env=environment();await increment(env,A,NOW);await increment(env,A,NOW);
 assert.equal(env.STATS_DB.rows().length,1);assert.equal(env.STATS_DB.rows()[0].requests,2);
 assert.deepEqual(env.STATS_DB.bindings,[[A,'2026-11-30'],[A,'2026-11-30']]);
});
test('disabled and unbound counting do not write',async()=>{
 for (const env of [{STATS_ENABLED:'false',STATS_DB:new D1()},{STATS_ENABLED:'true'},{STATS_DB:new D1()}]) {
  await increment(env,A,NOW);if(env.STATS_DB)assert.equal(env.STATS_DB.rows().length,0);
 }
});
test('fresh real database returns true zero, not sample counts',async()=>{
 const env=environment();const s=await summary(env.STATS_DB,[A],NOW);
 assert.equal(s.total,0);assert.equal(s.today,0);assert.equal(s.week,0);assert.equal(s.days.length,7);
});
test('lifetime, today and inclusive seven UTC days are exact',async()=>{
 const env=environment();
 for (const day of ['2025-01-01','2026-11-23','2026-11-24','2026-11-29','2026-11-30','2026-11-30']) await increment(env,A,new Date(day+'T12:00:00Z'));
 const s=await summary(env.STATS_DB,[A],NOW);assert.equal(s.total,6);assert.equal(s.week,4);assert.equal(s.today,2);
});
test('SHA aliases counted once, separate versions combined by unique object',async()=>{
 const env=environment();await increment(env,A,NOW);await increment(env,B,NOW);
 const s=await summary(env.STATS_DB,[A,A,B],NOW);assert.equal(s.total,2);assert.equal(s.object_count,2);
});
test('mapping chunks below D1 bound-variable limit',async()=>{
 const env=environment();const hashes=Array.from({length:161},(_,n)=>n.toString(16).padStart(64,'0'));
 const s=await summary(env.STATS_DB,hashes,NOW);assert.equal(s.object_count,161);
 assert.deepEqual(env.STATS_DB.bindings.map(v=>v.length),[80,80,1]);
});
test('GET 200 produces exactly one asynchronous aggregate write',async()=>{
 const {response,env}=await fetchWorker();assert.equal(response.status,200);assert.equal(await response.text(),'0123456789');assert.equal(env.STATS_DB.rows()[0].requests,1);
});
test('GET 206 Range counts each retry, not full download',async()=>{
 const env=environment();
 for(let i=0;i<3;i++){
  const {response}=await fetchWorker(undefined,{headers:{Range:'bytes=2-5'}},env);
  assert.equal(response.status,206);assert.equal(response.headers.get('Content-Range'),'bytes 2-5/10');assert.equal(await response.text(),'2345');
 }
 assert.equal(env.STATS_DB.rows()[0].requests,3);
});
test('suffix and open ended ranges are valid counted requests',async()=>{
 const env=environment();
 for(const [range,body] of [['bytes=-3','789'],['bytes=8-','89']]){
  const {response}=await fetchWorker(undefined,{headers:{Range:range}},env);assert.equal(response.status,206);assert.equal(await response.text(),body);
 }
 assert.equal(env.STATS_DB.rows()[0].requests,2);
});
test('HEAD including Range never counts',async()=>{
 const {response,env}=await fetchWorker(undefined,{method:'HEAD',headers:{Range:'bytes=1-2'}});
 assert.equal(response.status,200);assert.equal(await response.text(),'');assert.equal(env.STATS_DB.rows().length,0);
});
test('304 validators and 412 preconditions never count',async()=>{
 for(const [headers,status] of [[{'If-None-Match':'"etag"'},304],[{'If-Modified-Since':'Mon, 30 Nov 2026 00:00:00 GMT'},304],[{'If-Match':'"different"'},412]]){
  const {response,env}=await fetchWorker(undefined,{headers});assert.equal(response.status,status);assert.equal(env.STATS_DB.rows().length,0);
 }
});
test('invalid/unsatisfied/multiple Range 416 never count',async()=>{
 for(const Range of ['bytes=99-100','bytes=4-2','bytes=-0','bytes=0-1,4-5','garbage']){
  const {response,env}=await fetchWorker(undefined,{headers:{Range}});assert.equal(response.status,416);assert.equal(env.STATS_DB.rows().length,0);
 }
});
test('If-Range mismatch serves and counts full 200',async()=>{
 const {response,env}=await fetchWorker(undefined,{headers:{Range:'bytes=1-2','If-Range':'"wrong"'}});assert.equal(response.status,200);assert.equal(await response.text(),'0123456789');assert.equal(env.STATS_DB.rows()[0].requests,1);
});
test('404 missing object and 503 object race never count',async()=>{
 for(const options of [{missing:true},{changed:true}]){
  const env=environment(options);const {response}=await fetchWorker(undefined,{},env);assert.equal(response.status,options.missing?404:503);assert.equal(env.STATS_DB.rows().length,0);
 }
});
test('405 POST cannot alter aggregate',async()=>{
 const {response,env}=await fetchWorker(undefined,{method:'POST'});assert.equal(response.status,405);assert.equal(env.STATS_DB.rows().length,0);
});
test('non-DEB resources including generated css/js do not count',async()=>{
 for(const [path,type] of [['/depictions/auto/detail.css','text/css'],['/depictions/auto/detail.js','application/javascript'],['/depictions/auto/record/index.html','text/html'],['/Release','application/octet-stream']]){
  const {response,env}=await fetchWorker(path);assert.equal(response.status,200);assert.ok(response.headers.get('Content-Type').includes(type));assert.equal(env.STATS_DB.rows().length,0);
 }
});
test('unsafe path decoding and unlisted routes fail closed',async()=>{
 for(const path of ['/debs/%GG.deb','/debs/%252e%252e/deb.deb','/depictions/%2f%2fsecret','/api/private','/.git/config']){
  const {response,env}=await fetchWorker(path);assert.ok([400,404].includes(response.status));assert.equal(env.STATS_DB.rows().length,0);
 }
});
test('D1 synchronous and asynchronous failure are fail-open for body/range',async()=>{
 for(const db of [{prepare(){throw new Error('down');}},{prepare(){return {bind(){return {run:async()=>{throw new Error('quota');}};}};}}]){
  const env={STATS_ENABLED:'true',STATS_DB:db,REPO:r2()};const {response}=await fetchWorker(undefined,{headers:{Range:'bytes=0-1'}},env);assert.equal(response.status,206);assert.equal(await response.text(),'01');
 }
});
test('missing waitUntil is also fail-open',async()=>{
 const env=environment();const response=await worker.fetch(new Request('https://preview.invalid/debs/'+A+'.deb'),env,{});assert.equal(response.status,200);assert.equal(await response.text(),'0123456789');
});
test('stats API returns data and HEAD never creates writes',async()=>{
 const env=environment();await increment(env,A,NOW);
 const req=new Request('https://preview.invalid/api/stats/'+A+'.json');const response=await statsAPI(req,env,new URL(req.url).pathname,NOW);
 const value=await response.json();assert.equal(value.available,true);assert.equal(value.total,1);assert.equal(value.today,1);assert.equal(value.timezone,'UTC');
 const head=await statsAPI(new Request(req,{method:'HEAD'}),env,new URL(req.url).pathname,NOW);assert.equal(head.status,200);assert.equal(await head.text(),'');assert.equal(env.STATS_DB.rows()[0].requests,1);
});
test('unknown SHA returns 404 rather than fake zero',async()=>{
 const env=environment({missing:true});const response=await statsAPI(new Request('https://preview.invalid/'),env,'/api/stats/'+A+'.json',NOW);assert.equal(response.status,404);
});
test('stats disabled/missing binding fails explicitly not zero',async()=>{
 for(const env of [{STATS_ENABLED:'false'},{}]){
  const response=await statsAPI(new Request('https://preview.invalid/'),env,'/api/stats/'+A+'.json',NOW);assert.equal(response.status,503);assert.equal((await response.json()).available,false);assert.equal(response.headers.get('Cache-Control'),'no-store');
 }
});
test('package API maps versions and aliases without duplicate SHA',async()=>{
 const env=environment({mapping:{schema:1,objects:[A,A,B],records:[{version:'1'},{version:'2'}]}});await increment(env,A,NOW);await increment(env,B,NOW);
 const response=await statsAPI(new Request('https://preview.invalid/'),env,'/api/stats/package/'+C+'.json',NOW);const value=await response.json();assert.equal(value.total,2);assert.equal(value.object_count,2);assert.equal(value.scope,'package_current_catalog_unique_sha256');
});
test('missing or malformed package mapping cannot expose fake data',async()=>{
 for(const mapping of [undefined,{schema:1,objects:['malformed']},{schema:0,objects:[A]}]){
  const env=environment({mapping});const response=await statsAPI(new Request('https://preview.invalid/'),env,'/api/stats/package/'+C+'.json',NOW);assert.equal(response.status,mapping?503:404);assert.equal((await response.json()).available,false);
 }
});
test('D1 query error returns 503, not invented zero',async()=>{
 const env=environment();env.STATS_DB={prepare(){throw new Error('read unavailable');}};
 const response=await statsAPI(new Request('https://preview.invalid/'),env,'/api/stats/'+A+'.json',NOW);assert.equal(response.status,503);assert.equal((await response.json()).available,false);
});
test('malformed read paths and public mutation methods are rejected',async()=>{
 const env=environment();assert.equal(await statsAPI(new Request('https://preview.invalid/'),env,'/api/stats/../../bad',NOW),null);
 const response=await statsAPI(new Request('https://preview.invalid/',{method:'POST'}),env,'/api/stats/'+A+'.json',NOW);assert.equal(response.status,405);assert.equal(env.STATS_DB.rows().length,0);
});
test('count helper never counts empty responses or non-success statuses',async()=>{
 const env=environment(),ctx=context(),req=new Request('https://preview.invalid/');
 for(const status of [200,206,304,400,404,416,500])countResponse(req,new Response(null,{status}),'debs/'+A+'.deb',env,ctx,NOW);
 await ctx.flush();assert.equal(env.STATS_DB.rows().length,0);
});
