"""合成 CHOICES（schema 生成器等价性夹具）：bool / 数字 / 字符串 / instance_type 四种取值形态。"""

CHOICES = {
    "log_level": {"DEBUG": "调试", "INFO": "信息", "WARNING": "警告"},
    "ocr_gpu_acceleration": {"auto": "自动", "cpu": "仅 CPU", "onnx_cpu": "ONNX CPU", "gpu": "GPU"},
    "ui_theme": {"auto": "跟随系统", "light": "三月", "dark": "长夜", "evernight": "长夜（解锁）"},
    "after_finish": {"None": "无", "RunScript": "运行脚本", "Loop": "循环", "Shutdown": "关机"},
    "debug_switch": {"true": True, "false": False},
    "cloud_count": {"1": 1, "2": 2},
    "instance_type": {"历战余响": "echo", "差分宇宙": "divergent"},
}
