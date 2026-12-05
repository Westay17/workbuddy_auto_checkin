#!/bin/zsh
# add_account.sh —— 智能账号登记（登录谁就认谁，自动填到对应位置）
#
# 用法：
#   ./add_account.sh              # 自动识别当前登录的账号 → 写入它的槽位 Secret + 更新花名册
#   ./add_account.sh --status     # 查看花名册：账号1/2/3 分别是谁、哪个是空位
#   ./add_account.sh --slot N     # 强制把当前账号登记到指定槽位（识别错了才用）
#
# 原理：accessToken 是 JWT，含 uid(账号唯一身份)/昵称/手机尾号。
# 脚本读本机当前登录态解出 uid，在 account_map.json 里查它属于账号几，
# 然后把 token 写进对应 Secret —— 你切换账号后不用再手动填 2 还是 3。
set -e
REPO="Westay17/workbuddy_auto_checkin"
cd "$(dirname "$0")"

export WORKBUDDY_EXE="/Applications/WorkBuddy.app/Contents/MacOS/Electron"
export WORKBUDDY_AUTH_FILE="$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info"
export GH_TOKEN="$(cat "$HOME/.workbuddy/gh_oauth_token" 2>/dev/null || true)"
export PATH="$HOME/.local/bin:$PATH"

python3 smart_add.py --repo "$REPO" "$@"
