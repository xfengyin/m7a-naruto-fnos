#!/usr/bin/env python3
"""FPK 校验（新基座壳包）：解包 .fpk 后逐项自检。

检查项：
  1. 顶层成员：manifest / app.tgz / cmd / config / wizard / ICON.PNG / ICON_256.PNG / LICENSE
  2. app.tgz 内含 app/panel/VERSION == 期望版本（--expect-version）
  3. manifest appname == com.naruto.daily
  4. app/panel/panel.py 无 LOGS/qrcode_login.png 落盘写入（红线）
  5. templates 无三月七/星铁残留词（版权链接除外）
  6. 无 __pycache__ / *.pyc

用法：python3 packaging/verify-fpk.py <xxx.fpk> [--expect-version 0.1.0]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import tarfile
import tempfile
from pathlib import Path

APPNAME = "com.naruto.daily"
REQUIRED_TOP = ["manifest", "app.tgz", "cmd", "config", "wizard", "ICON.PNG", "ICON_256.PNG", "LICENSE"]
RESIDUAL = ["三月七", "星穹铁道", "星铁", "开拓力", "每日实训", "历战余响", "拟造花萼",
            "花萼", "米游社", "清体力", "mihoyo", "clgm", "hkrpg"]
ALLOWED = ["Nosafari", "moesnow", "March7thAssistant", "基座", "m7a-naruto-fnos"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fpk")
    ap.add_argument("--expect-version", default=None)
    args = ap.parse_args()

    fpk = Path(args.fpk)
    report: dict = {"fpk": str(fpk), "size_bytes": fpk.stat().st_size, "problems": []}
    problems = report["problems"]

    with tarfile.open(fpk, "r:*") as tf:
        top = tf.getnames()
        report["top_entries"] = len(top)
        for name in REQUIRED_TOP:
            if name not in top:
                problems.append(f"缺顶层成员 {name}")
        # manifest 字段
        mf = tf.extractfile("manifest")
        fields: dict[str, str] = {}
        if mf:
            for line in mf.read().decode("utf-8", "replace").splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    k, _, v = line.partition("=")
                    fields[k.strip()] = v.strip()
        report["manifest"] = {"appname": fields.get("appname"), "version": fields.get("version")}
        if fields.get("appname") != APPNAME:
            problems.append(f"manifest appname={fields.get('appname')!r}（应为 {APPNAME}）")
        # 解 app.tgz
        with tempfile.TemporaryDirectory() as td:
            tf.extract("app.tgz", td)
            with tarfile.open(Path(td) / "app.tgz", "r:*") as at:
                names = at.getnames()
                report["app_entries"] = len(names)
                if "NOTICE" not in names:
                    problems.append("app.tgz 缺 NOTICE（三方来源署名）")
                # 构建资产：构建期注入的 MFA OCR 模型（build-assets.json 逐文件 sha256）
                assets_rel = "engine/mfa/build-assets.json"
                if assets_rel not in names:
                    problems.append("app.tgz 缺 engine/mfa/build-assets.json（构建资产清单）")
                else:
                    try:
                        meta = json.loads(at.extractfile(assets_rel).read().decode("utf-8"))
                        ocr = (meta.get("assets") or {}).get("mfa_ocr_model") or {}
                        ocr_files = ocr.get("files") or {}
                        if not ocr_files:
                            problems.append("build-assets.json 缺 mfa_ocr_model.files")
                        for fname, info in sorted(ocr_files.items()):
                            p = f"engine/mfa/resource/base/model/ocr/{fname}"
                            if p not in names:
                                problems.append(
                                    f"app.tgz 缺 MFA OCR 模型 {fname}（构建期未注入 MFA_OCR_MODEL_DIR）")
                                continue
                            h = hashlib.sha256(at.extractfile(p).read()).hexdigest()
                            if h != info.get("sha256"):
                                problems.append(f"MFA OCR 模型 {fname} sha256 不符：{h}")
                        report["build_assets"] = {"mfa_ocr_model_files": len(ocr_files)}
                    except Exception as exc:
                        problems.append(f"build-assets.json 解析失败：{exc}")
                if any("__pycache__" in n or n.endswith(".pyc") for n in names):
                    problems.append("app.tgz 含 __pycache__/.pyc")
                # VERSION（fnpack 把 app/* 解到 app.tgz 根部，不带 app/ 前缀）
                ver = None
                for cand in ("panel/VERSION", "VERSION"):
                    if cand in names:
                        ver = at.extractfile(cand).read().decode("utf-8", "replace").strip()
                        break
                report["app_version"] = ver
                if args.expect_version and ver != args.expect_version:
                    problems.append(f"panel/VERSION={ver!r}（应为 {args.expect_version}）")
                # panel.py 红线（同行判定：qrcode/LOGS-png 路径 + 写调用同时出现）
                if "panel/panel.py" in names:
                    py = at.extractfile("panel/panel.py").read().decode("utf-8", "replace")
                    qr_defs = re.findall(r"QR_FILE\s*=\s*[^\n]*", py)
                    if any("PRIVATE" not in d for d in qr_defs):
                        problems.append(f"QR_FILE 未指向 private：{qr_defs}")
                    write_call = re.compile(r"write_bytes|open\([^)]*[\"']w[bx]|\.save\(|shutil\.(copy|move)")
                    for i, line in enumerate(py.splitlines(), 1):
                        if ("qrcode_login.png" in line or re.search(r"LOGS[^\"']*\.png", line)) and write_call.search(line):
                            problems.append(f"panel.py:{i}: qrcode/LOGS 图片落盘写入")
                # templates 残留词
                for tpl in ("panel/templates/index.html", "panel/templates/login.html"):
                    if tpl in names:
                        text = at.extractfile(tpl).read().decode("utf-8", "replace")
                        for i, line in enumerate(text.splitlines(), 1):
                            for w in RESIDUAL:
                                if w in line and not any(a in line for a in ALLOWED):
                                    problems.append(f"{tpl}:{i}: 残留词「{w}」")

    ok = not problems
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if ok:
        print(f"FPK-VERIFY: PASS（{report['size_bytes']} bytes）")
        return 0
    print(f"FPK-VERIFY: FAIL（{len(problems)} 条问题）")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
