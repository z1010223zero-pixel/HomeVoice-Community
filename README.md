# HomeVoice — 旧手机 / 旧小爱音箱变身「家庭贾维斯」

> **不强求 Home Assistant，也不用买新硬件。** 一台闲置安卓手机或旧小爱音箱，就能接上**豆包 / DeepSeek / 通义千问 / Gemini / GPT / Ollama**（甚至直接拉起官方 App 免费通话）；接上 Home Assistant 后，再解锁**本地快路径 + 零信任物理安全阀**的全屋控制。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)

> [!WARNING]
> **当前状态（Pre-P0 开源预览版 `v0.2.0`）**：核心网关、演示控制台、多大脑接口与 MCP 桥接已可零依赖本地运行，但独立审查已发现 4 类 P0 安全/回读待修复项（否定句前置拦截、统一鉴权与生产隔离、严格状态回读、幂等去重）。**在 [`BACKLOG_AND_ROADMAP.md`](docs/BACKLOG_AND_ROADMAP.md) 中全部 P0 清零前，请仅使用默认 `mock` 模拟器体验，暂勿接入真实 Home Assistant 设备。**

## English Summary

**HomeVoice** turns spare Android phones and legacy smart speakers (such as XiaoAI) into a local-first **home Jarvis** — **Home Assistant is optional**.
- **Lite Mode (Zero Server)**: An old Android phone connects directly to LLM APIs or launches official free voice calls (Doubao / Gemini / ChatGPT) via an isolated, opt-in App Voice Launcher plugin (`ha_permissions: "none"`).
- **Hub Mode (Lightweight Gateway)**: Unifies old phones, a built-in no-flash XiaoAI bridge (`bridges/xiaoai/`), and open-protocol terminals (`open-xiaoai`, ESP32, browsers, MCP) with shared personas, reminders, local memory, and pluggable brains (**Doubao, DeepSeek, Qwen, Gemini Live, OpenAI, Ollama**).
- **Optional Home Assistant + Zero-Trust Firewall**: Tier 0/1/2/X allowlists, strict boolean confirmation, hard blocks on locks & critical plugs, readback verification, and a SHA-256 audit chain — no LLM ever receives your `HA_TOKEN`.
- Licensed under the [MIT License](LICENSE). See [`docs/PRODUCT_SPEC.md`](docs/PRODUCT_SPEC.md) and [`docs/BACKLOG_AND_ROADMAP.md`](docs/BACKLOG_AND_ROADMAP.md) for the full spec and active P0 fixes.

---

## 核心特色

1. **纯智能助手也成立（无需 Home Assistant）**：围绕客厅闲置旧手机与旧音箱打造桌面时钟、唤醒与连续对话、防鼓包监控、自由换脑、闹钟提醒、天气简报、备忘录和可控本地长期记忆。
2. **渐进式双模式**：
   - **Lite 模式**：零服务器，单台旧手机即插即用（直连 API 或通过独立插件拉起豆包/Gemini/GPT 官方 App 免费通话）。
   - **Hub 模式**：PC / NAS / Docker 跑轻量网关，统一纳管旧手机、免刷机小爱音箱（规划内置 `bridges/xiaoai/`）及开放协议硬件（`open-xiaoai` / ESP32 / MCP）。
3. **可选 Home Assistant 零信任控家**：大模型永远拿不到 `HA_TOKEN`；所有写入经过 `Tier 0/1/2/X` 分级白名单、门锁/关键插座硬禁、60s 单次验证码二次确认与 SHA-256 哈希链审计。
4. **国内友好 + 多生态解耦**：开箱预置火山方舟豆包、DeepSeek、通义千问、Ollama、OpenAI，以及豆包实时双工协议与 Gemini Live 骨架。

```mermaid
flowchart LR
    U1["旧安卓手机<br/>Lite 直连 / Hub 终端"] --> G["HomeVoice 网关<br/>(鉴权 / 幂等 / 前置守卫)"]
    U2["旧小爱音箱<br/>bridges/xiaoai/（规划）"] --> G
    U3["open-xiaoai / ESP32 /<br/>浏览器 / MCP"] --> G
    G --> FP["本地快路径<br/>精确中文解析"]
    G --> SK["纯助手技能 & 记忆<br/>（无需 HA）"]
    G --> MB["VoiceBrain 多大脑插件<br/>豆包 / DeepSeek / 通义 / Gemini / Ollama"]
    FP & MB --> FW["零信任安全阀（可选 HA）<br/>Tier 0/1/2/X · 审计链"]
    FW --> E["Mock 模拟器 / Home Assistant"]
```

