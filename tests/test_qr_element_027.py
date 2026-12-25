"""0.1.27：QQ 二维码页（L2）真实结构夹具与负控。

真机 0.1.26 第二轮（runs/20261225-144040.json，blocked/pre_click/qr_probe_failed）实测：
- L2 的 `img#qrlogin_img` currentSrc 为
  `https://xui.ptlogin2.qq.com/ssl/ptqrshow?...`（旧判据只认 `/ptqrshow` → ambiguous）；
- 二维码图上叠有同父容器（`SPAN#qr_area.qr_0`）内的透明 `SPAN.qrlogin_img_out`
  （hover 提示层，85×85，无文本、无背景），elementFromPoint 部分点命中它
  （旧判据要求 9 点全部命中 img 本身 → ambiguous）。
- `QR_CLIP_JS` 在 L1/顶层对 OAuth iframe 的命中经真机实测 9 点全部命中，
  因此不改其判据，仅用本夹具几何验证整条 `_qr_clip` 投影链。

本文件：① 无 Chrome 时的契约断言（旧实现必红）；② Chrome 离线 DOM 正负控：
真实结构必须返回矩形、未知遮挡/错误 path/错误 origin/未加载/重复都必须拒绝。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController


def test_qr_element_js_contract_027() -> None:
    """契约：QR_ELEMENT_JS 必须接受 /ssl/ptqrshow 且只放行同父 qrlogin_img_out。"""
    js = StartCloudController.QR_ELEMENT_JS
    assert "'/ssl/ptqrshow'" in js and "'/ptqrshow'" in js, "必须同时接受两种二维码路径"
    assert "qrlogin_img_out" in js, "必须允许 QR 自身容器的透明覆盖层"
    assert "h.parentElement===e.parentElement" in js, "覆盖层必须限定同父容器"
    # 旧实现不含这些判据，此断言在旧实现上必红。
    assert "classList.contains('qrlogin_img_out')" in js


def _dom_qr(tmp_path: Path) -> dict:
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("需要 Chrome 才能跑离线 DOM 夹具")
    page = tmp_path / "qr_dom.html"
    page.write_text(
        r"""<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'">
<style>html,body{margin:0}#root{position:relative;width:800px;height:600px}</style>
<div id="root"></div><script>
const qrJs = """
        + json.dumps(StartCloudController.QR_ELEMENT_JS)
        + r""";
const loc = new URL('https://xui.ptlogin2.qq.com/cgi-bin/xlogin');
const fn = () => new Function('location', 'return function(){' + qrJs + '}')(loc)();
const root = document.getElementById('root');
const GOOD = 'https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=716027609&e=2';

function makeFixture(opt) {
  root.innerHTML =
    '<span id="qr_area" class="qr_0" style="position:absolute;left:160px;top:90px;width:87px;height:87px">' +
      '<img id="qrlogin_img" class="qrImg" style="position:absolute;left:0;top:0;width:87px;height:87px">' +
      (opt.overlay === 'own' ? '<span class="qrlogin_img_out" style="position:absolute;left:1px;top:1px;width:84px;height:84px"></span>' : '') +
      (opt.overlay === 'other-span' ? '<span class="qr-mask" style="position:absolute;left:1px;top:1px;width:84px;height:84px"></span>' : '') +
      (opt.overlay === 'own-class-other-parent' ? '' : '') +
    '</span>' +
    (opt.overlay === 'div' ? '<div class="mask" style="position:absolute;left:160px;top:90px;width:87px;height:87px"></div>' : '') +
    (opt.overlay === 'own-class-other-parent' ? '<span class="qrlogin_img_out" style="position:absolute;left:160px;top:90px;width:87px;height:87px"></span>' : '');
  const imgs = root.querySelectorAll('img#qrlogin_img');
  const e = imgs[0];
  if (e) {
    const src = opt.src || GOOD;
    Object.defineProperty(e, 'complete', {get: () => opt.loaded !== false});
    Object.defineProperty(e, 'naturalWidth', {get: () => opt.loaded === false ? 0 : 111});
    Object.defineProperty(e, 'naturalHeight', {get: () => opt.loaded === false ? 0 : 111});
    Object.defineProperty(e, 'currentSrc', {get: () => src});
    if (opt.duplicate) {
      const e2 = e.cloneNode(true);
      e2.style.left = '300px';
      e.parentElement.appendChild(e2);
    }
    if (opt.overlay === 'own') {
      const r = e.getBoundingClientRect();
      const ov = root.querySelector('.qrlogin_img_out');
      let hits = 0;
      for (const x of [r.left + 1, r.left + r.width / 2, r.right - 1])
        for (const y of [r.top + 1, r.top + r.height / 2, r.bottom - 1])
          if (document.elementFromPoint(x, y) === ov) hits++;
      window._lastHits = hits;
    } else {
      window._lastHits = 0;
    }
  }
  return fn();
}

