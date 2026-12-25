"""0.1.27 QA 负控：L2 QQ 二维码页真实结构（/ssl/ptqrshow + qrlogin_img_out 覆盖）。

0.1.26 真机第二轮：L2 的 `img#qrlogin_img` 的 currentSrc pathname 是 `/ssl/ptqrshow`
（代码只认 `/ptqrshow`），且 img 被同父 `SPAN#qr_area.qr_0` 内的透明
`span.qrlogin_img_out`（85×85 hover tips 层）覆盖 → `QR_ELEMENT_JS` 返回 ambiguous。

本文件用 Chrome 离线 DOM 夹具（真实结构）验证：
- `/ssl/ptqrshow` + `qrlogin_img_out` 覆盖：必须识别为有效 QR（返回 [x,y,w,h]）；
- `/ptqrshow`（旧路径，无覆盖）：仍然有效；
- 其它 path（非 /ptqrshow、非 /ssl/ptqrshow）：仍拒（'ambiguous'）；
- 未知遮挡（非 QR 自身容器覆盖层）：仍拒（'ambiguous'）；
- 无 img：'pending'。
旧实现（0.1.26）上 ssl_with_out 那条必红。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller


def _dom_results(tmp_path: Path) -> dict:
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("需要 Chrome 才能跑离线 DOM 夹具")
    page = tmp_path / "qr_dom.html"
    page.write_text(
        """<!doctype html><meta charset="utf-8">
<style>body{margin:0}</style>
<div id="root"></div><script>
const script = """
        + json.dumps(Controller.QR_ELEMENT_JS)
        + r""";
window.addEventListener('load', () => {
  const loc = new URL('https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=716027609&e=2');
  const fn = () => new Function('location', 'return function(){' + script + '}')(loc);
  const root = document.getElementById('root');
  const out = {};
  function build(o) {
    root.innerHTML = '<div id="qr_area" class="qr_0" style="position:relative;width:87px;height:87px">' +
      (o.img ? '<img id="qrlogin_img" style="width:87px;height:87px;display:block">' : '') +
      (o.overlay || '') + '</div>';
    if (o.img) {
      const img = root.querySelector('#qrlogin_img');
      Object.defineProperty(img, 'currentSrc', {value: o.src});
      Object.defineProperty(img, 'complete', {value: true});
      Object.defineProperty(img, 'naturalWidth', {value: 111});
      Object.defineProperty(img, 'naturalHeight', {value: 111});
    }
  }
  const fixtures = {
    ssl_with_out: {img: true, src: 'https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=716027609&e=2',
      overlay: '<span class="qrlogin_img_out" style="position:absolute;left:0;top:0;width:85px;height:85px;z-index:5"></span>'},
    classic: {img: true, src: 'https://xui.ptlogin2.qq.com/ptqrshow?appid=716027609'},
    wrong_path: {img: true, src: 'https://xui.ptlogin2.qq.com/other/foo'},
    unknown_overlay: {img: true, src: 'https://xui.ptlogin2.qq.com/ssl/ptqrshow?x=1',
      overlay: '<div class="unknown-mask" style="position:absolute;left:0;top:0;width:87px;height:87px;z-index:6"></div>'},
    no_img: {img: false},
  };
  for (const name of Object.keys(fixtures)) { build(fixtures[name]); out[name] = fn()(); }
  document.body.textContent = JSON.stringify(out);
});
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


def test_ssl_ptqrshow_with_own_overlay_is_recognized(tmp_path: Path) -> None:
    data = _dom_results(tmp_path)
    r = data["ssl_with_out"]
    assert isinstance(r, list) and len(r) == 4, f"/ssl/ptqrshow + qrlogin_img_out 应识别为有效 QR: {r}"
    assert r[2] == 87 and r[3] == 87, r


def test_classic_ptqrshow_still_recognized(tmp_path: Path) -> None:
    data = _dom_results(tmp_path)
    assert isinstance(data["classic"], list) and len(data["classic"]) == 4, data["classic"]


def test_other_qr_path_is_rejected(tmp_path: Path) -> None:
    data = _dom_results(tmp_path)
    assert data["wrong_path"] == "ambiguous", data["wrong_path"]


def test_unknown_overlay_is_still_rejected(tmp_path: Path) -> None:
    """未知遮挡（不是 QR 自身容器覆盖层）必须仍判 ambiguous，不得放宽成随便命中都行。"""
    data = _dom_results(tmp_path)
    assert data["unknown_overlay"] == "ambiguous", data["unknown_overlay"]


def test_missing_qr_img_is_pending(tmp_path: Path) -> None:
    data = _dom_results(tmp_path)
    assert data["no_img"] == "pending", data["no_img"]
