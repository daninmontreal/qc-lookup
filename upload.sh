#!/usr/bin/env bash
# 把 data/ 下的分块上传到 KV（绑定 QC，见 wrangler.toml）。只需跑一次（数据更新时重跑）。
# 前置：已 npx wrangler login，且 wrangler.toml 里已填好 KV namespace id。
set -e
cd "$(dirname "$0")"
for f in data/roll/*.txt data/postal/*.txt; do
  kind=$(basename "$(dirname "$f")")
  num=$(basename "$f" .txt)
  echo "上传 $kind:$num"
  npx wrangler kv key put --remote --binding QC "$kind:$num" --path "$f"
done
echo "✓ 全部上传完成"
