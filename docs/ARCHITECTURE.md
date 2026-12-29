# HomeVoice 架构设计（双模式 · 多载体 · 可选 HA）

> 完整产品定位、载体边界与安全铁律见 [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md)；当前 P0/P1/P2 缺陷修复与推进顺序见 [`BACKLOG_AND_ROADMAP.md`](BACKLOG_AND_ROADMAP.md)。

本文档描述 `HomeVoice-Community` 的分层架构，核心目标是：**不强求 Home Assistant、不绑定单一硬件或单一云端模型；接上 Home Assistant 后，以零信任网关守住家庭物理安全边界。**

---

## 1. 双模式总体拓扑

```mermaid
flowchart TB
    subgraph Lite["Lite 模式（零服务器 · 仅旧手机）"]
      P0["旧安卓手机 App<br/>唤醒 / 桌面时钟 / 防鼓包"]
      LP["独立 App 语音直达插件<br/>(豆包 / Gemini / GPT 免费通话<br/>Intent/Shortcut 优先 · 零 HA 权限)"]
      P0 --> LP
      P0 -->|"直连 API"| LLLM["豆包 / DeepSeek / 通义 / Gemini"]
    end

    subgraph Hub["Hub 模式（轻量网关 · PC / NAS / Docker）"]
      T1["旧安卓手机 Hub 模式"]
      T2["免刷机小爱音箱<br/>bridges/xiaoai/（内置可选）"]
      T3["开放协议终端<br/>open-xiaoai / ESP32 / 浏览器 / MCP"]
      G["HomeVoice Gateway<br/>鉴权 · 幂等 · 全局否定/疑问前置守卫"]
      T1 & T2 & T3 --> G
      G --> FP["本地快路径<br/>精确中文解析"]
      G --> SK["纯助手技能与记忆<br/>闹钟 / 提醒 / 天气 / 备忘 / 本地记忆"]
      G --> MB["VoiceBrain 多大脑插件层<br/>豆包方舟 / 豆包实时 / DeepSeek / Qwen / Ollama / Gemini Live"]
      FP & MB --> FW["零信任安全阀（可选启用 HA 时生效）<br/>Tier 0/1/2/X · 限流 · 二次确认 · SHA-256 审计"]
      FW --> E["Mock 模拟器 / Home Assistant REST<br/>（严格回读确认）"]
    end
```

---

## 2. 分层职责（对应当前与规划目录）

1. **交互终端与载体层**
   - Web 控制台（`homevoice/gateway_server.py`，已实现）与 CLI 模拟器（`homevoice/__main__.py`，已实现）。
   - 通用旧安卓手机客户端（`android-hub/`，规划中，支持 Lite + Hub 双模式与电池防鼓包监控）。
   - 独立 App 语音直达插件（`plugins/app-voice-launcher/`，规划中，JSON 规则驱动，面向无锁屏旧手机，严格 `ha_permissions: "none"`）。
   - 内置免刷机小爱桥接（`bridges/xiaoai/`，规划中，独立子目录与可选 Compose profile，明确标注云端轮询约 `2–3s` 延迟及接口变动风险）。
   - 标准开放协议入口：`POST /v1/chat/completions`（规划中，承接 `open-xiaoai`、`xiaozhi-esp32` 与 HA）、音频 WebSocket（规划中）、MCP JSON-RPC stdio（`homevoice/mcp_bridge.py`，已实现）。

2. **前置安全守卫、幂等与编排层（`homevoice/jarvis.py`）**
   - 目标执行顺序（P0 整改完成后严格落实）：
     1. 统一鉴权（配置 Token 后覆盖全部 API 入口）。
     2. `session_id` + `turn_id` 幂等去重与会话归属检查（P0-4）。
     3. **全局否定与疑问前置守卫**：在任何大脑调用前拦截所有控制类否定/疑问句，绝不透传绕过（P0-1）。
     4. 本地快路径精确匹配：低成本、断外网可用；未配置房间严禁跨房间回退。
     5. 慢路径路由至纯助手技能、本地记忆或 `VoiceBrain` 多大脑插件。

3. **多大脑插件层（`homevoice/brains/`）**
   - 统一 `VoiceBrain` 协议（`base.py`）：`MOCK` | `CASCADE_LLM` | `REALTIME_DUPLEX`。
   - 所有大脑仅能看见受限工具 Schema（`HOMEVOICE_TOOLS`），通过 `tool_runner` 回调向网关提交请求，永远拿不到 `HA_TOKEN`、宿主机 Shell 或文件系统权限。
   - 详细豆包（方舟级联与实时双工）配置见 [`BRAINS_DOUBAO.md`](BRAINS_DOUBAO.md)。

4. **纯助手技能与记忆层（规划中 `homevoice/skills/`）**
   - 与 Home Assistant 解耦：闹钟、倒计时、提醒、天气简报、备忘录、可控本地长期家庭记忆与通用 MCP 工具。

5. **零信任策略与审计层（`homevoice/security.py`）**
   - **四级权限**：`TIER_0_READ`、`TIER_1_SAFE_CONTROL`、`TIER_2_HIGH_RISK`（60s 单次验证码 + 严格布尔 `approve` + 外部通知失败 fail-closed）、`TIER_X_FORBIDDEN`（`lock.*`、关键插座、未授权实体、任何 `shell`/`exec`/`file.*` 动作）。
   - **演示与生产隔离**（P0-2 强化）：禁止在 `homeassistant` 模式下开启 `allow_inline_demo_confirm`。
   - **SHA-256 哈希链审计**：敏感键自动 `[REDACTED]`，支持 `/v1/audit/recent` 验链。

6. **执行器层（`homevoice/executors.py`）**
   - `MockHomeExecutor`：内存模拟，默认启用。
   - `HomeAssistantExecutor`：标准库 REST 接入；P0-3 将把 `dispatched`（已送达）与 `verification`（`verified` | `mismatch` | `readback_failed`）彻底拆开，消除假成功。

---

## 3. 相关文档

- [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) — 产品愿景、载体矩阵、插件隔离与 6 条安全不变量
- [`BACKLOG_AND_ROADMAP.md`](BACKLOG_AND_ROADMAP.md) — P0 审计修复项、P1/P2 路线图与并行协作分工
- [`BRAINS_DOUBAO.md`](BRAINS_DOUBAO.md) — 豆包（Doubao）与多大脑接入指南
- [`RIGHTS.md`](RIGHTS.md) — MIT 许可声明与外部依赖合规边界
