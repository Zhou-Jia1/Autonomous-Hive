# 原生数字助理工作台

独立开发并复用现有蜂巢后端；不依赖 RokBot 源码、界面资产或官方二进制。源码入口为 `hive/assistant`，页面为 `web/src/assistant`，独立页面 `/assistant/`。旧平台的 `#/m/ai-chat/chat` 跳到同一真实页面。真实 Cookie 账户与浏览器演示身份分别处理。

## 运行

前端在 `web` 执行 `npm run build`。现有 FastAPI `create_app` 自动安装接口及桌面生命周期。完整运行时 `Runtime.start` 包含助理队列；关闭其他运行队列的部署可单独设置 `HIVE_ASSISTANT_WORKER_ENABLED=true`。编码队列使用原有 `HIVE_CODING_WORKER_ENABLED=true`。

执行电脑镜像为 `hive-assistant-desktop:20261129`，构建说明见 `integrations/assistant-desktop/README.md`。浏览器和终端在受限容器内运行，宿主机不向模型提供通用终端。设备反向连接通道独立使用自己的凭证，当前提供诊断和授权工作目录访问，不等同于电脑桌面通道。

用户需要当前可见、已启用的模型连接和有效工具授权。桌面需要 `assistant.desktop`；终端及 GUI 输入还需要 `assistant.desktop.terminal`。图像、转写、语音与视频使用 `assistant.media` 或对应场景权限。授权不能由模型建议扩大。

## 数据与执行

- `service.py` 持久化助理配置、私有会话、消息、轮次与源引用；稳定请求键保证消息、任务、事件原子提交。会话目录和消息历史分页；事件与消息快照使用一致游标。
- `worker.py` 按会话顺序领取轮次，使用租约和代际防止停止/恢复后的旧输出。简单问题真实流式回答；复杂工作可由内部委托工具进入蜂巢；编码进入现有 Swarm。后台工作独立于页面生命周期。
- `gateway.py` 适配 Chat Completions、Responses 和 Anthropic 流；每次请求持久记录派发与预算回执。只在尚未交付内容或工具时尝试备用连接；已派发且结果未知时不重放副作用。
- `context.py` 把长窗口归档到私有任务目录，保留本轮原始要求和最近完整工具组；截图只有与正式回执的哈希一致才可进入视觉模型。显示计划、依据、工具和执行摘要，不提供模型内部隐含推理。
- `features.py` 管理私有记忆、技能版本/评测/发布/回退、时区例程、签名 Webhook 和隔离画布；`devices.py` 管理本人设备通道。
- `learning.py` 从实际成功/失败回执提炼工具名和参数名，不提炼任务正文或参数值。独立观察记录幂等，失败与纠正可降权/停用。三个有强验收证明的独立任务后，候选方法卡在无凭证独立进程中运行固定安全用例，通过后仅私有发布。评测只证明该卡片的权限和回执恢复契约，不证明通用业务成功率。团队发布仍需管理员审阅。
- `access.py` 将当前成员、任职、原始来源和任务权限保护贯穿原生 API、通用任务/成果/文件与事件；来源撤销或技能停用后，先前依赖该来源的回复与产物也会受保护。
- `media.py` 持久记录媒体准备、派发、供应商等待、交付和未知结果；POST 返回 202 后执行。下载进行来源、域名、公网地址、文件类型及摘要检查；配置就绪与真实供应商验收分开表示。

配置中的真实模型场景为 `chat/task/routine/review/coding`。备用连接切换当前用于对话；后台决策和编码使用明确主连接。记忆蒸馏和压缩目前使用确定性处理，不额外调用模型。

## 接口

接口前缀为 `/api/platform/v1/ai`。完整强类型说明以运行中的 `/openapi.json` 和 `docs/superpowers/plans/2026-11-29-assistant-api.md` 为准。

| 接口 | 用途 |
|---|---|
| `/workspace`、`/assistants`、`/sessions` | 真实账户可见目录与配置 |
| `/sessions/{id}/turns` | 使用 `Idempotency-Key` 持久提交 |
| `/sessions/{id}/messages` | `before` / `limit` 数字序号分页 |
| `/sessions/{id}/events[/stream]` | 游标轮询或 SSE 重连 |
| `/turns/{id}/stop`、`/resume` | 停止回复或停止底层任务，明确恢复 |
| `/sessions/{id}/workspace`、`/attachments` | 文件、任务、报告、编码交付 |
| `/memories`、`/skills` | 来源、版本、发布与回退 |
| `/learning`、`/learning/{id}/corrections` | 私有方法事实及纠正；纠正必须携带当前版本、理由和请求键 |
| `/routines`、`/canvases`、`/devices` | 主动执行、受限画布及设备 |
| `/desktops` | Docker 浏览器、终端、远程桌面与独占接管租约 |
| `/media/settings`、`/media/jobs`、`/media/assets` | 已授权媒体生成与受保护文件 |

## 恢复与部署边界

服务器重启会把过期流式执行转为可恢复中断，保留消息及工具回执；恢复会换代，旧工作者失去提交权。撤销后的包装任务同步退役、清理租约。媒体发送后未知的结果先核账；仅未发送的准备记录可以恢复发送。

仅开启助理队列时，也会定期对其自身过期模型与媒体预留执行核账，不依赖其他业务队列。后台候选只查询助理自身的任务宇宙，不会被其他队列的前一千条记录阻塞。

SQLite 和 PostgreSQL 都有实际回归；部署不要把 SQLite 目录当多主数据库使用。当前执行电脑由一个后端协调者管理，能力票据在内存中；后端关闭会关闭它拥有的电脑。该桌面实现不宣称多进程高可用。生产部署若使用多个 API 进程，应将桌面协调者独立部署后再开放该能力。

验证使用隔离账户、本地模型 HTTP 服务和真实 Docker；未以付费供应商调用来代替单元及联合验证。媒体生产能力必须配置实际支持对应协议的连接，界面会显示未配置、权限不足或结果未知等真实状态。
