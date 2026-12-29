# HomeVoice 总待办清单、双轨路线图与审计追踪

> 更新时间：2026-12-29 · 对应规格书：[`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) · 协议草案：[`GADGET_PROTOCOL.md`](GADGET_PROTOCOL.md)
>
> **双轨解耦原则**：为避免可选的智能家居安全整改卡住整个开源 Muse Gadget 主线，待办拆为两条独立轨道：
> - **轨道 S（P0 安全阻断项）**：仅阻断**接入真实 Home Assistant 生产设备**。
> - **轨道 G（核心主线 M1–M4）**：推进 Gadget 协议、真全双工实时语音、旧安卓 Kiosk、旧小爱与 `xiaozhi` 兼容、外部 Agent 桥接。

---

## 0. 当前基线快照（Wave 1–6 与 GPT Stage 1–4 / Cloud QA 已合入 · Wave 7 待审）

- **全仓验证全部通过（零警告、零隐私命中）**：
  - `python3 -X utf8 tools/check_privacy.py` → **`PASSED: 0 findings.`**
  - `python3 -X utf8 tools/doctor.py` → **`READY`（退出码 `0`，零密钥输出）**
  - `python3 -W error::ResourceWarning -X utf8 -m unittest discover -s tests -v` → **`85/85 OK`**
  - `python3 -X utf8 -m unittest discover -s clients/linux-gadget -v` → **`6 passed, 1 skipped`（可选 `websockets`）**
  - `python3 -X utf8 -m unittest discover -s bridges/xiaoai -v` → **`8/8 OK`**
  - `python3 -X utf8 tools/eval_benchmark.py` → **`132/134` 通过**（`power=28/28`、`temperature=12/12`、`brightness=10/10`、`kelvin=8/8`、`ir=8/8`、`correction=8/8`、`negative=24/24`、`repeat=8/8`；高频中文口令 **`66/66 = 100.00%`**；否定句误执行 / 疑问句写入 / 未配置房间写入 / 重复执行均为 **`0`**；仅 `question-110` 只读查询与 `unknown-122` 示例已有 `书房` 两项约定差异，均 `0` 写入）。
- **Wave 4–7 新增能力**：原生 TLS 1.2+ HTTPS/WSS 监听与校验、多房间主动推送路由（`POST /v1/push`）、设备侧受控工具调用（`POST /v1/devices/<id>/tool`）、`/v1/open-xiaoai/ws` 流式适配、`GadgetRealtimeBridge`（`GadgetHub` ↔ `DoubaoRealtimeBrain` / `GeminiLiveBrain` 全双工音频重采样/641B 分帧/打断/零信任工具回调/重唤醒 `session_id` 切换）、`HOMEVOICE_SCREEN_ALERT_DEVICE` 屏幕二次确认辅助通道（`AuxiliaryAlertSender`）、Web 控制台在线终端与主动推送面板、零依赖部署自检 CLI `tools/doctor.py`，以及 Android 端无电池传感器区分修复（待 GitHub Actions `android-build` 编译验证）。
- **诚实边界**：上述为**离线模拟与单元/本地 TCP(TLS) 互通验证**；**真实家庭 HA、真实云端实时语音 API、旧安卓真机 APK 长测（仅完成云端虚拟机短测，见 [`CLOUD_QA.md`](../clients/android-gadget/CLOUD_QA.md)）、真实小爱音箱与 ESP32 硬件仍待实测验收**。

---

## 1. 轨道 S（P0 — 代码与离线回归 ✅ 已全部闭环，待真实 HA 联调）

> **执行说明**：以下 5 项 P0 均已合入 `main` 并通过离线单测与独立盲审 `PASS`。接真实家庭 HA 时，仍须配置 `HOMEVOICE_API_TOKEN`、将 `allow_inline_demo_confirm` 设为 `false`，并配置 Webhook/Telegram 告警通道。旧版 `homevoice/router.py` 仍供 CLI `python -m homevoice` 使用，后续可按需另行迁移。

### P0-1：全局否定/疑问前置守卫 & 零跨房间误控
- **来源**：`cbd48b7` 独立只读审计（严重误操作风险）。
- **根因**：`parser.py` 先判断句子是否含「开/关」再查否定词，导致调亮度/调温否定句漏进大脑；`MockJarvisBrain` 在未匹配到房间时存在硬编码默认设备回退。
- **涉及文件**：`homevoice/jarvis.py`、`homevoice/parser.py`、`homevoice/brains/mock_brain.py`、`tests/test_jarvis.py`、`tests/test_brains.py`。
- **必过验收用例（全部模拟设备，设备写入必须精确核对）**：

| 输入口令 | 修复前 | 目标结果 | 预期写入 |
|---|---|---|---|
| `别开灯` | `reject` ✅ | `reject` | `0` |
| `不要把客厅灯亮度调到50%` | 修改了灯光亮度 ❌ | `reject`（本地前置拦截，`brain_calls=0`） | `0` |
| `别把客厅空调调到二十五度` | 执行了温度调整 ❌ | `reject`（本地前置拦截，`brain_calls=0`） | `0` |
| `客厅灯亮度调到50%可以吗` | 直接执行 ⚠️ | `clarify`（本地前置拦截，`brain_calls=0`） | `0` |
| `次卧空调调到二十六度`（配置无次卧） | 修改了**主卧空调** ❌ | `clarify` / `not_configured`（零跨房间回退） | `0` |
| `卧室灯亮度调到50%`（配置无卧室） | 修改了**客厅灯** ❌ | `clarify` / `not_configured`（零跨房间回退） | `0` |

- **附加要求**：覆盖 `color_temp`（色温）、红外指令与多步句式的否定/疑问句；同步注意防止误拦正向纠错句（如「灯不亮了帮我打开」），建议结合工具调用与原话一致性校验并补充脚本化异常大脑回归测试。

### P0-2：网关统一鉴权、演示/生产强隔离与真实二次确认通知
- **来源**：`cbd48b7` 独立只读审计。
- **根因**：`/v1/chat` 与 `/v1/audit/recent` 未与 `/v1/action` 统一强制 Bearer 鉴权；`allow_inline_demo_confirm=true` 未在 `homeassistant` 模式下强制禁用；无真实外部确认通知实现。
- **涉及文件**：`homevoice/gateway_server.py`、`homevoice/jarvis.py`、`homevoice/security.py`、`homevoice/alerts.py`（新增可选）、`tests/test_gateway_and_mcp.py`、`tests/test_security.py`。
- **验收标准**：
  - 设置 `HOMEVOICE_API_TOKEN` 后，`/v1/chat`、`/v1/action`、`/v1/confirm/*`、`/v1/audit/recent` 未带有效 Token 全部返回 `401`（后续新增的 `/v1/chat/completions`、`/v1/gadget/ws` 与 Push API 同样须纳入）。
  - `HOMEVOICE_EXECUTOR=homeassistant` 且 `allow_inline_demo_confirm=true` 时，网关**拒绝启动**并返回清晰错误。
  - 非 loopback 绑定（如 `0.0.0.0`）且未设 `HOMEVOICE_API_TOKEN` 时，默认**拒绝启动**（仅允许显式 `--allow-unauthenticated-mock-demo` 且 `executor=mock` 时放行）。
  - 提供标准 Webhook / Telegram 二次确认告警发送器；未配置或发送失败时，Tier 2 确认严格 fail-closed 返回 `503`，作废确认单且不返回验证码。

### P0-3：HA 执行器严格回读校验（消除假成功）
- **来源**：`cbd48b7` 独立只读审计。
- **根因**：`HomeAssistantExecutor.execute()` 在状态回读失败或设备状态仍为 `off` 时依然返回 `ok: true`。
- **涉及文件**：`homevoice/executors.py`、`homevoice/jarvis.py`、`tests/test_executors.py`（新增）。
- **验收标准**：
  - 返回结构明确拆分：`dispatched: bool`、`verification: "verified" | "mismatch" | "readback_failed"`、`ok: bool`（仅在 `dispatched and verification == "verified"` 时为 `true`）。
  - 分别验证 `turn_on`、`turn_off`、`set_temperature`、`brightness_pct`、`kelvin`、`send_command` 的期望状态/属性核对（`send_command` 这类无状态红外可显式标 `unverifiable` 而非假装 `verified`）。
  - 覆盖两个模拟故障用例：
    1. 开灯 POST 成功后回读超时/报错 → `dispatched=True, verification="readback_failed", ok=False`，回复明确提示“已送达但无法确认状态”。
    2. 开灯 POST 成功后回读仍为 `off` → `dispatched=True, verification="mismatch", ok=False`，回复明确提示“状态未按预期变化，请检查设备”。

### P0-4：Jarvis 主链路接入幂等去重（`turn_id`）与会话归属
- **来源**：`cbd48b7` 独立只读审计。
- **根因**：旧版 `homevoice/router.py` 中的 `turn_id` 重试去重与 `handed_off` 会话归属未迁入 `JarvisOrchestrator`。
- **涉及文件**：`homevoice/jarvis.py`、`homevoice/gateway_server.py`、`tests/test_jarvis.py`、`tests/test_gateway_and_mcp.py`；合入后清理废弃的 `homevoice/router.py` 与对应旧测试迁移。
- **验收标准**：
  - `handle_text` 与 `POST /v1/chat` 支持可选 `session_id` + `turn_id`。
  - 同 `session_id` + 同 `turn_id` + 同内容（含 `uncertain` 标记）重复请求时返回缓存结果，**写入次数与大脑调用次数均不增加**。
  - 同 `turn_id` + 不同内容返回 `409 Conflict`（或 `ValueError`），拒绝覆盖。
  - 明确记录并测试会话级归属转移，防止重试或流式并发造成本地与云端双重执行。

### P0-5：全仓隐私扫描、`.env` 一致性与 GitHub Actions CI（建议最先落地）
- **来源**：`cbd48b7` 独立只读审计。
- **根因**：缺少动态全仓隐私检查脚本；裸跑 Python 不自动读取 `.env`，与 Docker Compose 行为不一致；Docker 未实际构建验证；缺少自动 CI。
- **涉及文件**：`tools/check_privacy.py`（新增）、`.github/workflows/ci.yml`（新增）、`homevoice/gateway_server.py`、`Dockerfile`、`docker-compose.yml`、`.gitignore`。
- **验收标准**：
  - 隐私扫描脚本动态遍历仓库全部 tracked 文件，加入 CI 与本地校验入口（零命中才通过）。
  - 统一 `.env` 加载行为（标准库轻量解析，不覆写已有环境变量），确保裸跑 Python 与 `docker compose` 配置行为一致。
  - 实测通过 `docker build` 与容器内 `/health` 冒烟（无 Docker 环境时在 PR 中如实标注未测）。
  - CI 每次 push/PR 自动运行 `python -X utf8 -m unittest discover -s tests -v` 与 `check_privacy.py`。

---

## 2. 轨道 G（核心主线 — 开源版 Muse Gadget 里程碑 M1–M4）

> **载体独立验收原则**：Linux 参考端（M1）、旧安卓 Kiosk（M2）、旧小爱音箱与 `xiaozhi` 适配（M3）**各自独立验收、互不阻断**；旧小爱云端或刷机适配进度绝不拖慢旧安卓主线。

| 里程碑 | 状态 | 核心目标 | 关键交付与待办 |
|---|---|---|---|
| **M1：协议落地 + 真全双工 + Linux 参考端** | ✅ 离线已闭环（待实网语音） | 打通底层双工音频流与主动推送协议 | `homevoice/gadget_hub/`（RFC 6455 WS + Proactive Push + DND）、`DoubaoRealtimeBrain` / `GeminiLiveBrain` 真并发双工与打断、`clients/linux-gadget/` 参考端与真 TCP WS 端到端互通均已合入；**待接真实 API 凭证实测延迟** |
| **M2：原生旧安卓 Kiosk 硬件端** | 🟡 源码已合入（待编译与真机） | 把闲置旧手机改造成常驻免手硬件终端 | `clients/android-gadget/` 原生 Kotlin 工程（`minSdk=26`、Standalone 直连 + Hub 双模式、AEC、防鼓包、降级开关与脱敏诊断）已合入；**待 APK 编译、侧载并在 [`DEVICE_COMPATIBILITY_MATRIX.md`](DEVICE_COMPATIBILITY_MATRIX.md) 回填真机数据** |
| **M3：旧小爱复活 + `xiaozhi` 兼容 + 外部真 Agent 桥接** | 🟡 协议与云桥已合入（待实机） | 补齐远场音箱、复用现成硬件、接通外部 Agent | `POST /v1/chat/completions` & `GET /v1/models`、`GET /v1/xiaozhi/ws` MCP 桥接、`bridges/xiaoai/`（可选免刷机，默认关闭）与 `tools/ha_discover.py` 已合入；**待 `open-xiaoai` 实机流式适配、真实 ESP32 与小爱音箱验证** |
| **M4：视觉多模态 + 多房间协同 + 公开发布 `v1.0`** | ⏳ 待推进 | 完整体体验打磨与开源发布 | 1. 按需触发的摄像头单帧视觉抽帧（`vision_frame`，严禁静默持续推流）<br>2. 多终端协同（客厅旧小爱 + 书桌旧手机共享同一 Agent 与就近响应仲裁）<br>3. 可选红外 / BLE 扩展与真实演示视频/GIF、`v1.0` Release |

### 语音体验专项量化验收目标（待实测基线）

M1/M2 与自动化评测基准均对齐 [`PRODUCT_SPEC.md`](PRODUCT_SPEC.md) 第 4.1 节定义的 8 项建议目标（**当前尚未实测达成**）：本地指令句尾至发令 `≤ 500 ms`、唤醒响应 `≤ 400 ms`、AI 回复首声 `≤ 1.5 s`（全双工实时 API 争取 `≤ 1.0 s`）、打断停播 `≤ 300 ms`、24 小时误唤醒 `≤ 1 次 / 24h`、高频中文家庭口令准确率 `≥ 95%`、重复执行 `0 次`、否定句误执行 `0 次`。

---

## 3. 已裁撤方向（Out of Scope）

以下历史构想经评审已正式移除，**不再排期**，避免团队与协作 Agent 重复偏离：

1. **「App 语音直达插件」（无障碍 / Intent 自动点击拉起豆包 / Gemini / ChatGPT App）**：本质是脆弱的 UI 自动化脚本，破坏全双工、屏幕接管与设备能力反向调用，且存在界面改版失效与合规风险。
2. **「网关内置闹钟 / 倒计时 / 天气 / 新闻简报 / 长期记忆全家桶」**：HomeVoice 聚焦做物理终端与薄网关层（Muse Gadget 角色），思考、日程、持久记忆与业务工作流应交还给用户对接的外部 Agent 或实时大模型平台。

---

## 4. Antigravity × GPT 并行协作分工方案（零文件冲突）

> GPT 专属持续推进手册（分 Stage 工作流、独立分支、提交校验与汇报模板）见 [`GPT_TRACK_ROADMAP.md`](GPT_TRACK_ROADMAP.md)。

双方严格按**波次（Wave）+ 独占文件集**并行推进，避免交叉改同一文件造成冲突：

| 波次 | 负责方 | 分配任务 | 独占文件范围 | 状态 |
|---|---|---|---|---|
| **Wave 1** | **Antigravity** | 轨道 S `P0-5` + `P0-1 / P0-2 / P0-4` | `tools/check_privacy.py`、`.github/workflows/ci.yml`、`Dockerfile`、`docker-compose.yml`、`homevoice/jarvis.py`、`parser.py`、`security.py`、`alerts.py`、`env_loader.py`、`brains/mock_brain.py`、`gateway_server.py` 及对应既有 `tests/` | ✅ 已合入 `main`（盲审 `PASS`） |
| **Wave 1** | **GPT** | 轨道 S `P0-3` + 134 条中文路由基准 + `repeat` 回放对齐 | `homevoice/executors.py`、`tests/test_executors.py`、`tests/fixtures/cn_voice_benchmark.json`、`tools/eval_benchmark.py` | ✅ 已合入 `main` |
| **Wave 2** | **Antigravity** | M1 `gadget_hub` WS 双通道 + Proactive Push + 真并发实时双工 | `homevoice/gadget_hub/`、`homevoice/brains/doubao_realtime.py`、`homevoice/brains/gemini_live.py`、对应 `tests/` | ✅ 已合入 `main`（盲审 `PASS`） |
| **Wave 2** | **GPT** | Stage 2 `clients/linux-gadget/` + Stage 3 `clients/android-gadget/` | `clients/linux-gadget/`、`clients/android-gadget/` | ✅ 已合入 `main`（待 APK 编译/真机验证） |
| **Wave 3** | **Antigravity** | M3 OpenAI `/v1/chat/completions`、`/v1/xiaozhi/ws` MCP 桥接、端云互通测试、`MockJarvisBrain` 全覆盖 | `homevoice/openai_endpoint.py`、`homevoice/gadget_hub/xiaozhi_adapter.py`、`gateway_server.py`、`brains/mock_brain.py`、`tests/test_m3_openai_and_xiaozhi.py` | ✅ 已合入 `main`（盲审 `PASS`） |
| **Wave 3** | **GPT** | Stage 4 `bridges/xiaoai/` + `tools/ha_discover.py` | `bridges/xiaoai/`、`tools/ha_discover.py` | ✅ 已合入 `main`（待真实音箱/HA 验证） |

### 合入契约与统一 PR 验收清单

- **分支与边界**：各自在独立分支开发（如 `ai-team/*` 或 `feat/*`），**严禁跨界修改对方独占文件**；确需跨文件接口变更时先在 PR/契约文档中对齐。
- [ ] `python3 -X utf8 -m unittest discover -s tests -v` 全部通过（含新增回归用例）。
- [ ] 全仓隐私/泄密扫描 0 命中（不含私人设备型号、真实凭据、内网地址或个人路径）。
- [ ] 未破坏 `PRODUCT_SPEC.md` 第 5 节的 6 条零信任不变量。
- [ ] 若新增第三方库、协议适配或模型说明，已同步更新 `docs/RIGHTS.md`。
- [ ] 文档仅记录已实际验证的结论，未测部分显式标注 `未测` / `待实测` / `协议骨架` / `RFC 草案` / `规划中`。
