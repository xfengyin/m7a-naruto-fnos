#!/usr/bin/env python3
"""FPK 校验（新基座壳包）：解包 .fpk 后逐项自检。

检查项：
  1. 顶层成员：manifest / app.tgz / cmd / config / wizard / ICON.PNG / ICON_256.PNG / LICENSE
  2. app.tgz 内含 panel/VERSION（任意深度）== 期望版本（--expect-version）
  3. manifest appname == com.naruto.daily
  4. app.tgz 内全部 *.py 无 LOGS/qrcode_login.png 落盘写入（红线，整树；原只查 panel/panel.py）
  5. app.tgz 内全部 *.html / *.js 无三月七/星铁残留词（版权链接除外，整树；原只查两个模板）
  6. 无 __pycache__ / *.pyc

阶段 0 · 0.3 去路径化：第 4/5 条与 VERSION 定位改为整树校验（拆分 panel.py 后仍能覆盖）。
正则 WRITE_CALL / 残留词 RESIDUAL / ALLOWED 一字不改。

--self-test：在临时目录构造最小合法 fpk（正对照）与三个坏 fpk（QR 写入 / 残留词 / 版本错），
走同一个 verify()，坏包必须 FAIL。

用法：python3 packaging/verify-fpk.py <xxx.fpk> [--expect-version 0.1.0]
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import io
import re
import sys
import tarfile
import tempfile
from pathlib import Path

APPNAME = "com.naruto.daily"
REQUIRED_TOP = ["manifest", "app.tgz", "cmd", "config", "wizard", "ICON.PNG", "ICON_256.PNG", "LICENSE"]
RESIDUAL = ["三月七", "星穹铁道", "星铁", "开拓力", "每日实训", "历战余响", "拟造花萼",
            "花萼", "米游社", "清体力", "mihoyo", "clgm", "hkrpg"]
ALLOWED = ["Nosafari", "moesnow", "March7thAssistant", "基座", "m7a-naruto-fnos"]
WRITE_CALL = re.compile(r"write_bytes|open\([^)]*[\"']w[bx]|\.save\(|shutil\.(copy|move)")


QR_FILE_DEF = re.compile(r"QR_FILE\s*=\s*[^\n]*")


def _qr_file_assignments(name: str, text: str, problems: list[str]) -> None:
    """只把 AST 里 `QR_FILE = ...` 赋值语句的源码段当定义（docstring/注释里的说明文字不算），
    再交给原正则 QR_FILE_DEF 判定；正则本身一字不改。与 G3「行首定义」口径一致且更严（任意缩进的真定义都查）。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return  # 非法 Python 不在这里报，由 G5/编译门禁负责
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "QR_FILE" for t in targets):
                seg = ast.get_source_segment(text, node) or ""
                if "PRIVATE" not in seg:
                    problems.append(f"{name}:{node.lineno}: QR_FILE 未指向 private：{seg.splitlines()[0][:80]}")


def _check_py(name: str, text: str, problems: list[str]) -> None:
    """与 scripts/check_qr_disk_write.py G3 同口径：QR_FILE 定义须指向 PRIVATE；qrcode/LOGS-png 行 + 写调用同行即红。"""
    _qr_file_assignments(name, text, problems)
    for i, line in enumerate(text.splitlines(), 1):
        if ("qrcode_login.png" in line or re.search(r"LOGS[^\"']*\.png", line)) and WRITE_CALL.search(line):
            problems.append(f"{name}:{i}: qrcode/LOGS 图片落盘写入")


def _check_text(name: str, text: str, problems: list[str]) -> None:
    for i, line in enumerate(text.splitlines(), 1):
        for w in RESIDUAL:
            if w in line and not any(a in line for a in ALLOWED):
                problems.append(f"{name}:{i}: 残留词「{w}」")


def verify(fpk: Path, expect_version: str | None) -> dict:
    """解包校验；返回 report（含 problems）。"""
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
                for n in names:
                    if n == "panel/VERSION" or n.endswith("/panel/VERSION"):
                        ver = at.extractfile(n).read().decode("utf-8", "replace").strip()
                        break
                report["app_version"] = ver
                if expect_version and ver != expect_version:
                    problems.append(f"panel/VERSION={ver!r}（应为 {expect_version}）")
                # 4) 整树 QR 红线：app.tgz 内全部 *.py（原只查 panel/panel.py）
                py_names = [n for n in names if n.endswith(".py")]
                report["py_scanned"] = len(py_names)
                for n in py_names:
                    _check_py(n, at.extractfile(n).read().decode("utf-8", "replace"), problems)
                # 5) 整树残留词：全部 *.html / *.js（原只查两个模板）
                web_names = [n for n in names if n.endswith((".html", ".js"))]
                report["web_scanned"] = len(web_names)
                for n in web_names:
                    _check_text(n, at.extractfile(n).read().decode("utf-8", "replace"), problems)
    return report

