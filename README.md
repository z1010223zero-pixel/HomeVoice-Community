# HomeVoice — 旧手机 / 旧小爱变身「开源版 Muse Gadget」

> **零新增硬件、免手张嘴唤醒，复活家里吃灰的旧安卓手机和旧小爱音箱。** 统一薄网关向上对接**任意外部 Agent**（全双工实时语音 + 异步长任务 + 主动语音推送），向下兼容 **`xiaozhi` 硬件** 与 **`open-xiaoai` 流式协议**；叠加可选的 **Home Assistant 零信任物理安全阀** 后，再安全解锁全屋控家。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)

> [!WARNING]
> **当前状态（轨道 S P0 代码已闭环 · 待真实硬件与实网联调）**：`P0-1` ~ `P0-5` 的代码修复与离线回归单测、`Gadget Hub` WebSocket 双通道、OpenAI 兼容入口、`/v1/xiaozhi/ws` 桥接、`clients/linux-gadget/`、`clients/android-gadget/` 源码工程、`bridges/xiaoai/` 与 `tools/ha_discover.py` 均已合入 `main`；但尚未完成**真实家庭 Home Assistant、真实云端实时语音、旧安卓真机 APK 编译与 7×24 长测、以及真实小爱音箱验证**。接入真实 HA 前，请务必配置 `HOMEVOICE_API_TOKEN`、关闭 `allow_inline_demo_confirm` 并配置 Webhook / Telegram 告警通道。

## English Summary

**HomeVoice** is an open-source **Muse Gadget-inspired hardware runtime and thin gateway** — no new hardware required. It turns spare Android phones and legacy smart speakers (such as XiaoAI) into always-on, hands-free physical bodies for **Bring Your Own Agent (BYOA)** workflows.
- **Hands-Free Old Android Kiosk (Planned, M2)**: Native Kotlin runtime targeting Android 8.0+ / API 26+ spare phones (as well as modern phones) with foreground kiosk keep-alive, hardware AEC, offline wake word, expressive idle screen/cards, optional on-demand vision frames, resource budgets, and battery/thermal protection. Supports both **zero-server direct API mode** (no Git/Docker/Python required) and **Hub gateway mode**.
- **Legacy XiaoAI & `xiaozhi` Compatibility (Planned, M3)**: Prioritizes `open-xiaoai` low-latency streaming for supported Linux-based XiaoAI speakers (plus an optional cloud-polling bridge fallback) and adapts the `xiaozhi` WebSocket/Opus/Device-MCP protocol so existing ESP32 hardware works out of the box.
- **Thin Gateway + External Agents + Proactive Push (Planned, M1/M3)**: Fast path connects directly to native full-duplex voice APIs (Volcengine Doubao Realtime / OpenAI Realtime / Gemini Live); slow path delegates memory, workflows, and async tasks to external agents (Coze / Dify / MCP / custom webhooks) with proactive speech & card push back to devices.
- **Optional Zero-Trust Home Assistant Plugin**: Tier 0/1/2/X allowlists, strict confirmation, hard blocks on locks & critical plugs, readback verification, and a SHA-256 audit chain — no LLM or gadget ever receives your `HA_TOKEN`.
- Licensed under the [MIT License](LICENSE). See [`docs/PRODUCT_SPEC.md`](docs/PRODUCT_SPEC.md), [`docs/GADGET_PROTOCOL.md`](docs/GADGET_PROTOCOL.md), and [`docs/BACKLOG_AND_ROADMAP.md`](docs/BACKLOG_AND_ROADMAP.md).

---

## 为什么是 HomeVoice：与豆包 App / `xiaozhi` 的错位对比

HomeVoice **不做手持聊天 App**，也**不重造一套重型语音聊天服务端**。我们卡在两者的空档上：

| 对比维度 | 豆包等官方 App | `xiaozhi` 生态 | HomeVoice（目标定位） |
|---|---|---|---|
| **核心形态** | 手持手机 App | **新买** ESP32 开发板做桌面语音终端 | **零新增硬件**：复活家里现成的 **旧手机 + 旧小爱音箱**（并兼容小智硬件） |
| **免手随时唤醒** | ❌ 需解锁点开 App | ✅ 支持（廉价板麦克风/AEC 参差） | ✅ **核心卖点**：常驻桌显/音箱，张嘴唤醒、全双工打断 |
| **复活旧音箱** | ❌ 无法安装 | ❌ 非核心场景 | ✅ **核心卖点**：借用旧小爱现成的 3–5m 远场多麦阵列与喇叭 |
| **大脑与记忆** | 锁定官方账号自身 | 偏重型自研服务端管道（ASR/LLM/TTS + DB） | **Bring Your Own Agent**：薄网关直连原生全双工实时语音 + 异步桥接任意外部真 Agent 与**主动推送** |
| **控家物理安全** | ❌ 基本不支持 HA | ⚠️ 偏裸接 MCP，缺物理安全防线 | ✅ 可选零信任安全阀（Tier 分级、回读、审计链）+ 旧手机屏幕确认 |

---

## 目标架构总览

```mermaid
flowchart LR
    subgraph G1["物理终端层（Gadgets）"]
      A["旧安卓手机 Kiosk<br/>（规划 M2 · 1–2m 近场/带屏/AEC）"]
      X["旧小爱音箱<br/>open-xiaoai 流式 / 可选免刷机桥接<br/>（规划 M3 · 3–5m 远场）"]
      E["兼容 xiaozhi ESP32 /<br/>Linux 参考端（规划 M1/M3）"]
    end

    subgraph GW["HomeVoice 薄网关"]
      W["统一 Gadget 流式协议<br/>主动推送 · 鉴权 · 幂等"]
    end

    subgraph BR["语音与 Agent 接入层"]
      RT["快通路：原生全双工实时语音<br/>豆包实时 v3 / OpenAI Realtime / Gemini Live"]
      AG["慢通路：外部真 Agent 桥接<br/>Coze / Dify / MCP / Webhook 异步回调"]
    end

    subgraph OPT["可选物理能力插件"]
      FW["零信任安全阀（Tier 0/1/2/X · 审计链）<br/>+ 旧手机屏幕确认"]
      HA["Mock 模拟器 / Home Assistant"]
    end

    A & X & E <--> W
    W <--> RT
    W <--> AG
    W --> FW --> HA
```

