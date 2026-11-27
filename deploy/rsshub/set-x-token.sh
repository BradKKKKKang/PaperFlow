#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="$DIR/.env"

if [[ $# -lt 1 || -z "${1// }" ]]; then
  echo "用法: $0 <你的_X_auth_token> [可选_PROXY_URI]"
  echo "示例: $0 0123456789abcdef0123456789abcdef01234567"
  exit 1
fi

TOKEN="$1"
PROXY="${2:-}"

umask 077
{
  echo "TWITTER_AUTH_TOKEN=${TOKEN}"
  if [[ -n "$PROXY" ]]; then
    echo "PROXY_URI=${PROXY}"
  fi
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"

echo "已写入 $ENV_FILE (权限 600)，正在重启本地 RSSHub..."
cd "$DIR"
docker compose up -d --force-recreate rsshub

echo "等待 RSSHub 就绪..."
for _ in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:1200/healthz >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "正在测试 X 路由 (/twitter/user/physical_int)..."
HTTP_CODE=$(curl -sS -o /tmp/rsshub_x_test.xml -w "%{http_code}" http://127.0.0.1:1200/twitter/user/physical_int || true)
if [[ "$HTTP_CODE" == "200" ]]; then
  echo "成功! HTTP 200，已抓到 RSS 内容 ($(wc -c < /tmp/rsshub_x_test.xml) bytes)。"
  echo "现在可在 PaperFlow 网页左下角点击「同步」，X 分类将自动开始收录推文！"
else
  echo "测试返回 HTTP ${HTTP_CODE}，响应摘要："
  head -c 400 /tmp/rsshub_x_test.xml || true
  echo ""
fi
rm -f /tmp/rsshub_x_test.xml
