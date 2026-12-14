#!/bin/sh
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null; then
  echo "请先从 https://www.python.org/downloads/ 安装 Python 3.11 或更新版本。"
elif python3 start.py "$@"; then
  exit 0
fi
echo "启动失败。按回车关闭。"
read -r answer
exit 1
