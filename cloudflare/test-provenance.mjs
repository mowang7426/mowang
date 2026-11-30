import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import candidate from './worker.mjs';

// This is a saved uploader artifact identity, NOT an online bundle export.
// Same deployment receipt is strong provenance, not proof of current byte equality.
const source=readFileSync(new URL('./worker.mjs',import.meta.url),'utf8');
function once(text,from,to){assert.equal(text.split(from).length,2,`one reviewed patch: ${from}`);return text.replace(from,to);}
let baseline=source.slice(source.indexOf('import {statsAPI, countResponse}'));
baseline=once(baseline,'import {statsAPI, countResponse} from "./stats.mjs";\n','');
baseline=once(baseline,'async fetch(request, env, ctx)','async fetch(request, env)');
baseline=once(baseline,'  const api=await statsAPI(request,env,path);\n  if(api)return api;\n','');
baseline=once(baseline,":rel.endsWith('.css')?'text/css; charset=utf-8':rel.endsWith('.js')?'application/javascript; charset=utf-8'",'');
baseline=once(baseline,'  const response=new Response(data.body,{status,headers:h});\n  countResponse(request,response,rel,env,ctx);\n  return response;','  return new Response(data.body,{status,headers:h});');

test('reviewed minimal reverse patch exactly reconstructs saved 1c118693 uploader artifact',()=>{
 assert.equal(createHash('sha256').update(baseline).digest('hex'),'2ce5c8034492393d2db9a5e120fac212b44f742ce9820d64be8c0b3bb1d18627');
 assert.match(source,/NOT verified online source/);
});
const original=(await import('data:text/javascript;base64,'+Buffer.from(baseline).toString('base64'))).default;
const sha='a'.repeat(64),deb='/debs/'+sha+'.deb';
function env({missing=false,changed=false}={}){
 const calls=[],body=Buffer.from('0123456789');
 const metadata={size:10,etag:'etag',httpEtag:'"etag"',uploaded:new Date('2026-11-29T10:00:00Z'),writeHttpMetadata:h=>h.set('Content-Encoding','gzip')};
 const value={STATS_ENABLED:'false',REPO:{
  head:async key=>{calls.push(['head',key]);return missing?null:metadata;},
  get:async(key,options)=>{calls.push(['get',key,options]);if(changed)return {};const r=options?.range;return {body:r?body.subarray(r.offset,r.offset+r.length):body};}
 }};
 Object.defineProperty(value,'STATS_DB',{get(){throw new Error('disabled baseline must not access D1');}});
 return {value,calls};
}
async function result(worker,path,options={},flags={}){
 const e=env(flags);const request=new Request('https://baseline.invalid'+path,options);
 const response=await worker.fetch(request,e.value,{waitUntil(){throw new Error('disabled baseline must not schedule writes');}});
 return {status:response.status,headers:[...response.headers],body:Buffer.from(await response.arrayBuffer()).toString('base64'),r2:e.calls};
}
const cases=[
 ['root','/'],['root HEAD','/',{method:'HEAD'}],['index','/Release'],['gzip index','/Packages.gz'],
 ['Deb GET',deb],['Deb HEAD',deb,{method:'HEAD'}],['range',deb,{headers:{Range:'bytes=2-5'}}],
 ['suffix',deb,{headers:{Range:'bytes=-3'}}],['open range',deb,{headers:{Range:'bytes=8-'}}],
 ['416',deb,{headers:{Range:'bytes=99-'}}],['multi range',deb,{headers:{Range:'bytes=0-1,4-5'}}],
 ['304 etag',deb,{headers:{'If-None-Match':'"etag"'}}],
 ['304 weak etag',deb,{headers:{'If-None-Match':'W/"etag"'}}],
 ['304 date',deb,{headers:{'If-Modified-Since':'Mon, 30 Nov 2026 00:00:00 GMT'}}],
 ['412',deb,{headers:{'If-Match':'"different"'}}],
 ['If-Range mismatch',deb,{headers:{Range:'bytes=1-2','If-Range':'"different"'}}],
 ['missing',deb,{}, {missing:true}],['CAS changed',deb,{}, {changed:true}],
 ['static json','/sileo-featured.json'],['image','/assets/image.png'],['html','/depictions/auto/x/index.html'],
 ['forbidden','/private.txt'],['method',deb,{method:'POST'}],['bad encoding','/%ZZ'],
 ['encoded slash','/debs%2F'+sha+'.deb'],['double slash','/debs//x.deb'],['escaped backslash','/debs/%5Cx.deb']
];
for(const [name,path,options,flags] of cases)test('saved artifact disabled parity: '+name,async()=>{
 assert.deepEqual(await result(candidate,path,options,flags),await result(original,path,options,flags));
});
for(const [ext,mime] of [['css','text/css; charset=utf-8'],['js','application/javascript; charset=utf-8']]){
 test('only reviewed MIME extension differs: '+ext,async()=>{
  const path='/depictions/auto/shared/detail.'+ext;
  const a=await result(candidate,path),b=await result(original,path);
  assert.equal(new Map(a.headers).get('content-type'),mime);
  assert.equal(new Map(b.headers).get('content-type'),'application/octet-stream');
  a.headers=a.headers.filter(([n])=>n!=='content-type');b.headers=b.headers.filter(([n])=>n!=='content-type');
  assert.deepEqual(a,b);
 });
}
