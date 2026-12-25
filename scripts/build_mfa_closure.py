#!/usr/bin/env python3
"""三任务 MFA 资源闭包裁剪：mail / chest(liveness_award) / sign(activity)。

上游：duorua/narutomobile（AGPL-3.0），固定提交 4c70577f69d8f1c1aff216477a90b0a71a1f0c63。
只裁剪 `Mail / Liveness_award / Activity / SharedNode / Naruto_club` 五个 pipeline 的
依赖闭包与引用到的模板图，写出 `UPSTREAM_FILES.json`（逐文件 sha256）。

裁剪说明（与 UPSTREAM.md 一致）：
- `Activity` 的月签到之后的上游「特权商店领铜币」分支（`store_enter` 起）不在本任务
  范围（sign = 月签到 + 一乐拉面）：套用上游 `assets/tasks/activity.json` 的
  「特权商店铜币奖励: No」override，把 `mouthly_signature_title_done` 与
  `check_mouthly_signature_title` 的 `next` 设为 `["back_main_screen_and_stop"]`
  （既裁掉商店分支，也保证不经 `retry_failed` 就能到达成功终止节点）；
- `Naruto_club` 的 `shut_qq` / `shut_social_media` 由上游的 `StopApp com.tencent.*`
  改为 `StopTask`，避免在 START 云游戏环境误杀本机应用。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

UPSTREAM_REPO = "duorua/narutomobile"
UPSTREAM_COMMIT = "4c70577f69d8f1c1aff216477a90b0a71a1f0c63"
PIPELINE_FILES = ("Mail.json", "Liveness_award.json", "Activity.json",
                  "SharedNode.json", "Naruto_club.json")
SEEDS = ("mail", "liveness_award", "activity")
REF_KEYS = ("next", "interrupt", "on_error", "timeout_next", "exceeded_next")
STORE_NEXT_NODES = ("mouthly_signature_title_done", "check_mouthly_signature_title")
STOP_APP_OVERRIDES = ("shut_qq", "shut_social_media")


def _clean_ref(ref: str) -> str:
    return ref.replace("[JumpBack]", "").replace("[Anchor]", "").strip()


def _refs(node: dict) -> set[str]:
    out: set[str] = set()
    for key in REF_KEYS:
        value = node.get(key)
        if isinstance(value, str):
            out.add(value)
        elif isinstance(value, list):
            out.update(x for x in value if isinstance(x, str))
    return out


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _walk(value)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(upstream: Path, dest: Path) -> dict:
    pipeline_dir = upstream / "assets" / "resource" / "base" / "pipeline"
    image_dir = upstream / "assets" / "resource" / "base" / "image"
    nodes: dict[str, dict] = {}
    origin: dict[str, str] = {}
    all_nodes: dict[str, dict] = {}
    all_origin: dict[str, str] = {}
    for name in PIPELINE_FILES:
        data = json.loads((pipeline_dir / name).read_text(encoding="utf-8"))
        for key, value in data.items():
            all_nodes[key] = value
            all_origin[key] = name

    # 裁剪 1：月签到之后不进入商店领铜币分支，等价上游 assets/tasks/activity.json
    # 里「特权商店铜币奖励: No」的 pipeline_override：两个结束节点直接
    # `back_main_screen_and_stop`。若只删 store_enter，路径只剩 retry_failed（固定
    # 失败）→ 成功终止节点不可达，sign 在真机必然超时/失败。
    for key in STORE_NEXT_NODES:
        node = dict(all_nodes[key])
        node["next"] = ["back_main_screen_and_stop"]
        all_nodes[key] = node
    # 裁剪 2：Android StopApp → StopTask（不误杀本机应用）。
    for key in STOP_APP_OVERRIDES:
        node = dict(all_nodes[key])
        node.pop("package", None)
        node["action"] = "StopTask"
        all_nodes[key] = node

    seen: set[str] = set()
    stack = list(SEEDS)
    unresolved: set[str] = set()
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        node = all_nodes.get(key)
        if node is None:
            unresolved.add(key)
            continue
        for ref in _refs(node):
            cleaned = _clean_ref(ref)
            if cleaned and cleaned not in seen:
                stack.append(cleaned)
    if unresolved:
        raise SystemExit("闭包存在未解析节点: %s" % sorted(unresolved))

    by_file: dict[str, dict[str, dict]] = defaultdict(dict)
    for key in sorted(seen):
        nodes[key] = all_nodes[key]
        by_file[all_origin[key]][key] = all_nodes[key]

    templates: set[str] = set()
    for node in nodes.values():
        for item in _walk(node):
            value = item.get("template")
            if isinstance(value, str):
                templates.add(value)
            elif isinstance(value, list):
                templates.update(x for x in value if isinstance(x, str))
    for template in templates:
        if not (image_dir / template).is_file():
            raise SystemExit("模板缺失: %s" % template)

    # 写出资源树（先清空 pipeline/image，避免残留旧闭包文件）。
    dest_pipeline = dest / "pipeline"
    dest_image = dest / "image"
    for target in (dest_pipeline, dest_image):
        if target.exists():
            for old in sorted(target.rglob("*"), reverse=True):
                if old.is_file():
                    old.unlink()
                elif old.is_dir():
                    old.rmdir()
        target.mkdir(parents=True, exist_ok=True)

    manifest_pipeline: dict[str, dict] = {}
    for name in PIPELINE_FILES:
        subset = by_file.get(name)
        if not subset:
            continue
        out = dest_pipeline / name
        out.write_text(json.dumps(subset, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        manifest_pipeline["pipeline/" + name] = {
            "source": "assets/resource/base/pipeline/" + name,
            "sha256": _sha256(out),
            "nodes": len(subset),
        }
    manifest_image: dict[str, dict] = {}
    for template in sorted(templates):
        source = image_dir / template
        target = dest_image / template
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        manifest_image["image/" + template] = {
            "source": "assets/resource/base/image/" + template,
            "sha256": _sha256(target),
        }

    manifest = {
        "upstream": UPSTREAM_REPO,
        "upstream_commit": UPSTREAM_COMMIT,
        "license": "AGPL-3.0",
        "scope": ["mail", "liveness_award", "activity"],
        "pipeline": manifest_pipeline,
        "image": manifest_image,
    }
    (dest.parent.parent / "UPSTREAM_FILES.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "nodes": len(nodes),
        "pipeline_files": len(manifest_pipeline),
        "images": len(manifest_image),
        "per_file": {name: len(subset) for name, subset in by_file.items()},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="裁剪三任务 MFA 资源闭包")
    parser.add_argument("--upstream", default="/vol1/work/ref-narutomobile")
    parser.add_argument("--dest", default="app/engine/mfa/resource/base")
    args = parser.parse_args()
    summary = build(Path(args.upstream), Path(args.dest))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
