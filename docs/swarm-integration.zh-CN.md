# Swarm 并行编码接入

[English](swarm-integration.md) · [项目首页](../README.zh-CN.md)

本模块采用 `macong0420/swarm-mvp` 的 MIT 源码，固定版本为 `633eab4696cc977f7a489350544a006a4a725395`。源代码保存在 `integrations/swarm`，原始文件摘要保存在 `upstream.json`。蜂巢继续管理账户、长期授权、任务和模型账本，Swarm 在独立容器中完成编码规划、并行工蜂、Git 集成和命令验收。

## 使用随附的英文命令行界面

蜂巢工作空间和独立运行的 Swarm 命令行工具分别管理配置。在蜂巢里提交任务，直接按下文操作。独立使用时，参考[随附版本的安装说明](../integrations/swarm/README.md#use-the-version-bundled-with-hive)。

- `swarm config` 打开配置页。选择规划模型、执行模型和任务路由。点 **Check configuration** 检查配置，点 **Save** 保存。
- `swarm viz` 打开运行视图。在 **Attempt timeline** 和 **Events** 中查看合并、重试和升级处理的任务。
- 现有配置键、任务原文、日志与决策记录保持不变。未设置单价的模型在本地估算中按零计入。

## 使用入口

启动后访问 `/coding/`。原版工作空间提供并行编码入口。该页面使用蜂巢真实登录会话。

1. 在模型连接中配置支持 OpenAI Chat Completions 和工具调用的模型。
2. 在长期授权中勾选“蜂巢并行编码”，或通过 API 授予 `coding.run`、`coding.status`、`coding.cancel`。`coding.*` 表示这三个工具。
3. 上传源码 ZIP，选择授权和模型，填写开发目标与可运行的验收要求。
4. 选择生成计划，检查计划后执行，或直接启动编码。必要时填写依赖安装命令，每行一条。
5. 在任务详情查看计划、工蜂事件、验收状态与 Token 用量。验收通过后下载候选源码 ZIP 和差异补丁。

上传限制为压缩后 50 MiB、展开后 250 MiB、10,000 个成员。导入会移除 `.git`、`.swarm`、依赖与虚拟环境目录，拒绝越界路径、符号链接与 Windows 文件名冲突。运行使用独立副本，候选成果由用户审查后应用。

## 原生部署

后端使用项目 Python 环境，前端按现有 `web` 构建流程发布。Docker Desktop 切换为 Linux 容器后，在项目根目录构建执行镜像。

```powershell
docker build --tag hive-swarm:633eab4 integrations/swarm
```

通过现有 `python -m hive.cli` 启动命令运行时，按实际 API 端口设置容器可达的模型中继地址。也可使用已安装的 `hive serve` 命令。原生启动读取导出的环境变量。

```powershell
$env:HIVE_CODING_WORKER_ENABLED = 'true'
$env:HIVE_CODING_RELAY_BASE_URL = 'http://host.docker.internal:8001/api/coding/relay'
python -m hive.cli serve --host 127.0.0.1 --port 8001 --data-dir '<已有数据目录>'
```

Docker 内必须能连接上述地址。Windows Docker Desktop 的转发模式因环境而异，部署时应从容器实际验证。Linux 需要提供可解析的主机地址及正确的文件权限。API 自身也部署在容器时，还需要专门配置执行器及宿主机可见的工作目录；默认不开启编码队列。

API 以 `--no-workers` 运行时，可设置 `HIVE_CODING_WORKER_ENABLED=true` 仅启用编码队列。正常启用工蜂的运行时自动维护编码队列。停止 API 后独立容器继续保留执行现场，重新启动后按持久状态恢复观察。通过任务的 Stop task 按钮终止执行。

## 数据与授权

- `coding_sources` 保存源码索引与 SHA-256。原始文件保存在数据目录的 `coding/sources/<tenant>/<source>`。
- `coding_runs` 保存运行状态、任务绑定、代际、执行租约、模型用量。工作区保存在 `coding/runs/<tenant>/<run>`。
- 直接创建编码任务时，蜂巢原子创建 `waiting_external` 任务。常规调度器将该任务交给编码执行器维护。
- 工蜂通过 `coding.run` 从自身工作区创建快照，立即获得运行 ID，再通过 `coding.status` 查询。已有提交可用原幂等键恢复回执。
- 所有读取、控制及下载校验实际所有者、租户、当前任务版本、授权有效期和模型启用状态。团队内其他成员也不能读取个人编码资源。
- 容器只收到单次运行能力令牌，模型密钥保存在蜂巢保险库。模型中继每次检查授权、固定供应商及模型、执行预算预留和实际用量结算。
- 默认总 Token 与费用上限为空，明确设置的授权和任务额度继续生效。每次请求输出长度、执行时长、重试与容器资源都有具体约束。

## 验收、恢复与运维

要求计划包含整体验收命令，使用严格基线检查，并在集成修复后复验。成功任务发布验证产物与下载引用；部分完成、失败、停止和中断保留现场，可以发起恢复。恢复会更换模型能力令牌和容器代际。账户、授权或任务失效会终止对应执行。

执行容器使用非 root 用户、只读镜像、能力移除、内存/CPU/PID 约束，只挂载单个运行目录。容器具备依赖下载所需网络，Docker 本身的网络与宿主机隔离仍须遵循部署环境配置。当前执行镜像提供 Node、npm、Python 3 和 Git，其他语言运行环境可通过定制 `HIVE_SWARM_IMAGE` 扩展。

`GET /api/coding/status` 检查 Docker 与镜像。OpenAPI 的“并行编码”分组提供上传、任务、停止、恢复、事件和下载接口。事件按游标分页，过长事件在页面显示长度，完整记录仍保存在该运行 `output/events.sqlite`。源码和执行现场须纳入既有备份与保留策略。

相关测试为 `tests/test_coding_integration.py` 和 `tests/test_coding_docker.py`。后者通过 `HIVE_TEST_CODING_DOCKER=1` 显式启用，使用本地模型桩，实际执行 Docker、Git、Node 验收、源码下载及账本结算。真实供应商的工具调用兼容性需要使用选定的模型另行验证。

## 本地上游补丁

本地修改使 `maxTokens`、`maxCostUsd` 支持 `null`，调度器、工蜂及状态回放保留无限额度语义。工蜂进程在上报结果后等待退出，以释放 Windows 文件与 SQLite 句柄。`hive-runner.mjs` 和 Dockerfile 属于蜂巢适配层。更新上游时应核对原始摘要、这些补丁及真实容器联合测试。
