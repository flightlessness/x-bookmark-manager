#!/bin/sh
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null; then
  echo "请先从 https://www.python.org/downloads/ 安装 Python 3.11 或更新版本。 Install Python 3.11 or later."
elif python3 start.py "$@"; then
  exit 0
fi
echo "启动失败。按回车关闭。 Press Enter to close."
read -r answer
exit 1
