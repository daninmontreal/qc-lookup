// 本地开发服务器：用文件系统冒充 KV，把 Worker 跑在 http://127.0.0.1:8096
// 用法：node test/dev_server.mjs，然后浏览器打开 http://127.0.0.1:8096/?q=H4P1C3
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import worker from '../src/index.js';

const DATA = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'data');
const cache = new Map();
const env = {
  QC: {
    async get(key) {
      if (cache.has(key)) return cache.get(key);
      const [kind, num] = key.split(':');
      try {
        const text = await readFile(path.join(DATA, kind, num + '.txt'), 'utf-8');
        cache.set(key, text);
        return text;
      } catch {
        return null;
      }
    },
  },
};

createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1:8096');
  const r = await worker.fetch(new Request(url, { method: req.method, headers: req.headers }), env);
  res.writeHead(r.status, Object.fromEntries(r.headers.entries()));
  res.end(await r.text());
}).listen(8096, () => console.log('dev server on http://127.0.0.1:8096'));
