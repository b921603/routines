#!/usr/bin/env bash
# git_push.sh — 本地推送韌性助手（遠端 origin config 累計6度被平台清空的對策）。
# 約定：① 變更先用 git commit 明列路徑（core-linux.node 永不 stage）
#       ② PAT 只走環境變數 GH_PAT——不寫進任何檔、收尾移除 remote
# 用法: GH_PAT=github_pat_... ./jobs/git_push.sh
set -euo pipefail
cd "$(dirname "$0")/.."
# 快照還原常把 exec 位重置成 644（content 不變）→ 開跑先自癒，否則 rebase 拒髒
chmod +x "$0" 2>/dev/null || true

: "${GH_PAT:?set GH_PAT (fine-grained PAT: Contents RW + Workflows RW)}"
URL="https://x-access-token:${GH_PAT}@github.com/b921603/routines.git"

STASHED=0
if ! git diff --quiet -- lib/native/core-linux.node 2>/dev/null; then
  git stash push -q -- lib/native/core-linux.node || true
  STASHED=1
fi

cleanup() {
  git remote remove origin 2>/dev/null || true
  if [ "$STASHED" = "1" ]; then git stash pop -q 2>/dev/null || true; fi
}
trap cleanup EXIT

git remote remove origin 2>/dev/null || true
git remote add origin "$URL"
git fetch origin main -q
git rebase origin/main
git push origin main
echo "pushed OK（remote 已於收尾移除，憑證不留在 config）"
