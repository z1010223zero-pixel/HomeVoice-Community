# HomeVoice 总待办清单、审计追踪与路线图

> 更新时间：2026-12-29 · 对应产品规格书：[`PRODUCT_SPEC.md`](PRODUCT_SPEC.md)
>
> **用法**：无论是人类贡献者、GPT 还是 Antigravity，接手前先查本表的**状态、负责范围与验收用例**，按“先 P0 闭环、再 P1 扩展、最后 P2 打磨”的顺序推进。

---

## 0. 当前基线快照（`v0.2.0` / 提交 `cbd48b7`）

- 现有 **31 项基础单元测试全部通过**（`python -X utf8 -m unittest discover -s tests -v`）。
- 仓库已补充 MIT 许可证（[`LICENSE`](../LICENSE)）并完成产品与架构口径对齐。
- **独立审查结论**：综合架构方向清晰，但存在 **4 类阻断级 P0 缺陷**（含否定/跨房间误操作、鉴权不一致、HA 回读假成功、主链路缺幂等去重）。**在全部 P0 项关闭并通过回归测试前，不得接入真实 Home Assistant 家庭设备。**

---

## 1. P0 — 安全与正确性阻断项（接入真实设备前必须全部清零）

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

- **附加要求**：同步检查 README 与文档中的承诺措辞，确保与测试覆盖严格一致；同时覆盖 `color_temp`（色温）、红外指令与多步句式的否定/疑问句。

### P0-2：网关统一鉴权、演示/生产强隔离与真实二次确认通知
- **来源**：`cbd48b7` 独立只读审计。
- **根因**：`/v1/chat` 与 `/v1/audit/recent` 未与 `/v1/action` 统一强制 Bearer 鉴权；`allow_inline_demo_confirm=true` 未在 `homeassistant` 模式下强制禁用；无真实外部确认通知实现。
- **涉及文件**：`homevoice/gateway_server.py`、`homevoice/jarvis.py`、`homevoice/security.py`、`homevoice/alerts.py`（新增可选）、`tests/test_gateway_and_mcp.py`、`tests/test_security.py`。
- **验收标准**：
  - 设置 `HOMEVOICE_API_TOKEN` 后，`/v1/chat`、`/v1/action`、`/v1/confirm/*`、`/v1/audit/recent` 未带有效 Token 全部返回 `401`。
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
- **涉及文件**：`homevoice/jarvis.py`、`homevoice/gateway_server.py`、`tests/test_jarvis.py`、`tests/test_gateway_and_mcp.py`。
- **验收标准**：
  - `handle_text` 与 `POST /v1/chat` 支持可选 `session_id` + `turn_id`。
  - 同 `session_id` + 同 `turn_id` + 同内容（含 `uncertain` 标记）重复请求时返回缓存结果，**写入次数与大脑调用次数均不增加**。
  - 同 `turn_id` + 不同内容返回 `409 Conflict`（或 `ValueError`），拒绝覆盖。
  - 明确记录并测试会话级归属转移（例如本地控制后继续允许本地快路径，移交云端连续对话后防重复抢控或明确隔离）。

### P0-5：全仓隐私扫描、`.env` 一致性与 GitHub Actions CI
- **来源**：`cbd48b7` 独立只读审计。
- **根因**：原私有检查器仅覆盖最初 14 个文件；裸跑 Python 不自动读取 `.env`，与 Docker Compose 行为不一致；Docker 未实际构建验证；缺少自动 CI。
- **涉及文件**：`tools/check_privacy.py`（新增）、`.github/workflows/ci.yml`（新增）、`homevoice/gateway_server.py`、`Dockerfile`、`docker-compose.yml`、`.gitignore`。
- **验收标准**：
  - 隐私扫描脚本动态遍历仓库全部 tracked 文件，加入 CI 与本地校验入口（零命中才通过）。
  - 统一 `.env` 加载行为（标准库轻量解析，不覆写已有环境变量），确保裸跑 Python 与 `docker compose` 配置行为一致。
  - 实测通过 `docker build` 与容器内 `/health` 冒烟（无 Docker 环境时在 PR 中如实标注未测）。
  - CI 每次 push/PR 自动运行 `python -X utf8 -m unittest discover -s tests -v` 与 `check_privacy.py`。

---

## 2. P1 — 多载体与「纯智能助手」核心体验（v0.3–v0.5）

