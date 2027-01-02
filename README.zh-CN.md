<h1 align="center"><img src="docs/images/hive.svg" width="100%" alt="自主蜂巢 · Autonomous Hive"></h1>

<p align="center"><strong>给蜂巢一个目标，看工蜂如何分工、拿出证据、互相质疑，最后交付一份报告。</strong></p>

<p align="center">
  <a href="https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-replay.zip"><b>下载任务复盘</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/sionmodis/Autonomous-Hive/releases/tag/v0.5.0"><b>完整版 v0.5.0</b></a> &nbsp;·&nbsp;
  <a href="README.md"><b>English</b></a><br>
  <a href="docs/tour.zh-CN.md"><b>24 张界面实拍</b></a> &nbsp;·&nbsp;
  <a href="docs/features.zh-CN.md"><b>50 项功能</b></a> &nbsp;·&nbsp;
  <a href="#快速启动"><b>快速启动</b></a>
</p>

**v0.5.0 统一开源**　[下载含前端的完整源码](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-with-ui.zip) · [中文控制台](http://127.0.0.1:8000/console/zh/) · [八个应用的使用指南](docs/platform.zh-CN.md)

<a href="docs/images/en/live-return.jpg"><img src="docs/images/en/live-return.jpg" width="100%" alt="三维控制台中，工蜂正在评审社区出行提案"></a>

<p align="center"><sub>Alveary 三维控制台 · 画面来自本机演练，脚本提供模型回答，调度、文件操作和评审由蜂巢后端执行。</sub></p>

- **试一试工蜂协作**　[下载离线演示](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-offline-demo.zip)，解压后打开 `Hive-demo.html`，点击 Try the demo 后，选中 Guard 查看分工与投票。浏览器模拟无需安装、登录或密钥。
- **看大图、查功能**　[下载 v0.5.0 离线图解](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-visual-guide.zip)，解压后打开 `Hive-guide.html`。24 张原图和 50 项功能可离线浏览、搜索，支持中英切换。
- **处理自己的任务**　按 [快速启动](#快速启动) 运行完整版，配置模型和工具。蜂群任务可从任务卡、任务详情或报告中心打开复盘。

## 从一句话到业务交付

安装后打开「全部应用」，用同一账号进入数字助理、任务工作台、工作大屏、报告中心、协同平台、企业工作台、编码工作台和安全测试。源码包与预构建包功能一致。下图来自临时组织首次登录后的实际页面。

| [全部应用](docs/platform.zh-CN.md) | [数字助理](hive/assistant/README.md) |
| --- | --- |
| [![蜂巢应用菜单](docs/images/platform/apps-zh.jpg)](docs/images/platform/apps-zh.jpg) | [![创建数字助理](docs/images/platform/assistant.jpg)](docs/images/platform/assistant.jpg) |
| [**协同平台与岗位**](hive/platform_v1/) | [**企业记录与审批**](hive/enterprise/) |
| [![组织与岗位工作台](docs/images/platform/operations.jpg)](docs/images/platform/operations.jpg) | [![企业工作台](docs/images/platform/business.jpg)](docs/images/platform/business.jpg) |

[角色与数据边界](docs/platform.zh-CN.md) · [防御检查与证据](hive/security_workbench/README.md) · [逐项核对规划与后端路由](docs/platform-routes.csv)

## 直接和蜂巢对话

在大屏底部输入问题。**Direct** 直接回答，**Auto** 判断是否交给工蜂，**Swarm** 启动混合任务。通过黑板继续工作，保留原任务和预算。打开 **Memory** 管理跨会话偏好。

| 你可以尝试 | 查看实现 |
| --- | --- |
| 在本机发起一次专业交接，观察工蜂接力和独立复核 | [免密钥演练](docs/hive-chat.zh-CN.md) |
| 为一条消息限制 Token 和预计费用 | [预留、结算和路由](hive/run_budget.py) |
| 在发布前自动检查证据、答案和 Token 增长 | [批量复评](scripts/evaluate_runs.py) |
| 只在需要时接入业务查询 | [独立履约 MCP 示例](integrations/fulfillment/README.md) |

离线演示只在浏览器模拟。持续记忆和真实调度需要运行本机后端。费用以配置价格估算，仍须通过供应商账单核对。

## 一份省下 180 元的提案，为什么被退回？

[下载复盘演练](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-replay.zip)，解压打开 `Hive-replay.html`，点右上角「中文」。在第 9 步查看两个反对理由，点「查看修订版」对比方案，再到第 13 步保存复盘卡。全程无需账号、密钥或网络。[查看 13 步操作指南](docs/replay.zh-CN.md)

<a href="docs/replay.zh-CN.md"><img src="docs/images/replay-zh.png" width="100%" alt="书展印刷任务的复盘卡。7 只工蜂参与，第二版解决了第一版遗漏的交期问题。"></a>

安装完整版后，从登录页也能打开示例。自己的蜂群任务会读取真实黑板记录。复盘只读，不会再次调用模型。

## 谁把第一版退了回来？

> 规划一次社区文化之旅，比较交通安排并给出备选方案。

同一场演练里，工蜂提出了交通方案，却漏掉了风险分析。**提案者不能给自己投票。** 其他工蜂给出反对理由，构建蜂补上风险说明，第二版才通过评审。[查看第二版通过时的画面](docs/images/en/live-delivered.jpg) · [自己复现一次](docs/rehearsal.zh-CN.md)

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/en/live-revision.jpg"><img src="docs/images/en/live-revision.jpg" width="100%" alt="右侧的投票记录显示初稿因缺少风险分析被退回"></a><br>
      <b>01 · 第一版没有通过</b><br>右侧Activity里能看到提案、反对票和原因。
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/en/inspector.jpg"><img src="docs/images/en/inspector.jpg" width="100%" alt="验证蜂的近期活动中保留了反对理由"></a><br>
      <b>02 · 点开投过票的工蜂</b><br>验证蜂已结束工作，近期活动仍保留它的异议。
    </td>
  </tr>
</table>

## 从任务到交付

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/en/workspace-wide.jpg"><img src="docs/images/en/workspace-wide.jpg" width="100%" alt="工作空间的任务、模式、实时事件与工具入口"></a><br>
      <b>工作空间</b><br>管理任务、执行流程、知识资料、模型和 MCP 连接。
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/en/overview.jpg"><img src="docs/images/en/overview.jpg" width="100%" alt="工作大屏汇总本地演练的可见任务、节点与已交付报告"></a><br>
      <b>工作大屏</b><br>同时查看多个目标、协作节点、待处理事项和交付进度。
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/en/reports.jpg"><img src="docs/images/en/reports.jpg" width="100%" alt="报告中心按任务标题或摘要检索交付报告"></a><br>
      <b>报告中心</b><br>按标题或摘要找到历史报告，任务结束后也能回来查看。
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/en/report.jpg"><img src="docs/images/en/report.jpg" width="100%" alt="书展演练报告展示印刷报价、交付时间和导出选项"></a><br>
      <b>报告与证据</b><br>检查原始数据，下载 Markdown 或网页版，也可以打印为 PDF。
    </td>
  </tr>
</table>

### 手机上也能跟进

在右上角新建目标，切到 Objectives 跟进任务。完成后，直接从任务卡打开报告。下图为不同阶段的窄屏实拍。

<p align="center">
  <a href="docs/images/en/phone-new.jpg"><img src="docs/images/en/phone-new.jpg" width="30%" alt="窄屏命令面板，输入目标或添加附件"></a>
  <a href="docs/images/en/phone-objectives.jpg"><img src="docs/images/en/phone-objectives.jpg" width="30%" alt="窄屏展示当前账号已完成的蜂群目标"></a>
  <a href="docs/images/en/phone-reports.jpg"><img src="docs/images/en/phone-reports.jpg" width="30%" alt="窄屏查找交付报告及复盘"></a>
</p>

[查看全部 24 张实拍](docs/tour.zh-CN.md) · [模型设置](docs/tour.zh-CN.md#连接模型) · [移动端](docs/tour.zh-CN.md#移动端) · [并行编码](docs/tour.zh-CN.md#并行编码)

## 选一种运行方式

| 模式 | 什么时候用 |
| --- | --- |
| **蜂群** `colony` | 需要多只工蜂分工和交叉复核。工蜂从共享黑板领取工作、提交证据、评审提案。三维控制台的文字目标默认走这里。 |
| **蜂巢** `hive` | 问题范围还不清楚。根据已有证据和验收条件决定下一步，复杂工作可继续拆成子任务。 |
| **编排** `orchestrated` | 步骤和顺序都很明确。系统依据计划和依赖关系执行已就绪的步骤。 |
| **混合** `hybrid` | 既有固定流程，又有需要自主处理的环节。保留步骤依赖，在局部允许自主决策。普通任务 API 默认使用此模式。 |

蜂群有协调、侦察、采集、构建、验证和记忆 6 类起始分工。积压和空闲会影响名册规模，贡献反馈会改变工蜂接手不同工作的倾向。名册人数、活跃工蜂和同时发出的模型请求各有自己的计数。[了解分工与评审规则](docs/runtime.zh-CN.md)

## 还能做什么

| 你想解决的问题 | 去哪里看 |
| --- | --- |
| 一条结论来自哪份材料？ | [资料和证据](docs/features.zh-CN.md#资料和证据) 支持任务附件、知识片段引用、工具回执和原始成果核对 |
| 怎样让下次少走弯路？ | [经验与复用](docs/features.zh-CN.md#经验与复用) 用经验卡记录适用条件和反馈，也可把任务保存为参数化模板 |
| 如何选模型、核对费用？ | [模型与账单](docs/features.zh-CN.md#模型与账单) 支持模型发现、连接测试、路由预览和账单导入核对 |
| 如何接入自己的工具？ | [工具与权限](docs/features.zh-CN.md#工具与权限) 可接入 MCP、OpenAPI 和自定义能力，按任务选择授权 |
| 多个任务如何协同运行？ | [执行与恢复](docs/features.zh-CN.md#执行与恢复) 涵盖长期目标、执行流程、任务隔离、运行监测及检查点迁移 |
| 想让工蜂并行改代码？ | [Swarm 编码](docs/swarm-integration.zh-CN.md) 在独立副本中规划、执行和验收，需要额外配置 Docker |

## 快速启动

[下载含界面完整版](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-with-ui.zip) · [下载源码](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-source.zip) · [核对下载文件](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/SHA256SUMS)

准备 **Python 3.11+**，推荐 3.12。完整版已包含构建好的界面。从源码或 Git 克隆启动还需要 **Node.js 22.14+** 和 npm。首次安装需要下载依赖，已安装 uv 时启动器按锁文件同步。

1. 解压后进入含 `pyproject.toml` 的 `Hive` 目录，Windows 可双击 `Start-Hive.cmd`。也可在项目根目录运行以下命令。

   ```sh
   python scripts/start.py
   ```

2. 打开[中文三维控制台](http://127.0.0.1:8000/console/zh/)，创建本机账号。默认仅监听本机，数据保存在当前目录的 `.hive/`。端口冲突时可用 `python scripts/start.py --port 8080`，并相应修改链接中的端口。
3. 按 <kbd>S</kbd> 进入设置，配置模型及工具授权。可先按 [本地演练](docs/rehearsal.zh-CN.md) 运行脚本模型，仅授权 `files.read` 和 `files.write`。处理自己的问题时，配置兼容 OpenAI 的模型及需要的工具授权。外部服务可能计费。
4. 按 <kbd>K</kbd> 提交目标，单击蜂房看工蜂活动，双击定位。按 <kbd>D</kbd> 切换自动运镜，按 <kbd>T</kbd> 调整视图。任务完成后查看报告。

**启动后的本机入口**　[中文控制台](http://127.0.0.1:8000/console/zh/) · [数字助理](http://127.0.0.1:8000/assistant/) · [协同平台](http://127.0.0.1:8000/platform/) · [企业工作台](http://127.0.0.1:8000/enterprise/) · [防御工作区](http://127.0.0.1:8000/security/) · [工作空间](http://127.0.0.1:8000/legacy/) · [工作大屏](http://127.0.0.1:8000/work-screen/) · [报告中心](http://127.0.0.1:8000/report/) · [并行编码](http://127.0.0.1:8000/coding/) · [API 文档](http://127.0.0.1:8000/docs)

## 运行原理与开发

```mermaid
flowchart LR
    A[目标与授权] --> B[(共享黑板)]
    B --> C[工蜂领取工作]
    C -->|证据和提案| B
    B --> D{独立评审}
    D -->|退回修订| B
    D -->|通过| E[报告与证据]
    E -.-> F[经验卡]
    F -.-> C
```

工蜂通过黑板共享结构化成果。控制台按当前身份显示操作、证据和评审意见，不展示工蜂的私有推理过程。经验卡按可见范围和适用条件检索，不更新模型权重。

[运行原理与排查](docs/runtime.zh-CN.md) · [蜂群设计](docs/COLONY.md) · [功能与源码索引](docs/features.zh-CN.md) · [可选检索服务](docs/local-search-stack.zh-CN.md) · [贡献指南](CONTRIBUTING.zh-CN.md) · [反馈问题](https://github.com/sionmodis/Autonomous-Hive/issues)

<details>
<summary><b>源码核验、发行范围与许可证</b></summary>

同一仓库提供蜂巢运行时、中英文控制台、数字助理、协同平台、企业业务及防御性安全工作区。发布包排除内部部署资料、真实账号、运行数据库、密钥和无权再分发的第三方软件。外部服务需要自行配置。[查看功能核验范围](docs/platform.zh-CN.md#核对实际能力)。

首次安装前，从 Git 克隆的目录运行 `python scripts/verify_release.py` 和 `git status --short`。从全新解压的原版 ZIP 运行 `python scripts/verify_release.py --strict`。`SOURCE_MAP.json` 记录源码清单和文件摘要，`SHA256SUMS` 记录文件摘要。重建过程见[打包与核验](docs/releases.md)，各压缩包的摘要见 [发布清单](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/SHA256SUMS)。

原创部分采用 [Apache-2.0](LICENSE)。请同时阅读 [NOTICE](NOTICE)、[第三方声明](THIRD_PARTY.zh-CN.md) 和 [安全说明](SECURITY.zh-CN.md)。Swarm 集成保留其 [MIT 许可证](integrations/swarm/LICENSE)。

</details>
