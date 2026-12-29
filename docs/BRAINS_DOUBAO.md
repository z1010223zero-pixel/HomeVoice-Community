# 豆包（Doubao）与多大脑接入指南

HomeVoice 彻底解耦「语音大脑」与「家居执行权」。无论你在中国大陆使用**豆包 / DeepSeek / 通义千问 / 本地 Ollama**，还是在海外使用 **Gemini Live / OpenAI**，只需更换环境变量即可切换，**无需改源码、无需向大模型交出 Home Assistant Token**。

---

## 方案对比：怎么选最划算？

| 档位 | 推荐组合 | 成本与网络 | 延迟与体验 | 适用人群 |
|---|---|---|---|---|
| **档位 A（主力推荐）** | **火山方舟豆包**（或 DeepSeek / 通义千问 / Ollama）+ 本地 ASR + 豆包/Edge TTS | 极低（甚至免费），**国内直连免代理** | 快路径 <10ms；慢路径 ~1s，工具调用极稳 | 绝大多数家庭玩家 |
| **档位 B（贾维斯顶配）** | **火山引擎·豆包端到端实时语音 API**（WebSocket 全双工二进制协议） | 按量/资源包，国内直连 | 端到端低延迟、拟人情感、可随时插话打断 | 追求极致对话体验 |
| **档位 C（多生态扩展）** | **Gemini Live** / **OpenAI** / **MCP 客户端** | 按各平台计费 | Gemini Live 默认工具隔离（纯闲聊更安全） | 海外用户或已有 Agent 生态 |

> **关键提醒**：不要尝试用手机「无障碍模拟点击豆包 App」作为开源主方案。UI 改版即失效、无法稳定返回结构化工具调用，且无法做零信任策略拦截。

---

## 一、档位 A：火山方舟豆包（OpenAI 兼容 + Function Calling）

**当前版本已完整实现**（`homevoice/brains/openai_compat.py`），零第三方依赖即可跑通多轮工具调用。

### 配置步骤

1. 在火山方舟控制台创建 API Key，并开通或记录一个支持 Function Calling 的模型 ID（或推理接入点 ID）。
2. 在 `.env` 中写入：

```env
HOMEVOICE_BRAIN=doubao
VOLC_ARK_API_KEY=你的_API_Key
VOLC_ARK_MODEL=doubao-1-5-pro-32k-250115
VOLC_ARK_BASE_URL=https://ark.cn-beijing.volces.com/api/v3
```

3. 启动网关：

```sh
python -X utf8 -m homevoice.gateway_server --config my-home.json --brain doubao --executor homeassistant
```

### 一键切换其他大模型

只需改 `HOMEVOICE_BRAIN` 和对应 Key：

- **DeepSeek**：`HOMEVOICE_BRAIN=deepseek`，配置 `DEEPSEEK_API_KEY`
- **通义千问**：`HOMEVOICE_BRAIN=qwen`，配置 `QWEN_API_KEY`
- **OpenAI**：`HOMEVOICE_BRAIN=openai`，配置 `OPENAI_API_KEY`
- **本地 Ollama（完全离线免费）**：`HOMEVOICE_BRAIN=ollama`，配置 `OLLAMA_BASE_URL=http://127.0.0.1:11434/v1`

---

## 二、档位 B：豆包端到端实时语音（全双工 WebSocket）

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
- 真实麦克风流接入、播报打断（barge-in）与服务端事件回传工具结果的完整闭环属于下一步演进项，待按真实凭证与音视频端联合实测。

---

## 三、档位 C：Gemini Live（默认工具隔离）

`homevoice/brains/gemini_live.py` 默认将 `allow_home_tools` 设为 `false`，这意味着：
- 适合把 Gemini Live 当成「只陪聊、不碰家中开关」的独立语音大脑；
- 只有显式设置 `GEMINI_ALLOW_HOME_TOOLS=true` 时，才会向 `setup` 载荷写入受限的 `functionDeclarations`，且最终执行仍受 HomeVoice 网关拦截。

---

## 四、MCP 统一接入任何外部 Agent

如果你已有自己的助理（如桌面 AI、工作流编排器或自定义语音前端），直接挂载 stdio 服务：

```sh
python -X utf8 -m homevoice.mcp_bridge --config my-home.json --executor homeassistant
```

暴露的 3 个标准工具：
- `home_list_devices`（Tier 0 只读）
- `home_get_state`（Tier 0 只读）
- `home_control_device`（Tier 1 白名单 / Tier 2 二次确认 / Tier X 硬禁）
