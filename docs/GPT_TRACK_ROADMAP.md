# GPT 专属持续推进路线图（Autonomous Track Playbook）

> 更新时间：2026-12-29 · 适用基线：`origin/main`（已合入文档收敛、Antigravity Wave 1 与 GPT Wave 1）
>
> **用途**：这是 GPT 在 `HomeVoice-Community` 仓库中**持续自主推进的唯一工作手册**。每完成一个 Stage 并推送分支汇报后，可直接基于最新 `origin/main` 衔接下一 Stage，无需反复询问大方向。

---

## 1. 必读基准文档（开工前核对）

1. [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) — **开源版 Muse Gadget** 定位、Non-Goals、8 项量化语音目标与 6 条零信任安全铁律。
2. [`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md) — `Gadget Wire Protocol` v0.1 RFC 草案（WebSocket 双通道、能力清单、`proactive_push`、`ui_card`/`ui_action`）。
3. [`DEVICE_COMPATIBILITY_MATRIX.md`](DEVICE_COMPATIBILITY_MATRIX.md) — 真机长测矩阵与 8 项采集维度。
4. [`BACKLOG_AND_ROADMAP.md`](BACKLOG_AND_ROADMAP.md) — 双轨总待办与 Antigravity × GPT 分工总表。

---

## 2. 硬性文件边界（防冲突铁律）

| 归属 | 允许/禁止路径 |
|---|---|
| **GPT 独占目录/文件** | `homevoice/executors.py`、`tests/test_executors.py`、`tests/fixtures/`、`tools/eval_benchmark.py`、`tools/ha_discover.py`、`clients/linux-gadget/`、`clients/android-gadget/`、`bridges/xiaoai/` |
| **严禁修改（Antigravity 独占）** | `homevoice/jarvis.py`、`homevoice/parser.py`、`homevoice/security.py`、`homevoice/alerts.py`、`homevoice/env_loader.py`、`homevoice/gateway_server.py`、`homevoice/gadget_hub/`、`homevoice/brains/`、`tools/check_privacy.py`、`.github/workflows/ci.yml`、`Dockerfile`、`docker-compose.yml` |

> 若确需跨界修改契约（例如调整 `GADGET_PROTOCOL.md` 字段或通知网关补充测试接口），**不要直接改对方文件**，在分支汇报中列出最小接口诉求与理由。

---

## 3. 每个 Stage 的固定工作流

1. **拉最新基线并开独立分支**（不要停留在旧提交，不要直接推 `main`）：
   ```sh
   git fetch origin
   git checkout -b feat/gpt-<stage-name> origin/main
   ```
2. **严守两条红线**：
   - **脱敏红线**：严禁写入任何私人设备型号、设备序列号、内网 IP、个人路径或真实凭据/Cookie/Token。
   - **Out-of-Scope 红线**：**不得**重新引入「无障碍/Intent 跳转豆包等消费端 App」、**不得**逆向破解商业 App 私有协议、**不得**在网关或客户端内自建天气/新闻/闹钟/记忆全家桶、**不得**向任何终端或大模型暴露 `HA_TOKEN`。
3. **提交前必过校验**：
   ```sh
   python3 -X utf8 tools/check_privacy.py
   python3 -X utf8 -m unittest discover -s tests -v
   ```
   外加本 Stage 专项测试/构建检查（如环境缺少 Gradle/Android SDK 或真实硬件，**必须如实标注 `未测` / `待真机验证`**，不得假报通过）。
4. **推送与汇报**：
   - 执行 `git push -u origin feat/gpt-<stage-name>`（仅推自己的分支，不直接推 `main`）。
   - 汇报：① 改动文件清单；② 真实命令输出与实测指标；③ 未测项/风险/跨界诉求。
   - 确认无阻断后继续推进下一 Stage。

---

## 4. 分阶段推进路线（Stage 1 → Stage 4）

### Stage 1：P0-3 HA 严格回读校验 + 134 条中文路由基准（✅ 已合入 `main`）
- **已交付**：`homevoice/executors.py`（拆出 `dispatched` / `verification` / `ok`，红外显式 `unverifiable`）、`tests/test_executors.py`（12 项单测）、`tests/fixtures/cn_voice_benchmark.json`（134 条用例）、`tools/eval_benchmark.py`。
- **已知对齐备注**（后续可按需另开小 PR 微调）：`tools/eval_benchmark.py` 中 `repeat` 组当前断言 `second == first`，而网关幂等回放会附带 `"replayed": True`，后续可改为忽略 `replayed` 标志后比对语义字段。

### Stage 2（立即执行）：M1 — `clients/linux-gadget/` 参考终端与 SLO 打点
- **目标**：严格按 [`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md) v0.1 实现最小 Linux/PC 参考 Gadget 客户端，用于在无真机/无麦克风环境下端到端验证双工协议、主动推送、交互卡片与量化延迟。
- **关键交付**：
  1. WebSocket 双通道客户端（JSON 文本控制帧 + `0x01` / `0x02` Binary 音频帧）、`Bearer` 鉴权、心跳与指数退避重连。
  2. 首帧 `hello`（`device_type: "linux_daemon"`、完整 `capabilities` 清单）与状态机（`idle` / `listening` / `thinking` / `speaking` / `alert`）。
  3. **`--mock-audio` 离线回环模式**（无声卡/麦克风也可在 CI 和本地验证）：模拟 `wake_detected` → 发送合成音频帧 → 接收下行音频/`avatar_state` → 触发 `barge_in` 并核对 `tts_stop` 清空队列。
  4. 支持接收 `proactive_push`（含免打扰 `respect_dnd` 与优先级处理）与 `ui_card` / 回传 `ui_action`（严格布尔 `approve`）。
  5. 内置 **SLO 延迟打点输出**：记录唤醒响应、首声延迟、打断停播耗时，对照 [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) 第 4.1 节 8 项验收目标（未达标或模拟数据须如实标注）。
  6. 配套纯标准库 `unittest` 测试（含模拟 WS/协议编解码单测）与 `clients/linux-gadget/README.md` 启动说明。
