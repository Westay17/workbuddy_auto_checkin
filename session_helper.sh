#!/bin/zsh
# session_helper.sh —— WorkBuddy 多账号切换助手（本机用，不进仓库）
#
# 原理：WorkBuddy 的登录态就在
#   ~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/
# 把这个目录搬走，客户端启动就是未登录状态（可扫新码登录别的账号）；
# 把备份的目录放回去，客户端启动直接恢复原账号登录态（无需扫码，
# accessToken 28 天 / refreshToken 60 天内有效，服务端从未注销过）。
#
# 全程不点客户端里的「退出登录」，避免服务端吊销会话。
#
# 用法：
#   ./session_helper.sh stash  <名字>    # 退出 App → 存好当前登录态到槽位 → 重启 App（出现扫码登录）
#   ./session_helper.sh restore <名字>   # 退出 App → 当前登录态另存 → 恢复指定槽位 → 重启 App
#   ./session_helper.sh list             # 查看已有槽位
#   ./session_helper.sh status           # 看当前 auth 目录里是哪个账号（uid 前缀）
set -e
AUTH_DIR="$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth"
SLOTS="$HOME/.workbuddy/session_slots"
APP="WorkBuddy"
mkdir -p "$SLOTS"

quit_app() {
  osascript -e "quit app \"$APP\"" 2>/dev/null || true
  for i in {1..10}; do
    pgrep -x "$APP" >/dev/null || break
    sleep 1
  done
  pgrep -x "$APP" >/dev/null && pkill -x "$APP" && sleep 2 || true
}

launch_app() { open -a "$APP"; }

show_status() {
  python3 - "$1" <<'PYEOF'
import json, sys, os
p = os.path.join(sys.argv[1], "workbuddy-desktop.info")
if not os.path.exists(p):
    print("  (空 —— 未登录状态)")
else:
    try:
        d = json.load(open(p))
        acc = d.get("account") or {}
        uid = str(acc.get("uid", "?"))
        print("  uid:", uid[:8] + "***" + uid[-4:] if len(uid) > 12 else uid,
              "| uin:", str(acc.get("uin", "?"))[:5] + "***")
    except Exception as e:
        print("  (无法解析: %s)" % e)
PYEOF
}

case "$1" in
  stash)
    NAME="$2"; [ -n "$NAME" ] || { echo "用法: $0 stash <名字>"; exit 1; }
    [ -d "$AUTH_DIR" ] || { echo "auth 目录不存在，无需 stash"; launch_app; exit 0; }
    quit_app
    DEST="$SLOTS/$NAME"
    rm -rf "$DEST"
    mv "$AUTH_DIR" "$DEST"
    echo "已把当前登录态存入槽位 [$NAME]："
    show_status "$DEST"
    launch_app
    echo "WorkBuddy 已重启，应显示扫码登录页 —— 请登录目标账号，登录完成后运行:"
    echo "  ./session_helper.sh stash <下一个槽位名>   （继续切下一个账号）"
    echo "或登录完成后直接跑 ./add_account.sh N 导出 token，然后 ./session_helper.sh restore main 回主账号"
    ;;
  restore)
    NAME="$2"; [ -n "$NAME" ] || { echo "用法: $0 restore <名字>"; exit 1; }
    [ -d "$SLOTS/$NAME" ] || { echo "槽位 [$NAME] 不存在。已有槽位:"; ls "$SLOTS"; exit 1; }
    quit_app
    if [ -d "$AUTH_DIR" ]; then
      KEEP="$SLOTS/前一个登录态_$(date +%H%M%S)"
      mv "$AUTH_DIR" "$KEEP"
      echo "当前登录态已另存到槽位 [$KEEP]："
      show_status "$KEEP"
    fi
    cp -Rp "$SLOTS/$NAME" "$AUTH_DIR"
    echo "已恢复槽位 [$NAME]："
    show_status "$AUTH_DIR"
    launch_app
    echo "WorkBuddy 已重启 —— 应已回到该账号的登录态（无需扫码）。"
    ;;
  list)
    echo "已有槽位（$SLOTS）："
    for d in "$SLOTS"/*/; do
      [ -d "$d" ] || continue
      echo "▸ $(basename "$d")"
      show_status "$d"
    done
    ;;
  status)
    echo "当前生效的登录态（$AUTH_DIR）："
    show_status "$AUTH_DIR"
    ;;
  *)
    echo "用法: $0 {stash|restore|list|status} [名字]"; exit 1
    ;;
esac
