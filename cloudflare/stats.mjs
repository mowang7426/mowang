/** Privacy-minimal daily aggregate. No event records, IPs, cookies or fingerprints.
 * Counting = a Worker GET response constructed with R2 body and status 200/206.
 * Does NOT imply full transfer, unique user, installation, or archive validity.
 */
export const UPSERT = `INSERT INTO download_daily (sha, day, requests) VALUES (?, ?, 1)
ON CONFLICT(sha, day) DO UPDATE SET requests = requests + 1`;
const SHA = /^[a-f0-9]{64}$/;
export function utcDay(now = new Date()) { return now.toISOString().slice(0, 10); }
export function daysEnding(now = new Date()) {
  const today = new Date(utcDay(now) + 'T00:00:00.000Z');
  return Array.from({length: 7}, (_, i) => new Date(today.getTime() - (6-i)*86400000).toISOString().slice(0,10));
}
export async function increment(env, sha, now = new Date()) {
  if (env.STATS_ENABLED !== 'true' || !env.STATS_DB || !SHA.test(sha)) return;
  await env.STATS_DB.prepare(UPSERT).bind(sha, utcDay(now)).run();
}
export function countResponse(request, response, rel, env, ctx, now = new Date()) {
  const match = /^debs\/([a-f0-9]{64})\.deb$/.exec(rel);
  if (!match || request.method !== 'GET' || ![200,206].includes(response.status) || !response.body || env.STATS_ENABLED !== 'true' || !env.STATS_DB) return;
  // Asynchronous failures are swallowed deliberately: never block the DEB.
  // Each successful GET/Range retry counts independently. No user deduplication.
  try { ctx.waitUntil(increment(env, match[1], now).catch(() => {})); } catch { /* fail open */ }
}
function json(data, status = 200, head = false) {
  return new Response(head ? null : JSON.stringify(data), {status, headers:{'Content-Type':'application/json; charset=utf-8','X-Content-Type-Options':'nosniff','Cache-Control': status === 200 ? 'public, max-age=60' : 'no-store'}});
}
export async function summary(db, hashes, now = new Date()) {
  const unique = [...new Set(hashes)];
  if (!unique.length || unique.length > 5000 || unique.some(x => !SHA.test(x))) throw new Error('Invalid mapping');
  const buckets = new Map();
  // Below D1's SQL bound-parameter limit; de-duplicate SHA across all chunks.
  for (let i=0; i<unique.length; i+=80) {
    const part = unique.slice(i,i+80);
    const query = `SELECT day, SUM(requests) AS requests FROM download_daily WHERE sha IN (${part.map(()=>'?').join(',')}) GROUP BY day`;
    const result = await db.prepare(query).bind(...part).all();
    if (result.success === false || !Array.isArray(result.results)) throw new Error('D1 unavailable');
    for (const row of result.results) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(row.day) || !Number.isSafeInteger(row.requests) || row.requests < 0) throw new Error('Invalid count');
      buckets.set(row.day, (buckets.get(row.day) || 0) + row.requests);
    }
  }
  const days = daysEnding(now).map(day=>({day, requests: buckets.get(day) || 0}));
  const total = [...buckets.values()].reduce((sum,n)=>sum+n,0);
  if (!Number.isSafeInteger(total)) throw new Error('Count overflow');
  return {available:true, timezone:'UTC', metric:'worker_get_deb_responses_200_206', deduplication:'none; each Range/retry is a request', total, today:days[6].requests, week:days.reduce((sum,d)=>sum+d.requests,0), days, object_count:unique.length};
}
export async function statsAPI(request, env, path, now = new Date()) {
  const single = /^\/api\/stats\/([a-f0-9]{64})\.json$/.exec(path);
  const pkg = /^\/api\/stats\/package\/([a-f0-9]{64})\.json$/.exec(path);
  if (!single && !pkg) return null;
  const head = request.method === 'HEAD';
  if (!['GET','HEAD'].includes(request.method)) return json({available:false},405,head);
  if (env.STATS_ENABLED !== 'true' || !env.STATS_DB) return json({available:false, reason:'statistics_disabled_or_unavailable'},503,head);
  try {
    let hashes;
    if (single) {
      // Unknown/unlisted R2 SHA is not a legitimate zero-valued active object.
      if (!await env.REPO.head('repo/debs/'+single[1]+'.deb')) return json({available:false,reason:'not_found'},404,head);
      hashes=[single[1]];
    } else {
      const mapping = await env.REPO.get('repo/depictions/auto/packages/'+pkg[1]+'.json');
      if (!mapping) return json({available:false,reason:'package_mapping_missing'},404,head);
      const value = await mapping.json();
      if (value.schema !== 1 || !Array.isArray(value.objects)) throw new Error('Invalid mapping');
      hashes=value.objects;
    }
    return json({...await summary(env.STATS_DB,hashes,now), scope:single?'sha256':'package_current_catalog_unique_sha256', key:(single||pkg)[1]},200,head);
  } catch { return json({available:false,reason:'statistics_unavailable'},503,head); }
}
