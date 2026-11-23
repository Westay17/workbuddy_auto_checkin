#!/bin/zsh
# setup_accounts.sh —— 一次性向导：把 2 个副账号的 token 全部写入 GitHub Secret
#
# 设计：
#   · 主账号登录态已存在槽位 main（session_helper.sh 负责搬运），全程不丢
#   · 每一步都用 read 等你按回车，你可以慢慢扫码，脚本不会自己往下跑
#   · 全程不点客户端里的「退出登录」——只搬本地文件，服务端会话不会被吊销
#   · 任何一步失败，重跑本脚本即可；主账号用 ./session_helper.sh restore main 随时恢复
set -e
cd "$(dirname "$0")"

echo "=============================================="
echo " WorkBuddy 多账号配置向导（账号2 + 账号3）"
echo "=============================================="
echo "主账号登录态已备份为槽位 [main]，随时可恢复，无需再次扫码。"
echo "接下来每次切换，WorkBuddy 会自动退出并重启，属于正常现象。"
echo ""

echo ""
read -r "?确认开始？按回车后 WorkBuddy 会立即退出并重启到登录页（本对话会暂时中断）... " _

# ---------- 准备：把主账号登录态挪进槽位，留出干净登录页 ----------
if [ -f "$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info" ]; then
  echo "▶ 第 0 步：移走当前登录态（已备份在 main 槽位），WorkBuddy 将重启到登录页"
  ./session_helper.sh stash __tmp
else
  echo "▶ 当前已是未登录状态，跳过第 0 步"
fi
echo ""

# ---------- 账号 2 ----------
echo "▶ 第 1 步：请在 WorkBuddy 登录页扫描【账号2】的二维码完成登录"
read -r "?登录成功后回到这里按回车，继续导出账号2 token... " _
echo ""
./add_account.sh 2
echo ""
echo "▶ 保存账号2 的登录态到槽位 [a2]，并重启到登录页"
./session_helper.sh stash a2
echo ""

# ---------- 账号 3 ----------
echo "▶ 第 2 步：请扫描【账号3】的二维码完成登录"
read -r "?登录成功后按回车，继续导出账号3 token... " _
echo ""
./add_account.sh 3
echo ""
echo "▶ 保存账号3 的登录态到槽位 [a3]"
./session_helper.sh stash a3
echo ""

# ---------- 回主账号 ----------
echo "▶ 第 3 步：恢复主账号登录态（不需要扫码）"
read -r "?按回车恢复主账号... " _
./session_helper.sh restore main
echo ""

rm -rf "$HOME/.workbuddy/session_slots/__tmp"
echo "=============================================="
echo " ✅ 全部完成"
echo "   · 账号1（主）：Secret WB_ACCESS_TOKEN"
echo "   · 账号2：Secret WB_ACCESS_TOKEN_2"
echo "   · 账号3：Secret WB_ACCESS_TOKEN_3"
echo " 三个账号现在都会在每天定时任务里自动签到，飞书卡片带账号标签。"
echo " 若 WorkBuddy 窗口没自动回来，手动打开 App 即可（已是主账号登录态）。"
echo "=============================================="
