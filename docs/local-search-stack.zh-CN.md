# 本地搜索栈

2026-11-09 已在本机部署并通过真实工具调用验证。搜索与抓取服务独立于模型连接，连接核验不调用大模型。Tavily 保持停用，路由不包含任何付费云搜索入口。

## 已运行的服务

| 服务 | 地址 | 用途 |
| --- | --- | --- |
| SearXNG | http://127.0.0.1:8889 | 浏览器搜索页与 JSON 聚合检索；已启用 DuckDuckGo、Bing、Google、Brave、搜狗、百度。 |
| web-search-fast | http://127.0.0.1:8897 | Camoufox 浏览器搜索；网关只使用带鉴权的 `/search`。 |
| web-search-mcp 适配器 | http://127.0.0.1:8898 | 复用原项目 SearchEngine 和 EnhancedContentExtractor；Bing / Brave 浏览器搜索及正文静态清洗。 |
| Firecrawl | http://127.0.0.1:3002 | 自建 `/v2/scrape` 正文抓取与 Markdown 提取。 |
| 蜂巢检索 MCP | http://127.0.0.1:8899/mcp | 带私有 Bearer 认证，统一提供 `search`、`read_page`、`source_status`、`probe_engine`。 |

DuckDuckGo 是远端搜索引擎，本机部署的是访问它的检索服务，并未复制其搜索索引。启用某个引擎不表示该引擎对所有查询都可用。

SearXNG、Firecrawl 及其 Redis / RabbitMQ / PostgreSQL / Playwright 依赖运行在 Docker。两个浏览器项目及统一 MCP 网关是本机独立后台进程。所有对外监听端口只绑定 `127.0.0.1`；数据库和队列不发布宿主端口。

## 工蜂调用链

```mermaid
flowchart LR
  W[授权工蜂] --> S[web.search]
  S --> M[结构化 MCP 路由]
  M --> X[SearXNG 聚合检索]
  X -->|没有有效结果| F[web-search-fast]
  F -->|没有有效结果| B[web-search-mcp]
  B -->|失败| L[内置公开搜索入口]
  W --> R[web.read]
  R --> C[本地 Firecrawl]
  C -->|失败| E[静态正文提取]
  E -->|失败| H[内置 HTTP 阅读]
  M --> A[原始回执归档与脱水摘要]
```

路由配置保存在用户的 MCP 记录中，`retrieval` 示例：

```json
{"search_tool":"search","read_tool":"read_page","priority":10}
```

在“MCP 设置”中编辑连接、启用检索路由、保存并“测试并获取工具”。服务必须返回 MCP `structuredContent`；文本形式的 JSON 不冒充结构化成功结果。搜索至少提供 `results`，其中每项含 `title`、`url`、`snippet`；阅读提供公开 `url` 与完整 `content`，本地路由负责分页。优先级数字越小越先尝试。

调用仍同时检查原生网页权限、具体 MCP 工具别名权限、连接启用状态、执行模式、工蜂阶段、私网连接授权，以及当前任务和所有上级任务的 MCP 范围。私有连接不会自动开放给其他用户。当前研究授权已加入该本地连接的搜索与阅读工具；新授权须自行选择需要开放的工具。

结果按域名和主题关联筛选、去重；Bing / Google / DuckDuckGo 的标准结果跳转地址会解析为原站链接。回执保存实际提供方和各入口的 `attempts`，模型摘要控制在 3000 字节以内。失败、空结果或验证码不作为事实证据；索引日期与访问日期不作为原文发布日期。

## 启停与核验

以下命令在仓库根目录执行，使用现有 `.venv`、已安装的供应商项目与浏览器文件：

```powershell
.\scripts\search-stack.ps1 -Action Status
.\scripts\search-stack.ps1 -Action Start
.\scripts\search-stack.ps1 -Action Stop
# 仅运行轻量搜索服务，不启动 Firecrawl：
.\scripts\search-stack.ps1 -Action Start -Lightweight
# 使用指定用户做真实工具核验，不调用模型：
.\scripts\search-stack.ps1 -Action Test -Owner 用户ID
```

首次为某个用户注册本地 MCP 连接：

```powershell
.venv\Scripts\python.exe scripts\search_stack.py configure --data-dir .hive/local
.venv\Scripts\python.exe scripts\search_stack.py start
.venv\Scripts\python.exe scripts\search_stack.py register --owner 用户ID --grant 授权ID
```

