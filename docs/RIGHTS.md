# 许可与来源清单

本仓库已采用 **MIT License** 开源许可，完整文本见根目录 [`LICENSE`](../LICENSE)（`Copyright (c) 2026 HomeVoice Contributors`）。

## 当前仓库内容

| 内容 | 来源与依赖 | 许可与分发说明 |
|---|---|---|
| `homevoice/*.py` | 本仓库编写：离线模拟、零信任策略与审计链、执行器、快慢双脑编排、HTTP 网关与 Web 控制台、MCP stdio 桥接 | MIT；运行时仅使用 Python 标准库 |
| `homevoice/brains/*.py` | 本仓库编写：`VoiceBrain` 插件接口、Mock 大脑、OpenAI 兼容适配器、豆包实时二进制协议编解码骨架、Gemini Live 协议骨架 | MIT；核心仅使用标准库，实时 WebSocket 连接按需使用可选依赖 `websockets` |
| `examples/*.json` | 虚构设备和房间配置，无真实网络地址或凭据 | MIT |
| `tests/*.py` | 配套单元测试和人工构造的中文测试句 | MIT；仅使用 `unittest`，零网络 |
| `Dockerfile` / `docker-compose.yml` / `.env.example` / `pyproject.toml` | 本仓库编写，仅含安全占位配置 | MIT |
| `docs/*.md` / `README.md` | 本仓库编写（简体中文为主，含英文摘要） | MIT |

## 后续规划中的可选外部依赖边界

以下组件在后续路线图中以**可选扩展**形式接入，**不会**在未核验许可前直接打包进本仓库：

| 规划模块 | 预期外部依赖 | 合规与隔离约束 |
|---|---|---|
| `bridges/xiaoai/`（免刷机小爱桥接） | 社区开源的小米云端对话桥接库（如 MiGPT / xiaogpt 同类依赖） | 独立子目录与可选 Compose profile，明确记录依赖版本、上游许可与接口变动风险；小米账号凭据仅经 `.env` 注入 |
| 实时全双工语音连接 | `websockets` | 声明在 `pyproject.toml` `[project.optional-dependencies].realtime` 中，按需安装 |
| 本地语音前端（ASR / VAD） | `onnxruntime`、`numpy`、Paraformer / SenseVoice / Silero 模型权重 | 仅提供下载说明与校验值，不在 Git 仓库中分发模型权重 |
| App 语音直达插件（豆包 / Gemini / ChatGPT） | 仅包含用户本地已安装官方 App 的包名、Intent / Shortcut 与社区维护的 JSON 规则 | 不分发第三方 App 安装包、不逆向破解接口、不包含 HA 控制权限 |

## 分发前核查要求

- 严禁提交真实凭据、API Token、小米账号 Cookie、家庭内网地址、个人路径、录音或私有审计日志。
- 新增任何第三方库或资源文件前，必须同步更新本表并记录版本、来源、许可证与署名要求。
