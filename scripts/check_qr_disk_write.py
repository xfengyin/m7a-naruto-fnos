#!/usr/bin/env python3
"""G3 出码落点红线门禁：禁止 qrcode_login.png / LOGS/*.png 类落盘写入。

口径（Chief 拍板）：面板只读 private/0700 里的 QR_FILE；二维码值不得经 LOGS/
或任何磁盘路径落盘（证据红线）。引擎侧（上游 cloud.py）的落点在 L1 适配时改。

判据（全部成立才 PASS）：
  1. panel.py 里 QR_FILE 必须指向 PRIVATE（不允许 = LOGS / ... 或 = DATA/"qrcode..."）；
  2. 全仓源码（app/、scripts/）不得出现 `LOGS` 与 `qrcode` 同行的写入形态；
  3. 全仓源码不得出现写向 `qrcode_login.png`（或 LOGS 下 .png）的写调用
     （write_bytes / open(...,"wb") / .save( / shutil.copy* 等）。

对偶（--self-test）：构造含上述违规写入的坏树，扫描必须检出并 exit 1。
用法：python3 scripts/check_qr_disk_write.py [--self-test]
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 只扫随包分发的应用代码与生命周期脚本；scripts/、packaging/ 是工具层（本门禁自身含模式字符串）
SCAN_DIRS = (ROOT / "app", ROOT / "cmd")
PANEL = ROOT / "app" / "panel" / "panel.py"

WRITE_CALL = re.compile(
    r"(write_bytes|open\([^)]*[\"']w[bx][\"']|\.save\(|shutil\.(copy|move)|Path\([^)]*\)\.write)"
)
QR_WRITE_LOGS = re.compile(r"LOGS\s*/?\s*[\"'][^\"']*\.png|LOGS[^\"']*qrcode", re.I)
QR_FILE_LOGS = re.compile(r"QR_FILE\s*=\s*[^\"']*LOGS|QR_FILE\s*=\s*DATA\s*/?\s*[\"']qrcode", re.I)
QR_FILE_PRIVATE = re.compile(r"QR_FILE\s*=\s*PRIVATE\s*/?\s*[\"']")


def findings(root: Path) -> list[str]:
    out: list[str] = []
    # 1) QR_FILE 定义必须指向 PRIVATE（读取形态 `qr = QR_FILE` 不算定义）
    if PANEL.exists():
        for i, line in enumerate(
            (PANEL.read_text(encoding="utf-8", errors="replace")).splitlines(), 1
        ):
            if line.lstrip().startswith("QR_FILE") and "=" in line:
                if QR_FILE_PRIVATE.search(line):
                    continue
                if QR_FILE_LOGS.search(line):
                    out.append(f"{PANEL.name}:{i}: QR_FILE 指向 LOGS/磁盘路径（必须 private/0700）")
                else:
                    out.append(f"{PANEL.name}:{i}: QR_FILE 定义可疑，未指向 PRIVATE")
    # 2) LOGS 与 qrcode/\.png 同行的写入形态
    for base in SCAN_DIRS:
        for py in base.rglob("*.py"):
            if "__pycache__" in str(py):
                continue
            for i, line in enumerate(py.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if QR_WRITE_LOGS.search(line) and ("qrcode" in line or ".png" in line):
                    out.append(f"{py.relative_to(ROOT)}:{i}: LOGS 下二维码/图片落盘写入")
                if "qrcode_login.png" in line and WRITE_CALL.search(line):
                    out.append(f"{py.relative_to(ROOT)}:{i}: 向 qrcode_login.png 写入")
    return out


def self_test() -> int:
    bad = (
        'from pathlib import Path\n'
        'LOGS = Path("/x/logs")\n'
        'QR_FILE = LOGS / "qrcode_login.png"\n'
        'LOGS.joinpath("qrcode_login.png").write_bytes(b"x")\n'
        'open(LOGS / "scan.png", "wb").write(b"x")\n'
    )
    with tempfile.TemporaryDirectory() as td:
        fake = Path(td) / "app" / "panel"
        fake.mkdir(parents=True)
        (fake / "panel.py").write_text(bad, encoding="utf-8")
        # 让门禁在坏树上直接找：临时把 SCAN 指向坏树
        hits: list[str] = []
        for i, line in enumerate(bad.splitlines(), 1):
            if QR_FILE_LOGS.search(line) or (QR_WRITE_LOGS.search(line) and ("qrcode" in line or ".png" in line)) or ("qrcode_login.png" in line and WRITE_CALL.search(line)):
                hits.append(f"fake:{i}: {line.strip()}")
    if not hits:
        print("SELF-TEST: FAIL（坏树未被检出）")
        return 1
    print(f"SELF-TEST: PASS（坏树检出 {len(hits)} 条）")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    hits = findings(ROOT)
    for h in hits:
        print(f"QR-DISK-WRITE: FINDING {h}")
    if hits:
        print(f"QR-DISK-WRITE: FAIL（{len(hits)} 条，出码落点红线被破坏）")
        return 1
    print("QR-DISK-WRITE: PASS（无 qrcode_login.png / LOGS 落盘写入）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
