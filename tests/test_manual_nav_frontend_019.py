"""0.1.19 人工导航前端修复单测（CI 无浏览器：纯函数经 node 直验 + 模板源码断言）。

对应 W4 三个前端真 bug（Chief 真机实证 2026-12-18）：
1. 取消前端二次开关：点击「运行画面」图片即转发（后端 manual_nav_enabled() 仍是总闸，
   未开启时 403 并 toast 提示）；旧 #nav-toggle + localStorage nav_manual 拦截点击已移除。
2. 采集期间持续刷新画面：collecting 为真时轮询继续（collect_batch 不写 task_state.json，
   task 显示「已结束」也不能停），并把运行页标注成「采集进行中」。
3. letterbox 坐标换算：#live-img object-fit:contain 实际绘制区 < 元素盒，
   按自然宽高比等比缩放后换算像素坐标；黑边（绘制区外）点击不转发。

node 可用性：GitHub Actions ubuntu-latest 预装 node（本机 node v24 亦可用）。
「CI 无浏览器」：node 是 JS 运行时，不是浏览器，满足约束。
"""

from __future__ import annotations

import json
import re
import subprocess
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "app" / "panel" / "templates" / "index.html"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

BEGIN = "/* ===== nav-pure:begin ===== */"
END = "/* ===== nav-pure:end ===== */"


def _require_node() -> str:
    exe = shutil.which("node")
    if not exe:
        raise AssertionError("CI 环境缺少 node（GitHub Actions ubuntu-latest 预装；纯函数单测依赖 node）")
    return exe


_RENDERED: dict[str, str] = {}

def _index_html(tmp_path: Path) -> str:
    """GET / 的响应体 —— 走**真实渲染路径**（与 views/system.py:get_index 同一条 render_template 调用）。

    阶段 4 · 4-1 改定位（§5.58 第 6 条，架构师已签）：原实现直接读 `templates/index.html`。
    4-2/4-3 把 JS/CSS 拆到 `static/` 之后 index.html 只剩骨架，直接读文件就找不到 nav-pure 块了。
    改为调用与 `get_index` 完全相同的 `render_template(...)`：渲染结果即 `GET /` 响应体 ——
    拆分前 = 文件原文（与改动前逐字节相同），拆分后 = 骨架 + 片段拼装结果，**本函数此后无需再改**。
    """
    key = str(tmp_path)
    if key in _RENDERED:
        return _RENDERED[key]
    panel = fk.load_panel(tmp_path / "idx_render")
    html = panel.render_template(
        "index.html",
        tasks=json.dumps(panel.TASKS, ensure_ascii=False),
        fields=json.dumps(panel.FORM_FIELDS, ensure_ascii=False),
        teams=json.dumps(panel.TEAM_KEYS, ensure_ascii=False),
    )
    _RENDERED[key] = html
    return html


def _pure_block(tmp_path: Path) -> str:
    html = _index_html(tmp_path)
    m = re.search(re.escape(BEGIN) + r"\n(.*?)" + re.escape(END), html, re.S)
    assert m, "GET / 响应体缺失 nav-pure 标记块（前后标记必须完整）"
    return m.group(1)


