# HomeVoice Community

**用闲置 Android 手机接入实时语音，或通过自托管网关把中文指令交给 Home Assistant。**

[版本 0.2.0](CHANGELOG.md) · [Python ≥ 3.10](pyproject.toml) · [MIT](LICENSE) · [安全指南](SECURITY.md) · [故障排查](docs/TROUBLESHOOTING.md) · [发布与回滚](docs/RELEASE.md)

| 想做什么 | 从哪里开始 | 需要准备 |
| --- | --- | --- |
| 和实时语音模型对话 | [Android 独立模式](clients/android-gadget/README.md) | Android 8+、本人授权的 Gemini Live 或 OpenAI Realtime 凭据 |
| 体验中文路由和安全策略 | [本机演示](#本机演示) | Python，无需模型密钥或家居设备 |
| 让多个终端共用网关 | [Gadget 协议](docs/GADGET_PROTOCOL.md) · [Linux 客户端](clients/linux-gadget/README.md) | WSS、受控网络和网关令牌 |
| 接入已有音箱 | [小爱桥接说明](bridges/xiaoai/README.md) | 已支持的外部桥接环境，购买设备前请核对兼容性 |

独立模式直接将语音发给所选服务商，可能产生费用。网关模式在服务端管理设备白名单和执行策略。两种模式都不需要把 HA 管理凭据交给手机。

## 本机演示

从干净源码目录运行，保留默认模拟配置。已有私有配置时，请在另一个干净目录试用。

```sh
python -X utf8 -m homevoice "打开客厅灯"
python -X utf8 tools/doctor.py
python -X utf8 -m homevoice.gateway_server --brain mock --executor mock
```

第一条应返回 `route=control` 和模拟回读 `on`。预检会提示本机 HTTP 未启用 TLS。
启动后打开 [控制台](http://127.0.0.1:18780/) 或 [健康检查](http://127.0.0.1:18780/health)，
确认 `executor` 和 `brain` 都是 `mock`，`audit_valid` 为真。按 Ctrl+C 停止。

也可使用 Docker Compose v2.24+。首次运行无需创建 .env，宿主机仅发布回环端口。

```sh
docker compose up --build -d --wait
docker compose ps
docker compose down
```

若端口已被占用，请先停止另一种启动方式。Compose 会保留审计数据卷。
不要在共享主机或不可信容器网络中启用免认证演示。

## 接入家庭设备前

1. 复制 [.env.example](.env.example) 到本地 .env。把 [示例策略](examples/jarvis.example.json) 另存为私有文件，使用 HOMEVOICE_CONFIG 指向它。容器需额外挂载该文件。
2. 先保留 mock，核实每个实体、房间、别名及读写权限。把 `allow_inline_demo_confirm` 设为 false，单独配置确认通知，验证无授权请求与过期确认会被拒绝。
3. 设置独立 HOMEVOICE_API_TOKEN、TLS 和受限网络访问，关闭免认证演示。仅在网关配置 HA_URL、HA_TOKEN。按 [安全指南](SECURITY.md) 测试后再切换 HOMEVOICE_EXECUTOR。
4. 真实执行以回读为准。红外发送只能证明已发出指令，不能据此声称设备状态已改变。

内置的 [MCP 入口](homevoice/mcp_bridge.py) 可用 `python -X utf8 -m homevoice.mcp_bridge` 启动。
接入云模型前请核对 [模型配置](docs/BRAINS_DOUBAO.md) 和服务商的数据处理条款。

网关支持 HTTPS/WSS、主动推送与实时语音桥接。音箱适配入口包括 `/v1/xiaozhi/ws` 和 `/v1/open-xiaoai/ws`。容器内可运行 `python tools/doctor.py` 检查配置。

## 验证范围

- [Android 云端回归](clients/android-gadget/CLOUD_QA.md) 记录了 Gemini Live 的双轮中文对话和播放数据校验。采用合成输入及测试中继，未测远场拾音、实体扬声器、声学打断或全天候保活。
- [中文基准](tests/fixtures/cn_voice_benchmark.json) 评估文本路由、写入和重复提交。它不衡量语音识别准确率。
- [兼容性矩阵](docs/DEVICE_COMPATIBILITY_MATRIX.md) 记录硬件验证要求。实际 HA、音箱和不同厂商系统需各自验收。调试 APK 仅用于开发测试。

## 开发与文档

- **外部工作流推送示例**：[examples/webhook_push/](examples/webhook_push/README.md)（Coze / Dify / n8n / cron 调用 `POST /v1/devices/<id>/push` 最小客户端）
- **设计提案**：[push_id 网关侧幂等 RFC](docs/PUSH_IDEMPOTENCY_RFC.md)（未合入核心网关前的调用侧去重说明）
- **核心文档**：[贡献流程](CONTRIBUTING.md) · [架构](docs/ARCHITECTURE.md) · [产品规格](docs/PRODUCT_SPEC.md) · [兼容性矩阵](docs/DEVICE_COMPATIBILITY_MATRIX.md) · [故障排查](docs/TROUBLESHOOTING.md) · [路线图](docs/BACKLOG_AND_ROADMAP.md) · [第三方权利](docs/RIGHTS.md)

## 架构与验证摘要

```text
[Android Kiosk / Linux Gadget / XiaoAI Bridge]
        │  WSS / Standalone Realtime API
        ▼
[HomeVoice Gateway (Bearer Auth · Tier-2 Confirm · DND/Push)]
        │  Official HTTPS /api/states + readback verify
        ▼
[Home Assistant (or offline mock executor)]
```

- **离线路由基准**：`134/134` 中文用例通过（高频口令 `66/66`、否定误执行 `0`、疑问写入 `0`、同 ID 重投重复执行 `0`）。
- **隐私红线**：`tools/check_privacy.py` 强制 `0 findings`；Android `Snapshot.kt` 自动剥离 JPEG EXIF/注释元数据并限制 `180,000` 字节上限。

## English

HomeVoice pairs an Android voice client with an optional self-hosted gateway for Chinese home automation. Try the offline simulator above with Python 3.10+ or use the Android client with your own provider credentials. The default gateway simulates device changes. Review the security guide before connecting real devices.
