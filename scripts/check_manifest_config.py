#!/usr/bin/env python3
"""G5 manifest / ui-config 定稿断言门禁（L0 口径）。

断言（全部成立才 PASS）：
  manifest: appname=com.naruto.daily、service_port=18765、display_name 含「火影」、
            version 形如 0.x.y（semver）、checkport=true
  app/ui/config: .url.<appname>.Application: protocol=http、port=18765、url=/、allUsers=true

对偶（--self-test）：把任一字段改坏必须检出并 exit 1。
用法：python3 scripts/check_manifest_config.py [--self-test]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "manifest"
UI_CONFIG = ROOT / "app" / "ui" / "config"

APPNAME = "com.naruto.daily"
SERVICE_PORT = "18765"
DISPLAY_HINT = "火影"


def check_manifest(text: str, path: str = "manifest") -> list[str]:
    out: list[str] = []
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, _, v = line.partition("=")
            fields[k.strip()] = v.strip()
    if fields.get("appname") != APPNAME:
        out.append(f"{path}: appname={fields.get('appname')!r}（应为 {APPNAME}）")
    if fields.get("service_port") != SERVICE_PORT:
        out.append(f"{path}: service_port={fields.get('service_port')!r}（应为 {SERVICE_PORT}）")
    if not re.fullmatch(r"\d+\.\d+\.\d+", fields.get("version", "")):
        out.append(f"{path}: version={fields.get('version')!r}（应为 semver）")
    if DISPLAY_HINT not in fields.get("display_name", ""):
        out.append(f"{path}: display_name 不含「{DISPLAY_HINT}」")
    if fields.get("checkport") != "true":
        out.append(f"{path}: checkport={fields.get('checkport')!r}（应为 true，port 形态）")
    return out


def check_ui_config(obj: object, path: str = "app/ui/config") -> list[str]:
    out: list[str] = []
    try:
        cfg = obj[".url"][f"{APPNAME}.Application"]
    except (KeyError, TypeError) as exc:
        out.append(f"{path}: 缺少 .url.{APPNAME}.Application（{exc}）")
        return out
    if cfg.get("protocol") != "http":
        out.append(f"{path}: protocol={cfg.get('protocol')!r}（应为 http，port 形态）")
    if str(cfg.get("port")) != SERVICE_PORT:
        out.append(f"{path}: port={cfg.get('port')!r}（应为 {SERVICE_PORT}）")
    if cfg.get("url") != "/":
        out.append(f"{path}: url={cfg.get('url')!r}（应为 /）")
    if cfg.get("allUsers") is not True:
        out.append(f"{path}: allUsers={cfg.get('allUsers')!r}（应为 true）")
    return out


def main() -> int:
    if "--self-test" in sys.argv:
        bad_m = "appname               = com.m7a.fnos\nversion               = 0.1.0\nservice_port          = 18765\ncheckport             = true\ndisplay_name          = 火影日常小助手\n"
        bad_u = {".url": {"com.naruto.daily.Application": {"protocol": "https", "port": "8088", "url": "/x", "allUsers": False}}}
        hits = check_manifest(bad_m, "fake-manifest") + check_ui_config(bad_u, "fake-ui-config")
        if not hits:
            print("SELF-TEST: FAIL（坏输入未被检出）")
            return 1
        print(f"SELF-TEST: PASS（坏输入检出 {len(hits)} 条）")
        return 0

    hits: list[str] = []
    if MANIFEST.exists():
        hits += check_manifest(MANIFEST.read_text(encoding="utf-8", errors="replace"))
    else:
        hits.append("manifest 缺失")
    if UI_CONFIG.exists():
        try:
            hits += check_ui_config(json.loads(UI_CONFIG.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            hits.append(f"app/ui/config 非法 JSON：{exc}")
    else:
        hits.append("app/ui/config 缺失")
    for h in hits:
        print(f"MANIFEST-CONFIG: FINDING {h}")
    if hits:
        print(f"MANIFEST-CONFIG: FAIL（{len(hits)} 条）")
        return 1
    print("MANIFEST-CONFIG: PASS（manifest 与 ui/config 符合 L0 定稿）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
