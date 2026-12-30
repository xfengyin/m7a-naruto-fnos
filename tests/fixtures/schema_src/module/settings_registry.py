"""合成 settings_registry（schema 生成器等价性夹具）。

覆盖 build() 的全部分支：role=state / 空 keys / state_keys 排除 / DROP 与 VERIFY 过滤 /
len(kept)==1 与 >1 的 label / instance_names 与点号子键 / CHOICES hit / OPTION_OVERRIDES hit /
infer_type 六个出口（select/switch/number/complex/password/text）/ OPTION_ALLOW 过滤 /
script_path / ui_theme / LOCKED / VISIBILITY / LABEL_OVERRIDES / HELP_OVERRIDES /
page 不在 content_pages 里（continue）。
"""

_global(0, "日志级别", "main", "general", ("log_level",))
_global(1, "断线重连", "main", "general", ("browser_type", "browser_scale_factor", "refresh_hour"))
_global(2, "状态卡片", "main", "general", ("ui_profile_state",), role="state")
_global(3, "空键卡片", "main", "general", (), role="card")
_global(4, "副本与脚本 · 说明文字", "main", "advanced",
        ("instance_names", "instance_names.历战余响", "script_path"))
_global(5, "通知与主题", "main", "advanced",
        ("notify_level", "ui_theme", "ui_language", "ocr_gpu_acceleration"))
_global(6, "复杂项与锁定项", "main", "advanced", ("scheduled_tasks", "control_backend"))
_global(7, "外部页卡片", "not_a_page", "general", ("external_key",))
_global(8, "状态键排除", "main", "advanced", ("state_a", "borrow_enable"),
        role="card", state_keys=("state_a",))
_global(9, "过滤与覆盖", "main", "general",
        ("after_finish", "echo_of_war_enable", "echo_of_war_start_day_of_week", "api_token"))
_global(10, "回响副本", "echo", "instance", ("instance_names.历战余响", "instance_names.不存在"))
_plan(11, "计划项", "empty", "only", ("panel_port",))
_global(12, "复杂列表项", "main", "advanced", ("custom_list",))
_global(13, "可选值文本项", "main", "advanced", ("state_b",))
_global(14, "布尔选择与可见条件", "main", "advanced", ("debug_switch", "build_target_scheme"))
