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
- **已交付**：`homevoice/executors.py`（拆出 `dispatched` / `verification` / `ok`，红外显式 `unverifiable`）、`tests/test_executors.py`（12 项单测）、`tests/fixtures/cn_voice_benchmark.json`（134 条用例）、`tools/eval_benchmark.py`（含 `0cbff0b` 回放注解对齐修复，`repeat=8/8`，总分 **`132/134`**）。

### Stage 2：M1 — `clients/linux-gadget/` 参考终端与 SLO 打点（✅ 已合入 `main`，`24086a0`）
- **已交付**：PCM16 双工协议客户端、打断队列清空与模拟时延打点、卡片确认与 DND 抑制逻辑、离线单测（7 项通过/可选 `websockets` 跳过），并已与服务端 `/v1/gadget/ws` 完成真 TCP WS 端到端互通。

### Stage 3：M2 — `clients/android-gadget/` 原生旧安卓 Kiosk 端（✅ 源码已合入 `main`，`8a225da`，待 APK 编译与真机）
- **已交付**：`minSdk=26` Kotlin/Gradle 工程、Standalone 直连与 Hub 双模式、前台服务与 AEC、可插拔唤醒接口、防鼓包告警、资源预算降级开关与脱敏诊断快照。

### Stage 4：M3 / M4 — 旧小爱独立桥接 & HA 官方只读发现工具（✅ 已合入 `main`，`ea38a97`，待实机/HA）
- **已交付**：`bridges/xiaoai/`（独立 Compose profile，默认关闭，锁定 `miservice==3.0.1` SHA-256，披露 `~2–3s` 延迟与上游风控风险）、`tools/ha_discover.py`（仅调用官方 HTTPS `GET /api/states`，不跟随重定向，生成零授权候选草案）与 8 项专项单测。

### Stage 5（下一阶段可选推进方向）
1. **Android 工程编译与 CI 护航**：补齐 Gradle Wrapper 或文档化本地 SDK 构建步骤，跑通 `ProtocolTest.kt` JVM 单测与 debug APK 编译验证（真机指标回填 [`DEVICE_COMPATIBILITY_MATRIX.md`](DEVICE_COMPATIBILITY_MATRIX.md)）。
2. **`clients/linux-gadget/` 实机音频可选后端**：在不破坏零依赖离线模式前提下，增加真实声卡/麦克风与真实 WS 联调说明。
3. **外部 Agent 回调与 `open-xiaoai` 实验说明**：补充 Coze / Dify / 工作流调用 `POST /v1/devices/<id>/push` 的最小示例与可选 `open-xiaoai` 流式适配设计。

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
