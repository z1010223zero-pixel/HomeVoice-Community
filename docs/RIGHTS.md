# 许可与来源清单

本仓库已采用 **MIT License** 开源许可，完整文本见根目录 [`LICENSE`](../LICENSE)（`Copyright (c) 2026 HomeVoice Contributors`）。

## 当前仓库内容

| 内容 | 来源与依赖 | 许可与分发说明 |
|---|---|---|
| `homevoice/*.py`、`homevoice/gadget_hub/*.py` | 本仓库编写：离线模拟、零信任策略与审计链、严格回读执行器、快慢双脑编排、HTTP 网关、RFC 6455 WS Gadget Hub、`xiaozhi` 与 `open-xiaoai` 适配、多房间推送仲裁、设备侧工具调用、OpenAI 兼容入口、告警发送器、`.env` 加载、MCP stdio 桥接 | MIT；运行时仅使用 Python 标准库 |
| `homevoice/brains/*.py` | 本仓库编写：`VoiceBrain` 插件接口、Mock 大脑、OpenAI 兼容适配器、豆包实时/Gemini Live 真并发全双工适配器 | MIT；核心仅使用标准库，实时 WebSocket 连接按需使用可选依赖 `websockets` |
| `clients/linux-gadget/*`、`clients/android-gadget/*` | 本仓库编写：Linux 参考 Gadget 客户端、原生 Kotlin API 26+ 旧安卓 Kiosk 客户端源码 | MIT；无模型权重或闭源二进制 |
| `bridges/xiaoai/*` | 本仓库编写：可选免刷机小爱半双工云桥（默认关闭，独立 Compose profile） | MIT；可选外部依赖见下表 `miservice==3.0.1` |
| `tools/*.py`（`check_privacy.py`、`eval_benchmark.py`、`ha_discover.py`） | 本仓库编写：全仓隐私扫描、134 条中文基准评测、HA 官方只读发现工具 | MIT；仅使用标准库 |
| `examples/*.json` | 虚构设备和房间配置，无真实网络地址或凭据 | MIT |
| `tests/*.py`、`tests/fixtures/*.json`、`tools/*.py` | 配套单元测试、人工构造中文测试句与评测/隐私扫描工具 | MIT；零网络 |
| `Dockerfile` / `docker-compose.yml` / `.env.example` / `pyproject.toml` | 本仓库编写，仅含安全占位配置 | MIT |
| `README.md` / `docs/*.md`（含 `GADGET_PROTOCOL.md`、`DEVICE_COMPATIBILITY_MATRIX.md`、`GPT_TRACK_ROADMAP.md`） | 本仓库编写（简体中文为主，含英文摘要） | MIT |

## 后续规划中的可选外部依赖与生态边界

以下组件在后续路线图中以**可选扩展或协议适配**形式接入，**不会**在未核验许可前直接打包进本仓库：

| 规划模块 | 预期外部依赖 / 协议 | 合规与隔离约束 |
|---|---|---|
| `open-xiaoai` 流式旧小爱适配（已实现） | 仅适配开放流式 WebSocket 协议（`homevoice/gadget_hub/open_xiaoai_adapter.py`） | 纯标准库实现，不打包第三方固件镜像或私有二进制 |
| `bridges/xiaoai/requirements.txt`（可选免刷机小爱桥接） | `miservice==3.0.1`（MIT，上游 `https://github.com/Yonsm/MiService`，已锁定 SHA-256：`54d038808248fa0a5c1a1ec0140e2540605ef948283eb5e08fcdcf6724d27be`） | 独立子目录与可选 Compose profile，默认关闭，披露 `~2–3s` 轮询延迟与上游风险；凭据仅经独立 `.env` 注入 |
| `clients/android-gadget/build.gradle.kts` | `com.squareup.okhttp3:okhttp:4.12.0`（Apache-2.0）；测试依赖 `junit:junit:4.13.2`（EPL-1.0）、`org.json:json:20240303`（JSON License） | 由 Gradle 在构建时从 Maven Central 拉取，不在 Git 仓库提交 APK 或 JAR |
| `xiaozhi` 硬件协议兼容适配（M3） | 开源 `xiaozhi` WebSocket / Opus / Device-MCP 协议规范 | 网关层协议兼容，不直接搬运或分发外部固件仓库代码 |
| 实时全双工语音连接（M1） | `websockets` | 声明在 `pyproject.toml` `[project.optional-dependencies].realtime` 中，按需安装 |
| 端侧音频 / 离线唤醒 / 编解码（M1/M2） | 按需外部引入 `sherpa-onnx`、`libopus`、`onnxruntime`、`numpy` 及公开开源 KWS/VAD/ASR 模型权重 | 仅提供依赖声明、下载说明与校验值，不在 Git 仓库中分发闭源二进制或模型权重 |

## 合规红线与分发前核查要求

- **禁止逆向与绕过**：本仓库**不逆向破解任何第三方商业消费端 App（如豆包等）的私有协议**，也不分发第三方 App 安装包、绕过官方鉴权或引入脆弱的 UI 无障碍点击自动化。
- **严禁泄密**：严禁提交真实凭据、API Token、小米账号 Cookie、家庭内网地址、作者私人设备型号、个人路径、录音或私有审计日志。
- **变更登记**：新增任何第三方库、协议实现或资源文件前，必须同步更新本表并记录版本、来源、许可证与署名要求。
