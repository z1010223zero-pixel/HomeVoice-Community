# 豆包（Doubao）与多大脑接入指南

HomeVoice 将物理终端（Gadget）、实时语音通道与家居执行权彻底解耦。无论是作为 Muse Gadget 的「**实时全双工嘴和耳朵**」，还是通过级联模型/外部 Agent 处理工作流与记忆，只需更换环境变量即可切换，**无需改源码、无需向任何大模型交出 Home Assistant Token**。

> [!NOTE]
> 文中出现的模型 ID（如 `doubao-1-5-pro-32k-250115`、`gemini-2.0-flash-live-001`）**仅为配置示例**，可能随云厂商版本迭代而下线或更名。实际接入前请以各平台控制台当前在服模型 ID 为准。

---

## 方案对比：在 Muse Gadget 架构下怎么选？

| 档位 | 推荐组合 | 定位与体验 | 成本与网络 |
|---|---|---|---|
| **档位 A（Muse Gadget 体验首选）** | **火山引擎·豆包端到端实时语音 API**（WebSocket 全双工二进制协议） | 原生低延迟、拟人语气、随时插话打断，最适合当常驻终端的「**嘴和耳朵**」 | 按量/资源包，国内直连 |
| **档位 B（低成本级联 / 工具调用主力）** | **火山方舟豆包**（或 DeepSeek / 通义千问 / OpenAI / 本地 Ollama） | OpenAI 兼容 + 稳定 Function Calling，适合低成本问答、结构化工具调用与离线兜底 | 极低（Ollama 完全离线免费），国内直连 |
| **档位 C（多生态实时与外部 Agent）** | **Gemini Live** / **OpenAI Realtime** / **外部 Agent（Coze / Dify / MCP）** | Gemini Live 默认工具隔离；外部 Agent 负责持久记忆、异步长任务与**主动语音推送（Proactive Push）** | 按各平台计费 |

> **路线提醒**：本仓库已正式裁撤「无障碍模拟点击豆包 App」方案。靠 UI 自动化跳转第三方消费端 App 无法提供全双工打断、大屏卡片与设备能力反向调用，也存在改版失效与合规风险。

---

## 一、档位 A（首选）：豆包端到端实时语音（全双工 WebSocket）

`homevoice/brains/doubao_realtime.py` 提供了火山引擎 v3 实时对话二进制帧协议的**标准库编解码器**（`encode_realtime_frame` / `decode_realtime_frame`）、鉴权头构造函数和 `stream_session()` 异步骨架。

### 环境变量

```env
HOMEVOICE_BRAIN=doubao-realtime
VOLC_APP_ID=你的_App_ID
VOLC_ACCESS_TOKEN=你的_Access_Token
VOLC_RESOURCE_ID=volc.speech.dialog
VOLC_REALTIME_URL=wss://openspeech.bytedance.com/api/v3/realtime/dialogue
VOLC_SPEAKER=zh_female_vv_jupiter_bigtts
```

### 安装可选依赖

```sh
pip install ".[realtime]"
```

### 当前边界

- 二进制帧编解码、Header 鉴权与 `StartSession` payload 构造均已通过离线单元测试。
- 真异步并发收发、真实麦克风/Opus 音频流透传、播报打断（`barge_in` / `tts_stop`）与工具结果回传闭环将在 **M1** 与 `homevoice/gadget_hub/` 及 Linux 参考端联合打通并实测。

---

## 二、档位 B：火山方舟豆包（OpenAI 兼容 + Function Calling）

**当前版本已完整实现**（`homevoice/brains/openai_compat.py`），零第三方依赖即可跑通多轮工具调用（未联网实测）。

### 配置步骤

1. 在火山方舟控制台创建 API Key，并记录一个当前在服、支持 Function Calling 的模型 ID（或推理接入点 ID）。
2. 在 `.env` 中写入：

```env
HOMEVOICE_BRAIN=doubao
VOLC_ARK_API_KEY=你的_API_Key
# 仅作示例，请替换为控制台当前在服模型或接入点 ID
VOLC_ARK_MODEL=doubao-1-5-pro-32k-250115
VOLC_ARK_BASE_URL=https://ark.cn-beijing.volces.com/api/v3
```

3. 启动网关（真实 Home Assistant 须在轨道 S 全部 P0 项清零后再启用）：

```sh
python -X utf8 -m homevoice.gateway_server --config examples/jarvis.example.json --brain doubao --executor mock
```

### 一键切换其他 OpenAI 兼容模型

只需改 `HOMEVOICE_BRAIN` 和对应 Key：

- **DeepSeek**：`HOMEVOICE_BRAIN=deepseek`，配置 `DEEPSEEK_API_KEY`
- **通义千问**：`HOMEVOICE_BRAIN=qwen`，配置 `QWEN_API_KEY`
- **OpenAI**：`HOMEVOICE_BRAIN=openai`，配置 `OPENAI_API_KEY`
- **本地 Ollama（完全离线免费）**：`HOMEVOICE_BRAIN=ollama`，配置 `OLLAMA_BASE_URL=http://127.0.0.1:11434/v1`

---

## 三、档位 C：Gemini Live 与外部真 Agent（BYOA）

### 1. Gemini Live（默认工具隔离）

`homevoice/brains/gemini_live.py` 默认将 `allow_home_tools` 设为 `false`，且配置中的 `gemini-2.0-flash-live-001` **仅为示例模型 ID**（请以 Google AI 当前在服实时模型为准）：
- 适合把 Gemini Live 当成「只陪聊、不碰家中开关」的独立语音大脑；
- 只有显式设置 `GEMINI_ALLOW_HOME_TOOLS=true` 时，才会向 `setup` 载荷写入受限的 `functionDeclarations`，且最终执行仍受 HomeVoice 网关拦截。

### 2. 对接外部真 Agent（Coze / Dify / MCP / 自定义工作流）

按 **Bring Your Own Agent（BYOA）** 架构，持久记忆、知识库与异步长任务由你自己的外部 Agent 托管：
- **规划中（M3）**：标准 `POST /v1/chat/completions`、Coze / Dify / Webhook 异步回调适配器，以及向物理终端主动播报/弹卡片的 **Proactive Push API**（见 [`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md)）。
- **已实现**：零依赖 MCP stdio 服务，可将受控设备能力暴露给任意支持 MCP 的外部 Agent：

```sh
python -X utf8 -m homevoice.mcp_bridge --config examples/jarvis.example.json --executor mock
```

暴露的 3 个标准工具：
- `home_list_devices`（Tier 0 只读）
- `home_get_state`（Tier 0 只读）
- `home_control_device`（Tier 1 白名单 / Tier 2 二次确认 / Tier X 硬禁）
