# 功能与源码索引

[回到首页](../README.zh-CN.md) · [界面导览](tour.zh-CN.md) · [English](features.md) · [下载 v0.5.0 图解（50 项）](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-visual-guide.zip)

从 50 个常用操作和机制找到对应界面、实现或测试。每一项都附有仓库内的参考链接。外部模型、检索服务和容器按需配置。

[会话与交接](#会话交接和复评) · [任务复盘](#任务复盘) · [观察和评审](#观察和评审) · [资料和证据](#资料和证据) · [经验与复用](#经验与复用) · [模型与账单](#模型与账单) · [工具与权限](#工具与权限) · [执行与恢复](#执行与恢复)

## 会话、交接和复评

| 功能 | 使用方法与参考文件 |
| --- | --- |
| **蜂巢对话** | 在三维大屏直接提问、恢复私有会话或把同一轮工作交给蜂群。<br>[HiveConversation.tsx](../console/src/ui/chat/HiveConversation.tsx) · [runner.py](../hive/dialogue/runner.py) |
| **个人偏好** | 保存、修改或忘记工作偏好，重复要求可形成待确认建议。<br>[preferences.py](../hive/dialogue/preferences.py) · [MemoryPanel.tsx](../console/src/ui/chat/MemoryPanel.tsx) |
| **断线恢复** | 接收流式回复，断线后从已有游标恢复，处理模型连接错误后继续。<br>[transport.py](../hive/dialogue/transport.py) · [test_dialogue_transport.py](../tests/test_dialogue_transport.py) |
| **专业交接** | 把摘要、证据和下一步交给接任工蜂，沿用原目标，工具权限只能收窄。<br>[specialist.py](../hive/specialist.py) · [test_specialist.py](../tests/test_specialist.py) |
| **整次运行预算** | 子任务和复核共享 Token 与费用预留。优先连接超出余额时，按策略选择符合条件的模型。<br>[run_budget.py](../hive/run_budget.py) · [test_run_budget.py](../tests/test_run_budget.py) |
| **历史复评** | 核对交付和预期字段，并与历史基线比较，不重新调用模型。<br>[replay_eval.py](../hive/replay_eval.py) · [Evaluation.tsx](../web/src/replay/Evaluation.tsx) |
| **批量验收** | 当已保存的工作未通过复评时，使用失败返回码阻止发布。<br>[evaluate_runs.py](../scripts/evaluate_runs.py) · [test_eval_batch.py](../tests/test_eval_batch.py) |
| **可选业务适配器** | 独立接入只读履约 MCP 服务，核实工具发现、调用和停用。<br>[server.py](../integrations/fulfillment/server.py) · [test_runtime_boundary.py](../tests/test_runtime_boundary.py) |

## 任务复盘

| 功能 | 操作与参考 |
| --- | --- |
| **复盘真实记录** | 从任务卡、详情或报告中心查看当前可读的工蜂贡献，按快照翻页。<br>[接口](../hive/colony_api.py) · [来源核对](../hive/mission_replay.py) |
| **定位工蜂** | 点击协作图回到最近一次贡献，也可组合工蜂和事件类型筛选。<br>[协作图](../web/src/replay/SwarmMap.tsx) · [时间轴](../web/src/replay/Timeline.tsx) |
| **提案修订对照** | 查看原稿、新稿与对应版本的独立评审，按记录显示裁决。<br>[评审区](../web/src/replay/ReviewPanel.tsx) · [测试](../web/src/replay/model.test.ts) |
| **保存复盘卡** | 在浏览器本地导出当前步骤的 1600 × 900 PNG。<br>[导出](../web/src/replay/SaveCard.tsx) · [示例图片](images/replay-zh.png) |
| **离线演练** | 用 13 步示例体验播放、定位、暂停、变速和中英切换。<br>[使用说明](replay.zh-CN.md) · [构建脚本](../web/scripts/build-replay.mjs) · [后端回归](../tests/test_mission_replay.py) |

## 观察和评审

| 功能 | 操作与参考 |
| --- | --- |
| **三维蜂房** | 单击蜂房查看工蜂，双击定位。按 D 切换自动运镜，按 0 回到全景。<br>[HiveStage](../console/src/ui/HiveStage.tsx) · [HelpOverlay](../console/src/ui/HelpOverlay.tsx) |
| **工蜂详情** | 查看当前工作、近期活动与可见的工具回执。无权查看的任务不会展示私有内容。<br>[Inspector](../console/src/ui/Inspector.tsx) · [测试](../tests/test_public_boundary.py) |
| **执行时间线** | 按 B 打开监测面板，对照时间线、通信矩阵、吞吐量和队列变化。<br>[Deck](../console/src/ui/Deck.tsx) · [telemetry](../console/src/state/telemetry.ts) |
| **任务图** | 在「蜂巢观测」按状态筛选节点，核对工具调用、已验证产物和运行历史。<br>[HiveMonitor](../web/src/pages/HiveMonitor.tsx) · [observability](../hive/observability.py) |
| **共享黑板** | 未决问题、证据、候选版本和异议共同决定下一步工作。<br>[comb](../hive/comb.py) · [swarm](../hive/swarm.py) |
| **独立评审** | 作者自评不计票。同一个人的重复支持不累加。评审要求还包括覆盖度和证据。<br>[swarm](../hive/swarm.py) · [指南](../docs/runtime.zh-CN.md) |
| **迟到的结果** | 已封存目标只记录迟到调用的回执和消耗，结果与票数保持不变。<br>[swarm_publication](../hive/enterprise/swarm_publication.py) · [测试](../tests/test_swarm_publication.py) |

## 资料和证据

| 功能 | 操作与参考 |
| --- | --- |
| **任务附件** | 在新建目标时选择资料或拖入文件。原始输入与工蜂在任务中生成的文件分开管理。<br>[missionFiles](../console/src/api/missionFiles.ts) · [materials](../hive/materials.py) |
| **知识资料** | 导入资料后检索正文片段，沿文件、页码和来源引用回查。读取时重新核对可见性。<br>[KnowledgeLibrary](../web/src/pages/KnowledgeLibrary.tsx) · [knowledge](../hive/knowledge.py) |
| **本机图片识别** | 在具备 Windows OCR 环境时提取任务目录内图片的文字，受工具授权约束。<br>[ocr](../hive/ocr.py) · [测试](../tests/test_ocr.py) |
| **检索服务** | 按需自建检索或正文抓取服务。先确认服务连通、凭据和对应引擎能否返回数据。<br>[指南](../docs/local-search-stack.zh-CN.md) · [search_service](../hive/search_service.py) |
| **来源校验** | 网页证据需要关联成功的访问回执。仅在文本中出现一个 URL 不能证明已经读取该页。<br>[evidence](../hive/evidence.py) · [测试](../tests/test_completion_evidence.py) |
| **报告检索** | 在报告中心按标题或摘要检索。相同标题的多次交付可以结合完成时间区分。<br>[main](../web/src/report/main.tsx) · [model](../web/src/report/model.ts) |
| **报告导出** | 核对验证状态、来源和原始 JSON，下载 Markdown 或 HTML，也可在浏览器中打印为 PDF。<br>[TaskReport](../web/src/report/TaskReport.tsx) · [artifact_proofs](../hive/enterprise/artifact_proofs.py) |

## 经验与复用

| 功能 | 操作与参考 |
| --- | --- |
| **工蜂分工** | 六类初始分工有不同响应阈值。工作反馈会影响后续选择，持续积压和空闲会触发名册调整。<br>[colony](../hive/colony.py) · [测试](../tests/test_colony.py) |
| **动态指令** | 普通任务每轮根据目标、可执行动作和适用经验组合工蜂指令。<br>[genetics](../hive/genetics.py) · [decomposition](../hive/decomposition.py) |
| **经验卡** | 在「经验与演化」查看带来源的方法、适用条件和反馈。撤销和可见性会影响复用。<br>[experience](../hive/experience.py) · [测试](../tests/test_evolution.py) |
| **任务模板** | 在任务详情选择「保存为模板」。定义参数和可见范围，再用新的输入复用目标。<br>[TaskTemplates](../web/src/pages/TaskTemplates.tsx) · [templates](../hive/templates.py) |
| **反复执行与重规划** | 同一资料被反复读取时，检查进展记录和父任务复核，决定是否需要改变方法。<br>[progress](../hive/progress.py) · [测试](../tests/test_convergence.py) |

## 模型与账单

| 功能 | 操作与参考 |
| --- | --- |
| **模型发现** | 在系统设置中选择兼容的服务，获取可用模型列表，选中后测试结构化响应。<br>[Setup](../console/src/ui/Setup.tsx) · [测试](../tests/test_provider_checks.py) |
| **自动选模** | 在「选模与费用」配置优先级、协议、单价与响应目标。可先预览选择，也能为任务指定固定模型。<br>[ModelRouting](../console/src/ui/ModelRouting.tsx) · [model_routing](../hive/model_routing.py) |
| **失败和冷却** | 查看连接状态与冷却情况。固定模型和自动选择使用不同策略，测试通过也可能遇到后续限流。<br>[provider](../hive/provider.py) · [测试](../tests/test_provider_recovery.py) |
| **用量边界** | 普通任务可设置 Token 预算，留空表示当前任务不设上限。授权和服务商限制仍生效。<br>[Tasks](../web/src/pages/Tasks.tsx) · [测试](../tests/test_unlimited_budget.py) |
| **供应商对账** | 下载 CSV 模板，导入供应商账单，复核批次与未能匹配的原因。演练数字不能证明费用节省。<br>[ModelBilling](../console/src/ui/ModelBilling.tsx) · [billing_runs](../hive/billing_runs.py) |

## 工具与权限

| 功能 | 操作与参考 |
| --- | --- |
| **能力工具库** | 按来源和状态筛选能力，查看输入输出契约、依赖和有权查看的近期调用记录。<br>[CapabilityLibrary](../web/src/pages/CapabilityLibrary.tsx) · [测试](../tests/test_capability_catalog.py) |
| **MCP 接入** | 可选 Streamable HTTP、SSE 或 STDIO。保存连接后测试并发现工具，再为可用工具授予访问权。<br>[MCPSettings](../web/src/pages/MCPSettings.tsx) · [mcp_client](../hive/mcp_client.py) |
| **OpenAPI 导入** | 先预览规格中的操作，再选择导入的能力。可导出单项能力配置。<br>[capability_api](../hive/capability_api.py) · [openapi](../hive/openapi.py) |
| **自定义工具** | 为 HTTP 或隔离 Python 能力配置契约和用例，检查验证结果与调用回执。<br>[CapabilityLibrary](../web/src/pages/CapabilityLibrary.tsx) · [capability_catalog](../hive/capability_catalog.py) |
| **长期授权** | 选择工具和适用范围，查看授权是否到期。工具被发现后仍须有有效授权才能用于任务。<br>[Resources](../web/src/pages/Resources.tsx) · [access](../hive/enterprise/tool_read_access.py) |
| **团队可见性** | 选择私有或团队共享。任务详情、工作大屏和持续事件都按用户身份与当前范围展示。<br>[identity](../hive/identity.py) · [测试](../tests/test_identity_stream.py) |

## 执行与恢复

| 功能 | 操作与参考 |
| --- | --- |
| **目标和验收** | 选择模式和授权，逐行写入验收条件。查看任务当前方案、子任务和执行状态。<br>[Tasks](../web/src/pages/Tasks.tsx) · [task_creation](../hive/task_creation.py) |
| **执行流程** | 在工作空间查看流程版本和步骤。编排模式按依赖执行，混合模式容许局部自主工作。<br>[Resources](../web/src/pages/Resources.tsx) · [测试](../tests/test_runtime_recovery.py) |
| **长期目标** | 按时间间隔或事件触发目标。可在工作空间启用、暂停或手动触发。<br>[Resources](../web/src/pages/Resources.tsx) · [runtime](../hive/runtime.py) |
| **任务隔离与中断恢复** | 跟踪目标版本和租约。旧版本或租约失效的执行者无法直接改写当前任务。<br>[store](../hive/store.py) · [测试](../tests/test_distributed_runtime.py) |
| **运行监测** | 查看工作进度、节点状态和维护事件，区分主目标、子节点和当前持有执行租约的工作。<br>[work_screen](../hive/work_screen.py) · [测试](../tests/test_runtime_supervision.py) |
| **多节点移交** | 使用 PostgreSQL 和已校验的共享存储，普通任务可在检查点移交。进行中的模型请求与蜂群个体不随之迁移。<br>[cluster_preflight](../scripts/cluster_preflight.py) · [placement](../hive/placement.py) |
| **并行编码** | 可选 Docker 执行器在独立源码副本中工作。验收通过后检查候选源码和差异补丁。<br>[指南](../docs/swarm-integration.zh-CN.md) · [service](../hive/coding/service.py) |

---

[开始演练](rehearsal.zh-CN.md) · [运行原理](runtime.zh-CN.md) · [提交贡献](../CONTRIBUTING.zh-CN.md) · [私下报告安全问题](../SECURITY.zh-CN.md)
