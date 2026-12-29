"""面板更新视图（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

7 个更新 handler。`installed` 是打桩名字（`host.installed`）；`check_update` /
`check_client_update` / `download_client_update` 从 `panel_kit.services.update` 直接导入，
`start_install` 从 `panel_kit.services.install`、`uninstall_all` 从 `panel_kit.services.backup`
直接导入（均非打桩，§5.51 O1）；`apply_values` 仍在入口（views/settings.py 3b-5 才搬），
经 `host.apply_values` 读取。
"""
from __future__ import annotations

import base64
import json

from panel_kit import host
from panel_kit.services.backup import uninstall_all
from panel_kit.services.install import start_install
from panel_kit.services.update import check_client_update, check_update, download_client_update

def get_api_check_update(page, path):
    page.send_json(200, check_update())
    return
def get_api_client_update_check(page, path):
    page.send_json(200, check_client_update())
    return
def post_api_uninstall(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        payload = {}
    page.send_json(200, uninstall_all(dry_run=bool(payload.get("dry_run"))))
    return
def post_api_client_update_download(page, path, body):
    ok, result = download_client_update()
    if ok:
        page.send_json(200, {"ok": True, "path": result})
    else:
        page.send_text(409, result)
    return
def post_api_upload_banner(page, path, body):
    try:
        payload = json.loads(body or "{}")
        raw = str(payload.get("data") or "")
        if "," in raw:
            raw = raw.split(",", 1)[1]
        data = base64.b64decode(raw)
    except Exception:
        page.send_json(400, {"error": "invalid image"})
        return
    if not data or len(data) > 8 * 1024 * 1024:
        page.send_json(400, {"error": "image too large"})
        return
    target = host.DATA / "banner.png"
    target.write_bytes(data)
    ok, error = host.apply_values({"values": {"banner_path": str(target)}})
    if ok:
        page.send_json(200, {"ok": True, "path": str(target)})
    else:
        page.send_json(500, {"error": error})
    return
def post_api_install_start(page, path, body):
    force = False
    try:
        force = bool(json.loads(body or "{}").get("force"))
    except Exception:
        pass
    ok, error = start_install(force)
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(409, error)
    return
def post_api_update(page, path, body):
    ok, error = start_install(force=True, update_only=host.installed())
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(409, error)
    return
