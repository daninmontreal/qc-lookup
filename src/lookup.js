// CourtiaQC 地址查询服务 — 查询核心（Cloudflare Worker 与本地测试共用）。
// 逻辑移植自 build_index_pack.py 的 lookup（其本身是 mamh.js lookupByProvince 的等价实现），
// 数据为 prep/prep_data.py 生成的分块：块内按 (街键, 门牌数, 市代码, 单元) 排序，
// 用二分查找定位，避免整块扫描（Worker 免费版 CPU 10ms 上限）。
// provider: { getRoll(i) -> Promise<string>, getPostal(i) -> Promise<string> }
import { ROLL_ROOT, POSTAL_ROOT } from './roots.js';
import { MUNIS, ALIASES } from './directory.js';

const LINK_TOKENS = new Set(['DE', 'DU', 'DES', 'LA', 'LE', 'LES', 'AU', 'AUX', 'D', 'L', 'A']);
const POSTAL_RE = /\b[A-Za-z][0-9][A-Za-z]\s?[0-9][A-Za-z][0-9]\b/;

export function stripAccents(s) {
  return (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '');
}

export function indexKey(rawName) {
  const toks = stripAccents((rawName || '').toUpperCase()).split(/[-'’.\s]+/).filter(Boolean);
  return toks.filter((tk) => !LINK_TOKENS.has(tk)).join(' ');
}

// ---------- 市目录解析（移植 resolve_municipality / norm_name）----------
function normName(s) {
  let n = stripAccents((s || '').toLowerCase()).replace(/[-–]/g, ' ');
  n = n.replace(/\bst\b/g, 'saint').replace(/\bste\b/g, 'sainte');
  n = n.replace(/^(ville de|municipalite de|municipality of|les|le|la)\s+/, '');
  return n.replace(/\s+/g, ' ').trim();
}
const MUNI_BY_CODE = new Map(MUNIS.map(([c, n]) => [c, n]));
const MUNI_BY_NORM = new Map();
for (const [c, n] of MUNIS) {
  const k = normName(n);
  if (!MUNI_BY_NORM.has(k)) MUNI_BY_NORM.set(k, { code: c, name: n });
}
export function muniName(code) { return MUNI_BY_CODE.get(code) || ''; }

export function resolveMunicipality(cityHint) {
  const want = normName(cityHint);
  if (!want) return null;
  const exact = MUNI_BY_NORM.get(want);
  if (exact) return exact;
  const alias = ALIASES[want];
  if (alias && MUNI_BY_CODE.has(alias)) return { code: alias, name: MUNI_BY_CODE.get(alias) };
  const partial = MUNIS.filter(([c, n]) => {
    const nn = normName(n);
    return nn.startsWith(want) || want.startsWith(nn);
  });
  return partial.length === 1 ? { code: partial[0][0], name: partial[0][1] } : null;
}

function cityFromAddress(text) {
  for (const seg of (text || '').split(',').slice(1)) {
    let c = seg.replace(POSTAL_RE, '').replace(/\b(QC|Québec|Quebec|Canada)\b/gi, '');
    c = c.replace(/\s+/g, ' ').trim();
    if (/^[A-Za-zÀ-ÿ'’ .-]{2,40}$/.test(c)) return c;
  }
  return '';
}

// ---------- 地址解析（移植 parse_address_input 等）----------
const SUITE_RE = /\b(?:app|appt|apt|suite|ste|unité|unite|bureau|unit)\.?\s*#?\s*([0-9]+[A-Za-z]?)\b/i;
const SUITE_HASH_RE = /#\s*([0-9]+[A-Za-z]?)\b/;
const ADDR_RE = /^([0-9]+)\s*(?:-\s*([0-9]+))?\s*([A-Za-zÀ-ÿ])?\s+(.+)$/;

export function parseAddressInput(text) {
  let full = (text || '').trim();
  if (!full) return null;
  let suite = '';
  const sm = full.match(SUITE_RE) || full.match(SUITE_HASH_RE);
  if (sm) {
    suite = sm[1].toUpperCase();
    full = full.slice(0, sm.index) + ' ' + full.slice(sm.index + sm[0].length);
  }
  const t = full.split(',')[0].replace(POSTAL_RE, '').trim();
  if (!t) return null;
  const m = t.match(ADDR_RE);
  if (!m) return null;
  return {
    number: parseInt(m[1], 10),
    rangeEnd: m[2] ? parseInt(m[2], 10) : null,
    letter: m[3] ? m[3].toUpperCase() : '',
    street: m[4].trim(),
    suite,
  };
}

const TYPE_RE = /^(av|ave|avenue|r|rue|boul|boulevard|ch|chem|chemin|rte|route|imp|impasse|pl|place|sq|cote|côte|cr|croissant|montee|montée|mtee|mtée|rang|rg|allee|allée|promenade|terrasse|parc|cercle|cours|dr|drive|street|st)\.?\s+/i;
const CONN_RE = /^(du|de|des|la|le|les|d['’]|l['’])\s*/i;
const DIR_TAIL_RE = /\s+(ouest|est|nord|sud|o|e|n|s)$/i;

export function streetSearchName(street) {
  const s = (street || '').trim();
  let out = s.replace(TYPE_RE, '');
  if (out && out !== s) {
    let prev = null;
    while (prev !== out) { prev = out; out = out.replace(CONN_RE, ''); }
  }
  out = out || s;
  const dtoks = out.split(/\s+/);
  if (dtoks.length > 1) {
    const last = dtoks[dtoks.length - 1];
    const lk = stripAccents(last.replace(/\.$/, '').toLowerCase());
    const full = { o: 'Ouest', e: 'Est', n: 'Nord', s: 'Sud' }[lk];
    if (full && last.replace(/\.$/, '').length === 1) {
      dtoks[dtoks.length - 1] = full;
      out = dtoks.join(' ');
    }
  }
  return out;
}

export function streetVariants(street) {
  const core = streetSearchName(street).replace(DIR_TAIL_RE, '');
  const up = core.toUpperCase();
  const flat = stripAccents(up);
  const out = [];
  for (const v of [up, flat]) {
    for (const w of [v, v.replace(/-/g, ' '), v.replace(/\s+/g, '-')]) {
      if (w && !out.includes(w)) out.push(w);
    }
  }
  return out;
}

export function queryKeys(parsed) {
  const keys = [];
  for (const v of streetVariants(parsed.street)) {
    const k = indexKey(v);
    if (k && !keys.includes(k)) keys.push(k);
  }
  return keys;
}

// ---------- 块内二分查找 ----------
// 行格式：civic|letter|街键|suite|year|area|floors|units|lot|matricule|valL|valB|valTotal|valPrev|usage|streetName|cityCode
function lineStartAt(text, pos) {
  if (pos <= 0) return 0;
  return text.lastIndexOf('\n', pos - 1) + 1;
}
function readLine(text, start) {
  const end = text.indexOf('\n', start);
  return end < 0 ? text.slice(start) : text.slice(start, end);
}
function lineKeyCivic(line) {
  const p1 = line.indexOf('|');
  const p2 = line.indexOf('|', p1 + 1);
  const p3 = line.indexOf('|', p2 + 1);
  if (p1 < 0 || p2 < 0 || p3 < 0) return ['', 0];
  const civic = parseInt(line.slice(0, p1), 10);
  return [line.slice(p2 + 1, p3), Number.isNaN(civic) ? 0 : civic];
}
// 第一条 (街键, 门牌数) >= (key, civic) 的行起始偏移；不存在返回 text.length
function lowerBound(text, key, civic) {
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const start = lineStartAt(text, mid);
    if (start >= hi && mid > lo) { hi = mid; continue; }
    const [k, c] = lineKeyCivic(readLine(text, start));
    if (k < key || (k === key && c < civic)) lo = start + readLine(text, start).length + 1;
    else hi = start;
    if (lo > hi) break;
  }
  return lo;
}
function chunkFor(root, key) {
  let idx = -1;
  for (let i = 0; i < root.length; i++) {
    if (root[i][0] <= key) idx = root[i][1];
    else break;
  }
  return idx;
}

function lineMatches(f, keys, parsed) {
  if (!keys.includes(f[2]) || f[0] !== String(parsed.number)) return false;
  if (parsed.letter && f[1] && f[1].toUpperCase() !== parsed.letter) return false;
  if (parsed.suite && (f[3] || '').toUpperCase() !== String(parsed.suite).toUpperCase()) return false;
  return true;
}

function infoFromLine(f) {
  return {
    civic: f[0], letter: f[1], muniCode: f[16] || '', skey: f[2] || '',
    year: f[4], area: f[5], floors: f[6], units: f[7], lot: f[8],
    matricule: f[9], usage: f[14], suite: f[3], streetName: f[15],
    valL: f[10], valB: f[11], valTotal: f[12], valPrev: f[13], source: 'mamh',
  };
}

async function provExact(provider, parsed, cityCode) {
  const keys = queryKeys(parsed);
  const out = [];
  for (const k of keys) {
    if (out.length >= 8) break;
    const ci = chunkFor(ROLL_ROOT, k);
    if (ci < 0) continue;
    const text = await provider.getRoll(ci);
    let pos = lowerBound(text, k, parsed.number);
    while (pos < text.length && out.length < 8) {
      const line = readLine(text, pos);
      const [lk, lc] = lineKeyCivic(line);
      if (lk !== k || lc !== parsed.number) break;
      const f = line.split('|');
      if (f.length >= 16 && lineMatches(f, keys, parsed) && (!cityCode || (f[16] || '') === cityCode)) {
        out.push(infoFromLine(f));
      }
      pos += line.length + 1;
    }
  }
  return out;
}

function levenshtein(a, b) {
  if (a === b) return 0;
  const la = a.length, lb = b.length;
  if (Math.abs(la - lb) > 3) return 99;
  let prev = Array.from({ length: lb + 1 }, (_, j) => j);
  for (let i = 1; i <= la; i++) {
    const cur = [i];
    for (let j = 1; j <= lb; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    prev = cur;
  }
  return prev[lb];
}

// 模糊：在目标键的字母序邻域（前后各 ~150 个不同街键，跨块）里找近似键
async function provFuzzy(provider, parsed, cityCode) {
  const qks = queryKeys(parsed);
  const qk = qks[0];
  if (!qk) return [];
  const ci = Math.max(0, chunkFor(ROLL_ROOT, qk));
  const texts = new Map();
  const getT = async (i) => {
    if (i < 0 || i >= ROLL_ROOT.length) return null;
    if (!texts.has(i)) texts.set(i, await provider.getRoll(ROLL_ROOT[i][1]));
    return texts.get(i);
  };
  const text = await getT(ci);
  if (text == null) return [];
  // 收集邻域键：在本块插入点两侧走，必要时跨入相邻块
  const near = new Map();
  const score = (k) => {
    if (k === qk) return 0;
    if (k.startsWith(qk) || qk.startsWith(k)) return 1;
    const d = levenshtein(k, qk);
    return d <= (qk.length >= 8 ? 2 : 1) ? 2 + d : -1;
  };
  const collectFrom = async (startChunk, startPos, dir) => {
    let seen = 0, cIdx = startChunk, pos = startPos;
    while (seen < 150 && cIdx >= 0 && cIdx < ROLL_ROOT.length) {
      const t = await getT(cIdx);
      if (t == null) break;
      if (dir < 0 && pos === -1) pos = t.length;
      let p = pos;
      while (seen < 150) {
        if (dir > 0) {
          if (p >= t.length) break;
          const line = readLine(t, p);
          const [k] = lineKeyCivic(line);
          if (k && !near.has(k)) { const sc = score(k); if (sc >= 0) near.set(k, sc); seen++; }
          // 跳到本键跨度末尾
          p = lowerBound(t, k, Number.MAX_SAFE_INTEGER);
        } else {
          if (p <= 0) break;
          const start = lineStartAt(t, p - 1);
          const line = readLine(t, start);
          const [k] = lineKeyCivic(line);
          if (k && !near.has(k)) { const sc = score(k); if (sc >= 0) near.set(k, sc); seen++; }
          p = lowerBound(t, k, -1);
        }
      }
      if (dir > 0) { cIdx++; pos = 0; } else { cIdx--; pos = -1; }
      if (seen >= 150) break;
      // 只跨一块
      if (Math.abs(cIdx - startChunk) > 1) break;
    }
  };
  const insPos = lowerBound(text, qk, -1);
  await collectFrom(ci, insPos, +1);
  await collectFrom(ci, insPos, -1);
  const sorted = [...near.entries()].sort((a, b) => a[1] - b[1]);
  const out = [];
  for (const [nk] of sorted) {
    if (out.length >= 5) break;
    const nci = chunkFor(ROLL_ROOT, nk);
    if (nci < 0) continue;
    const t = await getT(ROLL_ROOT.findIndex((r) => r[1] === nci));
    if (t == null) continue;
    let pos = lowerBound(t, nk, parsed.number);
    while (pos < t.length && out.length < 5) {
      const line = readLine(t, pos);
      const [lk, lc] = lineKeyCivic(line);
      if (lk !== nk || lc !== parsed.number) break;
      const f = line.split('|');
      if (f.length >= 16 && lineMatches(f, [nk], parsed) && (!cityCode || (f[16] || '') === cityCode)) {
        out.push(infoFromLine(f));
      }
      pos += line.length + 1;
    }
  }
  return out;
}

function matriculeStem(m) {
  const s = m || '';
  const i = s.lastIndexOf('-');
  return i > 0 ? s.slice(0, i) : s;
}

async function countBuildingUnits(provider, info) {
  if (!info.suite || !info.matricule || !info.skey) return 0;
  const stem = matriculeStem(info.matricule);
  if (!stem || stem === info.matricule) return 0;
  const ci = chunkFor(ROLL_ROOT, info.skey);
  if (ci < 0) return 0;
  const text = await provider.getRoll(ci);
  let pos = lowerBound(text, info.skey, -1);
  let n = 0;
  while (pos < text.length) {
    const line = readLine(text, pos);
    const [lk] = lineKeyCivic(line);
    if (lk !== info.skey) break;
    const f = line.split('|');
    if (f.length >= 17 && f[16] === info.muniCode && f[9] && matriculeStem(f[9]) === stem) n++;
    pos += line.length + 1;
  }
  return n;
}

function buildCanonical(info, addressText, muni) {
  let s = (info.civic || '') + (info.letter || '');
  if (info.streetName) s = (s ? s + ' ' : '') + info.streetName;
  if (info.suite) s += ' app. ' + info.suite;
  s += ', ' + muni;
  const m = (addressText || '').match(POSTAL_RE);
  if (m) s += ' ' + m[0].toUpperCase();
  return s;
}

// ---------- 主查询（移植 lookup）----------
export async function lookupAddress(provider, addressText, cityCodeOverride) {
  const parsed = parseAddressInput(addressText);
  if (!parsed) return { ok: false, reason: 'addrformat' };
  let muni = null;
  let cityCode = cityCodeOverride || null;
  if (!cityCode) {
    const city = cityFromAddress(addressText);
    if (city) {
      muni = resolveMunicipality(city);
      if (!muni) return { ok: false, reason: 'mamhmuni' };
      cityCode = muni.code;
    }
  }
  const alt = parsed.rangeEnd && !parsed.suite
    ? { number: parsed.rangeEnd, rangeEnd: null, letter: parsed.letter, street: parsed.street, suite: String(parsed.number) }
    : null;
  const wrap = async (info) => {
    const name = muniName(info.muniCode) || (muni ? muni.name : '');
    const bu = await countBuildingUnits(provider, info);
    if (bu > 1) info.buildingUnits = bu;
    return { info, muni: name, muniCode: info.muniCode, canonical: buildCanonical(info, addressText, name) };
  };
  let hits = await provExact(provider, parsed, cityCode);
  if (!hits.length && alt) hits = await provExact(provider, alt, cityCode);
  if (hits.length === 1) {
    const w = await wrap(hits[0]);
    return { ok: true, info: w.info, muni: w.muni, muniCode: w.muniCode, canonical: w.canonical };
  }
  if (hits.length > 1) {
    const cands = [];
    for (const h of hits) cands.push(await wrap(h));
    return { ok: false, reason: 'candidates', candidates: cands };
  }
  let fz = await provFuzzy(provider, parsed, cityCode);
  if (alt) {
    const fzAlt = await provFuzzy(provider, alt, cityCode);
    if (fzAlt.length) {
      const seen = new Set(), merged = [];
      for (const inf of [...fzAlt, ...fz]) {
        const k = inf.matricule + '|' + inf.civic + '|' + (inf.suite || '');
        if (seen.has(k)) continue;
        seen.add(k);
        if (merged.length < 5) merged.push(inf);
      }
      fz = merged;
    }
  }
  if (fz.length) {
    const cands = [];
    for (const h of fz) cands.push(await wrap(h));
    return { ok: false, reason: 'candidates', candidates: cands };
  }
  return { ok: false, reason: 'notfound', muni: muni ? muni.name : '' };
}

// ---------- 邮编查询 ----------
// 邮编行：PC\t门牌\t街道\t单元\t市代码（按 邮编, 街道, 门牌 排序）
export async function lookupPostal(provider, codeRaw, limit = 1000) {
  const code = (codeRaw || '').replace(/\s+/g, '').toUpperCase();
  if (!/^[A-Z]\d[A-Z]\d[A-Z]\d$/.test(code)) return { ok: false, reason: 'badcode' };
  const ci = chunkFor(POSTAL_ROOT, code);
  if (ci < 0) return { ok: true, code, count: 0, addresses: [] };
  const text = await provider.getPostal(ci);
  // 二分找第一条 pc >= code 的行
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const start = lineStartAt(text, mid);
    if (start >= hi && mid > lo) { hi = mid; continue; }
    const line = readLine(text, start);
    const pc = line.slice(0, 6);
    if (pc < code) lo = start + line.length + 1;
    else hi = start;
    if (lo > hi) break;
  }
  const addresses = [];
  let pos = lo, truncated = false;
  while (pos < text.length) {
    const line = readLine(text, pos);
    if (!line.startsWith(code + '\t')) break;
    if (addresses.length >= limit) { truncated = true; break; }
    const f = line.split('\t');
    addresses.push({
      civic: f[1], street: f[2], unit: f[3] || '', cityCode: f[4] || '',
      city: muniName(f[4] || ''),
    });
    pos += line.length + 1;
  }
  return { ok: true, code, count: addresses.length, truncated, addresses };
}
