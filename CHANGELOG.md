# 更新记录

## Unreleased

- 新增全仓本地 Markdown 链接完整性校验与多房间并发离线 E2E 回归矩阵（同 `turn_id` 并发去重、DND 紧急覆盖与 `403` 越权拦截、错误确认码拒写及鉴权失败零回显）。

- Android Hub 拒绝含控制字符或嵌套过深的消息，打断后迟到的说话状态不再阻塞停止事件。音频关闭与清空队列同步，快照拒绝长度异常的帧头和仅含重启标记的扫描。
- Doctor 拒绝重复的 .env 变量。Doctor 和 HA 发现工具校验 IPv6 与 Punycode 地址，发现工具拒绝重复 JSON 字段和无效 UTF-8。

- 同一模拟会话串行处理并发请求，重复轮次等待原结果。OpenAI 兼容入口拒绝无效角色和格式错误的工具调用，避免异常消息重放旧指令。
- MCP 限制请求大小（64 KiB）和嵌套深度（64 层），跳过异常帧后继续处理，通知不触发工具。Webhook 示例加强地址和请求头校验，命令行报错不回显参数。

- Android 单帧拍摄按当前 Hub 会话就绪状态授权，拒绝空扫描 JPEG，停止后忽略迟到卡片，重复启动请求不再误停活跃会话。
- 离线基准在评分前拒绝重复字段、非有限数和不可读夹具。发布校验兼容 Python 3.10 的 tomli，并严格匹配版本和变更记录标题。

`v0.2.1` 候选加固（保持源码发布元数据为 `0.2.0`，待统一切换版本标签）：

- 小爱音箱桥接与 Linux 终端加强网关地址、凭据和 JSON 校验，丢弃过期回复及不匹配的停止事件。Linux 终端在重连时检查标准输入是否已关闭，空行不再触发退出。

- `homevoice/executors.py`：模拟执行器校验实体 ID；两个执行器均拒绝锁域写入、参数类型错误及冲突的实体或服务字段。HA 响应中的 `NaN` 和 `Infinity` 按无效 JSON 处理。
- `homevoice/config.py`：模拟器配置 JSON 嵌套过深时抛出命令行可处理的 `ValueError`。

- `homevoice/mcp_bridge.py`：拒绝非法 JSON-RPC `id` 类型（`bool`/`dict`/`list`/`float`）与非字符串/空白 `method`（`-32600`）；忽略无 `id` 或 `id: null` 的 `tools/call` 通知以防状态副作用；校验 `tools/call` 的 `params`/`name`/`arguments` 结构（`-32602`）；未知方法不再回显原始 `method` 字符串（防止敏感信息泄漏）。
- `homevoice/openai_endpoint.py`：`build_models_response` 过滤非字符串与空白 provider 名称并去重。
- `homevoice/router.py`：`Session.turn` 拒绝非字符串与纯空白 `key`/`text`。
- `tools/doctor.py`：拒绝带内嵌凭据或控制字符的 webhook URL（不回显密钥），并检出半配置的 Telegram 告警变量（即使在 `mock` 模式下）。
- `tools/ha_discover.py`：拒绝 `origin`/`credential` 中的控制字符/CRLF、URL 内嵌密码及非法端口（`:0`、越界），并先 `strip()` 再按大小写不敏感过滤反射名称/实体。
- `clients/android-gadget`：修复 `Audio.kt` 并发 flush/close 队列入队竞态与 `Protocol.kt` 过期 `speaking` 状态误恢复播放（`#28`）；补齐 2 组 100 步双工状态机测试与客户端文档。
- `homevoice/executors.py`：修复 `MockHomeExecutor` 重复 `turn_on` 误反转开关及显式 `turn_off` 状态（`#27`）；补齐域名参数校验与 `ha_discover` 反射凭据脱敏（`#24`）。
- 客户端与桥接：加固 `VoiceService` 生命周期与 CLI 校验脱敏（`#26`）、JPEG 元数据剥离、Kiosk 滞回、429 流关闭与断开清理（`#25`），以及基准脚本严格校验与 Python 3.10 兼容性（`#21`、`#23`）。
- 新增 `tests/test_router_mcp_and_openai_edge_matrix.py` 覆盖上述路由、MCP 桥接、OpenAI 适配器与配置校验边界。

## 0.2.0

首次使用正式版本标签交付社区版。范围为网关、客户端源码和开发工具。

- 提供中文离线模拟、网关控制台、MCP、Gadget WebSocket 接口和可选模型适配器。
- 加入设备白名单、分级确认、审计链、幂等重投及 HA 回读。区分已下发、已核验、回读失败、状态不符与无法核验。
- 提供 Android 和 Linux 终端、小爱桥接及 HA 发现工具。修复 Gemini Live 二进制 JSON 握手和音频事件处理。
- 增加安装包、容器及版本一致性检查。容器默认仅发布宿主机回环端口，使用非 root 用户、只读根文件系统和独立审计卷。
- Android 版本号为 0.2.0，内部版本码 2。调试包不提供生产签名或跨构建原位升级保证。

限制见 [测试范围](README.md#验证范围)。使用旧配置时请逐项对照 [.env.example](.env.example)，不要覆盖本地令牌或审计数据。
