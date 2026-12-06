#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wb_auto.py —— 云端 runner 执行的每日自动化：签到 + 派猫猫旅行，结果推飞书。

设计要点：
  1. 一次运行把签到与派猫都做掉；
  2. 先领已到家的旅行积分，再判断能否派新一趟；今日名额已用则不派；
  3. 签到与猫猫状态分开汇报；
  4. 猫猫失败不污染签到结论 —— 签到成功即整体成功。

凭证来自 GitHub Secret（由本机 refresh_token.py 注入），只读环境变量，不落盘、不打日志。
"""

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

DEFAULT_ENDPOINT = "https://copilot.tencent.com"
REQUEST_TIMEOUT = 20
MAX_RETRY = 3

# 长效令牌刷新端点：用 refreshToken 换取短效 accessToken。
# 该端点不校验 User-Agent，适合云端定时场景；长效令牌约 60 天有效，
# 轮换出的新令牌不会立即让旧刷新令牌失效，因此 Secret 里存一份即可反复用。
REFRESH_PATH = "/v2/plugin/auth/token/refresh"

CODE_NO_NETWORK = -1

# 签到失败时飞书要 @ 的人（open_id）。默认吴晨，可用 Secret FEISHU_AT_OPEN_ID 覆盖，
# 多个 open_id 用英文逗号分隔即可一起 @。open_id 不是秘密，但也不写死在日志里。
DEFAULT_AT_OPEN_ID = "ou_13955ec27a390724f1527178ea2ee0d9"


def log(msg):
    print(msg, flush=True)


def masked(text):
    """把返回体里的 token 类字段脱敏后再落日志。"""
    if isinstance(text, dict):
        out = {}
        for k, v in text.items():
            if isinstance(v, (dict, list)):
                out[k] = masked(v)
            elif isinstance(v, str) and len(v) > 24:
                out[k] = v[:6] + "***" + v[-4:]
            else:
                out[k] = v
        return out
    if isinstance(text, list):
        return [masked(x) for x in text]
    if isinstance(text, str) and len(text) > 200:
        return text[:200] + "..."
    return text


def dig(obj, *keys):
    """逐层取值，任一层缺失返回 None。"""
    for k in keys:
        if isinstance(obj, dict) and k in obj:
            obj = obj[k]
        else:
            return None
    return obj


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def request(url, headers, method="GET", payload=None, retry=True):
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    ctx = ssl.create_default_context()
    attempt = 0
    while True:
        attempt += 1
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT, context=ctx) as resp:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    return resp.status, json.loads(raw)
                except ValueError:
                    return resp.status, {"raw": raw[:300]}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"raw": raw[:300]}
            # 偶发 3xx（快速轮询时网关会短暂跳转）不是业务结论，退避后重试
            if 300 <= e.code < 400 and attempt < MAX_RETRY:
                log("  · 收到 %d 跳转，%.1fs 后重试（%d/%d）"
                    % (e.code, 2.0 * attempt, attempt, MAX_RETRY))
                import time
                time.sleep(2.0 * attempt)
                continue
            return e.code, body
        except Exception as e:
            # 只对网络抖动与 5xx 重试；写操作靠接口幂等，最多重试一次
            if not retry or attempt >= MAX_RETRY:
                return CODE_NO_NETWORK, {"error": "%s: %s" % (type(e).__name__, e)}
            log("  · 请求异常，%.1fs 后重试（%d/%d）" % (2.0, attempt, MAX_RETRY))
            import time
            time.sleep(2.0)


def get(url, headers):
    return request(url, headers, method="GET")


def post(url, headers, payload=None):
    return request(url, headers, method="POST", payload=payload)


def api_ok(code, body):
    return 200 <= code < 300 and (not isinstance(body, dict) or body.get("code", 0) == 0)


def unwrap(body):
    """真实返回统一是 {code,msg,data} 信封，业务字段都在 data 里。"""
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"]
    return body if isinstance(body, dict) else {}


# ---------------------------------------------------------------- 长效令牌刷新

def refresh_access_token(refresh_token, endpoint):
    """用长效 refreshToken 换取短效令牌。返回 (access_token, new_refresh_token, err)。

    请求头带 X-Refresh-Token / X-Auth-Refresh-Source / X-Domain；端点不校验 UA。
    实测响应（2026-12-07）在 data 下同时返回 accessToken 与轮换后的新 refreshToken，
    两者都是下轮可用凭据 —— 新 refreshToken 必须回写 Secret，否则若服务端开启
    Revoke Refresh Token（旧令牌用后即废），下一轮刷新会因旧令牌失效而 session revoked。
    """
    domain = (endpoint.replace("https://", "").replace("http://", "").strip("/"))
    headers = {
        "Content-Type": "application/json",
        "X-Refresh-Token": refresh_token,
        "X-Auth-Refresh-Source": "plugin",
        "X-Domain": domain,
        "User-Agent": "WorkBuddy-Checkin-Script/2.1",
    }
    code, body = post(endpoint + REFRESH_PATH, headers, payload={})
    if code == CODE_NO_NETWORK:
        return None, None, "刷新端点网络不可达"
    if not (200 <= code < 300):
        msg = (dig(body, "msg") or dig(body, "message")
               or ("HTTP %s" % code))
        return None, None, "长效令牌刷新失败：%s" % msg
    data = unwrap(body)
    at = dig(data, "accessToken") or dig(body, "accessToken")
    if not at:
        return None, None, "刷新成功但未返回 accessToken"
    # 轮换后的新长效令牌；端点可能不返回（未开启轮换），此时为 None，跳过回写。
    nrt = dig(data, "refreshToken") or dig(body, "refreshToken")
    return at, nrt, None


# ------------------------------------------------------------ 探活 / 回写

def probe_token(access_token, endpoint):
    """只读探活：拿短效令牌查一次签到状态，判断这条会话是否真的还活着。

    不要只看 JWT 的 exp —— 令牌可能被服务端提前 revoke（session revoked），
    表面没过期、实际已失效。返回 True 表示接口正常应答（含 HTTP 4xx 里
    明确非认证失败的业务码也算"活着"，交给后续 run_checkin 处理）。
    """
    headers = {
        "Accept": "application/json",
        "Authorization": "Bearer %s" % access_token,
        "Content-Type": "application/json",
        "User-Agent": "WorkBuddy",
    }
    code, body = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
    if code == CODE_NO_NETWORK:
        return False, "网络不可达"
    if code in (401, 403):
        msg = dig(body, "msg") or dig(body, "message") or ""
        return False, "认证被拒（HTTP %s%s）" % (code, ("：%s" % msg) if msg else "")
    if not (200 <= code < 300):
        return False, "状态接口 HTTP %s" % code
    return True, ""


def writeback_refresh_token(secret_name, new_rt):
    """把轮换出的新 refreshToken 回写 GitHub Secret，实现滚动续期。

    用本机 gh CLI（GitHub Actions runner 自带）+ GH_TOKEN 环境变量写入；
    明文只经 stdin 传给 gh，不进命令行、不落日志。返回 (ok, reason)。

    注意：GITHUB_TOKEN 无 secrets 权限（GitHub permissions 里无 secrets 键），
    因此必须在 workflow 里传入一个有 repo scope 的 PAT（Secret GH_TOKEN）。
    回写失败只告警、不影响签到结论 —— 签到仍可用本轮刚换到的令牌完成。
    """
    if not new_rt:
        return False, "本轮未返回新 refreshToken，跳过回写"
    gh = shutil.which("gh")
    if not gh:
        return False, "未找到 gh CLI，跳过回写"
    repo = os.environ.get("GH_REPO") or ""
    if not repo:
        return False, "未设置 GH_REPO，跳过回写"
    try:
        proc = subprocess.run(
            [gh, "secret", "set", secret_name, "--repo", repo],
            input=new_rt.encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except Exception as e:
        return False, "回写命令异常：%s: %s" % (type(e).__name__, e)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()[:200]
        return False, "gh secret set 失败：%s" % err
    return True, "已回写 %s（新令牌长度 %d）" % (secret_name, len(new_rt))


# ---------------------------------------------------------------- 签到

def run_checkin(headers, endpoint):
    """查状态 → 未签才领。返回 (ok, 汇报 dict)。"""
    scode, sbody = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
    log("  [签到-状态] HTTP %s %s" % (scode, json.dumps(masked(sbody), ensure_ascii=False)))

    if scode == CODE_NO_NETWORK:
        return False, {"result": "NETWORK", "report": "网络不可达，签到未完成"}
    if scode in (401, 403):
        return False, {"result": "AUTH", "report": "认证被拒（HTTP %s），请重新运行 refresh_token.py 注入新 token" % scode}
    if not (200 <= scode < 300):
        return False, {"result": "ERROR", "report": "状态接口异常（HTTP %s）" % scode}

    status = unwrap(sbody)
    if dig(status, "active") is False:
        name = dig(status, "activity_name")
        return True, {"result": "INACTIVE", "report": "签到活动未开启" + ("（%s）" % name if name else "")}

    if dig(status, "today_checked_in") in (True, 1):
        return True, {"result": "ALREADY", "report": _fmt_already(status)}

    ccode, cbody = post(endpoint + "/v2/billing/meter/daily-checkin", headers)
    log("  [签到-领取] HTTP %s %s" % (ccode, json.dumps(masked(cbody), ensure_ascii=False)))

    if ccode == CODE_NO_NETWORK:
        return False, {"result": "NETWORK", "report": "领取请求未送达，签到未完成"}
    if ccode in (401, 403):
        return False, {"result": "AUTH", "report": "认证被拒（HTTP %s）" % ccode}

    if _already_checked_in(ccode, cbody):
        _, fresh = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
        return True, {"result": "ALREADY",
                      "report": _fmt_already(unwrap(fresh), via="今日已签过（服务端判定已领取）")}

    credit = dig(unwrap(cbody), "credit")
    if credit is not None:
        _, fresh = post(endpoint + "/v2/billing/meter/checkin-activity-status", headers)
        s = unwrap(fresh)
        bonus = "，且为连签奖励日" if dig(s, "is_streak_day") else ""
        streak = dig(s, "streak_days")
        cum = dig(s, "total_credits")
        tail = ""
        if streak is not None:
            tail = "（连续 %s 天%s）" % (streak, "，累计 %s 积分" % cum if cum is not None else "")
        return True, {"result": "CLAIMED", "credit": credit,
                      "report": "成功领取 %s 积分%s%s" % (credit, bonus, tail)}

    if isinstance(cbody, dict) and ("code" in cbody or "msg" in cbody):
        return False, {"result": "ERROR",
                       "report": "领取失败：%s（HTTP %s）" % (cbody.get("msg") or cbody.get("code"), ccode)}
    return False, {"result": "UNKNOWN", "report": "未识别的领取返回"}


def _already_checked_in(code, body):
    if isinstance(body, dict):
        msg = body.get("msg") or ""
        if body.get("code") == 10001 or "已签" in msg:
            return True
    return False


def _fmt_eta(arrive_at, server_now):
    """把秒级时间戳差格式化成人类可读文案；数据缺失时不编造。"""
    if arrive_at is None or server_now is None:
        return ""
    try:
        left = int(arrive_at) - int(server_now)
    except (TypeError, ValueError):
        return ""
    if left <= 0:
        return "，已到家待领"
    if left < 3600:
        return "，约 %d 分钟后到家" % max(1, left // 60)
    return "，约 %.1f 小时后到家" % (left / 3600)


def _fmt_already(status, via="今日已签过"):
    parts = []
    if dig(status, "today_credit") is not None:
        parts.append("今日 +%s" % dig(status, "today_credit"))
    if dig(status, "streak_days") is not None:
        parts.append("连续 %s 天" % dig(status, "streak_days"))
    if dig(status, "total_credits") is not None:
        parts.append("累计 %s 积分" % dig(status, "total_credits"))
    return "%s（%s）" % (via, "，".join(parts)) if parts else via


# ---------------------------------------------------------------- 猫猫

def run_buddy(headers, endpoint):
    """先领已到家的旅行积分，再判断能否派新一趟。猫猫失败不影响签到结论。"""
    base = endpoint + "/v2/activity/growth"
    notes = []
    try:
        scode, sbody = get(base + "/buddy/travel/status", headers)
        log("  [猫猫-状态] HTTP %s %s" % (scode, json.dumps(masked(sbody), ensure_ascii=False)))

        if scode == CODE_NO_NETWORK:
            return {"result": "NETWORK", "report": "网络不可达，猫猫未处理", "notes": notes}
        if scode in (401, 403):
            return {"result": "AUTH", "report": "猫猫认证被拒（HTTP %s）" % scode, "notes": notes}
        if not (200 <= scode < 300):
            return {"result": "ERROR", "report": "旅行状态接口异常（HTTP %s）" % scode, "notes": notes}

        raw_state = dig(unwrap(sbody), "state")
        travel = raw_state
        daily_limit = bool(dig(unwrap(sbody), "daily_limit_reached"))
        travel_body = unwrap(sbody)

        # 1) 已到家 → 先领积分
        if travel == "arrived":
            ccode, cbody = post(base + "/buddy/travel/claim", headers,
                                {"record_id": dig(travel_body, "record_id")})
            log("  [猫猫-领礼物] HTTP %s %s" % (ccode, json.dumps(masked(cbody), ensure_ascii=False)))
            got = dig(unwrap(cbody), "reward_credit")
            if api_ok(ccode, cbody) and got is not None:
                notes.append("领旅行礼物 +%s 积分" % got)
                travel = "idle"
            else:
                return {"result": "ERROR",
                        "report": "领旅行礼物失败：%s（HTTP %s）" % (dig(cbody, "msg") or "未知", ccode),
                        "notes": notes}
        elif travel == "traveling":
            loc = dig(travel_body, "location", "name") or "?"
            notes.append("旅行中（%s%s）" % (loc, _fmt_eta(dig(travel_body, "arrive_at"),
                                                          dig(travel_body, "server_now"))))

        # 2) 判断能否派新一趟
        if travel == "traveling":
            return {"result": "IN_TRIP", "notes": notes,
                    "report": "；".join(notes) if notes else "猫猫在旅行中，无需派出"}

        if travel == "idle":
            if daily_limit:
                return {"result": "LIMIT_REACHED",
                        "report": "；".join(notes + ["今日旅行名额已用完，不再派出"])}
            kcode, kbody = get(base + "/buddy/travel/config", headers)
            log("  [猫猫-目的地] HTTP %s %s" % (kcode, json.dumps(masked(kbody), ensure_ascii=False)))
            locs = dig(unwrap(kbody), "locations") if 200 <= kcode < 300 else None
            if not locs or not isinstance(locs[0], dict):
                return {"result": "ERROR", "report": "未取到可派目的地", "notes": notes}
            loc = locs[0]
            dcode, dbody = post(base + "/buddy/travel/depart", headers,
                                {"location_id": loc.get("id")})
            log("  [猫猫-派出] HTTP %s %s" % (dcode, json.dumps(masked(dbody), ensure_ascii=False)))
            if 200 <= dcode < 300:
                depart = unwrap(dbody)
                name = dig(depart, "location", "name") or loc.get("name") or "?"
                dur = dig(depart, "duration_hours") or dig(depart, "location", "duration_hours")
                notes.append("已派猫猫去%s%s" % (name, "（约 %s 小时后回）" % dur if dur else ""))
                return {"result": "DEPARTED", "notes": notes, "report": "；".join(notes)}
            msg = dig(unwrap(dbody), "msg") or dig(dbody, "msg") or ""
            # 名额已用完属于正常幂等结果，不算失败
            if "limit" in str(msg).lower() or dcode == 429:
                notes.append("今日旅行名额已用完，不再派出")
                return {"result": "LIMIT_REACHED", "notes": notes, "report": "；".join(notes)}
            return {"result": "ERROR",
                    "report": "派出失败：%s（HTTP %s）" % (msg or "未知", dcode), "notes": notes}

        # 兜底：state 不是已知取值。原样汇报、不做写操作，避免误派或误领。
        return {"result": "UNKNOWN_STATE",
                "report": "；".join(notes) if notes else "未识别的旅行状态：%s" % raw_state,
                "notes": notes}
    except Exception as e:
        return {"result": "ERROR", "report": "猫猫模块异常（%s: %s）" % (type(e).__name__, e), "notes": notes}


# ---------------------------------------------------------------- 飞书

def push_feishu(webhook, title, checkin_line, buddy_line, overall_ok):
    """推送到飞书自定义机器人（单账号：签到 + 猫猫两段）。返回 (ok, reason)。

    重试策略与业务请求、WPS 版保持一致：
      - 网络异常 / HTTP 5xx → 自动重试（最多 MAX_RETRY 次，退避），瞬时故障自愈
      - 飞书业务拒绝（19001 地址无效、机器人开启签名校验等）→ 不重试（重试无用），
        原因带改法返回，写入结果供 step summary 展示
    兜底：脚本幂等，当天 cron 有多个时段时，下一次运行会自动再推一遍当天结果。
    """
    lines = [
        "**%s**" % title,
        "",
        "**签到**",
        checkin_line,
        "",
        "**猫猫旅行**",
        buddy_line,
    ]
    return push_feishu_lines(webhook, lines, overall_ok, header_title=None)


def at_mention_open_ids():
    """解析需要 @ 的 open_id 列表：优先 Secret FEISHU_AT_OPEN_ID，逗号分隔；默认吴晨。"""
    raw = os.environ.get("FEISHU_AT_OPEN_ID") or DEFAULT_AT_OPEN_ID
    return [x.strip() for x in re.split(r"[,，]", raw) if x.strip()]


def push_feishu_lines(webhook, lines, overall_ok, header_title=None, dry=None):
    """通用飞书卡片推送：把 lines 拼成 lark_md 正文。返回 (ok, reason)。

    失败时在正文最前面 @ 负责人：群开了免打扰也能收到 @ 提醒，避免漏看。
    成功时不 @，不打扰。
    """
    color = "green" if overall_ok else "red"
    body_lines = list(lines)
    if not overall_ok:
        mentions = " ".join("<at id=%s></at>" % oid for oid in at_mention_open_ids())
        if mentions:
            body_lines = [mentions + " 签到失败，请及时处理", ""] + body_lines
    payload = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": color,
                "title": {"tag": "plain_text",
                          "content": header_title or ("Buddy 加油站 · %s"
                                                      % ("成功" if overall_ok else "部分失败"))},
            },
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(body_lines)}}],
        },
    }
    if dry is None:
        dry = bool(os.environ.get("WB_PUSH_DRY"))
    if dry:
        log("  [飞书] DRY-RUN，不实际发送，卡片内容：\n%s"
            % json.dumps(payload, ensure_ascii=False))
        return True, "dry-run"
    data = json.dumps(payload).encode("utf-8")
    attempt = 0
    while True:
        attempt += 1
        try:
            req = urllib.request.Request(webhook, data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15, context=ssl.create_default_context()) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace"))
                log("  [飞书] HTTP %s %s" % (resp.status, json.dumps(body, ensure_ascii=False)))
                if body.get("code") == 0:
                    return True, ""
                return False, ("飞书返回码 %s（19001 多为地址不对；机器人若开了签名校验也会失败。"
                               "这是配置问题，重试无用：检查 Secret FEISHU_WEBHOOK，或建机器人时"
                               "不要勾选签名校验）" % body.get("code", "未知"))
        except urllib.error.HTTPError as e:
            if e.code >= 500 and attempt < MAX_RETRY:
                log("  [飞书] HTTP %s，退避后重试（%d/%d）" % (e.code, attempt, MAX_RETRY))
                time.sleep(2.0 * attempt)
                continue
            if e.code >= 500:
                return False, "重试 %d 次后仍 HTTP %s" % (MAX_RETRY, e.code)
            return False, "HTTP %s" % e.code
        except Exception as e:
            if attempt < MAX_RETRY:
                log("  [飞书] 请求异常，退避后重试（%d/%d）：%s: %s"
                    % (attempt, MAX_RETRY, type(e).__name__, e))
                time.sleep(2.0 * attempt)
                continue
            return False, "重试 %d 次后仍异常：%s: %s" % (MAX_RETRY, type(e).__name__, e)


# ---------------------------------------------------------------- 主流程

def collect_accounts():
    """收集全部账号，每个账号支持两种凭据通道。

    长效优先：WB_REFRESH_TOKEN（账号1）+ WB_REFRESH_TOKEN_2..N；
    短效回退：WB_ACCESS_TOKEN（账号1）+ WB_ACCESS_TOKEN_2..N。

    某槽位只要有一条凭据即算一个账号。下标连续才继续，遇到第一个空槽位即停止。
    返回 [(label, credential, kind, fallback, refresh_secret), ...]，
    kind 为 "refresh" 或 "access"；refresh_secret 是该槽位长效令牌的 Secret 名，
    供刷新轮换后回写新 refreshToken。
    """
    accounts = []
    index = 1
    while True:
        rt_secret = "WB_REFRESH_TOKEN" if index == 1 else "WB_REFRESH_TOKEN_%d" % index
        at_secret = "WB_ACCESS_TOKEN" if index == 1 else "WB_ACCESS_TOKEN_%d" % index
        rt = os.environ.get(rt_secret)
        at = os.environ.get(at_secret)
        if not rt and not at:
            break
        # 长效刷新失败时会自动回退到同一槽位的短效令牌（见 run_one）。
        # 若同时有两条，就把短效作为备胎一起带上；kind 仅用于日志标注主通道。
        if rt:
            accounts.append(("账号%d" % index, rt, "refresh", at or "", rt_secret))
        elif at:
            accounts.append(("账号%d" % index, at, "access", "", rt_secret))
        index += 1
    return accounts


def run_one(label, credential, webhook, endpoint, push=True, kind="access", fallback="",
            refresh_secret=""):
    """跑一个账号的完整流程（签到 + 猫猫 + 推送）。返回 (overall_ok, result_dict)。

    kind="refresh" 时按「探活 → 刷新 → 回写」三段式处理：
      1) 探活：先用同槽位短效令牌只读查状态，活着就直接用它签到 —— 不为刷新
         而刷新（每次刷新都会轮换令牌、徒增与桌面端同 session 撞车的概率）；
      2) 刷新：短效已失效（或没有短效）才用长效令牌换取新短效令牌；
      3) 回写：刷新成功且端点返回了新 refreshToken，就写回 Secret 滚动续期，
         避免服务端开启 Revoke 后旧长效令牌下次即废。
    若刷新失败且提供了 fallback，自动回退用短效令牌继续签到。
    push=False 时不在本函数内推送，由 main 汇总成一张「按 App 分组」的卡片再发。
    """
    token = credential
    if kind == "refresh":
        # —— 1) 探活：短效令牌还活着就直接用，不触发轮换 ——
        used_short = False
        if fallback:
            log("=== 0/4 短效令牌探活（%s）===" % label)
            alive, why = probe_token(fallback, endpoint)
            if alive:
                log("  ✅ 短效令牌探活通过，本轮直接用短效签到（不做刷新）")
                token = fallback
                used_short = True
            else:
                log("  ⚠️ 短效令牌探活失败：%s → 改用长效令牌刷新" % why)
        # —— 2) 刷新：仅在短效缺席/失效时进行 ——
        if not used_short:
            log("=== 1/4 长效令牌刷新（%s）===" % label)
            fresh, new_rt, err = refresh_access_token(credential, endpoint)
            if err:
                log("  ⚠️ 长效刷新失败：%s" % err)
                if fallback:
                    log("  ↩️ 自动回退到同账号短效令牌（WB_ACCESS_TOKEN）继续")
                    token = fallback
                else:
                    log("  ❌ 无短效回退令牌，判失败")
                    result = {
                        "label": label,
                        "checkin": {"ok": False, "result": "AUTH", "report": err},
                        "buddy": {"result": "SKIP", "report": "令牌刷新失败，未执行"},
                        "push": {"ok": None, "reason": "多账号模式：合并到汇总卡片统一推送"},
                        "overall_ok": False,
                    }
                    print("RESULT_JSON " + json.dumps(result, ensure_ascii=False))
                    return False, result, ("❌ " + err), "🐱 未执行"
            else:
                token = fresh
                log("  ✅ 刷新成功，拿到短效令牌（长度 %d）" % len(token))
                # —— 3) 回写：把轮换出的新长效令牌写回 Secret ——
                if new_rt and new_rt != credential:
                    log("=== 2/4 回写新长效令牌（%s → %s）===" % (label, refresh_secret or "?"))
                    ok, reason = writeback_refresh_token(refresh_secret, new_rt)
                    log("  %s %s" % ("✅" if ok else "⚠️", reason))
                elif new_rt:
                    log("  · 新长效令牌与旧值相同，无需回写")
                else:
                    log("  · 端点未返回新 refreshToken，本轮无需回写")

    headers = {
        "Accept": "application/json",
        "Authorization": "Bearer %s" % token,
        "Content-Type": "application/json",
        "User-Agent": "WorkBuddy",
    }

    log("=== 1/2 签到（%s）===" % label)
    checkin_ok, checkin = run_checkin(headers, endpoint)
    log("  结论：%s" % checkin["report"])

    # 猫猫独立 try：任何异常都不影响签到结论
    log("=== 2/2 猫猫旅行（%s）===" % label)
    try:
        buddy = run_buddy(headers, endpoint)
    except Exception as e:
        buddy = {"result": "ERROR", "report": "猫猫模块异常（%s: %s）" % (type(e).__name__, e)}
    log("  结论：%s" % buddy.get("report", ""))

    # 整体成败只看签到：签到成功即成功
    overall_ok = checkin_ok
    checkin_line = ("✅ " if checkin_ok else "❌ ") + checkin["report"]
    buddy_line = ("🐱 " + buddy.get("report", "")) if buddy.get("report") else "🐱 无结论"

    # 推送状态与业务结论分开呈现：失败原因可诊断，但不污染签到结论
    push_ok, push_reason = None, "未配置（缺少 FEISHU_WEBHOOK，本次不推送）"
    if webhook and push:
        push_ok, push_reason = push_feishu(webhook, "每日自动化 · %s" % label,
                                           checkin_line, buddy_line, overall_ok)
    elif webhook and not push:
        push_ok, push_reason = None, "多账号模式：合并到汇总卡片统一推送"

    result = {
        "label": label,
        "checkin": {"ok": checkin_ok, **checkin},
        "buddy": {k: v for k, v in buddy.items() if k != "notes"},
        "push": {"ok": push_ok, "reason": push_reason},
        "overall_ok": overall_ok,
    }
    print("RESULT_JSON " + json.dumps(result, ensure_ascii=False))
    return overall_ok, result, checkin_line, buddy_line


def main():
    webhook = os.environ.get("FEISHU_WEBHOOK")
    endpoint = os.environ.get("WB_ENDPOINT") or DEFAULT_ENDPOINT

    accounts = collect_accounts()
    if not accounts:
        log("缺少凭据环境变量 WB_REFRESH_TOKEN / WB_ACCESS_TOKEN"
            "（请在本机运行 refresh_token.py 注入 GitHub Secret）")
        return 2
    if not webhook:
        log("缺少环境变量 FEISHU_WEBHOOK")

    multi = len(accounts) > 1
    if multi:
        log("本次共 %d 个账号：%s" % (len(accounts), "、".join(lb for lb, *_ in accounts)))

    rows = []          # step summary 表格行（不含 token）
    card_lines = []    # 多账号汇总卡片正文
    overall_all_ok = True
    for seq, (label, credential, kind, fallback, refresh_secret) in enumerate(accounts, 1):
        if multi:
            channel = "长效(探活+回写)" if kind == "refresh" else "短效"
            if kind == "refresh" and fallback:
                channel += "+短效回退"
            log("========== %s（第 %d/%d 个，%s凭据）=========="
                % (label, seq, len(accounts), channel))
        ok, result, checkin_line, buddy_line = run_one(
            label, credential, webhook, endpoint,
            push=not multi, kind=kind, fallback=fallback, refresh_secret=refresh_secret)
        if not ok:
            overall_all_ok = False
        if multi:
            card_lines.append("**%s**\n%s\n%s" % (label, checkin_line, buddy_line))
        push = result["push"]
        push_line = ("✅ 已推送到飞书" if push["ok"]
                     else ("❌ 推送失败：%s" % push["reason"] if push["ok"] is False
                           else "未推送（%s）" % push["reason"]))
        rows.append((label, checkin_line, buddy_line, push_line))

    # 多账号：汇总成一张卡片（与可可影视签到卡分开，按 App 分组统计）
    if multi and webhook:
        head = "**WorkBuddy 加油站 · %d 个账号**\n成功 %d / 失败 %d" % (
            len(accounts),
            sum(1 for r in rows if r[1].startswith("✅")),
            sum(1 for r in rows if not r[1].startswith("✅")))
        agg_ok, agg_reason = push_feishu_lines(
            webhook, [head, ""] + ["\n".join([card_lines[i], ""]) for i in range(len(card_lines))],
            overall_all_ok, header_title="WorkBuddy 加油站 · %d 个账号 · %s"
            % (len(accounts), "成功" if overall_all_ok else "部分失败"))
        log("  [飞书] 汇总卡片推送：%s %s" % ("成功" if agg_ok else "失败", agg_reason))

    # 汇总行（多账号时便于一眼看全）
    if multi:
        summary = {"accounts": len(accounts),
                   "all_ok": overall_all_ok,
                   "labels": [lb for lb, *_ in accounts]}
        print("SUMMARY_JSON " + json.dumps(summary, ensure_ascii=False))

    # 结果文件只含结论文案，不含 token，供 Actions 写入 step summary
    result_file = os.environ.get("WB_RESULT_FILE")
    if result_file:
        try:
            with open(result_file, "w", encoding="utf-8") as f:
                f.write("| 项目 | 结论 |\n| --- | --- |\n")
                for label, checkin_line, buddy_line, push_line in rows:
                    if multi:
                        f.write("| %s · 签到 | %s |\n" % (label, checkin_line))
                        f.write("| %s · 猫猫旅行 | %s |\n" % (label, buddy_line))
                        f.write("| %s · 飞书推送 | %s |\n" % (label, push_line))
                    else:
                        f.write("| 签到 | %s |\n" % checkin_line)
                        f.write("| 猫猫旅行 | %s |\n" % buddy_line)
                        f.write("| 飞书推送 | %s |\n" % push_line)
                overall_text = ("成功（%s）" % ("全部签到已达成" if multi else "签到已达成")
                                if overall_all_ok else "失败（存在签到未达成）")
                f.write("| 整体 | %s |\n" % overall_text)
        except OSError as e:
            log("结果文件写入失败：%s" % e)

    return 0 if overall_all_ok else 1


if __name__ == "__main__":
    sys.exit(main())