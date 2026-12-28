"""快照：25 个 JS 探针常量哈希（切片 0.2 交付 2，对应 scripts/check_facade_parity.py 的 25 个探针）。

探针 = app/engine/start_cloud.py 里 StartCloudController 类级赋值中运行时值为 str 的常量；
哈希 = sha256(utf-8 运行时值)。名字与顺序取自类体定义顺序。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import freeze_kit as fk  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "golden" / "js_probes.json"
META = json.loads(GOLDEN.read_text(encoding="utf-8"))


def _actual():
    return fk.probe_hashes(fk.load_start_cloud(), fk.START_CLOUD_PY.read_text(encoding="utf-8"))


def test_probe_count_is_25():
    actual = _actual()
    assert len(actual["names"]) == META["count"] == 25


def test_probe_names_and_order_are_frozen():
    actual = _actual()
    assert actual["names"] == META["names"]


def test_probe_hashes_are_frozen():
    actual = _actual()
    assert actual["sha256"] == META["sha256"]
    assert actual["lengths"] == META["lengths"]
