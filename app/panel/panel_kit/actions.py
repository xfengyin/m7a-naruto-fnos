"""面板下一步动作表（阶段 3a 从 panel.py 逐字搬出；CHIEF-rulings §5.15 第 1 条）。

门禁原因 → 可执行的下一步：前端据此渲染可点引导，不再只甩枚举字符串。
本模块只有常量与纯函数，模块级零 I/O、零环境变量读取；`panel.py` 再导出三个公开名字。
"""
from __future__ import annotations


# 门禁原因 → 可执行的下一步：前端据此渲染可点引导，不再只甩枚举字符串。
# 原因名保持固定枚举，不新造；未知原因一律返回 None（不猜）。
NEXT_ACTION = {
    # 0.1.28：START 登录二维码过期（QQ 登录码约 2 分钟有效）。
    "qr_expired": {
        "task": "login",
        "label": "二维码已过期，重新出码",
        "hint": "START 登录二维码已过期（约 2 分钟有效）。程序已尝试换新码；"
                "若二维码区没有刷新，请再跑一次「仅登录」重新出码，然后用 QQ 手机版扫码。",
    },
    # 0.1.28：云端排队未轮到（外部服务限制，不是程序故障）。
    "queue_timeout": {
        "task": "game_manual",
        "label": "云端排队未轮到，稍后重试",
        "hint": "云游戏排队未轮到服务器（外部拥堵，非程序故障）。稍后再跑一次半自动登录即可，"
                "运行记录里有排队位次与等待时长。",
    },
    # 0.1.28：排队位次停滞且重排次数用尽。
    "queue_stalled": {
        "task": "game_manual",
        "label": "排队停滞，请稍后重试",
        "hint": "排队位次长时间没有前进，已自动重排过并用尽次数。稍后再跑一次半自动登录。",
    },
    # 0.1.30：START 会话快照显示已退出，需交还第一道门重新扫码（零自动点击、零代扫）。
    "start_session_expired": {
        "task": "login",
        "label": "START 会话已退出，请重新登录",
        "hint": "START 会话已失效，本轮已停手（未自动扫码、未代点）。请重新发起半自动登录，"
                "在实时画面上本人扫码；运行记录里保留了排队位次、等待时长与重排计数。",
    },
    # 0.1.30：会话快照显示已退出但当前排队仍有效，保队列不回页重排。
    "queue_session_expired": {
        "task": None,
        "label": "会话快照显示已退出，但当前排队仍有效",
        "hint": "START 会话快照显示已退出，但当前云游戏排队仍有效，本次不回页重排；"
                "若队列失效会提示重新登录。",
    },
    # 0.1.29：回页失败导致重排未能执行（外部页面状态导致，非程序逻辑故障）。
    "queue_requeue_failed": {
        "task": "game_manual",
        "label": "重排未能执行，请稍后重试",
        "hint": "排队停滞后的自动重排没能回到 START 详情页（外部页面状态导致）。"
                "请稍后再跑一次半自动登录；运行记录里有排队位次、等待时长与重排计数。",
    },
    "mfa_blocked_game_login": {
        "task": "game_manual",
        "label": "先运行半自动游戏登录",
        "hint": "游戏账号还没确认登录：先跑一次半自动游戏登录（你本人在画面上选平台、"
                "勾协议、手机扫码），判定主界面稳定后再点「完整运行」。",
    },
    "mfa_blocked_start_login": {
        "task": "login",
        "label": "先完成 START 登录",
        "hint": "START 还没登录：先跑「仅登录」完成扫码，再继续。",
    },
    "mfa_blocked_main_screen_unstable": {
        "task": "game_manual",
        "label": "重新确认游戏主界面",
        "hint": "主界面没能连续稳定确认：再跑一次半自动游戏登录，期间不要切换画面。",
    },
    "mfa_task_pending_real_device": {
        "task": None,
        "label": "该任务待真机验证",
        "hint": "这个任务还没有真机验证通过，暂不放行；当前只有邮箱任务可离线回放。",
    },
    "mfa_blocked_security_check": {
        "task": None,
        "label": "检测到安全验证，请本人处理",
        "hint": "画面出现验证码/人机/安全验证提示，程序已停手；请在页面上自行完成后继续，"
                "程序不会重试或绕过。",
    },
    "mfa_blocked_screen_unknown": {
        "task": "game_manual",
        "label": "先确认游戏画面",
        "hint": "当前画面无法判定（不是主界面也不是登录页）：先跑一次半自动游戏登录，"
                "把画面带到游戏主界面后再试。",
    },
    "mfa_legacy_anchor_mixed": {
        "task": None,
        "label": "旧锚点未清理",
        "hint": "还存在旧自研锚点与当前流程混用，已停手；请先在采集辅助里清理旧锚点再运行。",
    },
    "security_check": {
        "task": None,
        "label": "检测到安全验证，请本人处理",
        "hint": "画面出现验证码/人机/安全验证提示，程序已停手；请在页面上自行完成后再继续。",
    },
    "mfa_runtime_unavailable": {
        "task": None,
        "label": "MFA 运行时不可用",
        "hint": "缺少 MaaFramework 运行依赖或无法初始化：请重新安装应用后再试。",
    },
    "mfa_assets_missing": {
        "task": None,
        "label": "MFA 任务资源缺失",
        "hint": "任务资源闭包缺少文件或包含不允许的动作：请重新安装应用后再试。",
    },
    "mfa_geometry_unverified": {
        "task": None,
        "label": "画面几何无法确认",
        "hint": "游戏画面不是 16:9 居中显示（object-fit 非 contain 或元素异常），已停手不点击；"
                "请保持窗口为标准大小后再试。",
    },
    "mfa_task_security_check": {
        "task": None,
        "label": "检测到安全验证，请本人处理",
        "hint": "游戏画面出现验证码/人机/安全验证提示，程序已停手；请本人在页面上处理后再试，"
                "程序不会重试或绕过。",
    },
    "mfa_swipe_sink_unavailable": {
        "task": None,
        "label": "滑动操作不可用，已停手",
        "hint": "任务需要滑动手势，但当前滑动通道被禁用（未执行滑动）；"
                "请更新到最新版本或重新安装应用后再试。",
    },
    "mfa_task_security_probe_failed": {
        "task": "main",
        "label": "安全词检测失败，已停手",
        "hint": "安全提示检测未能完成（取帧或 OCR 异常），程序已停手不点击；"
                "请稍后重试，必要时重新安装应用。",
    },
    "mfa_task_timeout": {
        "task": "main",
        "label": "任务超时，可重试",
        "hint": "上一轮任务超时停手；确认游戏仍停在主界面后，可点「完整运行」重试。",
    },
    "mfa_task_pipeline_failed": {
        "task": "main",
        "label": "任务异常停手，可重试",
        "hint": "任务流程未能到达完成节点，已停手；确认游戏在主界面后，可点「完整运行」重试。",
    },
}


def next_action(reason):
    """固定门禁枚举 → 可执行下一步；未知/空原因返回 None。"""
    return NEXT_ACTION.get(str(reason or ""))


def run_blocked_reason(run):
    """取最近一轮第一个 blocked 原因；没有则 None（不推断）。"""
    for item in (run or {}).get("tasks") or []:
        if isinstance(item, dict) and item.get("status") == "blocked" and item.get("reason"):
            return str(item["reason"])
    return None
