#!/usr/bin/env python3
"""G3 出码落点红线门禁：禁止 qrcode_login.png / LOGS/*.png 类落盘写入。

口径（Chief 拍板）：面板只读 private/0700 里的 QR_FILE；二维码值不得经 LOGS/
或任何磁盘路径落盘（证据红线）。引擎侧（上游 cloud.py）的落点在 L1 适配时改。

判据（全部成立才 PASS）：
  1. app/** + cmd/** 全树任何 `QR_FILE = ...` 定义行必须指向 PRIVATE（不允许 = LOGS / ... 或 = DATA/"qrcode..."）；
  2. 全树源码不得出现 `LOGS` 与 `qrcode` 同行的写入形态；
  3. 全树源码不得出现写向 `qrcode_login.png`（或 LOGS 下 .png）的写调用
     （write_bytes / open(...,"wb") / .save( / shutil.copy* 等）。

阶段 0 · 0.3 去路径化：第 1 条从钉 panel.py 改为 app/** + cmd/** 全树（原钉 panel.py 禁用）。
四个正则常量一字不改（零正则放宽）；基线全树 QR_FILE 定义只在 panel.py 一处，结论不变。

对偶（--self-test）：复制真实树，分别注入 ①panel_kit/qr.py 定义 QR_FILE = LOGS / ...
②写向 LOGS 下 .png ③写向 qrcode_login.png → 必检出。
用法：python3 scripts/check_qr_disk_write.py [--self-test]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import emit, iter_py, read, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "QR-DISK-WRITE"
# 只扫随包分发的应用代码与生命周期脚本；scripts/、packaging/ 是工具层（本门禁自身含模式字符串）
SCAN_SUBDIRS = ("app", "cmd")
WRITE_CALL = re.compile(
    r"(write_bytes|open\([^)]*[\"']w[bx][\"']|\.save\(|shutil\.(copy|move)|Path\([^)]*\)\.write)"
)
QR_WRITE_LOGS = re.compile(r"LOGS\s*/?\s*[\"'][^\"']*\.png|LOGS[^\"']*qrcode", re.I)
QR_FILE_LOGS = re.compile(r"QR_FILE\s*=\s*[^\"']*LOGS|QR_FILE\s*=\s*DATA\s*/?\s*[\"']qrcode", re.I)
QR_FILE_PRIVATE = re.compile(r"QR_FILE\s*=\s*PRIVATE\s*/?\s*[\"']")


def findings(root: Path) -> list[str]:
    out: list[str] = []
    # 1) QR_FILE 定义必须指向 PRIVATE（全树，行级判据与正则不变；读取形态 `qr = QR_FILE` 不算定义）
    for py in iter_py(root, *SCAN_SUBDIRS):
        r = rel(root, py)
        for i, line in enumerate(read(py).splitlines(), 1):
            if line.lstrip().startswith("QR_FILE") and "=" in line:
                if QR_FILE_PRIVATE.search(line):
                    continue
                if QR_FILE_LOGS.search(line):
                    out.append(f"{r}:{i}: QR_FILE 指向 LOGS/磁盘路径（必须 private/0700）")
                else:
                    out.append(f"{r}:{i}: QR_FILE 定义可疑，未指向 PRIVATE")
    # 2) LOGS 与 qrcode/.png 同行的写入形态；3) 写向 qrcode_login.png
    for py in iter_py(root, *SCAN_SUBDIRS):
        r = rel(root, py)
        for i, line in enumerate(read(py).splitlines(), 1):
            if QR_WRITE_LOGS.search(line) and ("qrcode" in line or ".png" in line):
                out.append(f"{r}:{i}: LOGS 下二维码/图片落盘写入")
            if "qrcode_login.png" in line and WRITE_CALL.search(line):
                out.append(f"{r}:{i}: 向 qrcode_login.png 写入")
    return out


def _inject_qrfile_logs(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "qr.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('LOGS = Path("/x/logs")\nQR_FILE = LOGS / "qrcode_login.png"\n', encoding="utf-8")


def _inject_logs_png_write(tmp: Path) -> None:
    f = tmp / "app" / "panel" / "panel_kit" / "qr.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('LOGS = Path("/x/logs")\nopen(LOGS / "scan.png", "wb").write(b"x")\n', encoding="utf-8")


def _inject_qrcode_login_write(tmp: Path) -> None:
    f = tmp / "app" / "engine" / "task" / "qr_x.py"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('(PRIVATE / "qrcode_login.png").write_bytes(b"x")\n', encoding="utf-8")


def main() -> int:
    if "--self-test" in sys.argv:
        return run_selftest(LABEL, ROOT, findings, [
            ("panel_kit/qr.py 定义 QR_FILE = LOGS / ...", _inject_qrfile_logs),
            ("写向 LOGS 下 .png", _inject_logs_png_write),
            ("写向 qrcode_login.png", _inject_qrcode_login_write),
        ])
    return emit(LABEL, findings(ROOT), [], "无 qrcode_login.png / LOGS 落盘写入", "二维码落盘红线被破坏", require_anchor=False)


if __name__ == "__main__":
    sys.exit(main())
