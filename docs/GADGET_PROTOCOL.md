# HomeVoice Gadget Wire Protocol (`v0.1` RFC 草案)

> [!NOTE]
> **状态：v0.1 协议草案（RFC，尚未实现）**。本文档定义 HomeVoice 面向物理硬件终端与薄网关之间的统一通信契约，供后续网关 WebSocket 接入、Linux 参考守护进程、旧安卓 Kiosk 客户端与 `xiaozhi` / `open-xiaoai` 协议适配器实现对齐。

---

## 1. 设计目标

参考 Meta Muse Gadget SDK 将「**物理身体（Gadget）**」与「**个人智能体（Agent）**」彻底解耦的分层思路，并面向国内存量硬件生态做了两条务实取舍：

1. **极薄终端、统一抽象**：物理设备只负责唤醒、采音/播放、回声消除、显示状态卡片、按需视觉抽帧与暴露本机能力，**不内置重型 LLM 推理或私有记忆库**。
2. **拥抱已有开放协议而非造孤岛**：除定义清晰的 HomeVoice 原生 WebSocket 协议外，网关规划同时提供兼容适配器，直接复用：
   - **`xiaozhi` 生态协议**（WebSocket / Opus / Device MCP）—— 零固件成本纳管现成 ESP32 语音硬件。
   - **`open-xiaoai` 流式协议**（及可选的免刷机云端桥接 `bridges/xiaoai/`）—— 复活存量旧小爱音箱的远场多麦阵列与扬声器。

---

## 2. 传输层与双通道设计

### 2.1 原生 WebSocket 端点（规划）

- 默认路径：`ws://<gateway-host>:18780/v1/gadget/ws`（公网/跨网部署必须使用 `wss://`）。
- **双通道复用同一条长连接**：
  - **Text Frame（JSON / UTF-8）**：控制面消息，包含配对握手、能力声明、唤醒/打断事件、头像状态、UI 卡片、主动推送与设备侧工具调用（`tool_invoke` / `tool_result`）。
  - **Binary Frame（Opus 或 PCM）**：音频数据面，建议采用固定 1 字节帧头前缀 + 音频载荷，便于零拷贝转发与未来扩展：
    - `0x01`：上行音频帧（Gadget → Gateway）
    - `0x02`：下行音频帧（Gateway → Gadget）
    - 默认推荐格式：**Opus**（16kHz、单声道、20ms/60ms 帧长），低带宽适配 Wi-Fi 环境；局域网调试允许协商 `pcm_s16le`（16kHz、单声道）。
    - **下行 `pcm_s16le` 分帧与状态顺序**：当网关通过 `GadgetRealtimeBridge`（默认 `HOMEVOICE_GADGET_BRIDGE=auto`，可设为 `off` 关闭）桥接 `REALTIME_DUPLEX` 大脑时，服务端会自动将异频单声道 PCM（如 Gemini `rate=24000` 及 Doubao 二进制 `MSG_AUDIO_ONLY_RESPONSE` 未带头时默认推断的 `24000Hz`）重采样并严格按 `20ms`（`0x02` + `640` 字节，总长 **`641` 字节**）切帧下发；轮次结束（`turn_complete` / `tts_finished`）时尾帧补零对齐到固定帧长，`EVENT_CHAT_TTS_CANCEL`（`359`）则直接丢弃缓冲不补帧。同时，网关保证在首帧下行音频之前先发送 `avatar_state: "speaking"`，以确保终端在打断后正确解除静音状态。
    - **屏幕确认辅助通道绑定**：网关支持通过 `HOMEVOICE_SCREEN_ALERT_DEVICE=<device_id>`（或 CLI `--screen-alert-device`）在带屏终端弹出 Tier-2 确认卡（出于防窥考虑，卡片**不含** 6 位验证码）。该通道作为**辅助通知**与主告警通道（Webhook/Telegram）配合：当 `allow_inline_demo_confirm=false` 时，必须由携带验证码的主告警通道投递成功才进入 `202 pending_confirm`，主通道未配置或失败时即使屏幕在线仍严格 fail-closed 返回 `503`。

### 2.2 生态输入适配层（规划）

