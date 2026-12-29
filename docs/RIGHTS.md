# 许可与来源清单

本地评估与公开预览草案，**尚未正式授予开源许可**。拟采用 MIT，需权利人确认授权范围与署名后再添加正式 `LICENSE` 文件。不得把这项建议视为已经授权。

| 内容 | 来源与依赖 |
|---|---|
| `homevoice/*.py` | 本仓库编写：离线模拟、零信任策略与审计链、执行器、快慢双脑编排、HTTP 网关与 Web 控制台、MCP stdio 桥接。运行时仅使用 Python 标准库 |
| `homevoice/brains/*.py` | 本仓库编写：`VoiceBrain` 插件接口、Mock 大脑、OpenAI 兼容适配器（豆包方舟/DeepSeek/Qwen/OpenAI/Ollama）、豆包实时二进制协议编解码骨架、Gemini Live 协议骨架。仅使用标准库；实时 WebSocket 连接按需使用可选依赖 `websockets` |
| `examples/*.json` | 虚构设备和房间，无网络地址或真实凭据 |
| `tests/*.py` | 配套单元测试和人工构造的中文句子，使用 `unittest`（零网络） |
| `Dockerfile` / `docker-compose.yml` / `.env.example` / `pyproject.toml` | 本仓库编写，仅含安全占位配置 |
| `docs/*.md` / `README.md` | 本仓库编写 |

不分发 Python 解释器、外部库、模型权重、语音样本、设备驱动或第三方服务私有代码。添加任何强制依赖或资源文件前，须记录版本、来源、授权、署名与分发条件。发布前重新检查全部提交、作者信息、示例和构建产物。
