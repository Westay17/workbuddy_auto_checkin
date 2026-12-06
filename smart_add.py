#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
smart_add.py —— 智能账号登记：登录谁就认谁，自动填入对应槽位。

原理：
  WorkBuddy 的 accessToken 是 JWT，payload 里有 sub(uid)、nickname、
  preferred_username(手机号)。uid 是账号的唯一身份，永不重复。
  脚本读本机当前登录态 -> 解出 uid -> 在 account_map.json 里查这个 uid
  属于哪个槽位(账号1/2/3...) -> 把 token 写进对应的 GitHub Secret。

用法（由 add_account.sh 调用）：
  smart_add.py --repo OWNER/REPO --status              # 查看花名册
  smart_add.py --repo OWNER/REPO                       # 自动识别当前账号并登记
  smart_add.py --repo OWNER/REPO --slot 2              # 强制登记到账号2
  smart_add.py --repo OWNER/REPO --map-only            # 只更新花名册身份，不注入 token
"""
import base64
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MAP_PATH = os.path.join(HERE, "account_map.json")
REPO_DEFAULT = "Westay17/workbuddy_auto_checkin"
MAX_SLOTS = 5

sys.path.insert(0, HERE)
import refresh_token as rt


def log(msg):
    print(msg, flush=True)


def jwt_payload(token):
    """解 JWT payload（不做签名校验，仅读身份字段；token 本身来自本机加密凭据）。"""
    parts = token.split(".")
    if len(parts) != 3:
        raise SystemExit("token 不是 JWT，无法自动识别身份")
    p = parts[1]
    p += "=" * (-len(p) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception as e:
        raise SystemExit("JWT payload 解析失败：%s" % e)


def _decrypt(field):
    """把凭据字段（可能是加密信封）解成明文字符串。"""
    if not field:
        return None
    if isinstance(field, str):
        return field
    exe = rt.find_runtime()
    return rt.run_helper(exe, {"operation": "decrypt", "value": field})["accessToken"]


def current_identity():
    """从本机当前登录态解出 (uid, nickname, phone_tail, access_token, refresh_token)。"""
    auth_file = os.environ.get("WORKBUDDY_AUTH_FILE")
    if not auth_file:
        auth_file = rt.find_auth_file()
    if not auth_file:
        # macOS 默认路径兜底（refresh_token.py 的 candidates 偏 Windows）
        mac_default = os.path.expanduser(
            "~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info")
        if os.path.isfile(mac_default):
            auth_file = mac_default
    if not auth_file or not os.path.isfile(auth_file):
        raise SystemExit("未找到本机登录凭据，请先在 WorkBuddy 登录")
    session = rt.load_session(auth_file)
    token = _decrypt(session.get("auth", {}).get("accessToken"))
    if not token:
        raise SystemExit("凭据文件缺少 accessToken，请先登录")
    # 长效 refreshToken（WorkBuddy 5.6.2+ 加密信封，本机客户端可解）
    refresh = _decrypt(session.get("auth", {}).get("refreshToken"))
    payload = jwt_payload(token)
    uid = payload.get("sub", "")
    if not uid:
        raise SystemExit("JWT 缺少 sub(uid)，无法识别账号")
    nickname = payload.get("nickname", "") or ""
    phone = payload.get("preferred_username", "") or ""
    phone_tail = phone[-4:] if phone.isdigit() else ""
    return uid, nickname, phone_tail, token, refresh


def load_map():
    if not os.path.isfile(MAP_PATH):
        return {"version": 1, "accounts": {}}
    with open(MAP_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_map(m):
    m["version"] = 1
    with open(MAP_PATH, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
        f.write("\n")


def secret_for_slot(slot):
    return "WB_ACCESS_TOKEN" if slot == 1 else "WB_ACCESS_TOKEN_%d" % slot


def refresh_secret_for_slot(slot):
    return "WB_REFRESH_TOKEN" if slot == 1 else "WB_REFRESH_TOKEN_%d" % slot


def find_slot_by_uid(m, uid):
    for k, v in m.get("accounts", {}).items():
        if v.get("uid") == uid:
            return int(k)
    return None


def first_free_slot(m):
    used = {int(k) for k in m.get("accounts", {})}
    for s in range(1, MAX_SLOTS + 1):
        if s not in used:
            return s
    return None


def show_status(m):
    log("账号花名册（槽位 → 身份）：")
    log("-" * 66)
    accounts = m.get("accounts", {})
    if not accounts:
        log("  （空）尚未登记任何账号")
    for s in range(1, MAX_SLOTS + 1):
        v = accounts.get(str(s))
        if not v:
            log("  账号%d [%s] —— 空位，未登记" % (s, secret_for_slot(s)))
            continue
        ident = v.get("nickname", "") or "?"
        tail = v.get("phone_tail", "") or "****"
        uid = v.get("uid", "")
        log("  账号%d [%s / %s]  %s(尾号%s)  uid=%s…" %
            (s, refresh_secret_for_slot(s), secret_for_slot(s), ident, tail, uid[:8]))
    log("-" * 66)


def inject_token(token, repo, secret_name):
    """复用 refresh_token.py 的 gh 注入逻辑（已修复 --body bug）。"""
    import subprocess
    import shutil
    if not (repo and shutil.which("gh")):
        log("  [跳过注入] 未提供 --repo 或未找到 gh；仅更新花名册")
        return False
    proc = subprocess.run(
        ["gh", "secret", "set", secret_name, "--repo", repo],
        input=token.encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise SystemExit("  gh 写入 Secret 失败：%s" % err)
    return True


def main():
    args = sys.argv[1:]
    repo = REPO_DEFAULT
    if "--repo" in args:
        repo = rt.normalize_repo(args[args.index("--repo") + 1])
    want_status = "--status" in args
    map_only = "--map-only" in args
    forced_slot = None
    if "--slot" in args:
        forced_slot = int(args[args.index("--slot") + 1])

    m = load_map()

    if want_status:
        show_status(m)
        return

    uid, nickname, phone_tail, token, refresh = current_identity()

    slot = find_slot_by_uid(m, uid)
    if slot is None:
        if forced_slot is not None:
            slot = forced_slot
        else:
            slot = first_free_slot(m)
        if slot is None:
            raise SystemExit("槽位已满（最多 %d 个账号）" % MAX_SLOTS)
        # 若强制槽位已被别的 uid 占用，提示冲突
        occupied = m.get("accounts", {}).get(str(slot), {}).get("uid")
        if occupied and occupied != uid:
            log("⚠️ 账号%d 原本登记的是 uid=%s…" % (slot, occupied[:8]))
            log("   当前登录的是新账号 uid=%s…，将覆盖该槽位。" % uid[:8])
        is_new = True
    else:
        is_new = False

    ident = nickname or "未命名"
    tail = phone_tail or "****"
    log("当前登录：%s(尾号%s)  uid=%s…" % (ident, tail, uid[:8]))

    if not map_only:
        # 长效优先：refreshToken 约 60 天有效、切号不影响，云端每次用它换短效令牌。
        # 同时写短效 accessToken 作为回退通道。两者都写，用户只需跑一次。
        refresh_secret = refresh_secret_for_slot(slot)
        access_secret = secret_for_slot(slot)
        if refresh:
            log("正在写入长效 Secret %s …" % refresh_secret)
            inject_token(refresh, repo, refresh_secret)
            log("  ✅ 已写入 %s（长效，约60天，切号不受影响）" % refresh_secret)
        else:
            log("  ⚠️ 本机未取到 refreshToken，跳过长效通道")
        log("正在写入短效 Secret %s …" % access_secret)
        inject_token(token, repo, access_secret)
        log("  ✅ 已写入 %s（短效回退）" % access_secret)

    # 更新花名册
    m.setdefault("accounts", {})[str(slot)] = {
        "uid": uid,
        "nickname": nickname,
        "phone_tail": phone_tail,
        "secret": secret_for_slot(slot),
        "refresh_secret": refresh_secret_for_slot(slot),
    }
    save_map(m)

    if is_new:
        log("✅ 新账号已登记为【账号%d】，以后登录它会自动认出，无需手动填序号。" % slot)
    else:
        log("✅ 识别出这是【账号%d】，已更新对应 Secret。" % slot)
    log("")
    show_status(m)


if __name__ == "__main__":
    main()
