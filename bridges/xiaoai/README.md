# 旧小爱半双工云桥 · 可选实验扩展

独立 Compose profile，默认关闭。只使用 [MiService 3.0.1](https://pypi.org/project/miservice/3.0.1/)
的公开 Python 接口 get_latest_ask 与 text_to_speech，MIT，[上游](https://github.com/Yonsm/MiService)。
不安装音箱固件。此扩展不是 open-xiaoai 的刷机流式通道，不支持打断。
云端轮询通常有 **~2–3 秒** 延迟，另加模型与播放时间。该路径依赖非官方公开接口，
存在上游变动、账号风控与设备不兼容风险。未通过真实账号和音箱验收。

## 显式启用

1. 在本目录将 .env.example 复制为 .env，按字面填写，每行一个值，不加引号。
   只接受该文件。不接受命令行凭据，不提供 Cookie 导入或 OTP 自动化。
   限制文件权限，确保容器非特权用户能只读访问。不要使用仓库根目录的环境文件。
2. 填写本人有权使用的账号、目标设备 ID、专用前缀和可信 HTTPS 网关源地址。
   仅接入**禁用实体写入的独立模拟网关**，使用该网关单独的 API 令牌。
   不提供 HA 凭据，不连接家庭生产服务。专用前缀不是说话人认证。
3. 在本目录运行 `docker compose --profile xiaoai-cloud up --build speaker`。
   Compose 将 .env 作为只读 secret 挂载，不复制进镜像。按 Ctrl+C 结束。
   无 Docker 时可在独立环境用 `python -m pip install --only-binary=:all: --require-hashes -r requirements.txt`，
   再运行 `python bridge.py --enable-cloud`。直接运行不带开关的脚本不会访问云端。

设备对话记录经社区 SDK 读取，只取启动后、15 秒内、带前缀的最新问题。
转发给 /v1/chat 时包含会话标识与请求摘要。重复请求、过期队列、失败重投均不播报。
TTS 将回复提交给云服务，避免输入隐私内容。对话原文、凭据及设备标识不写日志。
依赖 SDK 返回毫秒时间戳、非空 request_id 与 question，缺字段会跳过。
连续三次异常后退出，不自动反复登录。

## 只读发现工具与测试

从仓库根目录运行 `python -m unittest discover -s bridges/xiaoai -v`。
发现工具与音箱进程完全独立，不需要安装 MiService。仅对授权的测试 HA 实例使用，
在单独进程设置 HA_URL（HTTPS 源地址）和 HA_TOKEN，运行
`python tools/ha_discover.py --output draft.json`，输出位置应选仓库外的新私有文件。
只请求一次 GET /api/states，不跟随重定向。仅提取灯、开关、空调和遥控器的实体 ID 与显示名。
不读取内部配置，不推断房间，不写回 HA。所有读写允许列表为空，
未配置真实大脑，设备名等敏感资料请在本地人工核对，切勿上传。
