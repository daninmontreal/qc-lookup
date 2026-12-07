// Worker 入口冒烟测试：假 KV（文件系统）+ 真 fetch 处理函数。
// 运行：node test/test_worker.mjs
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import worker from '../src/index.js';

const DATA = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'data');
const env = {
  QC: {
    async get(key) {
      const [kind, num] = key.split(':');
      try {
        return await readFile(path.join(DATA, kind, num + '.txt'), 'utf-8');
      } catch {
        return null;
      }
    },
  },
};

let fails = 0;
function check(name, cond, extra) {
  console.log((cond ? 'ok' : 'FAIL') + ' - ' + name + (cond ? '' : ' :: ' + extra));
  if (!cond) fails++;
}

let res = await worker.fetch(new Request('https://x/health'), env);
check('health', res.status === 200 && (await res.json()).ok === true);

res = await worker.fetch(new Request('https://x/'), env);
const html = await res.text();
check('test page at /', res.status === 200 && /text\/html/.test(res.headers.get('Content-Type')) && html.includes('id="q"') && html.includes('/api/postal'), res.status);

res = await worker.fetch(new Request('https://x/api/postal?code=H4P1C3', { headers: { Origin: 'https://daninmontreal.github.io' } }), env);
let body = await res.json();
check('postal via worker', res.status === 200 && body.count === 9, JSON.stringify(body).slice(0, 120));
check('CORS allowed origin', res.headers.get('Access-Control-Allow-Origin') === 'https://daninmontreal.github.io', res.headers.get('Access-Control-Allow-Origin'));

res = await worker.fetch(new Request('https://x/api/lookup?address=' + encodeURIComponent('766 avenue Johnson, Mont-Royal')), env);
body = await res.json();
check('lookup via worker', body.ok === true && body.info.valTotal === '1308800', JSON.stringify(body).slice(0, 160));

res = await worker.fetch(new Request('https://x/api/lookup'), env);
check('lookup missing address -> 400', res.status === 400);

res = await worker.fetch(new Request('https://x/nope'), env);
check('unknown route -> 404', res.status === 404);

console.log(fails ? ('FAILURES: ' + fails) : 'ALL PASS');
process.exit(fails ? 1 : 0);
