#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
echo "启动 Trader-Archives 本地服务: http://127.0.0.1:8787/"
exec python3 server.py "$@"
