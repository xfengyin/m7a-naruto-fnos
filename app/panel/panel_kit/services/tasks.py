"""面板任务进程服务（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4 / 裁定 R-同全局共置）。

6 个任务函数 + `_task_proc` 与 `TASKS` / `DIAGNOSTIC_TASKS` / `TASK_RUNNER_FLAGS` 共置本模块
（`start_task`/`stop_task`/`poll_task`/`task_snapshot`/`process_alive`/`_task_proc` 同文件，§5.33）。
`global _task_proc` 语句原样保留，语义从「panel.py 模块全局」平移到「本模块全局」。

搬移口径同 `services/install.py`：唯一改动是入口全局裸读改 `host.<name>`，标准库改顶层直接导入。
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

from panel_kit import host

TASKS = [
    ("main", "完整运行", "按固定顺序执行邮箱→活跃宝箱→月签到/一乐拉面"),
    ("login", "仅登录", "只完成 START 登录，不启动游戏或任务"),
    ("game", "游戏登录", "只执行启动游戏与游戏内登录检测，不运行任务"),
    ("mail", "邮箱", "领取邮件奖励"),
    ("chest", "活跃宝箱", "领取活跃宝箱"),
    ("sign", "月签到/一乐拉面", "签到与拉面领取"),
]
DIAGNOSTIC_TASKS = [
    ("game_probe", "采集游戏登录页画面", "零点击：只截一帧存 private/，不点任何东西"),
    ("game_manual", "半自动游戏登录", "平台/协议/扫码由你本人在画面上完成，程序零点击"),
]
TASK_RUNNER_FLAGS = {
    "game_probe": ("game", ("--probe-game-login",)),
    "game_manual": ("game", ("--manual-login",)),
}
_task_proc = None
def task_snapshot():
    state = host.read_json(host.TASK_STATE, {"status": "idle"})
    pid = state.get("pid")
    if state.get("status") == "running" and pid:
        if not host.process_alive(pid):
            state["status"] = "finished"
            state["finished_at"] = host.now_text()
            state["exit_code"] = None
            host.save_task(state)
    return state
def save_task(state):
    host.write_json(host.TASK_STATE, state)
def process_alive(pid):
    try:
        os.kill(int(pid), 0)
    except Exception:
        return False
    try:
        stat = Path("/proc/%s/stat" % pid).read_text()
        if stat.rsplit(")", 1)[-1].split()[0] == "Z":
            return False
    except Exception:
        pass
    return True
def start_task(task_id):
    global _task_proc
    if task_id not in host.RUN_NAME:
        return False, "未知任务"
    if not host.installed():
        return False, "资源还没装好"
    state = host.task_snapshot()
    # 基座 task_snapshot 已把「进程已死但状态 running」自动置 finished（已核实），
    # 此处 running+alive 才拦——真悬死（如驱动获取挂起）由 ensure_chromedriver 前置防止。
    if state.get("status") == "running" and host.process_alive(state.get("pid")):
        return False, "已有任务在运行：%s" % state.get("name", state.get("task"))
    # 0.1.17 采集互斥：collect 采集中禁止运行任务（防另起 chromium 抢 profile 顶掉采集）
    if host.collecting_active():
        return False, "采集进行中，禁止运行任务（collect 采集中）"
    host.cleanup_browser()
    # 新一轮开始：上一轮的旧码立即失效，避免用户在正式启动引擎前扫旧码。
    if not host.invalidate_qr():
        return False, "旧二维码未能作废，未启动任务"
    env = host.build_env({
        "TZ": os.environ.get("TZ", "Asia/Shanghai"),
    })
    env["PATH"] = str(host.VENV / "bin") + os.pathsep + env.get("PATH", "")
    env["NARUTO_DATA_DIR"] = str(host.DATA)
    env["NARUTO_APP_DEST"] = str(host.APP_DEST)
    # 生产恒开真实执行器（浏览器拉起/出码/扫码）；门控保留给 CI/测试占位（红线安全）
    env["NARUTO_EXECUTOR"] = "1"
    browser_env = host.read_json(host.DATA / "browser_env.json", {})
    if isinstance(browser_env, dict):
        for key, value in browser_env.items():
            if value:
                env[str(key)] = str(value)
    # 0.1.10：运行前自动确保 chromedriver（升级未重跑安装步时补装，绝不悬死联网）
    browser = env.get("NARUTO_BROWSER") or ""
    driver = env.get("NARUTO_DRIVER") or ""
    if browser:
        driver_path, error = host.ensure_chromedriver(browser, driver)
        if error:
            return False, error
        if driver_path:
            env["NARUTO_DRIVER"] = driver_path
    log_path = host.DATA / "task.log"
    handle = log_path.open("a", encoding="utf-8")
    handle.write("\n===== %s %s =====\n" % (host.now_text(), host.RUN_NAME[task_id]))
    handle.flush()
    try:
        # 诊断任务映射到 runner 的 game 分支 + 显式标志；普通任务一律不带标志。
        runner_task, runner_flags = TASK_RUNNER_FLAGS.get(task_id, (task_id, ()))
        proc = subprocess.Popen(
            [str(host.py_exe()), "-u", "engine/task/runner.py", runner_task, *runner_flags],
            cwd=str(host.APP_DEST), env=env, stdout=handle, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception as exc:
        handle.close()
        return False, "启动失败：%s" % exc
    _task_proc = proc
    host.save_task({
        "task": task_id,
        "name": host.RUN_NAME[task_id],
        "pid": proc.pid,
        "status": "running",
        "started_at": host.now_text(),
        "finished_at": None,
        "exit_code": None,
    })
    return True, None
def stop_task():
    state = host.task_snapshot()
    if state.get("status") != "running":
        host.invalidate_qr()
        return False, "当前没有运行中的任务"
    pid = state.get("pid")
    try:
        os.killpg(int(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass
    for _ in range(10):
        if not host.process_alive(pid):
            break
        time.sleep(0.5)
    if host.process_alive(pid):
        try:
            os.killpg(int(pid), signal.SIGKILL)
        except Exception:
            pass
    state["status"] = "stopped"
    state["finished_at"] = host.now_text()
    host.save_task(state)
    if not host.invalidate_qr():
        return False, "任务已停止，但旧二维码未能作废"
    return True, None
def poll_task():
    global _task_proc
    state = host.read_json(host.TASK_STATE, {"status": "idle"})
    if state.get("status") != "running":
        return
    pid = state.get("pid")
    if not pid:
        return
    code = None
    if _task_proc and _task_proc.pid == int(pid):
        code = _task_proc.poll()
        if code is None:
            return
    elif host.process_alive(pid):
        return
    state["exit_code"] = code
    state["finished_at"] = host.now_text()
    state["status"] = "success" if code == 0 else ("failed" if code is not None else "finished")
    host.save_task(state)
