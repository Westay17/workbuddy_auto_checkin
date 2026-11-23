#!/bin/zsh
# probe_account.sh —— 只读诊断：当前登录的是哪个账号、token 能否调通签到接口
# 用法：./probe_account.sh
# 不写入任何 Secret，不修改任何文件
set -e
cd "$(dirname "$0")"
AUTH="$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info"

if [ ! -f "$AUTH" ]; then echo "❌ 未找到凭据文件（当前未登录）"; exit 1; fi

echo "== 1. 凭据文件记录的账号 =="
python3 - "$AUTH" <<'PY'
import json, sys, time
d = json.load(open(sys.argv[1]))
a, au = d.get('account', {}), d.get('auth', {})
uid, uin = str(a.get('uid', '?')), str(a.get('uin', '?'))

def mask(s):
    return s[:8] + '***' + s[-4:] if len(s) > 12 else s
print('  uid :', mask(uid))
print('  uin :', mask(uin))
exp = au.get('expiresAt')
if exp:
    left = (exp / 1000 - time.time()) / 86400
    print('  accessToken 剩余有效期: %.1f 天' % left)
rtype = au.get('tokenType')
print('  tokenType:', rtype, '| domain:', au.get('domain'))
print('  token 是加密信封:', isinstance(au.get('accessToken'), dict))
PY

echo ""
echo "== 2. 解出 token（不打印内容）=="
TOK=$(WORKBUDDY_EXE="/Applications/WorkBuddy.app/Contents/MacOS/Electron" \
      WORKBUDDY_AUTH_FILE="$AUTH" \
      python3 refresh_token.py 2>/dev/null \
      | sed -n '/----- 以下为 token -----/,/----- 以上为 token -----/p' | sed '1d;$d')
if [ -z "$TOK" ]; then echo "❌ 解密失败"; exit 1; fi
echo "  token 长度: ${#TOK}"

echo ""
echo "== 3. 直接调用签到状态接口 =="
CODE=$(curl -s -o /tmp/wb_probe.json -w '%{http_code}' -X POST \
  "https://copilot.tencent.com/v2/billing/meter/checkin-activity-status" \
  -H "Authorization: Bearer $TOK" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json" \
  -H "User-Agent: WorkBuddy" \
  --data '{}' --max-time 20)
echo "  HTTP $CODE"
head -c 500 /tmp/wb_probe.json; echo
rm -f /tmp/wb_probe.json

if [ "$CODE" = "200" ]; then
  echo ""
  echo "✅ token 有效：这个账号可以正常签到"
else
  echo ""
  echo "❌ token 被拒（HTTP $CODE）：说明这个 token 所属会话已失效，需要重新登录导出"
fi