| 编号 | 模块 | 核心内容与验收目标 |
|---|---|---|
| **P1-1** | OpenAI 兼容入口 & 多轮会话 | 新增 `POST /v1/chat/completions` 与内存/可选 SQLite 多轮上下文管理；支持 `open-xiaoai-bridge`、`xiaozhi-esp32`、HA `Extended OpenAI Conversation` 零代码接入 |
| **P1-2** | 内置免刷机小爱桥接 `bridges/xiaoai/` | 在主仓独立子目录内置免刷机小爱适配服务（调用社区库对接小米云端）；独立 Compose profile、`env` 隔离凭据、明确标注轮询延迟（~2–3s）与接口变动风险 |
| **P1-3** | 通用 Android Hub APK（Lite + Hub 双模式） | 迁移脱敏后的通用安卓客户端：桌面时钟 UI、按键说话 + 离线自定义唤醒词、电池温度与防鼓包告警；支持 **Lite 零服务器直连 API** 与 **Hub 连接网关** 一键切换 |
| **P1-4** | 独立「App 语音直达插件」 | 面向无锁屏客厅旧手机，支持唤醒拉起**豆包 / Gemini / ChatGPT** 官方 App 免费通话；Intent/Shortcut 优先 + JSON 规则驱动的可选无障碍点击兜底；严格隔离 HA 权限（`ha_permissions: "none"`） |
| **P1-5** | 无 HA 纯助手技能与记忆 | 内置闹钟/倒计时/提醒、天气/新闻简报、家庭备忘录、可控本地长期家庭记忆（可见/可改/可清空）与 MCP 通用技能接入 |
| **P1-6** | 本地音频管线 & 真全双工实时语音 | 可选挂载本地 Paraformer/SenseVoice + VAD + 句首防吞字保护；补全 `DoubaoRealtimeBrain` 与 `GeminiLiveBrain` 真并发收发、打断（barge-in）与播放缓冲；校准阈值而非硬编码 |
| **P1-7** | 通用 HA 设备发现与别名工具 | 通过 HA 官方 REST/WebSocket 只读 API 生成/更新白名单候选别名配置，绝不使用 `docker exec` 直读内部 `.storage` |

---

## 3. P2 — 多房间协同与公开发布打磨（v1.0）

| 编号 | 模块 | 目标 |
|---|---|---|
| **P2-1** | 多房间/多终端协同 | 旧安卓手机 + 小爱音箱共享统一身份、记忆、提醒与就近响应仲裁 |
| **P2-2** | 硬件红外/蓝牙可选扩展 | 梳理旧手机自带红外与外置 ESP32 红外/BLE 桥接文档与通用配置模板 |
| **P2-3** | 实测对比与公开发布素材 | 录制 60 秒一镜到底演示视频/GIF（旧手机 + 小爱 + 豆包 + 零信任拦截），完成公开仓库泄密复审与 Release Tag |

---

## 4. 并行协作与防冲突分工建议

若多名开发者或 AI Agent 并行推进，建议严格按以下无文件重叠的子片开分支提 PR：

| 轨道 | 负责任务 | 独占修改范围 | 依赖关系 |
|---|---|---|---|
| **Track A（安全主控）** | P0-1、P0-2、P0-4 | `homevoice/jarvis.py`、`homevoice/parser.py`、`homevoice/security.py`、`homevoice/brains/mock_brain.py`、对应 `tests/` | 最先合并 |
| **Track B（执行器与工程）** | P0-3、P0-5 | `homevoice/executors.py`、`tools/check_privacy.py`、`.github/workflows/ci.yml`、`Dockerfile`、`docker-compose.yml`、`.env` 加载工具 | 与 Track A 协同合入 `gateway_server.py` |
| **Track C（音箱与协议）** | P1-1、P1-2、P1-6 | `bridges/xiaoai/`、`homevoice/brains/doubao_realtime.py`、`homevoice/brains/gemini_live.py`、`homevoice/openai_endpoint.py` | 依赖 Track A P0 合入 |
| **Track D（手机端与插件）** | P1-3、P1-4、P1-5 | `android-hub/`、`plugins/app-voice-launcher/`、`homevoice/skills/` | 可独立先做架构与骨架，联调依赖 P0 |

### 统一 PR 验收清单

- [ ] `python -X utf8 -m unittest discover -s tests -v` 全部通过（含新增回归用例）。
- [ ] 全仓隐私/泄密扫描 0 命中。
- [ ] 未破坏 `PRODUCT_SPEC.md` 第 6 节的 6 条零信任不变量。
- [ ] 若新增第三方库、模型说明或插件规则，已同步更新 `docs/RIGHTS.md`。
- [ ] 文档仅记录已实际验证的结论，未测部分显式标注 `未测` / `骨架` / `路线图`。
