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

另含「三层真实文档」夹具（顶层 start.qq.com → L1 graph.qq.com → L2
xui.ptlogin2.qq.com，均由本地 TLS 服务提供并做 host 映射，不联网），
在各自真实文档里执行产品未经改动的 QR_FRAME_JS / QR_ELEMENT_JS / QR_CLIP_JS：
- L2 的 qrlogin_img_out 确实抢到 elementFromPoint，但 L1（nested=True）与
  顶层的 QR_CLIP_JS 命中不受它影响（覆盖层属于另一份文档）；
- 同一份文档内的未知遮挡仍让 QR_CLIP_JS 返回 null（命中判据没有放空）。
0.1.26 上 L2 取不到码图矩形，这两条同样必红。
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


# ---------------------------------------------------------------------------
# 三层真实文档夹具（0.1.27 c 项）：顶层 start.qq.com → L1 graph.qq.com →
# L2 xui.ptlogin2.qq.com。三个文档都由本地 TLS 服务提供（受信域名映射到
# 127.0.0.1，其余域名一律 NOTFOUND，不联网），在各自文档里执行产品未经改动的
# QR_FRAME_JS / QR_ELEMENT_JS / QR_CLIP_JS，调用方式与 Selenium 相同
# （脚本作为函数体，参数经 arguments 传入）。
# ---------------------------------------------------------------------------

_TRUSTED_HOSTS = ("start.qq.com", "graph.qq.com", "xui.ptlogin2.qq.com")
_MASK_JS = (
    "function(){const m=document.createElement('div');"
    "m.style.cssText='position:fixed;left:0;top:0;width:100%;height:100%;z-index:99';"
    "document.body.appendChild(m);return m;}"
)

# 顶层（start.qq.com）：外层 OAuth 框 715×400 @ (285,111)；收到 L1 结果后判外层命中。
_TOP_HTML = """<!doctype html><meta charset="utf-8"><style>html,body{margin:0}</style>
<iframe id="outer" src="https://graph.qq.com/oauth/show?appid=716027609"
 style="position:absolute;left:285px;top:111px;width:715px;height:400px;border:0"></iframe>
<script>
const clipJs=@@CLIP@@, frameJs=@@FRAME@@, mask=@@MASK@@;
const out={top:null,l1:null}; let fin=false;
function compute(){
  if(out.top||!out.l1) return;
  const fr=new Function(frameJs)();
  if(!Array.isArray(fr)){out.top={frame:fr};return;}
  const fr1=out.l1.frame, r=out.l1.l2.rect;
  if(!Array.isArray(fr1)||!Array.isArray(r)){out.top={frame:fr.slice(1)};return;}
  const f=fr[0],x=fr[1]+fr1[0]+r[0],y=fr[2]+fr1[1]+r[1],w=r[2],h=r[3];
  const clip=new Function(clipJs)(f,x,y,w,h,false);
  const m=mask(), masked=new Function(clipJs)(f,x,y,w,h,false); m.remove();
  out.top={frame:fr.slice(1),x:x,y:y,clip:clip,masked:masked};
}
function finish(){ if(fin||!out.top||!out.l1) return; fin=true; document.body.textContent=JSON.stringify(out); }
addEventListener('message',e=>{const m=e.data; if(m&&m.tag==='l1'){out.l1=m.data;compute();finish();}});
addEventListener('load',()=>{compute();finish();});
setTimeout(finish,4000);
</script>"""

