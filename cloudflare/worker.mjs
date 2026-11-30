// CANDIDATE ONLY: saved uploader artifact with a matching deployment receipt, NOT verified online source.
// No new Worker backup is required; production still needs source verification and explicit approval.
import {statsAPI, countResponse} from "./stats.mjs";
export default {
 async fetch(request, env, ctx) {
  const method=request.method;
  const reply=(s,t)=>new Response(method==='HEAD'?null:t,{status:s,headers:{'Content-Type':'text/plain; charset=utf-8','Cache-Control':'no-store'}});
  if(!['GET','HEAD'].includes(method))return new Response(null,{status:405,headers:{Allow:'GET, HEAD'}});
  let path;try{path=decodeURIComponent(new URL(request.url).pathname);}catch{return reply(400,'Invalid path');}
  if(/[\\\x00-\x1f\x7f%]/.test(path)||path.split('/').some(x=>x==='.'||x==='..')||path.includes('//'))return reply(400,'Invalid path');
  const api=await statsAPI(request,env,path);
  if(api)return api;
  if(path==='/')return new Response(method==='HEAD'?null:'<!doctype html><meta charset="utf-8"><title>莫忘软件源</title><h1>莫忘软件源</h1><p>将本页地址添加到 Sileo / Zebra。只读 R2 直连入口。</p><a href="Release">Release</a>',{headers:{'Content-Type':'text/html; charset=utf-8','Cache-Control':'public, max-age=60'}});
  const rel=path.slice(1);
  if(!/^(?:Release(?:\.gpg)?|InRelease|Packages(?:\.(?:gz|xz|bz2))?|[A-Za-z0-9_-]+\.(?:png|jpg|jpeg|webp|ico|json|html)|(?:debs|assets|depictions)\/[^?#]+)$/.test(rel))return reply(404,'Not found');
  const key='repo/'+rel;
  const obj=await env.REPO.head(key);
  if(!obj)return reply(404,'Not found');
  const h=new Headers();obj.writeHttpMetadata(h);h.delete('Content-Encoding');
  h.set('ETag',obj.httpEtag);h.set('Last-Modified',obj.uploaded.toUTCString());h.set('Accept-Ranges','bytes');h.set('X-Content-Type-Options','nosniff');
  h.set('Cache-Control',/^debs\/[a-f0-9]{64}\.deb$/.test(rel)?'public, max-age=31536000, immutable':'public, max-age=60, must-revalidate');
  if(!h.has('Content-Type'))h.set('Content-Type',rel.endsWith('.deb')?'application/vnd.debian.binary-package':rel.endsWith('.json')?'application/json':rel.endsWith('.png')?'image/png':rel.endsWith('.html')?'text/html; charset=utf-8':rel.endsWith('.css')?'text/css; charset=utf-8':rel.endsWith('.js')?'application/javascript; charset=utf-8':'application/octet-stream');
  if(request.headers.has('If-Match')&&!request.headers.get('If-Match').split(/\s*,\s*/).some(x=>x==='*'||x===obj.httpEtag))return new Response(null,{status:412,headers:h});
  const inm=request.headers.get('If-None-Match');
  if(inm&&inm.split(/\s*,\s*/).some(x=>x==='*'||x.replace(/^W\//,'')===obj.httpEtag))return new Response(null,{status:304,headers:h});
  const ims=request.headers.get('If-Modified-Since');
  if(!inm&&ims&&Math.floor(obj.uploaded.getTime()/1000)<=Math.floor(Date.parse(ims)/1000))return new Response(null,{status:304,headers:h});
  let range=null,status=200;
  let rh=request.headers.get('Range');const ir=request.headers.get('If-Range');
  if(ir&&ir!==obj.httpEtag&&(!Number.isFinite(Date.parse(ir))||obj.uploaded.getTime()>Date.parse(ir)+999))rh=null;
  if(rh&&method==='GET'){
   const m=/^bytes=(\d*)-(\d*)$/.exec(rh);let start,end;
   if(m&&(m[1]||m[2])){if(m[1]){start=Number(m[1]);end=m[2]?Number(m[2]):obj.size-1;}else{start=Math.max(0,obj.size-Number(m[2]));end=obj.size-1;}}
   if(!m||!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||start<0||start>=obj.size||end<start){h.set('Content-Range','bytes */'+obj.size);return new Response(null,{status:416,headers:h});}
   end=Math.min(end,obj.size-1);range={offset:start,length:end-start+1};status=206;h.set('Content-Range',`bytes ${start}-${end}/${obj.size}`);
  }
  h.set('Content-Length',String(range?range.length:obj.size));
  if(method==='HEAD')return new Response(null,{status:200,headers:h});
  const data=await env.REPO.get(key,{...(range?{range}:{}),onlyIf:{etagMatches:obj.etag}});
  if(!data||!('body' in data))return reply(503,'Object changed; retry');
  const response=new Response(data.body,{status,headers:h});
  countResponse(request,response,rel,env,ctx);
  return response;
 }
};
