# HomeVoice 架构蓝图：零信任多大脑家庭贾维斯

本文档描述 `HomeVoice-Community` 的目标架构、当前已落地模块与安全边界。核心目标是：**在不向任何大模型泄露家居凭据的前提下，用低成本方式获得接近「贾维斯」的响应速度、自然对话与物理安全感。**

---

## 1. 整体分层

1. **交互入口层（Terminal / Hub）**
   - Web 演示台（`homevoice/gateway_server.py`，已实现）
   - 标准 CLI 模拟器（`homevoice/__main__.py`，已实现）
   - 通用旧安卓手机中枢（规划中）：利用抽屉里的闲置安卓机提供屏幕、麦克风、扬声器与电池温度/电量上报（配合智能插座做防鼓包充放管理）；低功耗唤醒可按机型选择按键说话、本地轻量 KWS 或外置低功耗离线唤醒模块。

2. **快慢双脑路由层（Orchestrator）**
   - 实现文件：`homevoice/jarvis.py`
   - **快路径（Local Fast Path）**：
     - 对每条输入先运行确定性中文整句解析（`homevoice/parser.py`）。
     - 明确的开关灯/设备指令直接下发给策略引擎，**零大模型调用、毫秒级响应、断外网仍可用**。
     - 句首缺失（`uncertain=True`）或含否定词（`别`/`不要`/`勿`）的句子在本地直接拒绝或要求重说，**严禁为了“更聪明”回退给云端大模型绕过保护**。
   - **慢路径（Multi-Brain Slow Path）**：
     - 未被快路径截获的查询、调亮度/色温、温度设定、多步推理与日常聊天，统一交给当前配置的 `VoiceBrain` 插件。

3. **多大脑插件层（`homevoice/brains/`）**
   - 统一协议 `VoiceBrain`（`base.py`）：
     - `name`: 大脑标识（如 `doubao`, `deepseek`, `qwen`, `ollama`, `doubao-realtime`, `gemini-live`, `mock`）
     - `mode`: `MOCK` | `CASCADE_LLM` | `REALTIME_DUPLEX`
     - `chat(messages, tools, tool_runner) -> BrainTurnResult`
   - 所有大脑**只能拿到标准工具 Schema（`HOMEVOICE_TOOLS`）**，通过回调函数 `tool_runner` 向网关发起受限请求，永远无法直接访问 `HA_TOKEN`、宿主机 Shell 或文件系统。

4. **零信任安全网关层（`homevoice/security.py`）**
   - **四级权限模型**：
     - `TIER_0_READ`：只读设备列表与允许实体的状态查询。
     - `TIER_1_SAFE_CONTROL`：白名单内的低风险控制（如普通灯光、空调 16–30℃ 整数设温、红外按键）。
     - `TIER_2_HIGH_RISK`：需二次确认的高风险实体（如加热棒、特殊电源）。生成 `confirm_id` + 6 位一次性验证码，60 秒过期，且 `approve` **必须为严格 JSON 布尔值**（拒绝字符串 `"false"`/`"true"` 或数字 `1`）。生产模式下若外部告警渠道未送达，**立即作废确认单并 fail-closed（503）**。
     - `TIER_X_FORBIDDEN`：永久硬禁域（`lock.*` 门锁）、受保护实体（如 NAS / 路由器插座）、未在白名单的设备、以及任何 `shell`/`exec`/`file.*` 动作。
   - **限流**：线程安全滑动窗口（每分钟 `rate_limit_per_min` 次）。
   - **防篡改审计链**：每条请求与决策追加至 SHA-256 哈希链（`prev_hash -> entry_hash`），自动对包含 `token`/`secret`/`password`/`key` 的参数键做 `[REDACTED]` 脱敏，支持 `/v1/audit/recent` 实时验链。

5. **执行器层（`homevoice/executors.py`）**
   - `MockHomeExecutor`：纯内存模拟，默认启用，用于零成本验证安全策略与演示。
   - `HomeAssistantExecutor`：仅使用标准库 `urllib.request` 调用 HA REST API，控制后执行 0.5 秒超时回读；异常信息绝不回显 Token。

6. **MCP 安全工具边界（`homevoice/mcp_bridge.py`）**
   - 通过 JSON-RPC 2.0 over stdio 暴露 `home_list_devices`、`home_get_state`、`home_control_device`。
   - 任何兼容 MCP 的外部 Agent 或个人工作流均可复用同一套网关权限与审计链，无需持有 Home Assistant 管理员凭据。

---

## 2. 推荐部署拓扑

```text
[家庭局域网]
  旧安卓手机 / 浏览器 / MCP 客户端
          │ (Bearer Token / 本地回环)
          ▼
  HomeVoice Gateway (homevoice-community)
     ├─ 本地快路径（无外网依赖）
     ├─ 安全策略 + 审计链（SHA-256）
     ├─ HA Executor ────────────► Home Assistant (仅局域网)
     └─ Brain Plugin ───────────► 豆包方舟 / 豆包实时 / DeepSeek / Ollama / Gemini Live
```

---

## 3. 安全设计原则与已知边界

- **最小暴露**：默认拒绝（deny by default），配置文件中未显式列入 `safe_control_entities` 的设备一律拦截。
- **演示与生产隔离**：`allow_inline_demo_confirm` 仅在 `examples/jarvis.example.json` 中为浏览器体验设为 `true`；真实部署必须改为 `false` 并接入外部告警（如 Telegram / 通知推送）。
- **无历史状态猜测**：对实时控制不做盲目重试；每次写入后尽力回读状态，若未确认则如实返回 `null` 或失败原因。
- **审计定位**：哈希链用于发现本地日志意外篡改与回溯决策，不替代操作系统用户隔离与 TLS 传输加密（跨机局域网访问建议前置反向代理或 HTTPS）。
