# HomeVoice — 零信任多大脑家庭贾维斯

把任意 **Home Assistant** 家庭（以及吃灰的旧安卓手机）变成你的本地优先「贾维斯」：**快慢双脑路由** + **豆包 / DeepSeek / 通义千问 / Gemini / GPT / Ollama 可插拔大脑** + **给 AI 装上物理安全阀的零信任控家网关**。

> 当前为 `v0.2.0` 开源预览版：核心网关、Web 演示台、MCP 安全桥接、多大脑插件层和豆包实时协议编解码器均已可运行（**零强制第三方依赖，仅需 Python 3.10+**）。

---

## 为什么做 HomeVoice？

开源语音助手已经不少，但把大模型直接接进家里往往卡在三件事上：
1. **怕 AI 幻觉乱控家电**：直接给大模型塞 Home Assistant 管理员 Token，万一听错或被提示注入，门锁、NAS/路由器插座、高功率电器都有风险。
2. **高频指令太慢太贵**：说句「开灯」还要绕云端大模型等 3–5 秒、烧 Token？没必要。
3. **不想被单一生态绑定**：国内玩家需要直连**豆包 / DeepSeek / 通义千问 / Ollama**，海外玩家希望接 **Gemini Live / OpenAI**，重度玩家希望通过 **MCP** 统一接入任何 Agent。

HomeVoice 的核心设计：

```mermaid
flowchart LR
    U["语音 / 文本 / 旧安卓中枢"] --> F{"本地快路径<br/>精确中文解析"}
    F -->|"开灯/关灯/否定拦截"| P["零信任安全网关<br/>Tier 0/1/2/X · 限流 · SHA-256 审计"]
    F -->|"复杂意图 / 闲聊 / 调参"| B["多大脑插件层 VoiceBrain"]
    subgraph Brains["可插拔大脑（均拿不到 HA Token）"]
      B1["火山方舟·豆包 / DeepSeek / Qwen / Ollama<br/>(OpenAI 兼容 Function Calling)"]
      B2["豆包端到端实时语音<br/>(WebSocket 双工二进制协议)"]
      B3["Gemini Live<br/>(默认工具隔离)"]
      B4["任意 MCP 客户端 / Agent"]
    end
    B --> B1 & B2 & B3 & B4
    B1 & B2 & B3 & B4 -->|"仅限受限工具调用"| P
    P -->|"Tier 0/1 允许"| E["Mock 模拟器 / Home Assistant REST"]
    P -->|"Tier 2 高危"| C["60s 单次验证码二次确认<br/>失败默认闭锁"]
    P -->|"Tier X 门锁/关键插座"| X["硬拦截 + 审计告警"]
```

---

## 30 秒零依赖体验（无需 API Key、无需真实设备）

### 1. 启动 Jarvis 实时演示台与零信任网关

```sh
python -X utf8 -m homevoice.gateway_server
```

打开浏览器访问 `http://127.0.0.1:18780`，一键点击即可体验：
- `打开客厅灯` → **本地毫秒级快路径**（`brain_calls=0`）
- `家里现在状态怎么样` → **大脑工具查询（Tier 0）**
- `客厅灯亮度调到50%` → **大脑工具安全控制（Tier 1）**
- `打开鱼缸加热棒` → **高风险二次确认（Tier 2，严格布尔校验）**
- `打开大门门锁` / `关掉NAS插座` → **硬拦截（Tier X）**
- `别开灯` → **否定词拦截（绝不转交云端绕过）**
- 右侧实时校验 **SHA-256 哈希审计链**

### 2. 启动标准 MCP 安全工具服务（stdio）

```sh
python -X utf8 -m homevoice.mcp_bridge --config examples/jarvis.example.json
```

把任何支持 MCP 的 Agent（桌面助理、代码助理、自定义工作流）接到此进程，它们**永远拿不到 `HA_TOKEN`**，所有控制都经过同一套 Tier 0/1/2/X 策略。

### 3. 运行原版纯离线命令行模拟

```sh
python -X utf8 -m homevoice
python -X utf8 -m homevoice 打开客厅灯 关灯 别开灯 打开台灯
python -X utf8 -m homevoice --uncertain 开灯
python -X utf8 -m homevoice --config examples/alternate.json 打开走廊灯
```

---

## 5 分钟接入真实豆包 & Home Assistant

1. 复制 `.env.example` 为 `.env`，按需填写（**切勿提交 `.env`**）：

   ```env
   HOMEVOICE_EXECUTOR=homeassistant
   HA_URL=http://homeassistant.local:8123
   HA_TOKEN=你的_HA_长期访问令牌

   # 推荐新手：火山方舟豆包（或改为 deepseek / qwen / openai / ollama）
   HOMEVOICE_BRAIN=doubao
   VOLC_ARK_API_KEY=你的火山方舟_API_Key
   VOLC_ARK_MODEL=doubao-1-5-pro-32k-250115
   ```

2. 复制 `examples/jarvis.example.json` 为你自己的家庭策略文件（例如 `my-home.json`），将生产环境的 `allow_inline_demo_confirm` 设为 `false`，填入真实实体 ID、房间与别名，启动网关：

   ```sh
   python -X utf8 -m homevoice.gateway_server --config my-home.json --brain doubao --executor homeassistant
   ```

3. 或使用 Docker Compose 一键运行：

   ```sh
   docker compose up --build
   ```

详细接入方式（包含**豆包级联省钱方案**与**豆包端到端实时双工语音 WebSocket 方案**）见 [豆包与多大脑接入指南](docs/BRAINS_DOUBAO.md)。

---

## 当前完成度与诚实边界

| 模块 | 状态 | 说明 |
|---|---|---|
| 零信任策略引擎 (`Tier 0/1/2/X` + 限流 + 二次确认 + 审计链) | ✅ 可运行 | 严格布尔 `approve` 校验、告警失败闭锁、凭据自动脱敏 |
| 本地快路径中文解析 + 否定词/句首缺失保护 | ✅ 可运行 | 复用严格整句规则，否定句绝不回退云端 |
| `MockJarvisBrain` + `OpenAICompatibleBrain`（豆包/DeepSeek/Qwen/OpenAI/Ollama） | ✅ 可运行 | 标准库实现完整多轮 Function Calling 循环 |
| `MockHomeExecutor` + `HomeAssistantExecutor` | ✅ 可运行 | 支持状态查询、控制与回读 |
| HTTP 网关 + 离线自包含 Web 演示台 + MCP stdio 桥接 | ✅ 可运行 | 零强制第三方依赖 |
| `DoubaoRealtimeBrain` 二进制协议编解码与会话骨架 | 🟡 骨架 | 编解码器已单测；真实双向音频需安装 `websockets` 与有效火山凭证 |
| `GeminiLiveBrain` 会话配置与工具隔离骨架 | 🟡 骨架 | 默认 `allow_home_tools=false`（纯闲聊隔离） |
| 通用安卓旧手机中枢 APK（防鼓包电量上报 / 唤醒） | ⏳ 路线图 | 架构设计见 [架构蓝图](docs/ARCHITECTURE.md) |
| 本地语音前端（Paraformer/SenseVoice + Silero VAD） | ⏳ 路线图 | 作为可选服务挂载，核心网关保持轻量 |

---

## 文档导航

- [系统架构蓝图（快慢双脑 + 零信任网关 + 旧手机中枢）](docs/ARCHITECTURE.md)
- [豆包（Doubao）与多大脑接入指南](docs/BRAINS_DOUBAO.md)
- [来源与许可清单](docs/RIGHTS.md)

## 运行测试

```sh
python -X utf8 -m unittest discover -s tests -v
```
