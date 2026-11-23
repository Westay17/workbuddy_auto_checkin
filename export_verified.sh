#!/bin/zsh
# export_verified.sh —— 带校验的 token 导出：确认凭据已切到新账号、且 token 真的能用，才写入 Secret
# 用法：./export_verified.sh <账号序号>      （例如 2 或 3）
# 流程：先等凭据文件反映「非主账号」，再解 token 实测签到接口，200 才写 Secret
set -e
N="${1:?用法: ./export_verified.sh 2}"
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
export GH_TOKEN="$(cat "$HOME/.workbuddy/gh_oauth_token")"
AUTH="$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info"
MAIN_INFO="$HOME/.workbuddy/session_slots/main/workbuddy-desktop.info"

uid_of() { python3 -c "
import json,sys
try:
    d=json.load(open(sys.argv[1])); print(d.get('account',{}).get('uid',''))
except Exception: print('')
" "$1"; }

MAIN_UID=$(uid_of "$MAIN_INFO")
[ -n "$MAIN_UID" ] && echo "（主账号 uid: ${MAIN_UID:0:8}***，将校验导出对象不等于它）"

echo ""
echo "== 等待凭据切到新账号 =="
for i in {1..12}; do
  if [ ! -f "$AUTH" ]; then echo "  [$i] 凭据文件不存在（可能正在写盘）"; sleep 3; continue; fi
  CUR_UID=$(uid_of "$AUTH")
  echo "  [$i] 当前凭据 uid: ${CUR_UID:0:8}***"
  if [ -n "$CUR_UID" ] && [ "$CUR_UID" != "$MAIN_UID" ]; then
    echo "  ✓ 已切换到新账号"
    break
  fi
  sleep 4
done

if [ "$CUR_UID" = "$MAIN_UID" ]; then
  echo ""
  echo "⚠️ 凭据文件仍是主账号 —— 请确认：已在 WorkBuddy 里退出登录，并扫码登录了账号$N"
  echo "   登录完成后重新运行：./export_verified.sh $N"
  exit 1
fi

echo ""
echo "== 实测 token 是否可用 =="
TOK=$(WORKBUDDY_EXE="/Applications/WorkBuddy.app/Contents/MacOS/Electron" \
      WORKBUDDY_AUTH_FILE="$AUTH" python3 refresh_token.py 2>/dev/null \
      | sed -n '/----- 以下为 token -----/,/----- 以上为 token -----/p' | sed '1d;$d')
[ -n "$TOK" ] || { echo "❌ 解密失败"; exit 1; }
echo "  token 长度: ${#TOK}"

OK=0
for i in {1..5}; do
  CODE=$(curl -s -o /tmp/wbv.json -w '%{http_code}' -X POST \
    "https://copilot.tencent.com/v2/billing/meter/checkin-activity-status" \
    -H "Authorization: Bearer $TOK" -H "Content-Type: application/json" \
    -H "Accept: application/json" -H "User-Agent: WorkBuddy" \
    --data '{}' --max-time 20)
  echo "  第 $i 次探测: HTTP $CODE"
  if [ "$CODE" = "200" ]; then OK=1; head -c 220 /tmp/wbv.json; echo; break; fi
  sleep 4
done
rm -f /tmp/wbv.json

if [ "$OK" != "1" ]; then
  echo ""
  echo "❌ token 实测不可用，未写入 Secret。请确认 WorkBuddy 已真正登录账号$N 后重试。"
  exit 1
fi

echo ""
echo "== 写入 GitHub Secret WB_ACCESS_TOKEN_$N =="
printf '%s' "$TOK" | gh secret set "WB_ACCESS_TOKEN_$N" --repo Westay17/workbuddy_auto_checkin
echo "✅ 账号$N 已写入并在实测中有效"
echo ""
echo "下一步：在 WorkBuddy 退出登录 → 扫码登录下一个账号 → 运行 ./export_verified.sh 下一个序号"
