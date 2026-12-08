#!/usr/bin/env bash
# 天气采集与大模型日报系统 - 启动脚本（macOS / Linux）
set -e
cd "$(dirname "$0")"

# 依次尝试候选解释器，选出第一个依赖齐全的
PY=""
for CAND in python3 python "$HOME/.workbuddy/binaries/python/envs/default/bin/python"; do
    if command -v "$CAND" >/dev/null 2>&1 && "$CAND" -c "import flask, pandas, bs4, requests" >/dev/null 2>&1; then
        PY="$CAND"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "[错误] 没找到已装好依赖的 Python。"
    echo "请先执行: python3 -m pip install -r requirements.txt"
    exit 1
fi

echo "[1/2] 解释器: $PY"
"$PY" cli.py init
echo "[2/2] 启动服务: http://127.0.0.1:8000  (Ctrl+C 停止)"
exec "$PY" server.py
