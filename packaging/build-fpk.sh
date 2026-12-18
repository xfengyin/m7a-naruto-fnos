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
find "$PROJ" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$PROJ" -name '*.pyc' -delete

VERSION="$(grep -E '^version[[:space:]]*=' "$PROJ/manifest" | awk '{print $3}')"
echo "$VERSION" > "$PROJ/app/panel/VERSION"
echo "== 版本 $VERSION"

echo "== fnpack build（--nosign，CI 无开发者证书）"
cd "$OUTDIR"
fnpack build -d "$PROJ" --nosign
ls -l "$OUTDIR"/*.fpk