---

## 30 秒零依赖体验（默认纯模拟，无真实设备风险）

仅需 **Python 3.10+**，无需 API Key 或 Docker：

```sh
# 1. 启动 Jarvis 演示控制台与网关
python -X utf8 -m homevoice.gateway_server
# 浏览器打开 http://127.0.0.1:18780

# 2. 启动零依赖 MCP stdio 服务
python -X utf8 -m homevoice.mcp_bridge --config examples/jarvis.example.json

# 3. 运行离线命令行模拟器
python -X utf8 -m homevoice
```

> 接入火山方舟豆包 / DeepSeek / Ollama 与豆包实时语音的配置步骤见 [豆包与多大脑接入指南](docs/BRAINS_DOUBAO.md)。真实 Home Assistant 接入请等待 P0 项闭环后再开启。

---

## 当前完成度一览

| 模块 | 状态 | 说明 |
|---|---|---|
| MIT 许可证、产品规格书、P0/P1/P2 路线图 | ✅ 已定稿 | 见下方文档导航 |
| 零信任分级策略、限流、二次确认、SHA-256 审计链 | 🟡 基础实现 | P0-2 待补齐统一鉴权、生产隔离与真实告警通道 |
| 本地快路径解析 | 🟡 基础实现 | P0-1 待把否定/疑问前置守卫扩展到全部控制意图 |
| 多大脑插件层（Mock / 豆包方舟 / DeepSeek / Qwen / OpenAI / Ollama） | ✅ 已实现 | 未联网实测；Mock 需修复 P0-1 跨房间回退 |
| `MockHomeExecutor` / `HomeAssistantExecutor` | 🟡 基础实现 | P0-3 待拆分「已送达」与「回读已确认」 |
| Web 控制台 / MCP stdio 桥接 / Docker 配置 | ✅ 基础实现 | P0-5 待补充 `.env` 一致加载、CI 与容器实测 |
| `DoubaoRealtimeBrain` / `GeminiLiveBrain` | 🟡 协议骨架 | 编解码与隔离载荷已单测，待真并发全双工联调 |
| OpenAI 兼容入口 `POST /v1/chat/completions` | ⏳ P1 | 承接 `open-xiaoai`、`xiaozhi-esp32` 与 HA |
| 内置免刷机小爱桥接 `bridges/xiaoai/` | ⏳ P1 | 独立子目录，标注 ~2–3s 轮询延迟与上游风险 |
| 通用 Android Hub APK（Lite + Hub 双模式） | ⏳ P1 | 桌面时钟、唤醒、连续对话、防鼓包监控 |
| 独立「App 语音直达插件」 | ⏳ P1 | 豆包/Gemini/ChatGPT 免费通话，零 HA 权限 |
| 无 HA 纯助手技能与记忆 | ⏳ P1 | 闹钟提醒、天气简报、备忘录、可控本地记忆 |

---

## 文档导航（协作唯一真相源）

- **[`docs/PRODUCT_SPEC.md`](docs/PRODUCT_SPEC.md)** — 完整产品规格书（双模式、纯助手价值、App 直达插件、`bridges/xiaoai/`、6 条零信任不变量）
- **[`docs/BACKLOG_AND_ROADMAP.md`](docs/BACKLOG_AND_ROADMAP.md)** — 审计问题清单、P0–P2 待办、验收用例与并行防冲突分工表
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 分层架构图与模块职责
- [`docs/BRAINS_DOUBAO.md`](docs/BRAINS_DOUBAO.md) — 豆包（Doubao）与多大脑接入指南
- [`docs/RIGHTS.md`](docs/RIGHTS.md) — MIT 许可与第三方依赖合规边界
- [`LICENSE`](LICENSE) — MIT 开源许可证

## 运行测试

```sh
python -X utf8 -m unittest discover -s tests -v
```