| 外部协议 | 映射方式 | 备注 |
|---|---|---|
| `xiaozhi`（WebSocket + Opus + Device MCP） | 适配器映射为 `device_type: "xiaozhi_esp32"`，将 Device MCP 映射为 `local_mcp_tools` | 避免重复维护嵌入式固件 |
| `open-xiaoai` 流式接口 | 适配器映射为 `device_type: "xiaoai_stream"`，直通双向音频与唤醒/打断事件 | 面向支持刷机/注入的 Linux 底座旧小爱 |
| 免刷机小爱桥接 `bridges/xiaoai/` | 独立进程经 HTTP/WS 将云端轮询文本与 TTS 播放接入网关 | 如实标注 `~2–3s` 轮询延迟与半双工限制，默认关闭 |

---

## 3. 连接、鉴权与生命周期

### 3.1 鉴权与配对

- 连接握手优先通过 HTTP Header 携带：`Authorization: Bearer <DEVICE_TOKEN>`（在不支持自定义 Header 的受限客户端上，仅允许在首次局域网配对后通过 `hello` 帧或 TLS 保护的参数传递短时配对凭据）。
- **生产强隔离**：网关监听非 loopback 地址且未配置鉴权 Token 时，默认拒绝启动（详见 [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) 第 5 节）。
- **设备类型（`device_type`）**：
  - `android_kiosk`：旧安卓手机原生 Kiosk 常驻硬件端
  - `xiaoai_stream`：流式接入的旧小爱音箱
  - `linux_daemon`：PC / 树莓派 / 嵌入式 Linux 参考守护进程
  - `xiaozhi_esp32`：通过兼容适配器接入的 `xiaozhi` ESP32 硬件

### 3.2 心跳与断线重连

- 客户端默认每 `20s` 发送 `{"type": "ping", "ts": ...}`，网关回应 `{"type": "pong", "ts": ...}`。
- 断线重连采用指数退避（例如 `1s → 2s → 4s → ... → 30s`），重连后必须重新发送 `hello` 帧以刷新能力清单与在线状态。
- 会话内的重试/幂等语义须沿用 `session_id` + `turn_id` 规则，避免网络抖动造成重复播报或重复设备写入。

---

## 4. 能力声明（Capability Manifest）

设备建立连接后的首帧必须是 `hello`，声明自身硬件能力。网关与外部 Agent 据此决定是否下发卡片、视觉请求、主动播报或本地工具调用。

| 字段 | 类型 | 含义 |
|---|---|---|
| `audio_in` | `bool` | 是否支持麦克风采集上行 |
| `audio_out` | `bool` | 是否支持扬声器播报下行 |
| `hardware_aec` | `bool` | 是否具备硬件/系统级回声消除（决定全双工打断灵敏度） |
| `screen` | `bool` | 是否配备可渲染拟人状态与交互卡片的屏幕 |
| `camera` | `bool` | 是否支持按需单帧视觉抓取（严禁未经触发持续偷拍） |
| `ir_blaster` | `bool` | 是否具备红外发射能力 |
| `local_mcp_tools` | `list[str]` | 本机通过 MCP/本地工具暴露的受控能力名列表 |
| `proactive_push` | `bool` | 是否允许接收外部 Agent 主动推送的语音/卡片 |
| `battery_monitor` | `bool` | 是否上报电量、电池温度与充电状态 |

### `hello` 示例（Gadget → Gateway）

```json
{
  "v": 1,
  "type": "hello",
  "device_id": "desk-android-01",
  "device_type": "android_kiosk",
  "room": "study",
  "audio": {
    "codec": "opus",
    "sample_rate": 16000,
    "channels": 1,
    "frame_ms": 20
  },
  "capabilities": {
    "audio_in": true,
    "audio_out": true,
    "hardware_aec": true,
    "screen": true,
    "camera": true,
    "ir_blaster": false,
    "local_mcp_tools": ["device.set_volume", "device.set_brightness"],
    "proactive_push": true,
    "battery_monitor": true
  },
  "fw_version": "0.1.0-draft"
}
```

---

## 5. 上行事件（Gadget → Gateway）

除 Binary 音频帧（前缀 `0x01`）外，JSON 控制帧字段如下：

| `type` | 说明 | 关键字段 |
|---|---|---|
| `hello` | 建连首帧，声明身份、音频协商与能力清单 | `device_id`, `device_type`, `room`, `audio`, `capabilities` |
| `wake_detected` | 离线唤醒词命中，请求开启对话轮次 | `session_id`, `turn_id`, `keyword`, `confidence` |
| `barge_in` | 端侧检测到用户插话打断 | `session_id`, `turn_id`, `reason` |
| `vision_frame` | 响应显式视觉请求的单帧图像上报 | `session_id`, `turn_id`, `mime`, `data_b64`, `trigger` |
| `ui_action` | 用户在设备上点击交互卡片按钮（含 Tier-2 二次确认） | `card_id`, `action`, `confirm_id`, `approve`, `code` |
| `device_telemetry` | 低频设备健康状态上报（电量、温度、防鼓包告警） | `battery_present`（可选）, `battery_pct`（可选）, `temp_c`（可选）, `charging`, `uptime_s` |
| `tool_result` | 执行 `tool_invoke` 后的结构化结果回传 | `call_id`, `ok`, `result`, `error` |

