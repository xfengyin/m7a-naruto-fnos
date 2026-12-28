"""快照：NEXT_ACTION 的 22 个键（原因枚举）及其取值（切片 0.2 交付 3）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import freeze_kit as fk  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "golden" / "next_action.json"
META = json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_next_action_has_22_keys_in_source_order(tmp_path):
    table = fk.next_action_table(fk.load_panel(tmp_path))
    assert len(table) == META["count"] == 22
    assert list(table) == META["keys"]


def test_next_action_values_are_frozen(tmp_path):
    table = fk.next_action_table(fk.load_panel(tmp_path))
    assert table == META["table"]
    for key, value in META["table"].items():
        assert set(value) == {"task", "label", "hint"}


def test_next_action_lookup_covers_every_reason_and_rejects_unknown(tmp_path):
    panel = fk.load_panel(tmp_path)
    for key, value in META["table"].items():
        assert panel.next_action(key) == value
    assert panel.next_action("not-a-known-reason") is None
    assert panel.next_action(None) is None
    assert panel.next_action("") is None
