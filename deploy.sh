#!/usr/bin/env bash
# 一键部署（在 Codespace 里运行）：
#   ./deploy.sh            用脚本所在目录下的 qc-packs.zip
#   ./deploy.sh <zip 路径>  用指定的包
#   ./deploy.sh --fetch    自动拉取 Actions 最近一次成功构建的包（冒烟包会被拦下）
# 自动完成：检查数据包 → 生成分块 → 检查登录 → 建 KV → 上传数据 → 部署 → 自检。
# 数据包 qc-packs.zip 由本仓库的 GitHub Actions「Build province index pack」生成：
# 跑完后把产物下载到本目录，再运行本脚本（MontrealInsturance 已停维护，不再从那边下载）。
# 中途只需配合一次 wrangler login 的浏览器授权。
set -e
cd "$(dirname "$0")"

# 1) 数据包（本仓库 Actions 构建）
REPO="daninmontreal/qc-lookup"
if [ "${1:-}" = "--fetch" ]; then
  echo "== 从 GitHub Actions 拉取最近一次成功构建的包…"
  RID=$(gh run list --repo "$REPO" --workflow "Build province index pack" --status success --limit 1 --json databaseId --jq '.[0].databaseId' 2>/dev/null || true)
  if [ -z "$RID" ] || [ "$RID" = "null" ]; then
    echo "✗ 没找到成功的构建运行（或 gh 未登录）。先到 Actions 页跑一次构建（limit 留 0）。"
    exit 1
  fi
  FETCH_DIR=$(mktemp -d)
  if ! gh run download "$RID" --repo "$REPO" --name qc-packs --dir "$FETCH_DIR"; then
    echo "✗ 产物下载失败（运行 #$RID）。"
    exit 1
  fi
  PACK="$FETCH_DIR/qc-packs.zip"
  SIZE=$(stat -c %s "$PACK")
  echo "== 已下载运行 #$RID 的产物（$((SIZE / 1048576)) MB）"
  if [ "$SIZE" -lt 41943040 ]; then
    echo "✗ 这个包只有 $((SIZE / 1048576)) MB，像是 limit 冒烟测试包，不能用来部署（会把服务数据冲成几个城市）。"
    echo "  先跑一次 limit 留 0 的全量构建，再用 --fetch。"
    exit 1
  fi
else
  PACK="${1:-./qc-packs.zip}"
  if [ ! -f "$PACK" ]; then
    echo "✗ 找不到数据包：$PACK"
    echo "  先到 GitHub 仓库的 Actions 页跑一次「Build province index pack」，"
    echo "  把产物 qc-packs.zip 下载下来，再重跑：./deploy.sh [它的路径]（或用 ./deploy.sh --fetch 自动拉取）"
    exit 1
  fi
  echo "== 数据包：$PACK"
fi

# 2) 生成分块（data/ 已生成就跳过）
if [ -z "$(ls data/roll/*.txt 2>/dev/null)" ]; then
  echo "== 生成数据分块（约 1 分钟）…"
  python3 prep/prep_data.py "$PACK"
fi

# 3) wrangler 登录检查
if ! npx wrangler whoami >/dev/null 2>&1; then
  echo "== 请先登录 Cloudflare（会打开浏览器授权页）…"
  npx wrangler login
fi

# 4) KV namespace：wrangler.toml 里还没有 id 就新建并写回
if grep -q REPLACE_WITH_YOUR_KV_NAMESPACE_ID wrangler.toml; then
  echo "== 创建 KV namespace…"
  OUT=$(npx wrangler kv namespace create QC)
  echo "$OUT"
  NSID=$(echo "$OUT" | grep -oE 'id = "[a-f0-9]+"' | head -1 | sed 's/.*"\(.*\)".*/\1/')
  if [ -z "$NSID" ]; then
    echo "✗ 没能从 wrangler 输出里读出 namespace id。请手动把 id 填进 wrangler.toml 后重跑 ./deploy.sh"
    exit 1
  fi
  sed -i "s/REPLACE_WITH_YOUR_KV_NAMESPACE_ID/$NSID/" wrangler.toml
  echo "== KV id 已写入 wrangler.toml"
fi

# 5) 上传数据分块
echo "== 上传数据（56 个分块，几分钟）…"
./upload.sh

# 6) 部署 + 自检
echo "== 部署 Worker…"
DEPLOY_OUT=$(npx wrangler deploy 2>&1)
echo "$DEPLOY_OUT"
URL=$(echo "$DEPLOY_OUT" | grep -oE 'https://[a-zA-Z0-9.-]+\.workers\.dev' | head -1)
if [ -n "$URL" ]; then
  echo "== 自检：$URL/api/postal?code=H4P1C3"
  sleep 5
  RESP=$(curl -s "$URL/api/postal?code=H4P1C3" || true)
  echo "$RESP" | head -c 300; echo
  if echo "$RESP" | grep -q '"count":9'; then
    echo "✓ 部署成功！测试页：$URL （搜 H4P1C3 应列出 9 个地址）"
  else
    echo "⚠ 自检没通过（可能 KV 还在同步，等 1 分钟后手动打开 $URL 试）"
  fi
else
  echo "✓ 部署命令已完成（没解析出地址，请看上面的输出找 workers.dev 地址）"
fi
