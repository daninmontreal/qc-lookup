// 测试页：只有一个搜索框。输邮编 → 列地址，点一个 → 显示评估卷数据；
// 输地址 → 直接查评估卷（多结果时点选）。页面底部可展开看原始 JSON。
// 支持 ?q= 参数：打开链接即自动搜索，方便分享测试链接。
export const PAGE_HTML = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>魁省地址查询 · 测试</title>
<style>
  body { font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; margin: 0; background: #f6f7f9; color: #1c2333; }
  .wrap { max-width: 640px; margin: 0 auto; padding: 28px 16px 48px; }
  h1 { font-size: 20px; margin: 0 0 4px; }
  .sub { color: #5b6474; font-size: 13px; margin-bottom: 18px; }
  .search { display: flex; gap: 8px; }
  .search input { flex: 1; min-width: 0; font-size: 16px; padding: 12px 14px; border: 1px solid #c6ccd6; border-radius: 10px; }
  .search button { font-size: 16px; padding: 12px 20px; border: 0; border-radius: 10px; background: #1a56db; color: #fff; cursor: pointer; }
  .search button:disabled { opacity: .55; }
  .hint { color: #8a93a5; font-size: 12px; margin-top: 8px; }
  .src { color: #8a93a5; font-size: 12px; margin-top: 24px; line-height: 1.6; }
  #out { margin-top: 20px; }
  .card { background: #fff; border: 1px solid #e2e6ee; border-radius: 12px; padding: 14px 16px; margin-bottom: 10px; }
  .clickable { cursor: pointer; }
  .clickable:hover { border-color: #1a56db; }
  .addr { font-size: 15px; font-weight: 600; }
  .meta { color: #5b6474; font-size: 13px; margin-top: 2px; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  td { padding: 5px 0; border-bottom: 1px solid #eef1f6; }
  td.k { color: #5b6474; width: 42%; }
  td.v { font-weight: 600; text-align: right; }
  .msg { color: #8a1c1c; }
  details { margin-top: 14px; }
  pre { background: #0f172a; color: #d7e0f0; padding: 12px; border-radius: 10px; overflow: auto; font-size: 11px; max-height: 320px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>魁省地址查询</h1>
  <div class="sub">评估卷公开数据 · 输入邮编或地址查询</div>
  <div class="search">
    <input id="q" type="text" placeholder="如 H4P 1C3 或 766 avenue Johnson, Mont-Royal" autocomplete="off">
    <button id="go" type="button">查询</button>
  </div>
  <div class="hint">输邮编：列出该邮编的地址，点一个看数据。输地址：直接查评估卷。</div>
  <div id="out"></div>
  <div class="src">数据来源：评估卷 — Ministère des Affaires municipales et de l'Habitation (MAMH)；地址 — Registre québécois des adresses (RQA)。均按魁北克政府开放数据许可使用。</div>
  <details id="rawbox" hidden><summary>原始返回 JSON</summary><pre id="raw"></pre></details>
</div>
<script>
var qEl = document.getElementById('q'), outEl = document.getElementById('out'),
    goEl = document.getElementById('go'), rawBox = document.getElementById('rawbox'),
    rawEl = document.getElementById('raw');
function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
function money(v) { var n = Number(v); return v && !isNaN(n) ? n.toLocaleString('en-CA') + ' $' : esc(v); }
function showRaw(obj) { rawEl.textContent = JSON.stringify(obj, null, 1); rawBox.hidden = false; }
function factsHtml(info, canonical) {
  var rows = '';
  function row(k, v) { if (v !== '' && v != null) rows += '<tr><td class="k">' + k + '</td><td class="v">' + v + '</td></tr>'; }
  row('规范地址', esc(canonical));
  row('建造年份', esc(info.year));
  row('建筑面积', info.area ? esc(info.area) + ' m²' : '');
  row('层数', esc(info.floors));
  row('户数', esc(info.units));
  if (info.buildingUnits) row('整栋单元数', esc(info.buildingUnits));
  row('占地面积', info.lot ? esc(info.lot) + ' m²' : '');
  row('地块号 (matricule)', esc(info.matricule));
  row('土地评估值', money(info.valL));
  row('建筑评估值', money(info.valB));
  row('总评估值', money(info.valTotal));
  row('上期总评估值', money(info.valPrev));
  return '<div class="card"><table>' + rows + '</table></div>';
}
function renderLookup(r) {
  if (r.ok) { outEl.innerHTML = factsHtml(r.info, r.canonical); return; }
  if (r.reason === 'candidates' && r.candidates) {
    outEl.innerHTML = '<div class="meta" style="margin-bottom:8px">找到多个结果，点选一个：</div>' + r.candidates.map(function (c, i) {
      return '<div class="card clickable" data-i="' + i + '"><div class="addr">' + esc(c.canonical) + '</div>' +
        '<div class="meta">建于 ' + esc(c.info.year) + ' · ' + esc(c.info.area) + ' m² · 总评估值 ' + money(c.info.valTotal) + '</div></div>';
    }).join('');
    Array.prototype.forEach.call(outEl.querySelectorAll('.clickable'), function (el) {
      el.addEventListener('click', function () {
        var c = r.candidates[Number(el.getAttribute('data-i'))];
        outEl.innerHTML = factsHtml(c.info, c.canonical);
      });
    });
    return;
  }
  outEl.innerHTML = '<div class="card msg">' + (r.reason === 'notfound' ? '没找到这个地址。' : '查询失败：' + esc(r.reason)) + '</div>';
}
function renderPostal(r, code) {
  if (!r.ok) { outEl.innerHTML = '<div class="card msg">邮编格式不对。</div>'; return; }
  if (!r.addresses.length) { outEl.innerHTML = '<div class="card msg">这个邮编下没有地址。</div>'; return; }
  outEl.innerHTML = '<div class="meta" style="margin-bottom:8px">' + esc(code) + ' 共 ' + r.count + ' 个地址' + (r.truncated ? '（只显示前 ' + r.addresses.length + ' 个）' : '') + '，点一个看数据：</div>' +
    r.addresses.map(function (a, i) {
      return '<div class="card clickable" data-i="' + i + '"><div class="addr">' + esc(a.civic) + ' ' + esc(a.street) + (a.unit ? ' app. ' + esc(a.unit) : '') + '</div>' +
        '<div class="meta">' + esc(a.city) + '</div></div>';
    }).join('');
  Array.prototype.forEach.call(outEl.querySelectorAll('.clickable'), function (el) {
    el.addEventListener('click', function () {
      var a = r.addresses[Number(el.getAttribute('data-i'))];
      var addr = a.civic + ' ' + a.street + (a.unit ? ' app. ' + a.unit : '') + ', ' + a.city;
      qEl.value = addr;
      doLookup(addr, a.cityCode);
    });
  });
}
function fetchJson(url) { return fetch(url, { cache: 'no-store' }).then(function (res) { return res.json(); }); }
function doLookup(addr, cityCode) {
  goEl.disabled = true;
  outEl.innerHTML = '<div class="meta">查询中…</div>';
  var url = '/api/lookup?address=' + encodeURIComponent(addr) + (cityCode ? '&cityCode=' + encodeURIComponent(cityCode) : '');
  fetchJson(url).then(function (r) { showRaw(r); renderLookup(r); }).catch(function (e) {
    outEl.innerHTML = '<div class="card msg">网络错误：' + esc(e.message) + '</div>';
  }).then(function () { goEl.disabled = false; });
}
function search() {
  var q = qEl.value.trim();
  if (!q) return;
  var pc = q.replace(/\\s+/g, '').toUpperCase();
  if (/^[A-Z][0-9][A-Z][0-9][A-Za-z][0-9]$/.test(pc)) {
    goEl.disabled = true;
    outEl.innerHTML = '<div class="meta">查询中…</div>';
    fetchJson('/api/postal?code=' + encodeURIComponent(pc)).then(function (r) {
      showRaw(r); renderPostal(r, pc.slice(0, 3) + ' ' + pc.slice(3));
    }).catch(function (e) {
      outEl.innerHTML = '<div class="card msg">网络错误：' + esc(e.message) + '</div>';
    }).then(function () { goEl.disabled = false; });
  } else {
    doLookup(q, null);
  }
}
goEl.addEventListener('click', search);
qEl.addEventListener('keydown', function (e) { if (e.key === 'Enter') search(); });
var initQ = new URLSearchParams(location.search).get('q');
if (initQ) { qEl.value = initQ; search(); }
</script>
</body>
</html>
`;
