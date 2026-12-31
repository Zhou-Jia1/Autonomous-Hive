# 参与 Hive 开发

[English](CONTRIBUTING.md) · [项目首页](README.zh-CN.md)

第一次接触项目时，建议按 [本地演练](docs/rehearsal.zh-CN.md) 跑通一次任务，再读 [运行原理](docs/runtime.zh-CN.md)。欢迎提交可以重现的问题、文档改进和有测试的代码变更。涉及其他账户的数据、凭据或安全边界时，请按 [安全说明](SECURITY.zh-CN.md) 私下反馈。

## 建立独立环境

使用单独的源码目录、Python 3.12、uv、Node.js 22.14 或更高版本及 npm。确保没有把部署环境的数据库或数据目录指向这里。源码包在首次安装前可执行 `python scripts/verify_release.py --strict`。该清单描述发行时的文件，开发过程中更改源码会导致摘要变化。

```sh
uv sync --frozen --extra dev
uv run --frozen --extra dev python scripts/build_ui.py --test
uv run --frozen --extra dev python -m pytest -q
```

- `build_ui.py` 会在 `console/` 和 `web/` 单独运行 `npm ci`，替换各自的 `node_modules`，随后做前端测试、类型检查和构建。日常迭代可在对应目录执行 `npm test` 或 `npm run build`。
- Python 测试使用临时目录。PostgreSQL 测试默认由 `pgserver` 启动临时服务。需要指定服务器时，只能使用专门为测试准备的 `HIVE_TEST_DATABASE_URL`。测试会创建和清理数据结构。缺少依赖时查看 pytest 的跳过原因。
- 快速启动会按运行时需求同步虚拟环境。继续开发时再次使用 `--extra dev`。原生模式可用 `uv run --frozen --extra dev python -m hive.cli serve` 启动。启动前确认当前终端的 `HIVE_*` 变量只指向开发环境。
- 检索适配器可直接运行 `node --test integrations/search/bridge.test.mjs integrations/search/dns-compat.test.cjs`。测试不需要外部搜索账号。
- 可选 [并行编码模块](docs/swarm-integration.zh-CN.md) 的引擎测试在 `integrations/swarm/` 内运行 `npm ci`、`npm run typecheck` 和 `npm test`。它需要 Git、可用的本机编译工具或适配的 SQLite 原生模块。引擎单测不包含容器部署。仅在专用 Docker 环境中显式启用 `HIVE_TEST_CODING_DOCKER=1`。
- 可选工具、集成测试与真实模型调用的成本和数据流各自独立。复现缺陷尽量使用本地脚本和合成数据。

## Windows 上的临时 PostgreSQL

如果 `pgserver` 在 `initdb` 时提示 `invalid byte sequence for encoding "UTF8"`，请检查测试解释器、临时目录和虚拟环境的完整路径。本机 PostgreSQL 工具链可能使用不同于 UTF-8 的系统编码。Windows 上建议把开发虚拟环境和临时数据库放在当前用户可写、路径仅含英文字母和数字的专用目录里。源码可以留在中文目录，SQLite 快速启动不受这个测试依赖影响。

例如，选一个有写权限、没有其他数据的专用目录，在新开的 PowerShell 窗口中运行以下命令。请按本机情况调整路径，运行完关闭该窗口即可还原环境变量。

```powershell
$testRoot = Join-Path $env:SystemDrive 'HiveDevTest'
[void][IO.Directory]::CreateDirectory($testRoot)
$env:UV_PROJECT_ENVIRONMENT = Join-Path $testRoot 'venv'
$env:TEMP = $testRoot
$env:TMP = $testRoot
uv sync --frozen --extra dev --no-install-project --python 3.12
$testPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts/python.exe'
& $testPython -m pytest -q
```

## 改动与验收

| 改动 | 最低验证建议 |
| --- | --- |
| 任务与评审 | 补充目标版本、并发领取、租约过期、重复提交、迟到结果、取消和恢复的相关用例。检查费用与成果分别记账 |
| 权限与经验 | 覆盖不同用户、不同团队、撤销授权和不可见来源。确认事件、摘要、搜索结果和下载接口遵守同一可见范围 |
| 控制台协议 | 对照 [服务端帧](hive/protocol.py) 与 [客户端源码](console/src/)，补充快照和增量事件测试，验证断线重连和无数据状态 |
| 工具与模型 | 使用本地模拟服务覆盖超时、异常返回和部分成功。避免记录密钥、原始私有提示和第三方内容 |
| 第三方组件 | 保留上游许可证、固定版本和变更记录。变更前端运行依赖时复核 [第三方说明](THIRD_PARTY.zh-CN.md) |

提交时请说明问题、改动范围、复现方式、验证结果与仍未验证的条件。不要提交 `.hive/`、环境密钥、私人工作区、依赖目录、真实客户任务或生产截图。原创贡献按本项目 [Apache-2.0](LICENSE) 条款提交，请确认你有权提供相关内容。

## 任务复盘

- 先运行 `python -m pytest tests/test_mission_replay.py`，用隔离的脚本演练核对工蜂回合、投票、版本和示例文件。运行真实模型并非测试前提。
- 在安装过锁定依赖的 `web/` 中运行 `npm test`、`npm run build` 和 `node scripts/build-replay.mjs output/replay`。最后一条命令保留已有文件，重复构建时使用新目录。
- 打开生成的 HTML，检查第 9 步退回、第 10 步清除旧票和第 13 步通过，以及双语导出。验证登录态和未登录态，确保真实任务访问失败时不会显示示例数据。
- 复盘演练只包含预先编写的书展示例。不要将本机任务、真实账号、授权或凭据打包进示例。[复盘协议与操作](docs/replay.zh-CN.md)
