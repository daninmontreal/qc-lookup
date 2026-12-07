# CourtiaQC 地址查询服务（Cloudflare Workers + KV） (https://qc-lookup.daninmontreal.workers.dev)

客户在 CourtiaQC 表单里输入邮编选地址、或输入地址，服务端查魁省公开评估卷，
自动返回建造年份、建筑面积、层数、户数、占地、地块号、评估值，免去手填。
服务无状态、不存任何客户数据（查的是公开记录，和 VIN 发去 NHTSA 解码同理）。

## 结构

- `src/index.js` — Worker 入口：`/api/postal?code=`、`/api/lookup?address=`、`/health`
- `src/page.js` — 测试页（服务根路径 `/`）：只有一个搜索框，输邮编列地址、输地址查评估卷，多结果点选，底部可展开原始 JSON；支持 `?q=H4P1C3` 打开即查
- `src/lookup.js` — 查询核心（移植自 build_index_pack.py 已验证的查询逻辑；
  块内二分查找，适配 Worker 免费版 10ms CPU 上限）
- `src/roots.js` / `src/directory.js` — 由 prep 生成：分块根索引 + 1,105 市目录
- `data/roll/*.txt`（33 块）、`data/postal/*.txt`（23 块）— 由 prep 生成，共约 447 MB，
  上传到 KV（键 `roll:NNN` / `postal:NNN`，单块 ≤8 MB，KV 单值上限 25 MB）
- `prep/prep_data.py` — 从 qc-packs.zip 生成数据分块
- `test/` — 本地测试（19 个评估卷/邮编用例 + Worker 冒烟），`node test/test_lookup.mjs`

## 免费额度对照（Cloudflare 免费版）

| 资源 | 免费额度 | 本服务用量 |
|---|---|---|
| Workers 请求 | 10 万/天 | 每次查询 1 次 |
| KV 读取 | 10 万/天 | 每次查询 1–3 次 |
| KV 存储 | 1 GB | 约 447 MB |
| KV 写入 | 1,000/天 | 部署时 56 个键，一次性 |

不需要绑信用卡。

## 把项目上传到 GitHub

1. 在 GitHub 网页上新建一个**空仓库**（如 `qc-lookup-service`），不要勾选 “Add a README”（保持空仓）。
2. 在自己电脑上把完整包解压，然后用 git 推上去（不要用网页上传，见下方注意）：

   ```bash
   git clone https://github.com/daninmontreal/qc-lookup-service.git
   # 把解压出的 qc-lookup-service 里的全部文件拷进 clone 出来的文件夹（连同隐藏文件 .gitignore）
   cd qc-lookup-service
   git add -A
   git commit -m "qc-lookup-service"
   git push
   ```

   备选：直接在该仓库的 Codespace 里把完整包拖进文件区，再在终端 `git add -A && git commit -m "qc-lookup-service" && git push`，效果一样。

注意：
- **qc-packs.zip 有 84 MB，超过 GitHub 网页上传的单文件 25 MB 上限，所以必须用 git 推**；git 推送的单文件硬上限是 100 MB，能过（超过 50 MB 会有个警告，无视即可），推送可能要几分钟。
- **data/ 不用传**：已写进 `.gitignore`——那是部署时自动生成的 447 MB 分块，不进仓库。
- 不要用 Git LFS 装这个 zip：部署脚本需要的是原始文件，LFS 会把它换成指针文件，反而坏事。

## 部署（在 Codespace 里做最顺）

**一键版**：把项目放进 GitHub 仓库、Codespace 打开后，只跑一条命令：

```bash
./deploy.sh
```

它自动完成下面 2–7 步（生成分块 → 建 KV → 上传 → 部署 → 自检；数据包 qc-packs.zip 已随项目附带，工程自成一体，不依赖外部下载），
中途只需配合一次 `wrangler login` 的浏览器授权。手动版步骤如下：


1. 在 Codespace 中打开上面这个仓库。
2. 生成数据（qc-packs.zip 已在项目根目录）：
   `python3 prep/prep_data.py <qc-packs.zip 的路径>`（约 1 分钟）
3. `npx wrangler login`（浏览器授权 Cloudflare 账号，没有就先注册，免费）
4. `npx wrangler kv namespace create QC` — 把输出的 `id` 填进 `wrangler.toml`
5. `./upload.sh`（上传 56 个数据分块，几分钟）
6. `npx wrangler deploy` — 得到地址，如 `https://qc-lookup.<你的子域>.workers.dev`
7. 验证：浏览器打开服务根地址 `<地址>/` 就是测试页，搜 H4P1C3 应列出 9 个地址；接口 `<地址>/api/postal?code=H4P1C3` 应返回 9 个地址；
   `<地址>/api/lookup?address=766 avenue Johnson, Mont-Royal` 应返回评估值 1308800。

部署后把 workers.dev 地址发给 Muse，表单那边再接上。

## 接口

- `GET /api/postal?code=H4P1C3` →
  `{ok, code, count, truncated, addresses: [{civic, street, unit, city, cityCode}]}`
- `GET /api/lookup?address=766 avenue Johnson, Mont-Royal`（可选 `&cityCode=66117`）→
  命中：`{ok: true, info: {year, area, floors, units, lot, matricule, valL, valB, valTotal, valPrev, buildingUnits?}, muni, canonical}`
  多个：`{ok: false, reason: "candidates", candidates: [...]}`
  其他：`reason: notfound | mamhmuni | addrformat`

## 数据更新

评估卷每年更新：重新生成 qc-packs.zip 后，重跑第 2 步 + `./upload.sh` 覆盖即可。
