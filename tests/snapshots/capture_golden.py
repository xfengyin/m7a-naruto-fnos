#!/usr/bin/env python3
"""生成 tests/snapshots/golden/* 金样（切片 0.2）。

只在一次性容器里、对冻结基线手工运行一次；CI 禁止运行（快照用例只比对、不更新）。

    PYTHONPATH=tests python tests/snapshots/capture_golden.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import freeze_kit as fk  # noqa: E402

GOLDEN = HERE / "golden"


def dump(name: str, payload: dict) -> None:
    GOLDEN.mkdir(parents=True, exist_ok=True)
    (GOLDEN / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", GOLDEN / name)


def main() -> int:
    panel_src = fk.PANEL_PY.read_text(encoding="utf-8")
    start_cloud_src = fk.START_CLOUD_PY.read_text(encoding="utf-8")

    # 1) GET / 字节金样：真实 HTTP 服务、空数据目录（无密码 → 认证直接放行）
    with tempfile.TemporaryDirectory() as tmp:
        status, headers, body = fk.snapshot_get_root(Path(tmp))
    header_names = [key for key, _ in headers]
    fixed = {key: value for key, value in headers if key not in ("Server", "Date")}
    server_value = dict(headers)["Server"]
    dump("get_root.json", {
        "_note": "GET / 在空数据目录下的真实响应；Date/Server 的值不冻结，Server 只冻结前缀",
        "status": status,
        "sha256": fk.sha256_bytes(body),
        "length": len(body),
        "header_names": header_names,
        "headers": fixed,
        "server_prefix": server_value.rsplit(" ", 1)[0],
        "body_file": "get_root_body.html",
    })
    (GOLDEN / "get_root_body.html").write_bytes(body)
    print("wrote", GOLDEN / "get_root_body.html", len(body), "bytes")

    # 2) 25 个 JS 探针哈希（StartCloudController 类级 str 常量，运行时取值）
    probes = fk.probe_hashes(fk.load_start_cloud(), start_cloud_src)
    dump("js_probes.json", {
        "_note": "sha256 = sha256(utf-8 运行时值)；names 为 StartCloudController 类体定义顺序",
        "count": len(probes["names"]),
        **probes,
    })

    # 3) NEXT_ACTION 22 键
    with tempfile.TemporaryDirectory() as tmp:
        panel = fk.load_panel(Path(tmp))
        table = fk.next_action_table(panel)
    dump("next_action.json", {
        "_note": "键顺序即源码顺序；值为 {task, label, hint}",
        "count": len(table),
        "keys": list(table),
        "table": table,
    })

    # 4) 路由表 65 = GET 33 + POST 32
    routes = fk.extract_routes(panel_src)
    by_method = {}
    for method, _, _ in routes:
        by_method[method] = by_method.get(method, 0) + 1
    dump("routes.json", {
        "_note": "do_GET/do_POST 内所有 `if path == X` / `path.startswith(X)` 分支，源码顺序，不存行号",
        "count": len(routes),
        "by_method": by_method,
        "routes": routes,
    })
    print("routes", by_method, "probes", len(probes["names"]), "next_action keys", len(table))
    return 0


if __name__ == "__main__":
    sys.exit(main())
