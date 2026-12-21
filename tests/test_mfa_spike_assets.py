from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app" / "engine" / "mfa_spike"
BASE = ROOT / "resource" / "base"


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value)


def test_only_mail_closure_is_vendored() -> None:
    files = sorted(p.name for p in (BASE / "pipeline").glob("*.json"))
    assert files == ["Mail.json", "Naruto_club.json", "SharedNode.json"]
    nodes = {}
    for path in (BASE / "pipeline").glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        nodes.update(data)
    assert len(nodes) == 32
    assert "mail" in nodes and "mail_entry" in nodes and "mail_done" in nodes
    for absent in ("activity", "liveness_award", "start_up", "start_up_check_is_android"):
        assert absent not in nodes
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
    assert len(templates) == 17
    for template in templates:
        assert (BASE / "image" / template).is_file(), template


def test_upstream_manifest_matches_vendored_hashes() -> None:
    manifest = json.loads((ROOT / "UPSTREAM_FILES.json").read_text(encoding="utf-8"))
    assert manifest["upstream"] == "duorua/narutomobile"
    assert manifest["upstream_commit"] == "4c70577f69d8f1c1aff216477a90b0a71a1f0c63"
    assert manifest["license"] == "AGPL-3.0"
    assert len(manifest["pipeline"]) == 3
    assert len(manifest["image"]) == 17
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
