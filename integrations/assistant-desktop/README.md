# 蜂巢独立执行桌面

这是自主实现的 Linux 桌面运行链路，使用 Debian 软件包提供 Xvfb、Openbox、Chromium、xterm、x11vnc 和 noVNC。没有使用 RokBot 源码、二进制、官方镜像、界面包或素材。

## 构建和接入

在系统源码目录运行：

```powershell
docker build -t hive-assistant-desktop:20261129 integrations/assistant-desktop
```

后端安装 `install_desktop_routes(app, assistant_service, principal)`。安装函数设置 `service.desktops`、`app.state.assistant_desktops`。应用 lifespan 开始时调用 `service.desktops.start()`，退出时调用 `service.desktops.shutdown()`；直接创建桌面也会启动巡检。执行环境依赖 Docker 引擎及已构建的镜像；缺失时列表返回 `available: false` 和原因，创建返回 503。

配置项：`HIVE_ASSISTANT_DESKTOP_ENABLED`（默认启用，`0` 禁用）、`HIVE_ASSISTANT_DESKTOP_IMAGE`（默认上面的镜像名）、`HIVE_ASSISTANT_DOCKER`（Docker CLI 路径）。Docker 守护进程必须属于可信执行主机；后端需要其管理权限，执行容器不挂载 Docker socket。

当前每个执行数据目录使用一个后端协调进程。短期查看能力保存在该进程内存中；本适配器没有实现多 worker 负载均衡下的共享查看凭据或高可用控制。浏览器关闭不会停止桌面，刷新后可以申请新查看地址；后端关闭会销毁所属活动桌面，并保留持久记录和工作目录供核对。

基础授权为 `assistant.desktop` 或 `*`。终端、任意 GUI 输入及人工接管还要求明确的 `assistant.desktop.terminal` 或 `*`。这是因为 GUI 输入可以在 xterm 中运行 shell。助理配置如果指定了非空工具清单，也必须包含相应能力。授权来自当前会话的真实 grant，前端声明或模型参数不能替代授权。

## HTTP 和实时接口

接口前缀为 `/api/platform/v1/ai/desktops`。所有 HTTP 接口需要平台真实登录；写操作要求 `Idempotency-Key`，Cookie 写操作还验证同源。创建和命令使用持久请求键去重，同一个命令不会因网络重试重复执行。结果未知时保留 `outcome_unknown`，由调用方核对后再决定新操作。

| 方法与路径 | 请求/结果 |
| --- | --- |
| `GET /?session_id=...` | `{items, available, reason}` |
| `POST /` | `{session_id, task_id?}`，返回真实健康的桌面 |
| `GET /{id}` | 状态、已发现且当前授权的能力、租约 |
| `DELETE /{id}` | 关闭自己的容器；授权撤销后仍可清理 |
| `POST /{id}/view` | `{url, expires_at, view_only}`，同源短期查看地址 |
| `POST /{id}/takeover` | `{ttl_seconds?:120}`，范围 15–300；返回人工租约 |
| `POST /{id}/release` | `{lease_id}` |
| `POST /{id}/commands` | `{action, arguments?:{}, lease_id?}`，等待实际命令回执 |
| `GET /{id}/commands` | `{items}`，持久回执 |
| `GET /{id}/commands/{command_id}` | 单条回执 |
| `GET /{id}/viewer?token=...` | 带 CSP 的 noVNC 页面；短凭据换为该桌面路径下的 HttpOnly Cookie |
| `WS /{id}/stream` | 二进制 VNC 转发；同源、真实登录与查看凭据同时有效 |

桌面状态为 `starting/running/failed/revoked/closed`。命令状态为 `running/succeeded/failed/cancelled/outcome_unknown`。只有容器健康检查和实际命令返回才产生成功结果。JSON 响应不含代理令牌、宿主路径或宿主端口。