const out = {};
out.real = makeFixture({overlay: 'own'});
out.realHits = window._lastHits;
out.legacy = makeFixture({overlay: null, src: 'https://ssl.ptlogin2.qq.com/ptqrshow?appid=716027609'});
out.badPathSuffix = makeFixture({overlay: 'own', src: 'https://xui.ptlogin2.qq.com/ssl/ptqrshow2?appid=716027609'});
out.badPathPrefix = makeFixture({overlay: 'own', src: 'https://xui.ptlogin2.qq.com/x/ptqrshow?appid=716027609'});
out.badOrigin = makeFixture({overlay: 'own', src: 'https://evil.example/ssl/ptqrshow'});
out.unknownDiv = makeFixture({overlay: 'div'});
out.unknownSpan = makeFixture({overlay: 'other-span'});
out.ownOtherParent = makeFixture({overlay: 'own-class-other-parent'});
out.notLoaded = makeFixture({overlay: 'own', loaded: false});
out.duplicate = makeFixture({overlay: 'own', duplicate: true});
document.body.textContent = JSON.stringify(out);
</script>""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [chrome, "--headless", "--disable-background-networking", "--disable-sync",
         "--no-first-run", "--host-resolver-rules=MAP * ~NOTFOUND",
         f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", page.as_uri()],
        check=True, capture_output=True, text=True, timeout=30,
    )
    return json.loads(proc.stdout.split("<body>", 1)[1].split("</body>", 1)[0])


def test_qr_element_real_structure_027(tmp_path: Path) -> None:
    data = _dom_qr(tmp_path)
    assert data["real"] == [160, 90, 87, 87], f"真实结构必须识别: {data}"
    assert data["realHits"] and data["realHits"] > 0, "夹具必须真的被 qrlogin_img_out 覆盖"
    assert data["legacy"] == [160, 90, 87, 87], "/ptqrshow 旧路径仍必须识别"
    assert data["badPathSuffix"] == "ambiguous"
    assert data["badPathPrefix"] == "ambiguous"
    assert data["badOrigin"] == "ambiguous"
    assert data["unknownDiv"] == "ambiguous", "未知遮挡必须拒绝"
    assert data["unknownSpan"] == "ambiguous", "非 qrlogin_img_out 的 sibling 遮挡必须拒绝"
    assert data["ownOtherParent"] == "ambiguous", "不同父容器的覆盖层必须拒绝"
    assert data["notLoaded"] == "pending"
    assert data["duplicate"] == "ambiguous"


def test_qr_clip_projection_live_geometry_027(tmp_path: Path) -> None:
    """用真机实测几何验证 _qr_clip 投影：L1 715×400@(285,111) → L2 407×331@(24.5,58)
    → QR 87×87@(160,90.5)；最终顶层 clip 应为 [469.5, 259.5, 87, 87]。"""
    ctl = StartCloudController(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
                               log=lambda m: None, browser="/usr/bin/chromium")

    class Driver:
        depth = 0

        @property
        def switch_to(self):
            return self

        def frame(self, f):
            assert f in ("outer", "inner")
            self.depth += 1

        def parent_frame(self):
            self.depth -= 1

        def default_content(self):
            self.depth = 0

        def execute_script(self, js, *args):
            if js in (ctl.SECURITY_JS, ctl.OAUTH_SECURITY_JS):
                return 'clear'
            if js == ctl.QR_FRAME_JS:
                if self.depth == 0:
                    return ['outer', 285, 111, 715, 400]
                if self.depth == 1:
                    return ['inner', 24.5, 58, 407, 331]
                raise AssertionError(self.depth)
            if js == ctl.QR_ELEMENT_JS:
                assert self.depth == 2
                return [160, 90.5, 87, 87]
            if js == ctl.QR_CLIP_JS:
                target, x, y, w, h, nested = args
                if nested:
                    assert self.depth == 1 and target == 'inner'
                else:
                    assert self.depth == 0 and target == 'outer'
                return [x, y, w, h]
            if js == ctl.DIALOG_ROOT_JS:
                return None
            raise AssertionError("unexpected script")

    ctl.driver = Driver()
    assert ctl._qr_clip() == [469.5, 259.5, 87, 87]
    assert not ctl.login_block
