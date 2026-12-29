# 版本交付与回滚

当前源码版本为 0.2.0。标签格式为 v 加三段版本号。Gadget 协议版本独立演进。
维护者以 main 上通过检查的合并提交创建附注标签，禁止覆盖已发布的标签。

## 从源码安装

在干净的 Python 3.10+ 虚拟环境中从仓库根目录运行。

```sh
python -m pip install .
homevoice --config examples/demo.json "打开客厅灯"
homevoice-gateway --config examples/jarvis.example.json --brain mock --executor mock
```

可选实时连接依赖通过 `python -m pip install ".[realtime]"` 安装。
从其他目录启动时显式传入配置路径。安装包中的示例目录可用以下命令查询。

```sh
python -c "import sysconfig, pathlib; print(pathlib.Path(sysconfig.get_path('data')) / 'share/homevoice/examples')"
```

## 发布检查

1. 更新 Python 元数据、MCP 服务版本、Android 版本名和递增版本码、README 与更新记录。执行 [贡献检查](../CONTRIBUTING.md)。
2. 确认 PR 对应的提交通过 Python、Android、容器和安装包检查。合并后复核 main 的 SHA 及全部作业。不要用其他分支的结果替代。
3. 校验标签不存在、仓库可见性符合授权。仅向该提交推送附注标签，回读远端解引用结果并核对标签 CI。
4. 标签交付源码。CI 的临时调试 APK 不是用户升级渠道。独立发布二进制前必须确认签名来源，下载核对 SHA-256，并验证升级和数据保留。

## 回退

保留上个已验证提交、配置备份和审计卷。停止当前实例，切回已验证的源码与匹配配置，先运行模拟模式并检查 /health，再按权限恢复服务。
首次交付没有历史标签时使用发布前记录的基线提交。禁止覆盖标签或删除审计卷。
