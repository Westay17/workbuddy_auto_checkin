#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本机兜底看守：检查今天（北京时间）是否已有成功的签到运行，没有就触发一次。

设计约束：
- 只用 gh CLI（~/.local/bin/gh）+ 本地 OAuth token（~/.workbuddy/gh_oauth_token）
- 幂等：今天已有 success 运行就什么都不做
- 任何异常都写日志后安静退出，绝不弹窗打扰
- 不修改仓库代码、不改 Secret，只做「查今天跑没跑 / 没跑就 workflow_dispatch」
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

REPO = "Westay17/workbuddy_auto_checkin"
WORKFLOW = "daily.yml"
GH = os.path.expanduser("~/.local/bin/gh")
TOKEN_FILE = os.path.expanduser("~/.workbuddy/gh_oauth_token")
LOG_FILE = os.path.expanduser("~/.workbuddy/watchdog.log")
CN = timezone(timedelta(hours=8))


def log(msg):
    stamp = datetime.now(CN).strftime("%Y-%m-%d %H:%M:%S")
    line = "[%s] %s" % (stamp, msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def gh(*args, timeout=120):
    env = dict(os.environ)
    env["PATH"] = os.path.expanduser("~/.local/bin") + ":" + env.get("PATH", "/usr/bin:/bin")
    with open(TOKEN_FILE) as f:
        env["GH_TOKEN"] = f.read().strip()
    proc = subprocess.run([GH] + list(args), capture_output=True, text=True, env=env, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError("gh %s 失败：%s" % (" ".join(args), (proc.stderr or proc.stdout).strip()[:300]))
    return proc.stdout


def today_has_success():
    """今天（北京时区）是否已有成功的运行。"""
    out = gh("api", "repos/%s/actions/runs?per_page=30" % REPO)
    runs = json.loads(out).get("workflow_runs") or []
    today = datetime.now(CN).date()
    hits = []
    for r in runs:
        ts = r.get("created_at") or ""
        try:
            # 形如 2026-11-04T01:11:47Z
            dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(CN)
        except ValueError:
            continue
        if dt.date() == today and r.get("conclusion") == "success":
            hits.append((dt.strftime("%H:%M"), r.get("event"), r.get("database_id") or r.get("id")))
    return hits


def main():
    if not os.path.exists(TOKEN_FILE):
        log("跳过：缺少 gh token（%s）" % TOKEN_FILE)
        return 0
    if not os.access(GH, os.X_OK):
        log("跳过：找不到 gh（%s）" % GH)
        return 0

    try:
        hits = today_has_success()
    except Exception as e:
        log("查询失败：%s" % e)
        return 1

    if hits:
        summary = "、".join("%s(%s)" % (t, ev) for t, ev, _ in hits[:3])
        log("今天已有成功运行：%s —— 无需补跑" % summary)
        return 0

    log("今天还没有成功运行，触发补跑……")
    try:
        gh("workflow", "run", WORKFLOW, "--repo", REPO)
    except Exception as e:
        log("触发失败：%s" % e)
        return 1

    # 等一会儿确认触发成功（不阻塞太久，跑没跑由下一次检查兜）
    import time
    time.sleep(45)
    try:
        out = gh("run", "list", "--repo", REPO, "--workflow", WORKFLOW, "--limit", "1",
                 "--json", "databaseId,status,conclusion", "--jq", ".[0]")
        log("已触发：%s" % out.strip())
    except Exception as e:
        log("触发后查询失败（运行可能仍在进行）：%s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