> 协议细节草案见 [`docs/GADGET_PROTOCOL.md`](docs/GADGET_PROTOCOL.md)；当前已落地与规划模块状态见下方「当前完成度一览」。

---

## 30 秒零依赖体验（当前 `v0.2.0`，默认纯模拟）

仅需 **Python 3.10+**，无需 API Key、真机或 Docker：

```sh
# 1. 启动 Jarvis 演示控制台与网关
python -X utf8 -m homevoice.gateway_server
# 浏览器打开 http://127.0.0.1:18780

# 2. 启动零依赖 MCP stdio 服务
python -X utf8 -m homevoice.mcp_bridge --config examples/jarvis.example.json

# 3. 运行离线命令行模拟器
python -X utf8 -m homevoice
```

> 火山引擎豆包实时双工与方舟豆包 / DeepSeek / Ollama 配置说明见 [豆包与多大脑接入指南](docs/BRAINS_DOUBAO.md)。真实 Home Assistant 接入须等待轨道 S 全部 P0 项闭环后再开启。

---

## 当前完成度一览

| 模块 | 状态 | 说明 |
|---|---|---|
| 定位规格书、RFC 协议草案、设备矩阵、双轨与 GPT 路线图 | ✅ 已定稿 | 见下方文档导航 |
| 轨道 S：`P0-1` ~ `P0-5`（守卫、统一鉴权、严格回读、幂等、CI/隐私扫描） | ✅ 代码已闭环 | 离线单测与盲审均 `PASS`；**待真实 HA 实例联调** |
| `homevoice/gadget_hub/`（RFC 6455 WS 双通道 + Proactive Push + DND） | ✅ 已实现 | 含 `urgent_sources`、顶层 `confirm_id`、有界 LRU 与预 `hello` 超时关连 |
| `DoubaoRealtimeBrain` / `GeminiLiveBrain` 真并发全双工适配 | ✅ 已实现 | 并发收发、`barge_in` 与工具隔离已单测；**待真实凭证实网验证** |
| `clients/linux-gadget/` 参考守护进程 | ✅ 已实现 | 离线测试通过，已与 `/v1/gadget/ws` 完成真 TCP WS 端到端互通 |
| `clients/android-gadget/` 原生旧安卓 Kiosk 端（Kotlin, API 26+） | 🟡 源码已合入 | 双模式、AEC、防鼓包与脱敏诊断已写就；**待 APK 编译与真机长测** |
| `POST /v1/chat/completions`、`GET /v1/models`（OpenAI 兼容） | ✅ 已实现 | JSON + SSE 流式、Bearer 鉴权、幂等 `409` |
| `GET /v1/xiaozhi/ws`（`xiaozhi` WebSocket MCP 桥接） | ✅ 已实现 | 共享零信任策略与硬禁规则；**待真实 ESP32 硬件验证** |
| `bridges/xiaoai/`（可选免刷机小爱云端轮询桥接） | 🟡 代码已合入 | 默认关闭、独立 Compose profile（~2–3s 延迟）；**待真实音箱验证** |
| `tools/ha_discover.py` & 134 条中文文本路由基准 | ✅ 已实现 | 基准 **`132/134` 通过**（高频口令 `66/66`，否定/疑问/重复写入均为 `0`） |
| `open-xiaoai` 刷机流式适配 & M4 视觉/多房间协同 | ⏳ 待推进 | 后续里程碑 |

---

## 文档导航（协作唯一真相源）

- **[`docs/PRODUCT_SPEC.md`](docs/PRODUCT_SPEC.md)** — 产品规格书（开源 Muse Gadget 定位、错位对比、Non-Goals、零服务器直连形态、量化语音目标、BYOA 与 6 条安全不变量）
- **[`docs/GADGET_PROTOCOL.md`](docs/GADGET_PROTOCOL.md)** — `Gadget Wire Protocol` v0.1 RFC 草案（WebSocket 双通道、能力声明、主动推送、屏幕确认卡片）
- **[`docs/DEVICE_COMPATIBILITY_MATRIX.md`](docs/DEVICE_COMPATIBILITY_MATRIX.md)** — 设备兼容性与真机长测矩阵（模板与 8 项采集维度）
- **[`docs/BACKLOG_AND_ROADMAP.md`](docs/BACKLOG_AND_ROADMAP.md)** — 双轨待办、语音量化基线与 Antigravity × GPT 并行分工方案
- **[`docs/GPT_TRACK_ROADMAP.md`](docs/GPT_TRACK_ROADMAP.md)** — GPT 专属持续推进路线图（Stage 1–4 工作流、文件边界与验收标准）
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 分层架构图、三条核心数据流与代码目录映射
- [`docs/BRAINS_DOUBAO.md`](docs/BRAINS_DOUBAO.md) — 豆包（实时双工 / 方舟）与多大脑接入指南
- [`docs/RIGHTS.md`](docs/RIGHTS.md) — MIT 许可声明与外部依赖合规边界
- [`LICENSE`](LICENSE) — MIT 开源许可证

## 运行测试

```sh
python -X utf8 -m unittest discover -s tests -v
```
