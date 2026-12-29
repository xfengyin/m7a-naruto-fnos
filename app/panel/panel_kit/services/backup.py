"""面板备份/卸载服务（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

3 个函数（`backup_data` / `backup_config` / `uninstall_all`）。

搬移口径同 `services/install.py`：函数体逐字保留，唯一改动是入口全局裸读改 `host.<name>`；
标准库改本模块顶层直接导入。本模块无可变模块状态。
"""
from __future__ import annotations

import shutil
import subprocess
from datetime import datetime

from panel_kit import host

def backup_data():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = host.DATA / ("backup-" + stamp)
    dest.mkdir(parents=True, exist_ok=True)
    if host.CONFIG.is_file():
        shutil.copy2(host.CONFIG, dest / "config.yaml")
    if host.LOGS.is_dir():
        shutil.copytree(host.LOGS, dest / "logs", ignore=shutil.ignore_patterns("runs"), dirs_exist_ok=True)
    return True, str(dest)
def backup_config():
    if host.CONFIG.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            host.CONFIG.with_name(host.CONFIG.name + ".bak." + stamp).write_bytes(host.CONFIG.read_bytes())
        except Exception:
            pass
def uninstall_all(dry_run=True):
    names = ["src", "python", "browser", "ocr", "logs", "config.yaml", "accounts",
             "update", "schema.json", "install_state.json", "task_state.json",
             "schedule_state.json", "schedule.json", "panel.log", "scheduler.log"]
    targets = []
    for name in names:
        path = host.DATA / name
        if path.exists() or path.is_symlink():
            targets.append(path)
    targets.extend(host.DATA.glob("backup-*"))
    targets.extend(host.DATA.glob("config.yaml.bak*"))
    if dry_run:
        return {"ok": True, "dry_run": True, "items": [str(path) for path in targets]}
    try:
        host.stop_task()
    except Exception:
        pass
    host.invalidate_qr()
    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        lines = [line for line in (result.stdout or "").splitlines() if "panel/scheduler.py" not in line]
        subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, timeout=10)
    except Exception:
        pass
    removed = []
    for path in targets:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed.append(str(path))
        except Exception:
            continue
    return {"ok": True, "removed": removed}