# L1（graph.qq.com）：内层登录框 407×331 @ (154,98)；在内层框加载后判内层命中（nested=True）。
_L1_HTML = """<!doctype html><meta charset="utf-8"><style>html,body{margin:0}</style>
<iframe id="inner" src="https://xui.ptlogin2.qq.com/web/login?appid=716027609"
 style="position:absolute;left:154px;top:98px;width:407px;height:331px;border:0"></iframe>
<script>
const clipJs=@@CLIP@@, frameJs=@@FRAME@@, mask=@@MASK@@;
let l2=null, done=false;
function post(){ if(done) return; done=true;
  top.postMessage({tag:'l1',data:{l2:{rect:l2.rect,hits:l2.hits},frame:l2.frame,clip:l2.clip,masked:l2.masked}},'*'); }
function run(){
  if(done||!l2) return;
  const fr=new Function(frameJs)();
  if(!Array.isArray(fr)){l2.frame=fr;post();return;}
  l2.frame=fr.slice(1);
  if(!Array.isArray(l2.rect)){post();return;}
  const f=fr[0],x=fr[1]+l2.rect[0],y=fr[2]+l2.rect[1],w=l2.rect[2],h=l2.rect[3];
  l2.clip=new Function(clipJs)(f,x,y,w,h,true);
  const m=mask(); l2.masked=new Function(clipJs)(f,x,y,w,h,true); m.remove();
  post();
}
addEventListener('message',e=>{const m=e.data; if(m&&m.tag==='l2'){l2=m.data;run();}});
setTimeout(()=>{ if(!l2){l2={rect:'no_l2_message',hits:[]};post();} },3000);
</script>"""

# L2（xui.ptlogin2.qq.com）：真实结构——span#qr_area.qr_0 内 img#qrlogin_img（/ssl/ptqrshow）
# + 同父透明 span.qrlogin_img_out（85×85）。
_L2_HTML = """<!doctype html><meta charset="utf-8"><style>html,body{margin:0}</style>
<div style="position:absolute;left:100px;top:60px;width:300px;height:300px;background:#fff">
 <span id="qr_area" class="qr_0" style="position:relative;display:block;width:87px;height:87px">
  <img id="qrlogin_img" style="width:87px;height:87px;display:block"
   src="https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=716027609&e=2">
  <span class="qrlogin_img_out" style="position:absolute;left:1px;top:1px;width:85px;height:85px"></span>
 </span>
 <p>快捷登录&nbsp;使用QQ手机版扫码登录</p>
</div>
<script>
const elementJs=@@ELEMENT@@;
addEventListener('load',()=>{
  const rect=new Function(elementJs)();
  const hits=[];
  if(Array.isArray(rect)){
    const img=document.getElementById('qrlogin_img'), r=img.getBoundingClientRect();
    for(const x of [r.left+1,r.left+r.width/2,r.right-1])
      for(const y of [r.top+1,r.top+r.height/2,r.bottom-1]){
        const h=document.elementFromPoint(x,y);
        hits.push(h===img?'i':(h&&h.classList.contains('qrlogin_img_out')?'o':'?'));
      }
  }
  parent.postMessage({tag:'l2',data:{rect:rect,hits:hits}},'*');
});
</script>"""


def _page(template: str) -> str:
    return (
        template.replace("@@CLIP@@", json.dumps(Controller.QR_CLIP_JS))
        .replace("@@FRAME@@", json.dumps(Controller.QR_FRAME_JS))
        .replace("@@ELEMENT@@", json.dumps(Controller.QR_ELEMENT_JS))
        .replace("@@MASK@@", "(" + _MASK_JS + ")")
    )


