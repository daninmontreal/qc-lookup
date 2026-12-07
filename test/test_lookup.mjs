// 本地测试：用文件系统冒充 KV，验证查询核心与已知记录一致。
// 运行：node test/test_lookup.mjs
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { lookupAddress, lookupPostal } from '../src/lookup.js';

const DATA = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'data');
const cache = new Map();
async function read(kind, i) {
  const key = kind + ':' + i;
  if (!cache.has(key)) {
    cache.set(key, await readFile(path.join(DATA, kind, String(i).padStart(3, '0') + '.txt'), 'utf-8'));
  }
  return cache.get(key);
}
const provider = { getRoll: (i) => read('roll', i), getPostal: (i) => read('postal', i) };

let fails = 0;
function check(name, cond, extra) {
  console.log((cond ? 'ok' : 'FAIL') + ' - ' + name + (cond ? '' : ' :: ' + JSON.stringify(extra)));
  if (!cond) fails++;
}

// 评估卷精确命中（数字均为已核实的记录）
let r = await lookupAddress(provider, '210-5175 rue Mackenzie, Montréal');
check('Mackenzie 210 unit-first', r.ok && r.info.valTotal === '421900' && r.info.buildingUnits === 205, r);
r = await lookupAddress(provider, '5175 rue Mackenzie app. 210, Montréal');
check('Mackenzie app. 210', r.ok && r.info.valTotal === '421900' && r.info.matricule === '9339-23-3535-7-002-0067', r);
r = await lookupAddress(provider, '1806 boulevard de Sainte-Adèle, Sainte-Adèle');
check('Sainte-Adèle 1806', r.ok && r.info.valTotal === '332700' && r.info.year === '1955', r);
r = await lookupAddress(provider, '766 avenue Johnson, Mont-Royal');
check('Johnson 766', r.ok && r.info.year === '1954' && r.info.valTotal === '1308800' && r.info.area === '182.3', r);
r = await lookupAddress(provider, '1348 rue Michel-Brouillet, Chambly');
check('Chambly 1348', r.ok && r.info.valTotal === '581900', r);
r = await lookupAddress(provider, '1635 rue de Madrid, Saint-Hubert');
check('Madrid 1635 via Saint-Hubert alias', r.ok && r.info.valTotal === '453900' && /Longueuil/.test(r.canonical), r);
r = await lookupAddress(provider, '3131 boulevard Saint-Martin Ouest, Laval');
check('Laval Saint-Martin 3131', r.ok && r.info.valTotal === '14033600', r);
r = await lookupAddress(provider, '403-1188 rue Saint-Antoine Ouest, Montréal');
check('Saint-Antoine 403-1188', r.ok && r.info.valTotal === '460400' && r.info.buildingUnits === 593, r);
r = await lookupAddress(provider, '11 rue Abel, Saint-Philippe');
check('Saint-Philippe 11 Abel', r.ok && r.info.valTotal === '409700' && r.info.year === '1967', r);
r = await lookupAddress(provider, '10 rue de la Berge, Saint-Philippe');
check('Saint-Philippe Berge absent in pack data (matches Python reference)', !r.ok && r.reason === 'notfound', r);

// 候选 / 未找到
r = await lookupAddress(provider, '100 rue Principale');
check('Principale no city -> candidates multi-city', !r.ok && r.reason === 'candidates' && r.candidates.length > 1 &&
  new Set(r.candidates.map((c) => c.muniCode)).size > 1, r);
r = await lookupAddress(provider, '999999 rue Inexistante, Montréal');
check('Inexistante -> not ok', !r.ok, r);
r = await lookupAddress(provider, 'pas une adresse');
check('garbage -> addrformat', !r.ok && r.reason === 'addrformat', r);

// 邮编
let p = await lookupPostal(provider, 'H4P 1C3');
check('postal H4P1C3 has 766 Johnson', p.ok && p.addresses.some((a) => a.civic === '766' && /Johnson/.test(a.street) && a.city === 'Mont-Royal'), p.addresses && p.addresses.length);
console.log('   H4P1C3 count:', p.count);
p = await lookupPostal(provider, 'J8B0K2');
check('postal J8B0K2 has 1806 Sainte-Adèle', p.ok && p.addresses.some((a) => a.civic === '1806' && /Sainte-Adèle/.test(a.street)), p.count);
console.log('   J8B0K2 count:', p.count);
p = await lookupPostal(provider, 'H3W0B3');
check('postal H3W0B3 Mackenzie units >= 200', p.ok && p.count >= 200 && p.addresses.some((a) => a.civic === '5175' && a.unit === '210'), p.count);
console.log('   H3W0B3 count:', p.count);
p = await lookupPostal(provider, 'XXX');
check('postal bad code', !p.ok && p.reason === 'badcode', p);

r = await lookupAddress(provider, '1768 Chem. Lucerne');
check('Chem. abbreviation (Lucerne)', r.ok && r.info.year === '1952' && r.info.valTotal === '1269900', r);
r = await lookupAddress(provider, '1768 Ch. Lucerne');
check('Ch. abbreviation (Lucerne)', r.ok && r.info.valTotal === '1269900', r);

console.log(fails ? ('FAILURES: ' + fails) : 'ALL PASS');
process.exit(fails ? 1 : 0);