命令：`browser.navigate {url}`、`browser.state {}`、`screen.capture {}`、`terminal.exec {command,timeout_seconds?:30}`、`desktop.click {x,y,button?:1}`、`desktop.type {text}`、`desktop.key {key}`。终端最长 120 秒，结果最多保留 256 KiB；它在容器的 `/workspace` 运行，后端不会把用户 shell 交给宿主执行。截屏返回 `{mime_type,data_base64}`。

## 隔离、接管与撤销

每个桌面绑定租户、所有者、会话与可选任务；每个会话同一时刻只创建一个活动桌面。容器以 UID/GID 10001 运行，根文件系统只读，capabilities 全部移除，启用 no-new-privileges，限制为 1.5 CPU、1536 MiB 内存、256 PID。只有独立的会话工作目录以 bind mount 挂载；`/tmp`、用户 home 和共享内存使用限定大小的易失空间。端口只发布到宿主 `127.0.0.1`。删除容器前核对桌面、实例、租户和用户四组标签，拒绝清理不匹配对象。

平台登录 Cookie、模型密钥和 vault 密钥留在后端。容器仅持有随机的本地 agent 传输凭据，数据层加密保存；这个凭据不能登录平台。查看能力最长五分钟，人工控制能力同时受人工租约期限限制。能力还必须与当前登录的租户、所有者和桌面一致，不能单独替代登录。

每次 API、命令轮询及活动 VNC 数据帧重新检查当前会话、成员/任职、助理、grant 和任务状态。活动通道每 0.5 秒额外检查登录和授权；后台每秒巡检容器。授权撤销、成员停用、任务取消/结束、助理停用或 grant 范围变化会阻止新操作并停止对应容器。代理依赖后端心跳；心跳丢失时网络隧道在五秒期限后关闭，容器代理最长二十秒后退出。清理失败保留 `cleanup_pending` 并重试，不会宣称已删除。

默认连接的 VNC 服务使用 `-viewonly`，因此只读由执行端限制。人工接管先持久化输入代际栅栏，再等待执行容器确认已停止当前输入命令，最后激活人工租约。人工控制连接只在该租约有效期间连接可写 VNC 服务。释放/替换/过期后原控制连接关闭，自动输入在人工租约有效期间返回冲突；调用方须重新打开查看地址。

浏览器自动导航只接受授权域名的 HTTP(S) 80/443 端口，复用 `runtime.tools.checked_ip` 和 `public_dns` 检查，向代理固定已检查的 IP，并保留原 TLS 主机身份。专用 Chromium 代理继续检查所有 HTTP/CONNECT 目的地址、子资源与跳转；未经允许的域名或私网解析被拒绝。宿主 DNS 同时返回 IPv4/IPv6 benchmark 合成地址时，只在所有答案均为合成范围且已有 HTTPS 公共 DNS 证实真实公网地址时回退。终端授权包含一般的容器进程和网络能力；本方案没有声称它是仅 HTTP 的受限命令语言。

Chromium 在当前 cap-drop-all/no-new-privileges 容器环境使用 `--no-sandbox`，安全边界是独立非 root 容器。该实现适合可信 Docker 主机上的工作台；需要更强内核隔离时，应将执行池放到专用主机或增强容器运行时。宿主本机管理员及 Docker 管理员属于可信边界。

## 本地验收

常规测试使用真实 Store/Auth 和隔离身份，只替换容器传输。真实验收显式启用，使用隔离目录，不调用模型或计费服务：

```powershell
$env:HIVE_TEST_REAL_DESKTOP='1'
uv run --extra dev python -m pytest tests/test_assistant_desktop.py -q
```

验收覆盖实际 Chromium 页面、非 root 终端、独立挂载文件、真实 X 屏幕 PNG、VNC 协议、HTTP noVNC 资产和 WebSocket、活动通道注销、人工接管、跨用户拒绝、授权撤销与容器清理。运行前后核对其他运行容器仍在。保留 `desktop-acceptance.json` 与 `actual-desktop.png` 作为证据。

第三方构件及许可来源见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