- **依赖约束**：核心运行仅使用 Python 标准库（可选实时 WS 依赖 `websockets` 须在 README 明确标注按需安装，不提交模型权重）。

### Stage 3（紧接执行）：M2 — `clients/android-gadget/` 原生旧安卓 Kiosk 硬件端
- **目标**：打造零新增硬件的常驻免手桌面硬件端（**非手持聊天 App**），覆盖老旧存量安卓机型与现代安卓机型。
- **关键交付**：
  1. 原生 **Kotlin + Gradle** 工程，`minSdk = 26`（兼容 Android 8.0+ / 4GB RAM 级别老旧存量机型），`targetSdk` 覆盖现代 Android 14+。仓库内**零私人机型硬编码**。
  2. **双连接模式一键切换**：
     - **Standalone 零服务器直连模式**：装完 APK → 选择实时语音服务商并填入 API 凭据 → 授权麦克风 → 开聊（**无需 Git / Docker / Python 或自建服务器**；严禁改为跳转第三方消费 App）。
     - **Hub 网关模式**：连接 HomeVoice 网关 WebSocket（遵循 [`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md) v0.1，`device_type: "android_kiosk"`），解锁外部 Agent 主动推送、多终端协同与 HA 屏幕确认。
  3. **常驻保活与音频底层**：低亮度全屏 Kiosk 前台常驻、声明 `FOREGROUND_SERVICE_MICROPHONE`、开机自启选项、硬件/系统 AEC（`VOICE_COMMUNICATION`）、以及可插拔的离线唤醒词接口（**不在 Git 仓库中提交模型权重或闭源 `.so`**）。
  4. **界面、安全确认与防鼓包守护**：拟人待机状态屏（`idle` / `listening` / `thinking` / `speaking` / `alert`）、`ui_card` 交互卡片（含 Tier-2 确认 + 严格布尔回传）、电量与电池温度实时监控及高温/满电防鼓包告警。
  5. **资源预算与降级开关**：提供低功耗/低内存开关（可独立关闭动效、按需视觉抽帧与高算力唤醒档位），保证内存/功耗/发热/稳定性永远优先于功能数量。
  6. **兼容性诊断导出**：内置脱敏诊断面板，输出对齐 [`DEVICE_COMPATIBILITY_MATRIX.md`](DEVICE_COMPATIBILITY_MATRIX.md) 8 项采集维度的汇总摘要（不含序列号、Token、IP 或个人路径）。
- **验证要求**：编写纯 JVM Kotlin 单元测试（状态机、协议序列化、资源降级与告警阈值逻辑）；若当前环境无 Android SDK / Gradle 缓存，在 PR 中如实标注 `未完成 APK 编译验证` 与 `待真机验证`。

### Stage 4（后续执行）：M3 / M4 — 旧小爱独立桥接 & HA 官方只读发现工具
- **`bridges/xiaoai/`（独立扩展、独立验收，绝不拖慢旧安卓主线）**：
  - 独立子目录 + 可选 Docker Compose profile，默认关闭，小米账号/Cookie 仅允许通过 `.env` 注入。
  - 在 `bridges/xiaoai/README.md` 如实披露两项限制：云端轮询通常存在 **`~2–3 秒`** 延迟（半双工），以及非官方公开接口的上游变动/风控风险。
  - 若新增第三方依赖，须同步在汇报中注明版本、来源与许可证，提醒更新 `docs/RIGHTS.md`。
- **`tools/ha_discover.py`（HA 设备候选别名只读发现）**：
  - 仅调用 Home Assistant 官方只读 REST API（`/api/states`）生成白名单候选别名 JSON 草案（供人工审核后启用，默认不自动放开写入）。
  - **严禁**使用 `docker exec` 或直读 HA 内部 `.storage` 文件；严禁在输出中打印 `HA_TOKEN`。

---

## 5. 汇报模板（每个 Stage 完成后返回）

```text
Stage: <Stage 2 / 3 / 4>
Branch: feat/gpt-<stage-name> (based on <commit>)
Changed files:
- ...
Checks run:
- python3 -X utf8 tools/check_privacy.py -> ...
- python3 -X utf8 -m unittest discover -s tests -v -> ...
- <stage-specific test/build> -> ...
Unverified / pending hardware:
- ...
Cross-boundary requests for Antigravity (if any):
- ...
```
