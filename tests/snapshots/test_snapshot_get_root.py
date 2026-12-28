"""快照：GET / 响应体逐字节、响应头集合（切片 0.2 交付 1）。

金样 tests/snapshots/golden/get_root.json + get_root_body.html 由 capture_golden.py 在冻结基线上生成；
CI 里只比对、不更新。Date/Server 的值随时间与解释器变化，不冻结；Server 只冻结前缀。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import freeze_kit as fk  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "golden"
META = json.loads((GOLDEN / "get_root.json").read_text(encoding="utf-8"))


def test_get_root_body_is_byte_identical(tmp_path):
    status, _, body = fk.snapshot_get_root(tmp_path)
    assert status == META["status"] == 200
    assert body == (GOLDEN / META["body_file"]).read_bytes()
    assert fk.sha256_bytes(body) == META["sha256"]
    assert len(body) == META["length"]


def test_get_root_header_set_is_frozen(tmp_path):
    _, headers, _ = fk.snapshot_get_root(tmp_path)
    assert [key for key, _ in headers] == META["header_names"]
    values = dict(headers)
    for key, value in META["headers"].items():
        assert values[key] == value
    assert values["Server"].startswith(META["server_prefix"] + " ")
