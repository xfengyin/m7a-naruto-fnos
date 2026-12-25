#!/bin/bash
# FPK 构建脚本（新基座 L0）：把三月七壳换皮后的仓库布局装进 FPK，用 fnpack 构建。
#
# 口径：构建只在 CI 跑（fnpack 由 CI 在 runner 上安装，官方 CDN）；
# 本脚本也支持 fnOS 宿主系统自带 fnpack 手工执行（两者同一脚本、产物一致）。
# 用法：packaging/build-fpk.sh [输出目录]
set -euo pipefail

OUTDIR="${1:-dist}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
case "$OUTDIR" in
    /*) : ;;
    *) OUTDIR="$ROOT/$OUTDIR" ;;
esac
mkdir -p "$OUTDIR"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
PROJ="$WORK/proj"
mkdir -p "$PROJ"

echo "== 装入 FPK 载荷（manifest/app/cmd/config/wizard/ICONs/LICENSE，NOTICE 进 app 载荷）"
cp -a "$ROOT/manifest" "$ROOT/app" "$ROOT/cmd" "$ROOT/config" "$ROOT/wizard" \
      "$ROOT/ICON.PNG" "$ROOT/ICON_256.PNG" "$ROOT/LICENSE" "$PROJ/"
cp "$ROOT/NOTICE" "$PROJ/app/NOTICE"   # fnpack 不收录顶层非常规文件，NOTICE 随 app 载荷进包
cp "$ROOT/packaging/build-assets.json" "$PROJ/app/engine/mfa/build-assets.json"   # 构建资产清单随包可审计
find "$PROJ" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$PROJ" -name '*.pyc' -delete

VERSION="$(grep -E '^version[[:space:]]*=' "$PROJ/manifest" | awk '{print $3}')"
echo "$VERSION" > "$PROJ/app/panel/VERSION"
echo "== 版本 $VERSION"

# —— MFA OCR 模型（ppocr_v6-small）构建期注入；仓库不提交模型（见 ocr/.gitignore）——
OCR_DIR="$PROJ/app/engine/mfa/resource/base/model/ocr"
if [ -n "${MFA_OCR_MODEL_DIR:-}" ]; then
    echo "== 注入 MFA OCR 模型（MFA_OCR_MODEL_DIR=$MFA_OCR_MODEL_DIR）"
    mkdir -p "$OCR_DIR"
    for f in det.onnx rec.onnx keys.txt; do
        src="$MFA_OCR_MODEL_DIR/$f"
        [ -f "$src" ] || { echo "ERROR: 缺 MFA OCR 模型文件：$src" >&2; exit 1; }
        cp "$src" "$OCR_DIR/$f"
    done
    python3 - "$ROOT/packaging/build-assets.json" "$OCR_DIR" <<'PY'
import hashlib, json, sys
meta = json.load(open(sys.argv[1], encoding="utf-8"))
ocr = meta["assets"]["mfa_ocr_model"]
out = sys.argv[2]
bad = 0
for name, info in ocr["files"].items():
    path = f"{out}/{name}"
    h = hashlib.sha256(open(path, "rb").read()).hexdigest()
    ok = h == info["sha256"]
    print(f"   {name}: {h} {'OK' if ok else 'MISMATCH'}")
    bad += 0 if ok else 1
if bad:
    sys.exit(f"ERROR: MFA OCR 模型 sha256 不匹配（{bad} 个文件）")
PY
else
    echo "== 未设置 MFA_OCR_MODEL_DIR：跳过 MFA OCR 模型注入（本地开发构建，包内不含 OCR 模型）"
fi

echo "== fnpack build（--nosign，CI 无开发者证书）"
cd "$OUTDIR"
fnpack build -d "$PROJ" --nosign
ls -l "$OUTDIR"/*.fpk
