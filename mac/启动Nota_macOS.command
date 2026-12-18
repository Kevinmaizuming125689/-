#!/usr/bin/env bash
set -euo pipefail

# 双击即可在 macOS 上直接以源码运行 Nota 桌面版（首次运行会自动安装依赖）
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

if [ ! -d ".venv_mac" ]; then
  echo "首次启动：正在初始化 Python 虚拟环境并安装依赖（约需 1-3 分钟）..."
  python3 -m venv .venv_mac
  source .venv_mac/bin/activate
  python -m pip install --upgrade pip
  pip install -r requirements.txt
else
  source .venv_mac/bin/activate
fi

python nota_desktop.py
