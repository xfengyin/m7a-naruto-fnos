# MFA 三任务执行层（mail / chest / sign）

复用 MaaFramework 5.15 与 MaaAutoNaruto 三任务资源闭包；**不自动登录、不点击登录页/
协议、不绕过安全验证**。点击只在门禁放行后由任务层执行（`run_tasks`），离线回放默认
用 `RecordingClickSink`（只记录反变换坐标，不向浏览器发送事件）或 `DisabledClickSink`。

## 文件

- `geometry.py`：截图 ↔ MFA 1280x720 的 16:9 裁切/反变换；要求显式 `content_rect`，
  或 `element_rect + videoWidth/videoHeight` 按 `contain` 推导；非 16:9 直接抛
  `GeometryError`，禁止拉伸。
- `live.py`：CDP 运行时探针（`videoWidth/videoHeight`、元素矩形、`object-fit`、dpr）；
  `contain` 用 `FrameGeometry.from_video_element`，`fill`/`cover`/未知 → 
  `GeometryUnavailable`（`mfa_geometry_unverified`）；探针不可用时才用
  `DATA/game_login_geometry.json`（`verified: true` 的显式 `content_rect`）兜底，
  两者矛盾直接阻断；`CdpFrameSource`、`CdpClickSink`、`CdpSwipeSink`（按 dpr 把 raw
  截图坐标换回视口 CSS 坐标、校验 video_rect 后交 CDP 滑动：mousePressed → 分步
  mouseMoved → mouseReleased）、`SecurityProbe`（低频关键词探针，fail-closed：取帧/
  OCR 异常抛 `SecurityProbeError` → `mfa_task_security_probe_failed` 停手）。
- `controller.py`：MaaFramework CustomController 薄适配；`start_app/stop_app`、`touch_*`、
  键盘输入全部拒绝；`click/swipe` 坐标反变换后交给 sink。
- `sources.py`：离线帧来源（`StaticFrameSource` / `ImageSequenceSource`），只读取
  调用方传入的 private/0700 帧目录；不写帧、不写 OCR 原文。
- `actions.py`：`StopTaskList` 与安全版 `RetryFailed`（不截图、不写配置）。
- `runner.py`：`run_tasks(task, *, frame_source, click_sink, log_dir, swipe_sink=None,
  geometry=None, per_task_ms=600_000, round_ms=1_800_000, security_probe=None)`：
  - `main` 固定顺序 `mail → chest → sign`；单任务只跑对应一个；
  - `done`/`already_done`：到达成功终止节点（`mail_done` / `check_main_screen_and_stop`）
    且命中领取动作节点（`CLAIM_NODES`）记 `done`，否则记 `already_done`；未到终止节点、
    超时或安全词命中 → `blocked`/`failed`，不把「没报错」当成功；
  - `swipe_sink` 默认 `DisabledSwipeSink()`（安全）；pipeline 需要 Swipe 而 sink 被禁用
    → 明确阻断 `mfa_swipe_sink_unavailable`（不静默失败、不等超时、不落 retry_failed）；
  - 首个 `blocked`/`failed` 立即停手；原因枚举 `mfa_runtime_unavailable`、
    `mfa_assets_missing`、`mfa_geometry_unverified`、`mfa_task_security_check`、
    `mfa_task_security_probe_failed`、`mfa_swipe_sink_unavailable`、`mfa_task_timeout`、
    `mfa_task_pipeline_failed`；
  - 失败标记优先于成功终局（`retry_failed`/`back_main_screen_failed` → failed）；
    `done`/`already_done` 按是否命中领取动作节点（`CLAIM_NODES`）判定，不按点击数；
  - 每项 `tasks[]` 带 `phase="mfa_task"`；结果带 `started_at`/`finished_at`；
  - `Tasker.set_save_draw(False)` / `set_save_on_error(False)` / `set_debug_mode(False)`。
- `resource/base`：三任务闭包（69 节点、5 个 pipeline、42 张模板图，约 480 KB 数据）。

## 依赖与 OCR 模型

```bash
python -m pip install -r app/engine/mfa/requirements.txt
mkdir -p app/engine/mfa/resource/base/model/ocr
# 按 MFA docs/develop/index.md 下载 ppocr_v6-small.zip，解压 det.onnx/rec.onnx/keys.txt 到上面目录
```

`maafw==5.15.0` 同时写进 `app/engine/requirements.txt`（安装期 uv 装进 `.venv`）。
模型文件位于 `.gitignore` 内，只由 CI/私有环境准备。

## 离线回放命令

```bash
PYTHONPATH=app python -m engine.mfa.runner \
  --task main \
  --frames-dir /path/to/private/0700/frames \
  --raw-size 1280x577 \
  --element-rect 0,0,1280,577 --video-size 1920,1080 \
  --log-dir /path/to/private/0700/mfa-log \
  --allow-recorded-clicks
```

## 明确未做

- 主界面多特征 OCR 阈值、二维码实时可见判定、`object-fit` 真值须最后一次真机确认。
- 第二道自动点击继续 fail-closed，不进关键路径；半自动登录成功后不自动续跑任务。
