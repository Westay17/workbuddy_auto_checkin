#!/bin/zsh
# fix_accounts.sh —— 一次性修好账号2、账号3 的 token（带三重校验，绝不再写死 token）
#
# 校验链：① 凭据文件里的 uid 必须不是主账号、也不是刚导过的账号
#         ② 解密出来的 token 必须实测签到接口返回 200
#         ③ 两条都通过才写 GitHub Secret
#
# 用法：./fix_accounts.sh
set -e
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
export GH_TOKEN="$(cat "$HOME/.workbuddy/gh_oauth_token")"
REPO="Westay17/workbuddy_auto_checkin"
AUTH="$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info"
MAIN_INFO="$HOME/.workbuddy/session_slots/main/workbuddy-desktop.info"
DONE_FILE="/tmp/wb_fix_done_uids"
: > "$DONE_FILE"

uid_of() {
  python3 -c "
import json,sys
try:
    d=json.load(open(sys.argv[1])); print(d.get('account',{}).get('uid',''))
except Exception: print('')
" "$1"
}

MAIN_UID=$(uid_of "$MAIN_INFO")
if [ -z "$MAIN_UID" ]; then
  echo "⚠️ 找不到主账号基准（$MAIN_INFO），改用当前凭据作为基准"
  MAIN_UID=$(uid_of "$AUTH")
fi
echo "主账号 uid: ${MAIN_UID:0:8}***  （导出对象必须不等于它）"

export_one() {
  local N="$1"
  echo ""
  echo "──────────────────────────────────────────────"
  echo "  账号$N：请在 WorkBuddy 里「退出登录」→ 扫码登录【你的第 $N 个号】"
  echo "  登录进主界面后，回到这个终端按回车（我会自动校验，不需要你判断）"
  echo "──────────────────────────────────────────────"
  read -r _

  local CUR_UID="" TRIES=0
  while [ $TRIES -lt 20 ]; do
    TRIES=$((TRIES+1))
    CUR_UID=$(uid_of "$AUTH")
    if [ -n "$CUR_UID" ] && [ "$CUR_UID" != "$MAIN_UID" ] && ! grep -qx "$CUR_UID" "$DONE_FILE" 2>/dev/null; then
      echo "  ✓ 检测到新账号登录：uid ${CUR_UID:0:8}***"
      break
    fi
    if [ -n "$CUR_UID" ] && grep -qx "$CUR_UID" "$DONE_FILE" 2>/dev/null; then
      echo "  ✗ 这个账号刚刚已经导过了，请换另一个号登录"
      echo "    按回车重试..."; read -r _
      TRIES=0; continue
    fi
    if [ "$CUR_UID" = "$MAIN_UID" ]; then
      echo "  [${TRIES}/20] 还是主账号 —— 请先退出登录，扫码登录账号$N"
    else
      echo "  [${TRIES}/20] 凭据尚未写盘，等待..."
    fi
    sleep 4
  done

  if [ -z "$CUR_UID" ] || [ "$CUR_UID" = "$MAIN_UID" ]; then
    echo "❌ 没等到账号$N 登录，跳过（可稍后重跑本脚本）"
    return 1
  fi

  local TOK="" OK=0
  for i in 1 2 3 4 5; do
    TOK=$(WORKBUDDY_EXE="/Applications/WorkBuddy.app/Contents/MacOS/Electron" \
          WORKBUDDY_AUTH_FILE="$AUTH" python3 refresh_token.py 2>/dev/null \
          | sed -n '/----- 以下为 token -----/,/----- 以上为 token -----/p' | sed '1d;$d')
    if [ -z "$TOK" ]; then echo "  第 $i 次解密：失败，重试"; sleep 4; continue; fi
    CODE=$(curl -s -o /tmp/wbf.json -w '%{http_code}' -X POST \
      "https://copilot.tencent.com/v2/billing/meter/checkin-activity-status" \
      -H "Authorization: Bearer $TOK" -H "Content-Type: application/json" \
      -H "Accept: application/json" -H "User-Agent: WorkBuddy" \
      --data '{}' --max-time 20)
    echo "  第 $i 次实测：HTTP $CODE（token 长度 ${#TOK}）"
    if [ "$CODE" = "200" ]; then
      OK=1
      echo -n "  账号积分快照："
      python3 -c "
import json
d=json.load(open('/tmp/wbf.json')).get('data',{})
print('累计 %s / 今日 %s / 连签 %s 天' % (d.get('total_credits'), d.get('today_credit'), d.get('streak_days')))
" 2>/dev/null || echo "(解析失败)"
      break
    fi
    sleep 5
  done
  rm -f /tmp/wbf.json

  if [ "$OK" != "1" ]; then
    echo "❌ token 实测不可用，未写入 Secret（不会污染现有配置）"
    return 1
  fi

  printf '%s' "$TOK" | gh secret set "WB_ACCESS_TOKEN_$N" --repo "$REPO"
  echo "$CUR_UID" >> "$DONE_FILE"
  echo "✅ 账号$N 已写入 Secret，且实测有效（uid ${CUR_UID:0:8}***）"
  return 0
}

echo ""
echo "=============================================="
echo "  一键修好账号2 / 账号3（各扫一次码即可）"
echo "  每一步我都会实测接口，只写真正能用的 token"
echo "=============================================="

export_one 2 || true
export_one 3 || true

echo ""
echo "──────────────────────────────────────────────"
echo "  最后一步：退出登录 → 让朋友扫回他的号（主账号）"
echo "  主账号 Secret 一直有效，签到不受任何影响"
echo "──────────────────────────────────────────────"
echo ""
echo "已修复的账号数：$(wc -l < "$DONE_FILE" | tr -d ' ')"
echo "当前 Secrets："
gh secret list --repo "$REPO"
echo ""
echo "完成后回 WorkBuddy 说一声「修好了」，我会立刻触发一次三账号运行验证。"
