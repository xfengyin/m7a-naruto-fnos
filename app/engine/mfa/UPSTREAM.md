# MFA 三任务闭包上游来源与许可

本目录（`app/engine/mfa`）复用 **MaaAutoNaruto / duorua/narutomobile** 的
`mail` / `liveness_award`（活跃宝箱）/ `activity`（月签到 + 一乐拉面）三任务闭包：

- 上游：https://github.com/duorua/narutomobile
- 固定提交：`4c70577f69d8f1c1aff216477a90b0a71a1f0c63`
- 上游许可：**AGPL-3.0**（与本仓库整体许可一致；版权归原作者与贡献者所有）
- 复制范围：`resource/base/pipeline` 中 `Mail.json`、`Liveness_award.json`、
  `Activity.json`、`SharedNode.json`、`Naruto_club.json` 按三入口的并集依赖闭包裁剪
  （共 69 个节点、5 个 pipeline 文件），以及闭包引用到的 42 张模板图
  （`resource/base/image`）；逐文件来源与 sha256 见 `UPSTREAM_FILES.json`。
  裁剪可由 `scripts/build_mfa_closure.py` 复现。
- 修改说明：
  - 裁掉闭包外节点/模板；
  - `Activity` 的月签到之后的上游「特权商店领铜币」分支（`store_enter` 起）不在
    sign 任务范围（月签到 + 一乐拉面）：套用上游 `assets/tasks/activity.json` 的
    「特权商店铜币奖励: No」override，把 `mouthly_signature_title_done` 与
    `check_mouthly_signature_title` 的 `next` 设为 `["back_main_screen_and_stop"]`；
    既裁掉 `Shop.json`（与额外的 `ShopSwipeBack` 自定义动作），也保证不经
    `retry_failed`（固定失败）就能到达成功终止节点；
  - 把两个 `StopApp com.tencent.mobileqq` / `com.tencent.mm` 节点（`shut_qq`、
    `shut_social_media`）改为 `StopTask`，防止在 START 环境误杀本机应用；
  - `RetryFailed` 不复制上游实现，而由本目录 `actions.py` 提供安全空实现
    （不写整页截图、不改配置）；`StopTaskList` 只停止任务。
- 未复制：`Startup.json`（Android `StartApp com.tencent.KiHan`/协议自动点击）、
  其它任务、MaaAutoNaruto 图标/公告图片、MFA 的 Windows/Android 前端与 agent 代码。

## MaaFramework

- 依赖：`maafw==5.15.0`（PyPI，LGPL-3.0；https://github.com/MaaXYZ/MaaFramework）
- 仅作为 Python 运行依赖引入，不复制其源码；版权归 MaaFramework 作者与贡献者所有。
- OCR 模型 `ppocr_v6-small` 由 MFA 官方文档指定地址下载，仅在 CI 或 private 环境使用，
  不提交进仓库（`resource/base/model/ocr/.gitignore`）。

本项目整体按 GNU AGPL-3.0 分发，完整许可见仓库根目录 `LICENSE` 与 `NOTICE`。