def _node_run(tmp_path: Path, assertions: str) -> None:
    """把 nav-pure 纯函数块 + 断言代码交给 node 执行（CI 无浏览器）。"""
    exe = _require_node()
    prog = tmp_path / "nav-pure-test.mjs"
    prog.write_text(_pure_block(tmp_path) + "\n" + assertions, encoding="utf-8")
    r = subprocess.run([exe, str(prog)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, "node 断言失败:\n" + r.stdout + r.stderr


def test_collecting_true_keeps_polling(tmp_path: Path) -> None:
    """「collecting 为真时轮询继续」：无论 task 终态如何都继续轮询（2s）。"""
    _node_run(tmp_path, r"""
function check(cond, msg) { if (!cond) throw new Error(msg); }
// 采集为真：running/终态/idle 一律继续轮询
for (const st of ['running', 'success', 'failed', 'finished', 'stopped', 'idle', '']) {
  check(navPollDecision(st, true) === 'poll', 'collecting=true 时 ' + JSON.stringify(st) + ' 必须继续轮询');
}
// 采集为假：running/idle/空 继续轮询，终态才停
check(navPollDecision('running', false) === 'poll', '未采集 running 继续轮询');
check(navPollDecision('idle', false) === 'poll', '未采集 idle 继续轮询');
for (const st of ['success', 'failed', 'finished', 'stopped']) {
  check(navPollDecision(st, false) === 'stop', '未采集 ' + st + ' 必须停轮询');
}
console.log('collecting-keeps-polling: OK');
""")
    # 源码断言：loadRunning 必须用 s.collecting 驱动轮询决策，并把运行页标注成采集进行中
    html = _index_html(tmp_path)
    assert "const collecting = !!s.collecting;" in html, "loadRunning 必须读取 /api/status.collecting"
    assert "navPollDecision(t.status, collecting)" in html, "轮询决策必须走 navPollDecision"
    assert "锚点采集进行中（画面持续刷新）" in html, "采集期运行页必须标注「采集进行中」"
    assert "if (navPollDecision(t.status, collecting) === 'stop') stopRunningPoll();" in html, \
        "仅 collecting 为假且 task 终态时停轮询"


def test_letterbox_coord_conversion(tmp_path: Path) -> None:
    """「letterbox 坐标换算」：object-fit:contain 等比绘制区校正，黑边点击返回 null。"""
    _node_run(tmp_path, r"""
function eq(a, b) {
  if (a === null || b === null) { if (a === b) return; throw new Error('期望 ' + a + ' 得到 ' + b); }
  if (a.length !== b.length) throw new Error('长度不符 ' + a + ' vs ' + b);
  for (let i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) > 0.5) throw new Error('期望 ' + a + ' 得到 ' + b);
}
// 盒 1000×360 内 1920×1080 横图：scale=min(1000/1920,360/1080)=1/3，绘制区 640×360，左右黑边各 180
const r1 = {left: 0, top: 0, width: 1000, height: 360};
eq(liveImgPointToPixel(500, 180, r1, 1920, 1080), [960, 540]);   // 中心点 → 原始像素中心
eq(liveImgPointToPixel(500, 0, r1, 1920, 1080), [960, 0]);       // 绘制区顶部
eq(liveImgPointToPixel(200, 180, r1, 1920, 1080), [60, 540]);    // 绘制区内
if (liveImgPointToPixel(179, 180, r1, 1920, 1080) !== null) throw new Error('左黑边必须不转发');
if (liveImgPointToPixel(900, 180, r1, 1920, 1080) !== null) throw new Error('右黑边必须不转发');
// 竖图 640×800 在宽盒：scale=min(1000/640,360/800)=0.45，绘制区 288×360，offX=356
const r2 = {left: 10, top: 20, width: 1000, height: 360};
eq(liveImgPointToPixel(10 + 356, 20 + 180, r2, 640, 800), [0, 400]);          // 绘制区左缘
if (liveImgPointToPixel(10 + 356 + 288 + 5, 20 + 180, r2, 640, 800) !== null) throw new Error('右黑边必须不转发');
// 无图片信息：naturalWidth=0 → null
if (liveImgPointToPixel(500, 180, r1, 0, 0) !== null) throw new Error('naturalWidth=0 必须不转发');
console.log('letterbox-conversion: OK');
""")
    # 源码断言：点击处理必须调用 letterbox 校正函数并忽略黑边
    html = _index_html(tmp_path)
    assert "liveImgPointToPixel(e.clientX, e.clientY, rect, img.naturalWidth, img.naturalHeight)" in html, \
        "点击换算必须走 letterbox 校正函数"
    assert "点在画面外（letterbox 黑边），未转发" in html, "黑边点击必须提示且不转发"


def test_click_image_forwards_directly_no_frontend_gate(tmp_path: Path) -> None:
    """「点击图片即转发」：前端二次开关已移除，点击 live-img 直接 POST /api/nav/click。"""
    html = _index_html(tmp_path)
    # 1) 旧的开关/存储门禁必须消失（注释里的历史说明除外）
    assert 'id="nav-toggle"' not in html, "前端二次开关 #nav-toggle 必须移除"
    assert "localStorage.getItem('nav_manual')" not in html, "nav_manual localStorage 门禁必须移除"
    # 2) 点击处理挂在图片上（不再只挂在受开关控制的 overlay 上）
    assert "img.addEventListener('click'" in html, "点击必须挂在 live-img 上"
    assert "'/api/nav/click'" in html, "点击必须 POST /api/nav/click 转发"
    # 3) overlay 只作提示层（pointer-events:none），不得拦截图片点击
    assert "#nav-overlay{position:absolute;inset:0;pointer-events:none;" in html, "overlay 必须 pointer-events:none"
    assert "#live-img{cursor:crosshair}" in html, "live-img 必须可点击样式"
    # 4) 后端未开启（403）时 toast 提示，不静默
    assert "d.error || d.message || res.status" in html, "403/失败必须 toast 出原因"
