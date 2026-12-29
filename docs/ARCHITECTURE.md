# HomeVoice 架构设计（开源版 Muse Gadget · 薄网关 · 可选 HA 插件）

> 产品定位与 6 条安全铁律见 [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md)；统一硬件线协议草案见 [`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md)；双轨待办与里程碑见 [`BACKLOG_AND_ROADMAP.md`](BACKLOG_AND_ROADMAP.md)。

本文档描述 HomeVoice 的极薄分层架构：**物理终端（Gadget）与外部智能体（Agent）通过统一流式协议彻底解耦，Home Assistant 零信任控家仅作为可选物理能力插件挂载。**

---

## 1. 总体拓扑

```mermaid
flowchart TB
    subgraph Gadgets["物理终端层（Gadget Runtime）"]
      G_AND["旧安卓手机 Kiosk（规划 M2）<br/>clients/android-gadget/<br/>Kotlin · 硬件 AEC · 离线唤醒 · 卡片/防鼓包"]
      G_XIAO["旧小爱音箱（规划 M3）<br/>open-xiaoai 流式（推荐）<br/>bridges/xiaoai/（可选免刷机兜底）"]
      G_OTH["兼容 xiaozhi ESP32（规划 M3）<br/>& Linux 参考端 clients/linux-gadget/（规划 M1）"]
    end

    subgraph Hub["HomeVoice 薄网关"]
      PROTO["Gadget Hub & 协议适配（规划 homevoice/gadget_hub/）<br/>WebSocket 双通道 · Proactive Push · 鉴权"]
      ORCH["前置安全守卫、幂等与编排<br/>homevoice/jarvis.py · gateway_server.py"]
    end

    subgraph Agents["语音与外部 Agent 层"]
      RT["快通路：原生全双工实时语音<br/>doubao_realtime.py / gemini_live.py / OpenAI Realtime"]
      EXT["慢通路：外部真 Agent 桥接（规划 M3）<br/>Coze / Dify / OpenAI 兼容 / MCP / 异步 Webhook"]
    end

    subgraph Plugin["可选物理能力插件（HA 控家）"]
      FW["零信任安全阀<br/>homevoice/security.py · parser.py"]
      EX["Mock / Home Assistant 执行器<br/>homevoice/executors.py"]
    end

    G_AND & G_XIAO & G_OTH <-->|"① 全双工实时语音流 + 控制帧"| PROTO
    PROTO <-->|"① 双向流与打断"| RT
    EXT <-->|"② 异步长任务 & Proactive Push"| PROTO
    PROTO <--> ORCH
    ORCH <-->|"级联 FC / mcp_bridge.py"| EXT
    ORCH -->|"③ 受控物理指令 / 确认卡"| FW --> EX
    FW -.->|"Tier-2 屏幕确认卡片"| PROTO
```

---

## 2. 三条核心数据流

1. **全双工实时语音流（快通路）**
   - `Gadget` 离线唤醒命中 → 发送 `wake_detected` → 上行 `0x01` Binary 音频帧（Opus/PCM）→ 网关转发至原生全双工实时大脑（豆包实时对话 v3 / Gemini Live / OpenAI Realtime）→ 下行 `0x02` 音频帧与 `avatar_state`。
   - 端侧检测插话触发 `barge_in` → 网关立即中断上游合成并下发 `tts_stop`，清空播放队列。
2. **异步长任务与主动推送流（慢通路）**
   - 用户指令或定时事件路由至外部真 Agent（Coze / Dify / MCP / 自定义工作流）→ Agent 后台完成耗时任务 → 调用网关 Push API → 网关结合来源白名单与免打扰策略，通过 `proactive_push` 向指定或就近 `Gadget` 发起**主动语音播报 + `ui_card` 卡片**。
3. **可选物理控家链路（零信任能力插件）**
   - 本地快路径精确中文解析或 Agent 工具调用 → 统一经过前置否定/疑问守卫、幂等检查、`Tier 0/1/2/X` 策略校验、频率限制与（高危操作）二次确认（Webhook/Telegram 或绑定带屏旧手机的 `ui_card` 确认卡）→ `MockHomeExecutor` / `HomeAssistantExecutor`（拆分 `dispatched` 与 `verification`）→ 写入 SHA-256 哈希链审计日志。

---

## 3. 分层职责与仓库目录映射

| 层级 | 当前已存在文件 | 后续待办/实测 | 说明 |
|---|---|---|---|
| **物理终端层** | `clients/linux-gadget/`、`clients/android-gadget/`、`bridges/xiaoai/` | `open-xiaoai` 实机流式适配；APK 编译与真机长测 | Linux 端已通过 WS 互通测试；旧安卓端支持零服务器直连与 Hub 双模式（API 26+）；免刷机小爱默认关闭、独立验收（标注 `~2–3s` 轮询延迟） |
| **协议与 Hub 层** | `homevoice/gadget_hub/`（`ws_transport.py`、`protocol.py`、`hub.py`、`xiaozhi_adapter.py`）、`homevoice/openai_endpoint.py`、`homevoice/gateway_server.py`、`homevoice/mcp_bridge.py` | 真实 ESP32 / 外部 Agent 联调 | 统一 Bearer 鉴权覆盖 `/v1/gadget/ws`、`/v1/xiaozhi/ws`、`/v1/chat/completions`、`/v1/models`、`/v1/gadgets`、`/v1/devices/*/push|dnd` |
| **编排与前置守卫** | `homevoice/jarvis.py`、`homevoice/parser.py`、`homevoice/config.py`、`homevoice/env_loader.py`（注：`router.py` 供 CLI 使用） | — | 执行顺序：统一鉴权 → `session_id`/`turn_id` 幂等去重 → 全局前置守卫 → 本地快路径 → 慢通路大脑/Agent |
| **语音与 Agent 插件** | `homevoice/brains/base.py`、`mock_brain.py`、`openai_compat.py`、`registry.py`、`doubao_realtime.py`、`gemini_live.py` | 真实 API 凭证实网延迟打点；Coze / Dify 回调示例 | `doubao_realtime.py` / `gemini_live.py` 已实现真并发双工与打断；Gemini 默认隔离家庭工具 |
| **零信任安全与审计** | `homevoice/security.py`、`homevoice/alerts.py`、`tools/check_privacy.py` | 真实 Webhook/Telegram 实网验收 | 四级权限 `TIER_0/1/2/X`、硬禁门锁与关键插座、SHA-256 哈希链审计、全仓隐私扫描与 CI |
| **物理执行器与发现工具** | `homevoice/executors.py`、`tools/ha_discover.py` | 真实 HA 实例联调验收 | `dispatched`/`verification`/`ok` 已拆分（红外 `unverifiable`）；`ha_discover.py` 仅调用 HTTPS 只读 `/api/states` |

---

## 4. 相关文档

- [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) — 产品愿景、错位对比、Non-Goals、设备矩阵、BYOA 与 6 条安全铁律
- [`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md) — `Gadget Wire Protocol` v0.1 RFC 草案
- [`DEVICE_COMPATIBILITY_MATRIX.md`](DEVICE_COMPATIBILITY_MATRIX.md) — 设备兼容性与真机长测矩阵（待实测模板）
- [`BACKLOG_AND_ROADMAP.md`](BACKLOG_AND_ROADMAP.md) — 轨道 S（P0 安全阻断项）、轨道 G（M1–M4 里程碑）与 Antigravity × GPT 并行分工
- [`BRAINS_DOUBAO.md`](BRAINS_DOUBAO.md) — 豆包（实时双工 / 方舟）与多大脑接入指南
- [`RIGHTS.md`](RIGHTS.md) — MIT 许可声明与外部依赖合规边界
