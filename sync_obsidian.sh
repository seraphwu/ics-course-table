#!/usr/bin/env bash
# 本機一鍵同步最新課表並匯出至 Obsidian Vault (預設 ~/dev/Vault/SHU)
# 用法範例：
#   ./sync_obsidian.sh
#   ./sync_obsidian.sh --year 115 --semester 1 --dry-run
#   ./sync_obsidian.sh --year 114 --semester 2 --out ~/dev/Vault/SHU

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo ">>> [1/2] 拉取最新課表 JSON..."
git pull --ff-only || echo "警告: git pull 跳過（可能為離線或有未提交變更）"

echo ">>> [2/2] 匯出至 Obsidian Vault..."
python3 export_obsidian.py "$@"