def _qr_like_png(size: int = 111) -> bytes:
    """占位图（不是真实二维码）：三个定位角 + 固定种子伪随机模块，只为让
    img.complete / naturalWidth 成立；二维码帧不落盘、不外传。"""
    import struct
    import zlib

    m = 3
    n = size // m
    grid = [[0] * n for _ in range(n)]

    def finder(x0: int, y0: int) -> None:
        for dy in range(7):
            for dx in range(7):
                ring = max(abs(dx - 3), abs(dy - 3))
                grid[y0 + dy][x0 + dx] = 1 if ring in (0, 1, 3) else 0

    finder(0, 0)
    finder(n - 7, 0)
    finder(0, n - 7)
    seed = 0x27
    for y in range(n):
        for x in range(n):
            reserved = (x < 8 and y < 8) or (x >= n - 8 and y < 8) or (x < 8 and y >= n - 8)
            if reserved:
                continue
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            grid[y][x] = seed & 1
    rows = []
    for py in range(size):
        row = bytearray(b"\x00")
        for px in range(size):
            v = 0 if grid[py // m][px // m] else 255
            row += bytes((v, v, v))
        rows.append(bytes(row))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


def _run_nested(tmp_path: Path) -> dict:
    import http.server
    import ssl
    import threading
    import urllib.parse

    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("需要 Chrome 才能跑三层嵌套夹具")
    if not shutil.which("openssl"):
        pytest.skip("需要 openssl 为夹具生成一次性自签证书")
    work = tmp_path / "nested"
    work.mkdir()
    cert, key = work / "cert.pem", work / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=start.qq.com",
            "-addext", "subjectAltName=" + ",".join(f"DNS:{h}" for h in _TRUSTED_HOSTS),
            "-keyout", str(key), "-out", str(cert),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    pages = {
        "/start.html": ("text/html; charset=utf-8", _page(_TOP_HTML).encode("utf-8")),
        "/oauth/show": ("text/html; charset=utf-8", _page(_L1_HTML).encode("utf-8")),
        "/web/login": ("text/html; charset=utf-8", _page(_L2_HTML).encode("utf-8")),
        "/ssl/ptqrshow": ("image/png", _qr_like_png()),
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802 - http.server 约定的方法名
            route = pages.get(urllib.parse.urlparse(self.path).path)
            if route is None:
                self.send_response(404)
                self.end_headers()
                return
            ctype, body = route
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    rules = ",".join(f"MAP {h} 127.0.0.1:{port}" for h in _TRUSTED_HOSTS) + ", MAP * ~NOTFOUND"
    try:
        proc = subprocess.run(
            [
                chrome, "--headless", "--disable-background-networking", "--disable-sync",
                "--no-first-run", "--ignore-certificate-errors",
                f"--host-resolver-rules={rules}", "--virtual-time-budget=10000",
                f"--user-data-dir={work / 'profile'}", "--dump-dom",
                "https://start.qq.com/start.html",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=90,
        )
    finally:
        server.shutdown()
        server.server_close()
    return json.loads(proc.stdout.split("<body>", 1)[1].split("</body>", 1)[0])


@pytest.fixture(scope="module")
def nested(tmp_path_factory: pytest.TempPathFactory) -> dict:
    return _run_nested(tmp_path_factory.mktemp("nested027"))


def test_nested_l2_overlay_does_not_block_l1_and_top_clip(nested: dict) -> None:
    """c 项：L2 的 qrlogin_img_out 不应影响 L1（nested=True）与顶层的 QR_CLIP_JS 命中。"""
    l1, top = nested["l1"], nested["top"]
    l2 = l1["l2"]
    assert set(l2.get("hits", [])) <= {"i", "o"} and "o" in l2.get("hits", []), f"夹具自检：覆盖层应抢到命中点: {l2}"
    assert l2.get("rect") == [100, 60, 87, 87], f"三层真实文档内 L2 码图应被识别: {l2.get('rect')}"
    assert l1.get("frame") == [154, 98, 407, 331], l1.get("frame")
    assert l1.get("clip") == [254, 158, 87, 87], f"L1 内 QR_CLIP_JS(nested) 不应被 L2 覆盖层挡住: {l1}"
    assert top.get("frame") == [285, 111, 715, 400], top.get("frame")
    assert top.get("clip") == [539, 269, 87, 87], f"顶层 QR_CLIP_JS 不应被 L2 覆盖层挡住: {top}"


def test_nested_same_document_overlay_still_blocks_clip(nested: dict) -> None:
    """同一文档内的未知遮挡：L1 内对内层框、顶层对外层框的命中都必须判失败。"""
    l1, top = nested["l1"], nested["top"]
    assert isinstance(l1.get("clip"), list) and isinstance(top.get("clip"), list), f"正控失败: {nested}"
    assert l1.get("masked") is None, f"L1 内同文档遮挡应使 QR_CLIP_JS 返回 null: {l1.get('masked')}"
    assert top.get("masked") is None, f"顶层同文档遮挡应使 QR_CLIP_JS 返回 null: {top.get('masked')}"
