"""面板写接口幂等（阶段 3a 从 panel.py 逐字搬出；`stage3a-extraction-list.md` §2.2）。

`_WRITE_LOCK` / `_REQUEST_LOG_PATH` / `read_json` / `now_text` 留在 panel.py，经 `host.` 晚绑定读取：
测试 patch `panel.now_text` 等入口属性后，本模块下一次调用即可见（不拷贝值）。
搬移时唯一改动是裸读改 `host.`（§5.35 第 3 条硬提醒）；其余逐字节不变。
"""
from __future__ import annotations

import json
import os

from panel_kit import host


def _request_log():
    data = host.read_json(host._REQUEST_LOG_PATH, None)
    return data if isinstance(data, dict) else {}


def _save_request_log(data):
    path = host._REQUEST_LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _request_error(status, error):
    return status, {"ok": False, "error": error}


def _validate_request_id(request_id):
    """参数类错误一律 400；返回 (status, body) 表示拒绝，None 表示通过。"""
    if request_id is None:
        return _request_error(400, "request_id_required")
    if not isinstance(request_id, str):
        return _request_error(400, "request_id_invalid")
    if not request_id.strip():
        return _request_error(400, "request_id_required")
    if len(request_id) > 128:
        return _request_error(400, "request_id_invalid")
    return None


def run_idempotent(action, request_id, payload, execute):
    """统一写接口幂等入口；返回 (status, body)。

    - 缺/非法 request_id → 400
    - 同 id 不同负载 → 409 request_id_payload_mismatch
    - 同 id 执行中 → 409 request_in_progress（不阻塞、不 sleep）
    - 同 id 已完成 → 原 status + 原 body，顶层追加 idempotent_replay=true
    """
    rejected = _validate_request_id(request_id)
    if rejected is not None:
        return rejected
    fingerprint = json.dumps({"action": action, "payload": payload},
                             ensure_ascii=False, sort_keys=True)
    with host._WRITE_LOCK:
        log = _request_log()
        previous = log.get(request_id)
        if isinstance(previous, dict):
            if previous.get("fingerprint") != fingerprint:
                return _request_error(409, "request_id_payload_mismatch")
            if previous.get("state") != "done":
                return _request_error(409, "request_in_progress")
            body = dict(previous.get("body") or {})
            body["idempotent_replay"] = True
            return int(previous.get("status") or 200), body
        log[request_id] = {"action": action, "fingerprint": fingerprint,
                           "state": "in_flight", "at": host.now_text()}
        if len(log) > 500:
            for key in list(log)[: len(log) - 500]:
                log.pop(key, None)
        _save_request_log(log)
    try:
        status, body = execute()
    except Exception:
        with host._WRITE_LOCK:
            log = _request_log()
            log.pop(request_id, None)
            _save_request_log(log)
        raise
    with host._WRITE_LOCK:
        log = _request_log()
        item = log.get(request_id)
        if isinstance(item, dict):
            item.update({"state": "done", "status": status, "body": body})
            _save_request_log(log)
    return status, body


def idempotent_write(action, request_id, payload):
    """兼容旧调用的薄封装：只做去重登记，返回 (duplicate, previous_body)。"""
    rejected = _validate_request_id(request_id)
    if rejected is not None:
        raise ValueError(rejected[1]["error"])
    fingerprint = json.dumps({"action": action, "payload": payload},
                             ensure_ascii=False, sort_keys=True)
    with host._WRITE_LOCK:
        log = _request_log()
        previous = log.get(request_id)
        if isinstance(previous, dict):
            if previous.get("fingerprint") != fingerprint:
                raise ValueError("request_id_payload_mismatch")
            if previous.get("state") != "done":
                raise ValueError("request_in_progress")
            body = dict(previous.get("body") or {})
            body["idempotent_replay"] = True
            return True, body
        log[request_id] = {"action": action, "fingerprint": fingerprint,
                           "state": "in_flight", "at": host.now_text()}
        _save_request_log(log)
        return False, None
