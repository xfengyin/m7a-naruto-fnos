# 第二道游戏登录门 verified 证据规范（game-login-evidence-v1）

状态：**流程与工具就绪，证据本体未产出**。产出证据的前置条件是用户明确回答
「游戏登录页（四平台 + 协议勾选屏）没有验证码/人机/安全验证提示」。
在得到确认前，QA 候选坐标一律保持 `candidate`，不得写入 `verified: true`。

## 1. 文件位置与权限

- 证据文件：`<DATA>/game_login_evidence.json`
- 权限：`0600`；所在目录 `0700`
- 读取端：`app/engine/game_login.py::load_evidence()`（严格校验，任一不符即 `None`）
- 生成端：`tools/gen_game_login_evidence.py`（校验不全即拒绝，不落盘）

## 2. 字段

```json
{
  "verified": true,
  "version": "game-login-evidence-v1",
  "platform_options": {
    "ios_wechat":     {"click_rel": [0.0, 0.0], "selected_check": "<选中态判定特征>"},
    "android_wechat": {"click_rel": [0.0, 0.0], "selected_check": "<...>"},
    "ios_qq":         {"click_rel": [0.0, 0.0], "selected_check": "<...>"},
    "android_qq":     {"click_rel": [0.0, 0.0], "selected_check": "<...>"}
  },
  "agreement": {"click_rel": [0.0, 0.0], "checked_check": "<勾选态判定特征>"},
  "qr": {"visible_check": "<二维码可见判定特征>"},
  "main_screen": {"features": ["<特征1>", "<特征2>"]},
  "source": {
    "captured_at": "2026-12-23T00:00:00Z",
    "frame_sha256": "<64 位 hex，必须与真实帧文件一致>",
    "frame_size": [1280, 577],
    "operator": "<采集人>",
    "safety_confirmed": true
  }
}
```

### 约束

| 字段 | 规则 |
|---|---|
| `verified` | 必须**布尔** `true`；`"true"`/`"candidate"` 一律拒绝 |
| `version` | 必须等于 `game-login-evidence-v1` |
| `click_rel` | 必须 `[x, y]` 两个数，均落在 `0.0–1.0`（相对视频元素矩形的归一化坐标） |
| `selected_check` / `checked_check` / `visible_check` | 非空字符串，描述如何判定「已选中/已勾选/二维码可见」 |
| `main_screen.features` | 至少 2 个非空特征（如邮箱、宝箱、签到） |
| `source.safety_confirmed` | 必须 `true`，代表用户已确认该画面无安全验证 |
| `source.frame_sha256` | 生成器会**重算**帧文件哈希并比对，不信任输入值 |

## 3. 生成流程

```bash
python3 tools/gen_game_login_evidence.py \
  --input  draft.json \
  --frame  /path/to/private/frame.png \
  --out-dir <DATA>
```

- 退出码 `0`：通过校验并写入 `game_login_evidence.json`
- 退出码 `2`：草案不可读
- 退出码 `3`：被拒绝，`stderr` 输出固定原因枚举（不含画面原文）

拒绝原因枚举（`stderr` 前缀 `REJECTED:`）：

```
verified_not_true            version_mismatch
platform_options_missing     platform_missing:<names>
platform_item_invalid        platform_click_rel_invalid:<name>
platform_selected_check_missing:<name>
agreement_missing            agreement_click_rel_invalid
agreement_checked_check_missing
qr_visible_check_missing     main_screen_missing
main_screen_features_insufficient
source_missing               source_field_missing:<key>
source_frame_size_invalid    source_frame_missing
source_hash_mismatch         security_check_unconfirmed
```

**任一拒绝都不会写入任何文件**（含 `.tmp` 残留），由负控测试固化。

## 4. 负控测试

`tests/test_evidence_generator_020_qa.py`（9 条）覆盖：

- 完整草案可通过，且生成结果能被引擎读取端判为 `evidence_ready`
- `verified` 非布尔 true / 版本错误 → 拒绝
- 坐标越界、长度不符、非数值、布尔当数值、协议坐标越界 → 拒绝
- 平台缺失、`selected_check` 空白、`checked_check` 空白、`qr` 缺失 → 拒绝
- 主界面特征 <2 或含空白 → 拒绝
- `safety_confirmed=false` 或缺失 → 拒绝
- `source` 缺失、字段缺失、帧尺寸非法、哈希不符、帧文件不存在 → 拒绝
- 拒绝时不落盘；CLI 退出码 2/3 正确

## 5. 红线

- 证据来自**真实帧的一次性受控采集**，不加任何自动化/隐身标记
- 二维码只在实时画面等待扫码，**不读取、不解码、不落盘**
- 帧文件本身不入库，只记录 sha256
- QA 候选坐标（`/vol1/work/qa-020-evidence/roi-map-020.json`）在用户确认前保持候选，
  不得作为 `verified` 证据使用

## 6. 当前阻塞

用户对「游戏登录页有无验证码/人机/安全验证」的确认未到 → 证据本体 **BLOCKED**，
第二道自动点击保持 fail-closed。
