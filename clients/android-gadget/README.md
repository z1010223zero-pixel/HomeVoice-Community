# HomeVoice Android Gadget · M2

独立 Gradle 项目。使用 JDK 17、Gradle 8.13、Android SDK 35 和 Build Tools 35。
在本目录运行 `gradle assembleDebug testDebugUnitTest testReleaseUnitTest`。
调试包在 `build/outputs/apk/debug/`。最低 API 26，目标 API 35。不要提交安装包、密钥或本地 SDK 路径。

## 使用

- 点「选择模式并连接」。Standalone 可选 OpenAI Realtime 或 Gemini Live（模型名可改）。
  填本人有权使用的服务凭据，授权麦克风。服务可能按量计费。凭据仅保留在会话内存，
  不打包共享密钥。切换服务会清空输入并替换连接。无需自建服务。
- Hub 使用 `wss://gateway.example/v1/gadget/ws`。连接本仓库网关时，设备令牌填网关配置的
  `HOMEVOICE_API_TOKEN`，请勿填写 HA 凭据。首次生成的随机安装标识不能代替鉴权。
  内网自签证书的指纹核对方法见[故障排查](../../docs/TROUBLESHOOTING.md)。
  协议 v0.1 的 PCM16 单声道 16kHz，每包 20ms。上行前缀 1，下行前缀 2。
  需 welcome 确认 pcm_s16le。网关提供 TTS 音频、DND 状态及授权的 urgent_sources。
  确认卡须有 card_id、confirm_id、actions、ttl_s。仅显式点击和输入一次性码后发布尔决策。
  网关仍须独立校验授权和有效期。未验收前只接模拟网关。
- 连接成功即开始采音，点「打断」停止本地播放，「开始说话」重新开轮。
  Hub 打断后会忽略旧的 `speaking`，直到收到本轮 `tts_stop` 或重新开轮。
  上行开启时，唤醒、成功入队的回复音频或 OpenAI 语音开始事件会重置 60 秒待机计时。
  仅发送麦克风帧不会续时。待机时默认释放录音器。
  点「结束」或通知操作释放会话。连接失败后按提示等待 1–30 秒再手动重连，不自动重投。
  如需本地免手唤醒，构建时在 Extensions.detector 注册按采样率和预算创建的
  WakeDetector。待机帧只交给本地插件。未附带模型、关键词包或第三方原生库。
- 「资源与启动」可关眨眼、禁用视觉、限制唤醒算力。低 RAM、手动低功耗档或电池温度达到
  42°C 时限制三项功能。降至 41°C 后解除温度限制，保留原设置。唤醒档位重连生效。
  只有主动启用、重新连接 Hub、授予权限且手动确认后才拍单张 JPEG。无静默摄像或图库写入。
  高温提示阈值 42°C，插电满电也提示。仅提醒，不控制充电，不保证电池安全。
- 重启选项仅发恢复通知，不会从后台静默启动麦克风或自动填写凭据。需允许通知、点击并重连。
  「诊断」可复制脱敏摘要。进程均值不等于空闲 CPU，未做的实测保留待测标记。

## 验证边界

JVM 测试覆盖协议、状态、卡片、DND、预算和告警。APK 编译不证明线上服务、厂商 ROM
保活、实际采音、硬件 AEC、打断、相机和充电长测通过。按设备矩阵独立记录八项实测。

运行依赖为 Maven Central 的 com.squareup.okhttp3:okhttp:4.12.0（Apache-2.0）。
仅测试使用 junit:junit:4.13.2（EPL-1.0）及 org.json:json:20240303（JSON License）。
服务接口参考 [OpenAI](https://developers.openai.com/api/docs/guides/realtime-websocket)、
[Gemini](https://ai.google.dev/api/live) 和 [Android 前台服务](https://developer.android.com/develop/background-work/services/fgs/service-types)。