### `ui_action` 示例（用户在带屏旧手机上确认或拒绝 Tier-2 操作）

```json
{
  "v": 1,
  "type": "ui_action",
  "card_id": "card-9f2c",
  "confirm_id": "cfm-20261229-01",
  "action": "tier2_confirm",
  "approve": true,
  "code": "482910"
}
```

> 说明：`approve` 必须为严格布尔值 `true` / `false`，网关端仍会校验证书/单次验证码与有效期（`60s`），不因来自设备屏幕就跳过零信任校验。

---

## 6. 下行事件（Gateway → Gadget）

除 Binary 音频帧（前缀 `0x02`）外，JSON 控制帧字段如下：

| `type` | 说明 | 关键字段 |
|---|---|---|
| `welcome` | 服务端握手确认与策略下发 | `session_timeout_s`, `dnd_active`, `accepted_codec` |
| `tts_stop` | 立即停止播报并清空本地音频播放队列（用于打断） | `session_id`, `turn_id`, `reason` |
| `avatar_state` | 驱动终端拟人动态形象/LED 灯效状态机 | `state`（`idle` \| `listening` \| `thinking` \| `speaking` \| `alert`）, `emotion` |
| `ui_card` | 在带屏终端展示文本摘要、异步任务进度或交互确认卡 | `card_id`, `kind`, `title`, `body`, `actions`, `ttl_s` |
| `proactive_push` | 外部 Agent 主动发起的语音播报与可选卡片推送 | `push_id`, `source_agent`, `priority`, `speak_text`, `card`, `respect_dnd` |
| `tool_invoke` | 向终端下发受控本地能力调用（如调音量、按需抓拍） | `call_id`, `tool`, `params`, `timeout_ms` |

### `ui_card` 确认卡片示例（Gateway → Gadget）

```json
{
  "v": 1,
  "type": "ui_card",
  "card_id": "card-9f2c",
  "kind": "confirm_tier2",
  "title": "需要确认高风险操作",
  "body": "检测到请求：关闭书房电源插座。请在 60 秒内确认。",
  "ttl_s": 60,
  "actions": [
    { "id": "approve", "label": "确认执行", "style": "danger", "requires_code": true },
    { "id": "reject", "label": "取消", "style": "secondary" }
  ]
}
```

### `proactive_push` 主动推送示例（Gateway → Gadget）

```json
{
  "v": 1,
  "type": "proactive_push",
  "push_id": "push-77a1",
  "source_agent": "external-workflow-agent",
  "priority": "normal",
  "respect_dnd": true,
  "speak_text": "后台任务已完成：明早九点的行程备忘已经整理好了。",
  "card": {
    "card_id": "card-77a1",
    "kind": "info",
    "title": "任务完成 · 行程备忘",
    "body": "共整理 3 项日程，点击查看或语音追问。",
    "ttl_s": 300
  }
}
```

- **免打扰与优先级规则（草案）**：
  - `priority: "low"` 或 `respect_dnd: true` 时，处于免打扰时段仅静默显示卡片或入队，不主动出声。
  - `priority: "urgent"` 允许突破免打扰，但必须由网关显式策略白名单授权来源 Agent（防第三方滥用吵醒用户）。

---

## 7. 安全与隐私约束（协议级红线）

1. **零凭证下发**：网关永远不通过本协议向任何终端或外部 Agent 下发 `HA_TOKEN`、云端主密钥或宿主机凭据。
2. **默认拒绝与显式触发**：摄像头 `vision_frame` 仅在用户唤醒/显式授权触发时上报，禁止后台静默持续推流。
3. **高风险操作不降级**：`tool_invoke` 若涉及家庭物理控制或受保护实体，必须经过网关零信任安全阀（Tier 0/1/2/X、前置守卫、回读核验与 SHA-256 审计链），`ui_card` 只是额外交互确认渠道，不替代 fail-closed 机制。
4. **未定稿说明**：本 RFC 字段名与二进制帧头在 M1（Linux 参考守护进程 + 真全双工打通）实测后可按兼容性微调，变更时同步提升 `v` 版本号。
