"""面板定时调度服务（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

4 个函数（`load_schedule` / `scheduler_tick` / `scheduler_tick_locked` / `scheduler_loop`）。

搬移口径同上：函数体逐字保留，唯一改动是入口全局裸读改 `host.<name>`。
`SCHEDULE` / `SCHEDULE_STATE` 是入口的路径常量，仍留 `panel.py`，本模块经 `host.` 读取；
本模块无可变模块状态（无 `global` 语句）。
"""
from __future__ import annotations

import time
from datetime import datetime

from panel_kit import host

def load_schedule():
    data = host.read_json(host.SCHEDULE, None)
    if not isinstance(data, list):
        return [{"time": "04:00", "task": "main", "enabled": True}]
    return data
def scheduler_tick():
    if not host.installed():
        return
    schedule = host.load_schedule()
    state = host.read_json(host.SCHEDULE_STATE, {})
    now = datetime.now()
    minute_key = now.strftime("%Y-%m-%d %H:%M")
    changed = False
    for index, job in enumerate(schedule):
        if not isinstance(job, dict) or not job.get("enabled", True):
            continue
        if str(job.get("time") or "") != now.strftime("%H:%M"):
            continue
        fire_key = "%s@%s" % (minute_key, index)
        if state.get(fire_key):
            continue
        ok, error = host.start_task(job.get("task"))
        state[fire_key] = "fired" if ok else ("skipped: %s" % error)
        changed = True
    if changed:
        today = now.strftime("%Y-%m-%d")
        host.write_json(host.SCHEDULE_STATE, {k: v for k, v in state.items() if k[:10] >= today})
def scheduler_tick_locked():
    lock_path = host.DATA / "scheduler.lock"
    try:
        import fcntl
        with open(lock_path, "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            host.scheduler_tick()
    except BlockingIOError:
        return
    except Exception:
        try:
            host.scheduler_tick()
        except Exception:
            pass
def scheduler_loop():
    while True:
        try:
            host.poll_task()
        except Exception as exc:
            print("poll error:", exc, flush=True)
        try:
            host.scheduler_tick_locked()
        except Exception as exc:
            print("schedule error:", exc, flush=True)
        time.sleep(15)
