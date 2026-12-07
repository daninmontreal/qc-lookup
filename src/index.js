// CourtiaQC 地址查询服务 — Cloudflare Worker 入口。
// 数据在 KV（绑定名 QC）：roll:NNN / postal:NNN 分块（prep/prep_data.py 生成，upload.sh 上传）。
// 接口：
//   GET /api/lookup?address=766+avenue+Johnson,+Mont-Royal   （可选 &cityCode=66117）
//   GET /api/postal?code=H4P1C3
//   GET /health
import { lookupAddress, lookupPostal } from './lookup.js';
import { PAGE_HTML } from './page.js';

const chunkCache = new Map();
function makeProvider(env) {
  const get = async (kind, i) => {
    const key = kind + ':' + String(i).padStart(3, '0');
    if (chunkCache.has(key)) return chunkCache.get(key);
    const text = await env.QC.get(key, 'text');
    if (text == null) throw new Error('missing KV chunk ' + key);
    if (chunkCache.size > 12) chunkCache.clear(); // 控制 isolate 内存
    chunkCache.set(key, text);
    return text;
  };
  return { getRoll: (i) => get('roll', i), getPostal: (i) => get('postal', i) };
}

const ALLOWED_ORIGINS = new Set([
  'https://daninmontreal.github.io',
  'http://127.0.0.1:8095',
  'http://localhost:8095',
]);

function corsHeaders(req) {
  const origin = req.headers.get('Origin') || '';
  const h = { 'Access-Control-Allow-Methods': 'GET, OPTIONS', Vary: 'Origin' };
  if (ALLOWED_ORIGINS.has(origin)) h['Access-Control-Allow-Origin'] = origin;
  return h;
}

function json(req, obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': (obj && obj.ok === false) ? 'no-store' : 'public, max-age=86400',
      ...corsHeaders(req),
    },
  });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: corsHeaders(req) });
    try {
      if (url.pathname === '/' || url.pathname === '/index.html') {
        return new Response(PAGE_HTML, {
          headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-cache' },
        });
      }
      if (url.pathname === '/health') return json(req, { ok: true, service: 'qc-lookup' });
      if (url.pathname === '/api/postal') {
        const r = await lookupPostal(makeProvider(env), url.searchParams.get('code') || '');
        return json(req, r, r.ok ? 200 : 400);
      }
      if (url.pathname === '/api/lookup') {
        const address = url.searchParams.get('address') || '';
        if (!address) return json(req, { ok: false, reason: 'addrformat' }, 400);
        const r = await lookupAddress(makeProvider(env), address, url.searchParams.get('cityCode') || null);
        return json(req, r);
      }
      return json(req, { ok: false, reason: 'notfound' }, 404);
    } catch (e) {
      return json(req, { ok: false, reason: 'server', error: String(e && e.message || e) }, 500);
    }
  },
};
