"""登录闸（LoginGate）：START 登录弹层 / OAuth iframe / 二维码出码与登录态观测。

阶段 2a PR-2a-1：方法体与属性语义从 `app/engine/start_cloud.py` 的登录闸方法组
逐字搬入（结构不变，行为逐字节等价）。宿主 `StartCloudController` 保留同名门面
（property + 委托方法）与全部状态名的可写语义，测试与执行器看到的对象不变。

约定：本模块只做「登录」这件事——起弹层、出码、作废旧码、轮询登录信号；
浏览器生命周期（launch/relaunch）与进游戏仍归 start_cloud.py。
`StartCloudExecutor.ensure_start_login` 不搬：它有 3 条既有测试对
`engine.task.executor.invalidate_qr_file` 做模块级 monkeypatch，且状态归执行器自身。
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from engine.audit.log import format_log_line
from engine.audit.reasons import TARGET_FAILURES
from engine.queue.text import diag_summary
from engine.start_auth import probes
from engine.start_auth.qr_files import invalidate_qr_file, qr_valid_marker
from engine.start_auth.qr_geometry import offset_into_frame, parse_rect, valid_rect_list
from engine.start_auth.session_state import (build_session_snapshot, marker_payload,
                                           session_status)


# ---------------------------------------------------------------- QR 裁剪探测分段（PR-5-3）
# 说明：StartCloudController 不继承 LoginGate，而是用 `LoginGate.method(self, …)` 委托；
# 因此段与段之间**不能**用 `self._x()` 互相调用（那个 self 上没有这些方法）。
# 这五段一律收 `ctl` 作为第一位参数，内部只通过 `ctl.<原有方法>` 与 `ctl.driver` 交互。
def _qr_probe_frames(ctl, probe):
    """原 `for depth in range(2)` 段：返回早期状态（blocked/pending/ambiguous）或 None 表示继续。"""
    for depth in range(2):
        frame = ctl.driver.execute_script(ctl.QR_FRAME_JS)
        if frame == "security_check":
            ctl.login_block = frame
            return "blocked"
        if frame == "pending":
            if not depth:
                return "pending"
            break
        if frame == "ambiguous":
            return "ambiguous"
        if not isinstance(frame, list) or len(frame) != 5 or frame[0] is None:
            raise ValueError
        probe["frames"].append(frame)
        probe["saw"] = True
        ctl.driver.switch_to.frame(frame[0])
        if not ctl._safe_page("oauth_security_probe_failed", oauth=True):
            return "blocked"
    return None

def _qr_probe_element(ctl, probe, security_only):
    """原 QR_ELEMENT_JS 判定 + 分派：返回 (早期状态 or None, 顶层 rect 或帧内换算后的 coords)。"""
    value = ctl.driver.execute_script(ctl.QR_ELEMENT_JS)
    if value == "security_check":
        ctl.login_block = value
        return "blocked", None
    if value == "qr_expired":
        # 0.1.28：已知过期层 → 不是未知遮挡、不是安全验证；不写 login_block。
        return "qr_expired", None
    if value in ("pending", "ambiguous"):
        return value, None
    rect = ctl._qr_rect(value)
    if not ctl._safe_page("oauth_security_probe_failed", oauth=True) or security_only or not rect:
        return "ok", None
    return _qr_clip_in_frames(ctl, probe, rect)

def _qr_clip_in_frames(ctl, probe, rect):
    """原 `for index, (target, dx, dy, fw, fh) in enumerate(reversed(frames))` 段。"""
    frames = probe["frames"]
    x, y, w, h = rect
    for index, (target, dx, dy, fw, fh) in enumerate(reversed(frames)):
        moved = offset_into_frame((x, y, w, h), dx, dy, fw, fh)
        if moved is None:
            raise ValueError
        x, y, w, h = moved
        if len(frames) == 2 and index == 0:
            probe["failure"] = "oauth_frame_failed"
            ctl.driver.switch_to.parent_frame()
            if not ctl._safe_page("oauth_security_probe_failed", oauth=True):
                return "blocked", None
            hit = ctl.driver.execute_script(ctl.QR_CLIP_JS, target, x, y, w, h, True)
            if hit == "security_check":
                ctl.login_block = hit
                return "blocked", None
            if hit != [x, y, w, h]:
                return "ambiguous", None
    return None, (x, y, w, h)

def _qr_release_frames(ctl, probe):
    """原 finally 段：回到顶层、非阻断时记住 dialog root；切换失败仍转 oauth_frame_failed。"""
    frames = probe["frames"]
    if not frames:
        return
    try:
        ctl.driver.switch_to.default_content()
    except Exception:
        ctl.login_block = ctl.login_block or "oauth_frame_failed"
        raise
    if not ctl.login_block:
        ctl._remember_dialog_root(frames[0][0])

def _qr_confirm_clip(ctl, probe, coords):
    """原 finally 之后的收口：顶层安全页 → 顶层 clip 命中 → 有效性判定。"""
    if not ctl._safe_page("login_probe_failed"):
        return "blocked", None, probe["saw"]
    probe["failure"] = "qr_probe_failed"
    x, y, w, h = coords
    value = ctl.driver.execute_script(ctl.QR_CLIP_JS, probe["frames"][0][0], x, y, w, h, False)
    if value == "security_check":
        ctl.login_block = value
        return "blocked", None, probe["saw"]
    try:
        valid = bool(ctl._qr_rect(value)) and value[2:] == [w, h]
    except ValueError:
        valid = False
    if not valid:
        return "ambiguous", None, probe["saw"]
    return "ok", value, probe["saw"]


class LoginGate:
    """登录闸：持有登录组状态，方法名与签名与基线 StartCloudController 一致。"""

    @property
    def login_block(self) -> str | None:
        return self._login_block

    @login_block.setter
    def login_block(self, value: str | None) -> None:
        """任何阻断原因都立即作废旧码，不等下一轮轮询。"""
        self._login_block = value
        if value:
            self.invalidate_qr()

    def invalidate_qr(self) -> bool:
        return invalidate_qr_file(self.qr_file)

    def _notify_progress(self) -> None:
        """0.1.28：进度回调（排队阶段就地更新运行记录）。"""
        cb = getattr(self, 'progress_callback', None)
        if callable(cb):
            try:
                cb()
            except Exception:  # noqa: BLE001 - 记录失败不得影响主流程
                pass

    def ensure_login_dialog(self) -> bool:
        """打开 START 登录弹层（幂等：OAuth iframe 已开不重开、不重刷日志）。

        0.1.14 稳定化：登录闸每 2 秒轮询本方法，若不幂等则每轮都点登录、
        弹层每 2 秒重开、二维码每 2 秒刷新——用户无法稳定扫码（真机 20:39 实证）。
        """
        if self.login_ok():
            self._login_miss = 0
            self._log("[login] 已登录（无需弹层）")
            return False
        if self.login_block:
            return False
        if self.login_state not in ('signed_out', 'authorizing'):
            return False
        if self._dialog_open():
            return True  # 已开：不重开、不刷「点击/裁剪」日志（幂等）
        if self.login_block or self.login_state != 'signed_out':
            return False
        rect = self._evaluate_rect(self.LOGIN_BUTTON_JS)
        if rect is None:
            self._login_miss += 1
            if self._login_miss >= 10:  # ~20s（2s 轮询）仍未命中 → dump 页面诊断
                self._login_miss = 0
                self._dump_page_diagnostics()
            else:
                self._log("[login] 未找到登录按钮（等待 START 页面加载…）")
            return False
        self._login_miss = 0
        x, y, w, h = rect
        self._log('[login] 找到登录按钮')
        opened = self._evaluate(self.LOGIN_CLICK_JS, x + w // 2, y + h // 2)
        if opened is not True:
            self.login_block = 'security_check' if opened == 'security_check' else 'blocked_by_overlay'
            return False
        self._dialog_root = None
        # 点击后等 OAuth iframe 出现（至多 ~8s），让 extract_qr 能命中
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if not self._safe_page('login_probe_failed'):
                return False
            if self._dialog_open():
                self._log('[login] 登录弹层已开')
                return True
            if self.login_block:
                return False
            time.sleep(0.5)
        self._log("[login] 点击后 8s 未见 OAuth iframe")
        return False

    def _dialog_open(self) -> bool:
        """OAuth iframe 是否已开（幂等判定：QR_IFRAME_JS 命中 4 元 rect 即已开）。"""
        try:
            found = self.driver.execute_script(self.QR_IFRAME_JS)
            if found is None or isinstance(found, dict) and 'hosts' in found:
                return False
            if isinstance(found, list) and len(found) == 4 and all(type(n) is int for n in found):
                return True
            raise ValueError
        except Exception:
            self.login_block = 'oauth_frame_failed'
            return False

    def _remember_dialog_root(self, frame: Any) -> None:
        """授权复核通过时记录弹层根节点；失败不阻断当前安全判定，但后续关不靠猜测。"""
        try:
            root = self.driver.execute_script(self.DIALOG_ROOT_JS, frame)
        except Exception:
            return
        if root:
            self._dialog_root = root

    def _oauth_guard(self) -> bool:
        """关闭弹层/启动前复核仍存在的授权子框（含跨域）。

        本人账号区域已出现也不能跳过：进入每个受信 OAuth iframe 检查安全验证；
        子框切换/求值异常、未知或多余可见 iframe、超出已观察层级均按无法判定阻断。
        """
        if self.login_block:
            return False
        failure = 'oauth_security_probe_failed'
        frames: list[Any] = []

        try:
            if not self._safe_page(failure):
                return False
            for depth in range(2):
                frame = self.driver.execute_script(self.QR_FRAME_JS)
                if frame == 'security_check':
                    self.login_block = 'security_check'
                    return False
                if frame == 'pending':
                    if depth == 0:
                        return True
                    break
                if (not isinstance(frame, list) or len(frame) != 5
                        or frame[0] is None or frame[3] == 0 or frame[4] == 0):
                    raise ValueError
                frames.append(frame)
                self.driver.switch_to.frame(frame[0])
                if not self._safe_page(failure, oauth=True):
                    return False
            if len(frames) == 2:
                inner = self.driver.execute_script(self.QR_FRAME_JS)
                if inner == 'security_check':
                    self.login_block = 'security_check'
                    return False
                if inner != 'pending':
                    raise ValueError
            if frames:
                frame = frames[0][0]
                self.driver.switch_to.default_content()
                frames = []
                if not self._safe_page(failure):
                    return False
                self._remember_dialog_root(frame)
            return True
        except Exception:
            self.login_block = self.login_block or failure
            return False
        finally:
            if frames:
                try:
                    self.driver.switch_to.default_content()
                except Exception:
                    self.login_block = self.login_block or failure

    def close_login_dialog(self) -> bool:
        """等待自然关闭；只对已确认根节点内可见且中心命中的关闭控件点击一次。"""
        clicked = False
        for attempt in range(13):
            if not self.login_pending():
                self.login_block = self.login_block or 'login_unconfirmed'
                return False
            if not self.invalidate_qr():
                self.login_block = 'qr_invalidate_failed'
                return False
            if not self._oauth_guard():
                reason = self.login_block or 'oauth_security_probe_failed'
                self._log('[login] 授权框安全复核未通过：%s，未关闭弹层、未启动游戏' % reason)
                return False
            allow = attempt >= 4 and not clicked
            try:
                state = self.driver.execute_script(self.CLOSE_DIALOG_BTN_JS, self._dialog_root, allow)
            except Exception:
                # 已确认根节点可能随页面重渲染失效：丢弃引用后重判，不猜测关闭。
                state = None
                if self._dialog_root is not None:
                    self._dialog_root = None
                    state = self._evaluate(self.CLOSE_DIALOG_BTN_JS, None, allow)
            if state == 'clear':
                self._dialog_root = None
                if attempt:
                    self._log('[login] 登录弹层已关闭，启动前另行核验命中')
                return True
            if state == 'closing':
                clicked = True
            elif state != 'waiting':
                self.login_block = 'security_check' if state == 'security_check' else 'login_probe_failed'
                return False
            if attempt < 12:
                time.sleep(0.25)
        self.login_block = 'blocked_by_overlay'
        self._log('[login] 登录弹层仍在，停止本轮，未启动游戏')
        return False

    def refresh_expired_qr(self) -> bool:
        """0.1.28：点一次「二维码失效 请点击刷新」换新码（架构师签署）。

        前置五项缺一不可（QR_REFRESH_JS 内逐项校验）：① 唯一可见的 #qr_invalid_tips；
        ② 文本严格等于「二维码失效 请点击刷新」；③ 祖先链在二维码容器 span#qr_area 内；
        ④ 命中自检通过（elementFromPoint 落点确为该控件本身）；⑤ 整轮只点一次
        （本方法用 self.qr_refresh_clicked 兜底，已点过就返回 False 停手）。

        点后等待 QR_ELEMENT_JS 恢复（可扫矩形）；未恢复则不再点，交外层收口。
        只点第一道门登录页里的过期提示层，不涉及游戏账号/协议/平台。
        """
        if self.qr_refresh_clicked:
            return False
        if not self.driver:
            return False
        frames: list[Any] = []
        try:
            for depth in range(2):
                frame = self.driver.execute_script(self.QR_FRAME_JS)
                if frame == 'security_check':
                    self.login_block = 'security_check'
                    return False
                if frame == 'pending':
                    if not depth:
                        return False
                    break
                if frame == 'ambiguous':
                    return False
                if not isinstance(frame, list) or len(frame) != 5 or frame[0] is None:
                    return False
                frames.append(frame)
                self.driver.switch_to.frame(frame[0])
                if not self._safe_page('oauth_security_probe_failed', oauth=True):
                    return False
            if not frames:
                return False
            target = self.driver.execute_script(self.QR_REFRESH_JS)
            if target == 'security_check':
                self.login_block = 'security_check'
                return False
            if not isinstance(target, list) or len(target) != 4:
                return False
            if not self.driver.execute_script(self.QR_REFRESH_CLICK_JS):
                return False
            self.qr_refresh_clicked = True
            self._log('[qr] 二维码已过期，已点一次刷新控件换码')
            # 点后等码恢复（页面换码需要时间，最多 ~12s）
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                time.sleep(1.0)
                if self.login_block:
                    return False
                value = self.driver.execute_script(self.QR_ELEMENT_JS)
                if isinstance(value, list) and len(value) == 4:
                    self._log('[qr] 已取到刷新后的新二维码')
                    return True
            self._log('[qr] 刷新后未取到新二维码，不再重试')
            return False
        except Exception:  # noqa: BLE001
            return False
        finally:
            if frames:
                try:
                    self.driver.switch_to.default_content()
                except Exception:  # noqa: BLE001
                    pass

    def extract_qr(self) -> bytes | None:
        """只有探测、退框及顶层复核全部成功后，才请求浏览器截取码图区域。"""
        if not self._safe_page('login_probe_failed'):
            return None
        clip = self._qr_clip()
        if not clip or self.login_block:
            return None
        try:
            result = self.driver.execute_cdp_cmd('Page.captureScreenshot', {
                'format': 'png', 'clip': dict(zip(('x', 'y', 'width', 'height'), clip), scale=1),
                'captureBeyondViewport': False})
            png = base64.b64decode(result['data'], validate=True)
            if (not png.startswith(b'\x89PNG\r\n\x1a\n') or png[12:16] != b'IHDR'
                    or abs(int.from_bytes(png[16:20], 'big') - clip[2]) > 1
                    or abs(int.from_bytes(png[20:24], 'big') - clip[3]) > 1):
                raise ValueError
            return png
        except Exception:
            self.login_block = 'qr_capture_failed'
            return None

    @staticmethod
    def _qr_rect(value):
        return parse_rect(value)

    def check_oauth_status(self):
        if self._safe_page('login_probe_failed'):
            self._qr_clip(security_only=True)

    def _qr_clip(self, *, security_only=False):
        """仅支持已观察到的外层 OAuth → 可选内层登录框 → 唯一码图。

        0.1.26：OAuth iframe 刚出现时内层框/码图可能尚未就绪（QR_FRAME_JS/QR_ELEMENT_JS
        返回 pending/ambiguous、剪裁命中暂不通过），做有界等待（QR_READY_TIMEOUT）后
        重试；超时后 ambiguous 才按 qr_probe_failed 阻断，pending 交回外层循环继续等
        （不写 login_block）。安全验证/求值异常/层级越界仍立即阻断，不放宽任何判据。

        0.1.28：QR_ELEMENT_JS 新增 'qr_expired'（已知过期层 qr_mengban/qr_invalid_tips
        或可见 #qr_invalid）。过期**不是**未知遮挡，也不是安全验证：写 qr_expired
        标志并返回 None（不写 login_block），交外层执行「点一次刷新换码」；
        未点/点了没换回来时由外层按 qr_expired 收口。
        """
        deadline = time.monotonic() + self.QR_READY_TIMEOUT
        logged = False
        while True:
            state, clip, saw = self._qr_clip_attempt(security_only=security_only)
            if saw and not logged and not security_only:
                self._log('[qr] OAuth iframe 存在')
                logged = True
            if state == 'ok':
                return clip
            if state == 'qr_expired':
                # 过期不是阻断：标记后交外层处理（外层负责刷新或收口）。
                self.qr_expired = True
                return None
            if state == 'blocked' or security_only:
                return None
            if time.monotonic() >= deadline:
                if state == 'ambiguous':
                    self.login_block = self.login_block or 'qr_probe_failed'
                return None
            time.sleep(self.QR_READY_POLL)

    def save_qr(self, png: bytes) -> None:
        """二维码只写 private/（0700）；绝不写 LOGS/（取证红线）。"""
        if self.login_block:
            raise RuntimeError('登录已阻断，拒绝写入二维码')
        self.qr_file.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.qr_file.parent, 0o700)
        if not invalidate_qr_file(self.qr_file):
            self.login_block = 'qr_invalidate_failed'
            raise RuntimeError('旧二维码未能作废')
        tmp = self.qr_file.with_name(self.qr_file.name + '.tmp')
        try:
            tmp.write_bytes(png)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.qr_file)
            os.chmod(self.qr_file, 0o600)
            info = os.stat(self.qr_file)
            marker = qr_valid_marker(self.qr_file)
            marker.write_text(
                marker_payload(info.st_size, info.st_mtime_ns),
                encoding='utf-8',
            )
            os.chmod(marker, 0o600)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            invalidate_qr_file(self.qr_file)
            raise
        self._log('[qr] 二维码已生成（等待人工扫码）')

    def login_ok(self) -> bool:
        if self.login_block:
            return False
        state = self._evaluate(self.LOGIN_OK_JS)
        if state is True:
            self.login_state = 'confirmed'
            if not self.invalidate_qr():
                self.login_block = 'qr_invalidate_failed'
                return False
        elif state is False:
            self.login_state = 'signed_out'
        elif state in ('login_unconfirmed', 'authorizing', 'blocked_by_overlay'):
            self.login_state = state
        elif state == 'security_check':
            self.login_block = state
        else:
            self.login_block = 'login_probe_failed'
        self._record_session_state(state)
        return state is True

    def _record_session_state(self, state) -> None:
        """把真实页面探测结果写入会话快照（供面板账号页复用判定；不含任何凭据）。"""
        # bool 与 str 都是合法状态键；旧写法 `or state is True` 把 False 丢了，
        # signed_out 永远写不出来（面板只会显示「待核验」）。
        status = session_status(state, self.login_block)
        snapshot = build_session_snapshot(
            status, self.login_block, getattr(self, 'login_reused', False),
            time.strftime('%Y-%m-%dT%H:%M:%S%z'))
        try:
            path = Path(self.data_dir) / 'start_session_state.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.tmp')
            tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding='utf-8')
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except OSError:
            pass

    def note_login_reused(self) -> None:
        """本轮进闸时已登录（复用既有会话）：置标记并立刻刷新快照，供面板判定。"""
        self.login_reused = True
        self._record_session_state(True)

    def login_pending(self) -> bool:
        """登录身份已成立但已知登录弹层仍在，仅用于关闭弹层前的放行探测。"""
        if self.login_block:
            return False
        state = self._evaluate(self.LOGIN_PENDING_JS)
        if state == 'security_check':
            self.login_block = state
            return False
        return state is True

    def _safe_page(self, failure: str, *, oauth: bool = False) -> bool:
        if not self.login_block:
            state = self._evaluate(self.OAUTH_SECURITY_JS if oauth else self.SECURITY_JS)
            if state != 'clear':
                self.login_block = 'security_check' if state == 'security_check' else failure
        if self.login_block and failure != 'login_probe_failed' and self.last_enter is not None:
            self.last_enter['reason'] = self.login_block
        return not self.login_block

    def _evaluate(self, js: str, *args: object) -> object:
        """原始求值（返回列表/字典/纯值）；异常返回 None。"""
        if not self.driver:
            return None
        try:
            return self.driver.execute_script(js, *args)
        except Exception:  # noqa: BLE001
            return None

    def _evaluate_bool(self, js: str) -> bool:
        if not self.driver:
            return False
        try:
            return bool(self.driver.execute_script(js))
        except Exception:  # noqa: BLE001
            return False

    def _evaluate_rect(self, js: str) -> list[int] | None:
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(js)
        except Exception:  # noqa: BLE001
            if js == self.ENTER_BUTTON_JS:
                self.login_block = 'button_probe_failed'
            return None
        if value in self._TARGET_FAILURES:
            self.login_block = value
            return None
        rect = valid_rect_list(value)
        if rect is not None:
            return rect
        if js == self.ENTER_BUTTON_JS and value is not None:
            self.login_block = 'button_probe_failed'
        return None

    def _dump_page_diagnostics(self) -> None:
        """仅记录域名白名单与计数。"""
        value = self._evaluate(self.PAGE_DIAG_JS)
        if not isinstance(value, dict):
            self._log("[login] 页面诊断：求值失败（浏览器可能无响应）")
            return
        host, buttons, frames = diag_summary(value)
        self._log('[login] 页面诊断: host=%s 按钮候选=%d iframe=%d' % (host, buttons, frames))

    def _qr_clip_attempt(self, *, security_only=False):
        """一次二维码区域探测：返回 (state, clip, saw_oauth)。

        state ∈ ok / blocked / pending / ambiguous / qr_expired；异常仍按既有固定原因写 login_block。

        PR-5-3（阶段 5）纯结构拆分：原 84 行 / cc 37 按**出口逐条映射**切成 5 段，
        16 个 return 与 1 个 break 的语义逐条保持（早期出口一律 `(state, None, saw)`，
        只有最终成功是 `(state, value, saw)`）：
          `_qr_probe_frames`   for depth in range(2) 的帧探测（含 depth=1 的 break）
          `_qr_probe_element`  QR_ELEMENT_JS 五态判定 + 帧内 clip 分派
          `_qr_clip_in_frames` rect 偏移换算 + 两帧场景的内层命中自检
          `_qr_release_frames` finally 段（default_content / _remember_dialog_root / 转 oauth_frame_failed）
          `_qr_confirm_clip`   finally 之后的收口（顶层安全页 → 顶层 clip → 有效性）
        `probe` 是三键工作包（failure / saw / frames）：`failure` 跨段传递「当前失败原因」，
        供最外层 except 原样使用 —— 这是原实现 `failure` 局部变量的等价替代。
        """
        probe = {"failure": "oauth_frame_failed", "saw": False, "frames": []}
        coords = None
        try:
            try:
                state = _qr_probe_frames(self, probe)
                if state is not None:
                    return state, None, probe["saw"]
                probe["failure"] = "qr_probe_failed"
                state, coords = _qr_probe_element(self, probe, security_only)
                if state is not None:
                    return state, None, probe["saw"]
            finally:
                _qr_release_frames(self, probe)
            return _qr_confirm_clip(self, probe, coords)
        except Exception:
            self.login_block = self.login_block or probe["failure"]
            return "blocked", None, probe["saw"]

    def _login_ready_for_action(self) -> bool:
        """启动前放行：严格登录态；仅当唯一残留为已知登录弹层时先按既有规则关闭。

        0.1.30：login_ok() 判 False（signed_out）→ 拆出独立原因 start_session_expired，
        不再折叠进通用的 login_unconfirmed（架构师裁定：面板须能区分「需重新扫码」与
        「页面加载中」）。
        """
        if self.login_ok():
            return True
        if self.login_state == 'signed_out':
            self.last_enter['reason'] = 'start_session_expired'
            return False
        if self.login_state == 'blocked_by_overlay' and self.login_pending():
            if self.close_login_dialog():
                return self.login_ok()
        return False
