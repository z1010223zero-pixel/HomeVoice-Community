# 参与开发

从最新 main 创建独立分支。修改协议时说明兼容性，修复问题时提供最小回归用例。
提交前在干净源码目录执行下列检查。请先移走未跟踪的构建产物，避免把机器本地路径带入测试。

```sh
python -X utf8 tools/check_privacy.py
python -X utf8 -m unittest discover -s tests -v
python -X utf8 -m unittest discover -s clients/linux-gadget -v
python -X utf8 -m unittest discover -s bridges/xiaoai -v
python -X utf8 tools/eval_benchmark.py --strict
```

Android 构建见 [客户端说明](clients/android-gadget/README.md)。PR 请标明运行环境、实际通过项、跳过项、风险及回滚方法。
只提交合成样例。禁止上传凭据、设备标识、私人路径、真实语音或私人模型。
涉及漏洞请遵循 [安全指南](SECURITY.md)。
