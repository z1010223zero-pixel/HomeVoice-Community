# HomeVoice Community · 中文家居口令离线实验

本地开发预览，尚未发布。用 Python 3.10+ 在仓库根目录运行，无需安装依赖、申请账号或连接设备。只接受文本，所有写入和回读都在内存中。没有录音、真实家居接入或云端推理。

```sh
python -X utf8 -m homevoice
python -X utf8 -m homevoice 打开客厅灯 关灯 别开灯 打开台灯
python -X utf8 -m homevoice --uncertain 开灯
python -X utf8 -m homevoice --config examples/alternate.json 打开走廊灯
python -X utf8 -m unittest discover -v
```

## 读懂默认演示

| 顺序 | 口令 | route | 累计模拟写入 |
|---|---|---|---|
| 1–2 | 打开客厅灯、关灯 | control，readback 依次为 on 和 off | 1、2 |
| 3 | 别开灯 | reject | 2 |
| 4 | 打开台灯 | clarify，两间房共用别名 | 2 |
| 5 | 关闭书房空调 | denied，未获模拟写入权限 | 2 |
| 6–7 | 讲个故事、开灯 | chat，移交后本会话由模拟对话端接收 | 2 |

每行 JSON 对应一句。writes 和 chat_calls 是累计次数。输出不回显原句，命令行历史可能记录参数，请仅使用测试短句。一次运行对应一个会话，重新运行会清空所有状态。

## 更换虚构家庭

复制 examples/demo.json 到仓库外，修改 devices 中以 demo. 开头的唯一标识及中文别名列表。allow 逐一列出可写标识，省略即禁止。mock_chat 默认关闭，启用后也只返回固定答复。配置不接受服务地址或凭据。多个设备同名时不会自行选择。

## 行为边界

解析只覆盖整句开关口令。--uncertain 是手动模拟缺失句首的标志，没有自动语音检测。程序内的 Conversation.respond(text) 只返回文本，模拟对话端没有设备接口。Session.turn 在同一顺序会话内用相同的指令编号返回原结果，编号冲突会报错。模拟超时不会转回本地执行。没有跨进程、持久化或并发去重保证，不能用于真实设备安全控制。

详见[来源与许可状态](docs/RIGHTS.md)。
