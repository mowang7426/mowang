'use strict';
const tabs = [document.querySelector('#tab-desc'), document.querySelector('#tab-log')];
function selectTab(index) {
  tabs.forEach((tab, n) => {
    tab.classList.toggle('active', n === index);
    tab.setAttribute('aria-selected', String(n === index));
    tab.tabIndex = n === index ? 0 : -1;
    document.getElementById(n === 0 ? 'desc' : 'log').hidden = n !== index;
  });
}
tabs.forEach((tab, index) => {
  tab.onclick = () => selectTab(index);
  tab.onkeydown = event => {
    let n;
    if (['ArrowLeft', 'ArrowRight'].includes(event.key)) n = 1 - index;
    if (event.key === 'Home') n = 0;
    if (event.key === 'End') n = 1;
    if (n !== undefined) { event.preventDefault(); selectTab(n); tabs[n].focus(); }
  };
});
document.querySelector('#theme').onclick = () => {
  const dark = getComputedStyle(document.body).getPropertyValue('--bg').trim() === '#101117';
  document.body.classList.toggle('light', dark);
  document.body.classList.toggle('dark', !dark);
};
const count = value => Number.isSafeInteger(value) && value >= 0;
function validateStats(data) {
  if (!data || data.available !== true || data.timezone !== 'UTC' || !count(data.total) || !count(data.today) || !count(data.week) || !Array.isArray(data.days) || data.days.length !== 7 || data.days.some(d => !/^\d{4}-\d{2}-\d{2}$/.test(d.day) || !count(d.requests))) throw new Error('Invalid statistics');
  const times = data.days.map(d => Date.parse(d.day + 'T00:00:00.000Z'));
  if (times.some((t, i) => !Number.isFinite(t) || new Date(t).toISOString().slice(0, 10) !== data.days[i].day || (i > 0 && t - times[i-1] !== 86400000)) || data.week !== data.days.reduce((s,d) => s+d.requests,0) || data.today !== data.days[6].requests || data.total < data.week) throw new Error('Inconsistent statistics');
  return data;
}
async function readStats(path) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch(path, {signal: controller.signal, credentials: 'omit', referrerPolicy: 'no-referrer'});
    if (!response.ok) throw new Error('Statistics unavailable');
    return validateStats(await response.json());
  } finally { clearTimeout(timer); }
}
function unavailable() {
  document.querySelector('#stats-status').textContent = '统计不可用；不影响下载';
  for (const id of ['stat-total', 'stat-week', 'stat-today']) document.getElementById(id).textContent = '—';
  document.getElementById('download-chart').replaceChildren();
}
function renderStats(data) {
  document.querySelector('#stats-status').textContent = '真实 Worker 响应计数 · UTC · 可能缓存 60 秒';
  for (const [id, key] of [['stat-total', 'total'], ['stat-week', 'week'], ['stat-today', 'today']]) document.getElementById(id).textContent = String(data[key]);
  const chart = document.getElementById('download-chart');
  chart.replaceChildren();
  const max = Math.max(1, ...data.days.map(d => d.requests));
  for (const day of data.days) {
    const column = document.createElement('div'); column.className = 'chart-day';
    const amount = document.createElement('span'); amount.textContent = String(day.requests);
    const bar = document.createElement('div'); bar.className = 'bar'; bar.style.height = (day.requests / max * 66) + 'px';
    const label = document.createElement('span'); label.textContent = day.day.slice(5);
    column.append(amount, bar, label); chart.append(column);
  }
}
const sha = document.body.dataset.sha;
const packageKey = document.body.dataset.packageKey;
if (/^[a-f0-9]{64}$/.test(sha)) readStats('/api/stats/' + sha + '.json').then(renderStats).catch(unavailable);
else unavailable();
if (/^[a-f0-9]{64}$/.test(packageKey)) {
  readStats('/api/stats/package/' + packageKey + '.json').then(data => {
    document.getElementById('package-total').textContent = '本包全部当前收录版本（SHA 去重）累计请求：' + data.total + ' · 今日：' + data.today + ' · 近7天：' + data.week;
  }).catch(() => { document.getElementById('package-total').textContent = '本包全部版本统计不可用'; });
}
