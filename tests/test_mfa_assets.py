from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app" / "engine" / "mfa"
BASE = ROOT / "resource" / "base"


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value)


def test_only_three_task_closure_is_vendored() -> None:
    files = sorted(p.name for p in (BASE / "pipeline").glob("*.json"))
    assert files == ["Activity.json", "Liveness_award.json", "Mail.json",
                     "Naruto_club.json", "SharedNode.json"]
    nodes = {}
    for path in (BASE / "pipeline").glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        nodes.update(data)
    assert len(nodes) == 69
    for entry in ("mail", "liveness_award", "activity"):
        assert entry in nodes, entry
    for absent in ("start_up", "start_up_check_is_android", "store_enter", "shop_done"):
        assert absent not in nodes, absent
    # 月签到之后不再进商店领铜币分支（sign 范围 = 月签到 + 一乐拉面）。
    for node in ("mouthly_signature_title_done", "check_mouthly_signature_title"):
        assert "store_enter" not in (nodes[node].get("next") or []), node
    custom = set()
    templates = set()
    for data in _walk(nodes):
        action = data.get("action")
        if isinstance(action, str):
            assert action not in ("StartApp", "StopApp")
        elif isinstance(action, dict):
            assert action.get("type") not in ("StartApp", "StopApp")
        assert "package" not in data
        if isinstance(data.get("custom_action"), str):
            custom.add(data["custom_action"])
        if isinstance(action, dict) and isinstance(action.get("custom_action"), str):
            custom.add(action["custom_action"])
        val = data.get("template")
        if isinstance(val, str):
            templates.add(val)
        elif isinstance(val, list):
            templates.update(x for x in val if isinstance(x, str))
    assert custom <= {"RetryFailed", "StopTaskList"}, custom
    assert len(templates) == 42
    for template in templates:
        assert (BASE / "image" / template).is_file(), template


def test_upstream_manifest_matches_vendored_hashes() -> None:
    manifest = json.loads((ROOT / "UPSTREAM_FILES.json").read_text(encoding="utf-8"))
    assert manifest["upstream"] == "duorua/narutomobile"
    assert manifest["upstream_commit"] == "4c70577f69d8f1c1aff216477a90b0a71a1f0c63"
    assert manifest["license"] == "AGPL-3.0"
    assert manifest["scope"] == ["mail", "liveness_award", "activity"]
    assert len(manifest["pipeline"]) == 5
    assert len(manifest["image"]) == 42
    for section in ("pipeline", "image"):
        for rel, meta in manifest[section].items():
            got = hashlib.sha256((BASE / rel).read_bytes()).hexdigest()
            assert got == meta["sha256"], rel


def test_upstream_license_and_source_notice() -> None:
    upstream = (ROOT / "UPSTREAM.md").read_text(encoding="utf-8")
    for token in ("MaaAutoNaruto", "duorua/narutomobile", "AGPL-3.0",
                  "MaaFramework", "LGPL-3.0", "4c70577f69d8f1c1aff216477a90b0a71a1f0c63"):
        assert token in upstream, token
    root_notice = (ROOT.parents[2] / "NOTICE").read_text(encoding="utf-8")
    for token in ("MaaAutoNaruto", "MaaFramework", "LGPL-3.0"):
        assert token in root_notice, token
    assert not list(BASE.rglob("*.ico"))
