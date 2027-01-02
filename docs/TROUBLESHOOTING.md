# 故障排查

先在仓库根目录运行 `python -X utf8 tools/doctor.py`。若真实设备可能已收到指令，先查设备状态和受限审计记录，暂停自动重试。复现时使用[本机模拟网关](../README.md#本机演示)，不要公开令牌、确认码、录音或完整日志。

## 网关无法启动或连接

### 预检提示 TLS 未启用，或 WSS 证书校验失败

- `tls` 显示 `disabled (HTTP/WS only...)` 表示网关未启用原生 TLS。本机回环演示允许该警告。局域网直连请同时设置 `HOMEVOICE_TLS_CERT` 和 `HOMEVOICE_TLS_KEY`，确认进程能读取匹配的证书和私钥，重启后再预检。终端使用 `wss://` 连接 `/v1/gadget/ws`。
- 预检通过只说明服务端能加载证书。客户端仍需信任证书链，访问地址应匹配证书中的主机名。检查有效期和设备时间。
- **Android Hub 使用内网自签证书**时，在可信服务器上运行 `openssl x509 -in cert.pem -noout -fingerprint -sha256`，将文件名换成实际提供给终端的叶证书。通过可信渠道核对并填写 64 位十六进制指纹，可保留冒号。固定指纹后，Hub 以该证书摘要验证对端。换证后重新核验，遇到意外变化先停止连接。使用系统信任的证书时留空。Linux 客户端和小爱云桥没有这个指纹输入项，需使用其运行环境信任的证书。

### 切换到 homeassistant 后拒绝启动

检查 `HOMEVOICE_CONFIG` 指向的私有配置及容器挂载。示例中的 `policy.allow_inline_demo_confirm` 为 true，真实执行器会拒绝启动。设为 JSON 布尔值 `false`，关闭匿名演示，设置独立的 `HOMEVOICE_API_TOKEN`。先在 mock 下验证独立通知和确认流程，再按[安全指南](../SECURITY.md)接入 HA。

## 请求被拒绝

| 现象 | 检查与处理 |
| --- | --- |
| `401 unauthorized` | 在 HTTPS 请求或 WSS 握手中发送 `Authorization: Bearer <网关令牌>`。核对客户端的 `GADGET_TOKEN` 与目标网关的 `HOMEVOICE_API_TOKEN`，检查代理是否转发该请求头。勿使用 HA 令牌或把密钥放入 URL。 |
| `400 text must be a non-empty string` | `POST /v1/chat` 需要 JSON 对象，例如 `{"text":"客厅灯亮着吗"}`。缺少 text、传入 null、数字或纯空白都会被拒绝。语音识别无结果时跳过提交。 |
| `409 turn_id_conflict` | 同一 `session_id` 下的 `turn_id` 已用于不同的 `actor`、文本或 `uncertain` 值。核对客户端是否共用了默认会话。重试同一次请求时保持这些值不变。只有新的用户指令才分配新 turn_id，以免重复执行。 |

## 打断后仍有声音或下一轮无声

- [Android Hub](../clients/android-gadget/README.md) 点「打断」会立即清空本地播放队列。若下一轮无声，检查网关是否返回了同一 `session_id` 和 `turn_id` 的 `tts_stop`，并在新音频前发送 `avatar_state` 的 `speaking` 状态。已待机时点「开始说话」重新开轮。
- [Linux 终端](../clients/linux-gadget/README.md) 输入 `stop` 后，已缓冲的声音可能持续到收到 `tts_stop`。检查网关是否响应 `barge_in`。要关闭采音，输入 `end`，等停止事件到达后再输入 `wake`。

## Tier-2 确认失败

**`503 alert_delivery_failed`** 表示关闭演示内联确认后，独立通知未送达。网关立即取消待确认动作并阻止执行。`/v1/action` 直接返回 HTTP 503。`/v1/chat` 可能返回 HTTP 200，还要检查 `action_result` 或 `tool_results` 中的错误。核对 Webhook 地址、凭据或 Telegram 配置及接收端可达性。先用 mock 验证通知能送达，再重新发起需要确认的请求。不要开启演示确认来绕过故障。

**确认码正确仍被拒绝**时，查看 `POST /v1/confirm/{confirm_id}` 返回的 `reason`。`confirm_action` 默认对同一确认单累计错误码次数。前四次返回 `code_mismatch`，第五次返回 `max_attempts_exceeded` 并删除该确认单。此后即使输入原正确码也会得到 `not_found_or_expired`。停止重试，核对通知来源和动作，仍需执行时重新申请，使用新确认单与对应的新码。

## 设备没有按预期响应

- **红外返回 `verification=unverifiable`**。先看 `dispatched`。为 true 只说明发送服务已接受 `send_command`，无法确认电器状态。为 false 时连送达也未确认。检查发射器位置、指令映射和电器实际状态，尤其不要连续重发电源切换指令。
- **HA 返回 `verification=mismatch`**。网关读取了状态，但与目标不符。先在 HA 开发者工具的“状态”中核对实体 ID、开关状态及目标属性，等待设备同步后再只读查询。若为 `readback_failed`，检查 HA 连接、读取权限和响应时间。写入后的状态查询超时为 0.5 秒。两种情况都不能据此认定写入失败并自动重发。
- **小爱回复慢或没有播报**。[实验云桥](../bridges/xiaoai/README.md)每轮正常轮询后等待 2.5 秒，另需云端、模型和播放时间。核对设备 ID、专用前缀和时钟。只处理启动后产生、距当前不足 15 秒的最新匹配问题，重复记录和失败请求不会重播。连续异常后分别等待 5 秒、10 秒，第三次异常退出。检查独立桥接配置和服务商访问状态后再启动。仅连接禁用实体写入的独立模拟网关。
