"""面板任务视图（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

6 个任务 handler。打桩名字（`start_task` / `stop_task` / `task_snapshot` / `process_alive` /
`latest_run`）经 `host.<name>` 读取，测试 patch 入口后可见；`TASKS` / `DIAGNOSTIC_TASKS`
从 `panel_kit.services.tasks` 直接导入（非打桩，§5.51 O1）。
"""
from __future__ import annotations

import json

from panel_kit import host
from panel_kit.services.tasks import DIAGNOSTIC_TASKS, TASKS

def get_api_run(page, path):
    run = host.latest_run()
    page.send_json(200, {"exists": run is not None, "run": run})
    return
def get_api_live(page, path):
    data = host.cdp_screenshot()
    if data:
        page.send_bytes(200, data, "image/jpeg")
    else:
        page.send_text(404, "no live view")
    return
def get_api_tasks(page, path):
    page.send_json(200, TASKS)
    return
def get_api_tasks_diagnostics(page, path):
    page.send_json(200, [
        {"id": tid, "name": name, "desc": desc,
         "zero_click": True, "schedulable": False}
        for tid, name, desc in DIAGNOSTIC_TASKS
    ])
    return
def post_api_task_start(page, path, body):
    try:
        task_id = (json.loads(body or "{}") or {}).get("task")
    except Exception:
        task_id = None
    ok, error = host.start_task(task_id)
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_task_stop(page, path, body):
    ok, error = host.stop_task()
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
