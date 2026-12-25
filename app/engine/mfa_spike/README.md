# MFA-1 最小 spike（仅邮箱，离线回放）

范围严格限定为 `mail` entry 与 `mail` 依赖闭包。**不启动浏览器、不执行 CDP 点击、
不自动登录、不跑 Startup/协议勾选，也不加载其他三个任务。** 点击在离线回放中只记录
反变换坐标（`--allow-recorded-clicks`），默认是 `DisabledClickSink`（任何点击尝试都
直接失败并停手）。

## 文件

- `geometry.py`：raw 截图 ↔ 1280x720 的 16:9 裁切/反变换。要求显式 `content_rect`，
  或显式 `element_rect + videoWidth/videoHeight` 按 `contain` 推导；宽高比不是 16:9
  时直接抛 `GeometryError`，不会把 1280x633 盲目拉伸。
- `controller.py`：`MaaFramework 5.15 CustomController`；`start_app/stop_app`、
  `touch_*`、键盘输入全部拒绝或安全返回 False；`screencap` 返回裁剪/缩放后的
  1280x720 BGR 帧；`click/swipe` 做坐标反变换后交给 sink。
- `sources.py`：离线帧来源（`StaticFrameSource` / `ImageSequenceSource`），只读取
  调用方传入的 private/0700 帧目录；不写帧、不写 OCR 原文。
- `actions.py`：`StopTaskList` 与安全版 `RetryFailed`（不截图、不写配置）。
- `runner.py`：加载裁剪后的 `resource/base`，注册安全动作，运行 `mail` entry。
- `resource/base`：只包含 mail 闭包（32 个节点、17 张模板图，约 190 KB 数据）。

## 依赖与 OCR 模型

```bash
python -m pip install -r app/engine/mfa_spike/requirements.txt
mkdir -p app/engine/mfa_spike/resource/base/model/ocr
# 按 MFA docs/develop/index.md 下载 ppocr_v6-small.zip，解压 det.onnx/rec.onnx/keys.txt 到上面目录
```

`maafw==5.15.0` 的 PyPI 元数据是 `Requires-Python >=3.9`，manylinux2014 x86_64 有
`py3-none` wheel；本 spike 在 CI 的 Python 3.12 上验证，不要求 FNOS 宿主安装工具链。
模型文件位于 `.gitignore` 内，只由 CI/私有环境准备。

## 离线回放命令

```bash
PYTHONPATH=app python -m engine.mfa_spike.runner \
  --frames-dir /path/to/private/0700/frames \
  --raw-size 1280x633 \
  --content-rect 78,0,1125,633 \
  --log-dir /path/to/private/0700/mfa-log \
  --allow-recorded-clicks
```

也可以给 `--element-rect 0,0,1280,633 --video-size 1920,1080`（按 contain 推导），
但真实 START 页必须先实测 `videoWidth/videoHeight` / object-fit / 浏览器视口；探针
未确认前不要认定 1280x633 就是可用的 16:9 内容区（上面 78/1125 是 illustrative
的 16:9 contain 推导，不是已确认的线上坐标）。命令输出只包含节点序列、计数、
几何配置与安全事件，不输出帧内容、OCR 文本、二维码或账号信息。

## CI

- 既有 `Test (pytest)`：运行 `tests/test_mfa_spike_geometry.py` 与
  `tests/test_mfa_spike_assets.py`；`test_mfa_spike_replay.py` 无 `maafw` 时自动跳过。
- 新增 `MFA Spike (mail offline replay)`：Python 3.12，安装 `pytest`、
  `maafw==5.15.0`、`Pillow`，下载 `ppocr_v6-small` 到 gitignored 模型目录，运行三个
  测试文件；包含 MaaFramework 资源加载、模板匹配 `mail_done`（不点击）与控制器坐标
  反变换验证。

## 明确未做

- 未接真实 CDP 截图/鼠标；未在真机或已安装 0.1.19 上运行。
- 未导入 `Startup`、`activity`、`liveness_award`；未实现 OCR 真实游戏帧验证（需
  用户确认后的 private 离线真实帧与单步真机 spike）。
- 未改现有 `executor.py`/runner 主链路；旧自研引擎保留作为回退。
