# HIVE · 自主蜂巢

**提交一个目标，观察一群工蜂如何拆分问题、收集证据、交叉评审，再交付一份可追溯的报告。**

[English](README.en.md) · [本地演练](docs/rehearsal.md) · [运行原理](docs/runtime.md) · [参与开发](CONTRIBUTING.md) · [Apache-2.0](LICENSE)

![Alveary 实时显示原版蜂巢任务的调查与协作](docs/images/alveary.png)

*原版 Alveary 控制台实拍。决策由仓库内的本地演练脚本提供，工蜂调度、文件回执、黑板记录和评审来自实际运行时。*

## 先跑起来

准备 **Python 3.11 以上**，推荐 3.12。已构建界面的压缩包 `Hive-with-ui.zip` 同时包含完整前后端源码。源码包和仓库检出还需 **Node.js 22.14 以上和 npm**。首次安装需下载依赖，使用 [uv](https://docs.astral.sh/uv/) 可按 `uv.lock` 锁定安装。

解压后进入有 `pyproject.toml` 的目录，在 Windows 可双击 `Start-Hive.cmd`，也可运行下方命令。在 macOS 或 Linux 上可把 `python` 换成 `python3`。

```sh
python scripts/start.py
```

打开 [三维蜂巢控制台](http://127.0.0.1:8000/console/)，选择 **创建账户**。没有预置账号。快速启动在当前目录的 `.hive/` 下创建独立数据，默认只监听本机。如端口被占用，运行 `python scripts/start.py --port 8080`。

1. 在 **系统设置 → 模型** 填写兼容 OpenAI 的服务地址，获取模型列表、测试连接并保存。真实调用可能计费。只想体验协作流程时，使用 [无外部 API 的本地演练](docs/rehearsal.md)。
2. 在 **系统设置 → 授权** 选择任务需要的工具。演练只勾选 `files.read` 和 `files.write`。
3. 按 **K** 新建目标，手机上可点右上角金色按钮。提交后可点选蜂房查看工蜂状态、已执行操作、参与的任务和可见证据。单个工蜂的私有推理过程不对外输出。
4. 任务完成后，点击 **查看报告**，也可到 [报告中心](http://127.0.0.1:8000/report/) 阅读、导出 Markdown 或网页版报告。

## 在哪里工作

| 入口 | 内容 |
| --- | --- |
| [`/console/`](http://127.0.0.1:8000/console/) | 原版 Alveary 三维蜂巢、蜂房、工蜂详情、通信与共识、执行时间线。按 **T** 切换视觉预设 |
| [`/legacy/`](http://127.0.0.1:8000/legacy/) | 任务和流程、模型路由、团队、授权、工具、MCP 服务、经验和知识资料 |
| [`/work-screen/`](http://127.0.0.1:8000/work-screen/) | 聚合当前用户可读的主目标、协作节点、事件与实际交付 |
| [`/report/`](http://127.0.0.1:8000/report/) | 验证通过的任务报告、证据明细与导出 |
| [`/coding/`](http://127.0.0.1:8000/coding/) | 可选的 [Swarm 并行编码](docs/swarm-integration.md)，需要独立 Docker 执行环境 |
| [`/docs`](http://127.0.0.1:8000/docs) | 当前运行版本的 FastAPI 接口说明 |

## 一条目标如何流转

```mermaid
flowchart LR
    A[Alveary / 工作空间] --> B[目标与工具授权]
    B --> C[(任务黑板)]
    C --> D[按当前需求选取工作]
    D --> E[工蜂执行]
    E --> F[工具回执与证据]
    F --> C
    C --> G{独立评审与共识}
    G -->|需补充| C
    G -->|通过| H[已验证成果和报告]
    H --> I[可见范围内的经验卡]
    I --> D
    C -->|事件流| A
```

从三维控制台提交的文字目标走蜂群模式。工作空间还提供任务树、编排与混合模式。原版蜂群使用六类基础分工和可调节的工蜂名册，工作内容随黑板状态变化。复杂任务可进一步拆分，模型可按配置和任务上下文选择。具体算法、数据边界和实现限制见 [运行原理](docs/runtime.md) 与 [Colony 设计说明](docs/COLONY.md)。

## 发布范围与来源

本目录从原系统构建，保留原生 Python 运行时、Alveary 三维控制台和工作空间。独立安全测试产品、企业业务套件、独立助理产品、内部部署资料、运行数据库与凭据不在发行范围内。可选检索适配器的部署见 [检索服务](docs/local-search-stack.md)。

发行包的 `SOURCE_MAP.json` 区分直接复用、按范围裁剪和发布配套文件。解压后、首次启动前可运行 `python scripts/verify_release.py --strict`。它检查内容与清单是否一致，不能替代从可信渠道核对压缩包摘要。

项目原创部分采用 [Apache License 2.0](LICENSE)。请同时查看 [NOTICE](NOTICE)、[第三方声明](THIRD_PARTY.md) 和 [安全说明](SECURITY.md)。