`register` 只追加该本地服务的搜索 / 阅读工具权限及私网连接授权，不修改 Token 预算、使用量或任务状态。测试使用独立的临时授权和租约任务，结束后撤销授权并取消测试任务，回执仍可查看。业务任务是否成功还受模型服务、验收条件和其余工具影响。

配置及 PID / 日志保存在 `.hive/integrations/search-stack/`；MCP、浏览器适配器与内部 API 密钥使用 Hive SecretVault 加密保存。SearXNG 签名密钥保存在忽略提交的本机 `.env` 文件。`Stop` 保留容器数据卷；Docker 容器设置了重启策略，本机 Python / Node helper 需由启动脚本或服务管理器启动，不能据此宣称整套服务已经具备开机自启动或高可用。

## 版本与安装来源

源码提交和校验值见 `integrations/search/versions.json`；镜像使用不可变摘要固定在 Compose 文件中。Firecrawl API 镜像内部的 `BUILD_SHA` 已核对为 `9965df2b1d4e2bef848feee475b61124cea7902d`，供应商源码检出相同提交。没有将 SDK 安装误记为后端部署成功。

本机供应商源码位于 `.hive/integrations/{web-search-fast,web-search-mcp,firecrawl}`。重新准备干净环境时，按版本清单克隆并检出相同提交，分别执行 web-search-fast 的 `uv sync --no-dev`、Camoufox 浏览器安装，以及 web-search-mcp 的 `npm ci --ignore-scripts`、`npm run build`、`npx playwright install chromium firefox`。官方 Camoufox Windows 资产已用 SHA-256 校验后安装。该文档的启停脚本不替代第三方项目依赖安装器。

官方参考：[SearXNG 容器部署](https://docs.searxng.org/admin/installation-docker.html)、[SearXNG 搜索输出格式](https://docs.searxng.org/admin/settings/settings_search.html)、[Firecrawl 自建说明](https://docs.firecrawl.dev/contributing/self-host)、[web-search-fast](https://github.com/uk0/web-search-fast)、[web-search-mcp](https://github.com/mrkrsl/web-search-mcp)。供应商许可和原始声明保留在各自源码中。

## 本机验证记录

| 核验 | 结果 |
| --- | --- |
| 四个本地后端可达性 | 全部通过；浏览器池已启动。 |
| DuckDuckGo 独立查询 | 10 条结果，约 1.48 秒；未以其他引擎结果替代此项测试。 |
| `web.search` 英文官方域名查询 | 3 条结果，约 1.27 秒；实际提供方为本地 SearXNG。 |
| `web.search` 中文政府站点查询 | 3 条结果，约 0.86 秒；实际提供方为本地 SearXNG。 |
| `web.read` 原站正文 | 实际提供方为 Firecrawl；约 5.47 秒，返回请求页的 2000 字符及完整长度。 |
| MCP 界面 | 保存路由、重新发现 4 个工具通过，浏览器无页面脚本错误。 |
| 工程回归 | 190 项 Python 测试通过（含真实 PostgreSQL），4 项 Node 测试通过；Ruff 检查与前端构建通过。 |
| 私网目标 | 网关及 Firecrawl 不接受 `127.0.0.1` 页面目标；连接本地服务本身与允许抓取内网页面是两个独立边界。 |

证据与操作 ID 保存在 `.hive/integrations/search-stack/verification.json`，完整工具数据保存在对应测试任务的回执归档中。首次 DuckDuckGo 查询曾遇验证码，后续明确指定语言的独立查询通过；Google / Brave / 百度仍可能触发拒绝、限流或验证码，不能承诺绕过它们。

Docker 初次构建因 C 盘空间不足产生只读错误，并留下两张内容不完整的依赖镜像。已将数据盘迁至 `D:\DockerData`、验证原有 SearXNG 容器与镜像保留，并清除仅由本次安装产生的坏镜像。迁移前配置、校验记录与原磁盘回退副本保存在 `.hive/diagnostics/`。浏览器新安装文件移至项目盘并保留原路径的目录联接。

网络会返回 `198.18.0.0/15` 合成 DNS 地址。Firecrawl 的 Playwright 服务额外挂载了已测试的 DNS 兼容预加载器：仅对该合成范围查询 HTTPS 公共 DNS，仍拒绝实际私网地址，并继续使用原项目的 SSRF 校验和固定地址连接。未关闭 TLS 校验或私网防护。