def _build_fpk(path: Path, *, py_extra: dict[str, str] | None = None, web_extra: dict[str, str] | None = None,
               version: str = "9.9.9") -> None:
    """构造最小合法 fpk（含空 build-assets.json 清单，避免触发资产缺失）。"""
    py_extra = py_extra or {}
    web_extra = web_extra or {}
    ocr_bytes = b"fake-ocr-model"
    ocr_rel = "engine/mfa/resource/base/model/ocr/fake.onnx"
    app_members = {
        "NOTICE": "x",
        "engine/mfa/build-assets.json": json.dumps({"assets": {"mfa_ocr_model": {"files": {
            "fake.onnx": {"sha256": hashlib.sha256(ocr_bytes).hexdigest()}}}}}),
        ocr_rel: ocr_bytes,
        "panel/VERSION": version,
        "panel/panel.py": "QR_FILE = PRIVATE / 'qrcode_login.png'\n",
        # 与基线 engine/start_cloud.py:135 同形：docstring 说明文字含「QR_FILE = DATA/private/...」，不是定义
        "engine/start_cloud.py": '"""QR 落点：由外部传入（面板 QR_FILE = DATA/private/qrcode_login.png，0700）；\n"""\n',
        "panel/templates/index.html": "<html>ok</html>\n",
        "panel/templates/login.html": "<html>ok</html>\n",
        **py_extra, **web_extra,
    }
    with tempfile.TemporaryDirectory() as td:
        tgz = Path(td) / "app.tgz"
        with tarfile.open(tgz, "w:gz") as at:
            for name, content in app_members.items():
                data = content if isinstance(content, bytes) else content.encode("utf-8")
                info = tarfile.TarInfo(name)
                info.size = len(data)
                at.addfile(info, io.BytesIO(data))
        with tarfile.open(path, "w") as tf:
            for name in REQUIRED_TOP:
                if name == "app.tgz":
                    tf.add(tgz, arcname="app.tgz")
                elif name == "manifest":
                    data = f"appname={APPNAME}\nversion={version}\n".encode("utf-8")
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
                else:
                    info = tarfile.TarInfo(name)
                    info.type = tarfile.DIRTYPE
                    tf.addfile(info)


def self_test() -> int:
    label = "FPK-VERIFY"
    ok = True
    cases = [
        ("正对照：最小合法包", {}, {}, "9.9.9", True),
        ("坏包 1：panel_kit/qr.py 写 qrcode_login.png",
         {"panel/panel_kit/qr.py": "LOGS = DATA / 'logs'\n(LOGS / 'qrcode_login.png').write_bytes(b'x')\n"},
         {}, "9.9.9", False),
        ("坏包 1b：engine/qr.py 缩进处真定义 QR_FILE = LOGS / ...",
         {"engine/qr.py": "def setup():\n    LOGS = DATA / 'logs'\n    QR_FILE = LOGS / 'qrcode_login.png'\n"},
         {}, "9.9.9", False),
        ("坏包 2：static/js/x.js 含残留词", {}, {"panel/static/js/x.js": "// 清体力\n"}, "9.9.9", False),
        ("坏包 3：VERSION 不符", {}, {}, "0.0.1", False),
    ]
    for why, py_extra, web_extra, ver, expect_ok in cases:
        with tempfile.TemporaryDirectory() as td:
            fpk = Path(td) / "x.fpk"
            _build_fpk(fpk, py_extra=py_extra, web_extra=web_extra, version=ver)
            rep = verify(fpk, "9.9.9")
            passed = not rep["problems"]
            if passed != expect_ok:
                ok = False
                print(f"{label}: SELF-TEST FAIL（{why}：期望 {'PASS' if expect_ok else 'FAIL'}，"
                      f"实际 {'PASS' if passed else 'FAIL'}；problems={rep['problems'][:3]}）")
            else:
                tail = "PASS" if passed else "FAIL，如 " + rep["problems"][0]
                print(f"{label}: SELF-TEST PASS（{why} → {tail}）")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fpk", nargs="?", default=None)
    ap.add_argument("--expect-version", default=None)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if not args.fpk:
        ap.error("需要 fpk 路径（或 --self-test）")
    report = verify(Path(args.fpk), args.expect_version)
    problems = report["problems"]
    ok = not problems
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if ok:
        print(f"FPK-VERIFY: PASS（{report['size_bytes']} bytes）")
        return 0
    print(f"FPK-VERIFY: FAIL（{len(problems)} 条问题）")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
