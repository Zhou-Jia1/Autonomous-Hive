# 从一条目标到一份报告

[项目首页](../README.zh-CN.md) · [English](tour.md) · [功能索引](features.zh-CN.md) · [本地演练](rehearsal.zh-CN.md) · [下载离线图解](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.4.0/Hive-visual-guide.zip)

以下 24 张图片来自英文版。前两张展示浏览器模拟。其余为本机演练环境，使用合成数据和脚本回复。界面上的耗时与用量仅供演示。点击图片可查看原图。

[离线体验](#离线体验) · [连接模型](#连接模型) · [跟进一份提案](#跟进一份提案) · [复盘决策](#复盘决策) · [多任务管理](#多任务管理) · [报告](#报告) · [移动端](#移动端) · [并行编码](#并行编码)

## 离线体验

### 01 · 无需账号即可开始

打开 Hive-demo.html，先了解六类工蜂的分工。首页可以切换中文，选择 Try the demo 进入英文演示。

<a href="images/en/landing.jpg"><img src="images/en/landing.jpg" width="100%" alt="无需账号即可开始"></a>

### 02 · 观察模拟蜂巢

从右侧选择目标，点击蜂房查看对应工蜂。Simulated data 表示浏览器模拟，图表和控件可以交互。

<a href="images/en/demo.jpg"><img src="images/en/demo.jpg" width="100%" alt="观察模拟蜂巢"></a>

## 连接模型

### 03 · 验证结构化输出

在实时控制台按 S，点 List models 选择模型，点 Test connection 验证结构化输出后再保存。图中使用本地脚本和占位密钥。

<a href="images/en/connection.jpg"><img src="images/en/connection.jpg" width="100%" alt="验证结构化输出"></a>

## 跟进一份提案

### 04 · 描述要交付的结果

按 K 输入目标。示例要为社区出行比较两条路线并提供备选方案。检查预览后点 Run。

<a href="images/en/new-objective.jpg"><img src="images/en/new-objective.jpg" width="100%" alt="描述要交付的结果"></a>

### 05 · 找到正在工作的验证蜂

Live 表示已经连接本地后端。第一版正在评审，左侧 Guard 一栏显示正在核对方案的工蜂。

<a href="images/en/live-return.jpg"><img src="images/en/live-return.jpg" width="100%" alt="找到正在工作的验证蜂"></a>

### 06 · 查看反对理由

验证蜂指出方案没有权衡已知风险。提案被退回，目标仍在运行，构建蜂正在修订。

<a href="images/en/live-revision.jpg"><img src="images/en/live-revision.jpg" width="100%" alt="查看反对理由"></a>

### 07 · 查看工蜂的行动

点击 Activity 中的投票。右侧 Recent activity 可核对同一只验证蜂先反对、再支持的记录及理由。

<a href="images/en/inspector.jpg"><img src="images/en/inspector.jpg" width="100%" alt="查看工蜂的行动"></a>

### 08 · 打开交付物

评审通过后，目标卡提供查看报告、复盘和任务详情的入口。离开大屏后仍可回到报告中心。

<a href="images/en/live-delivered.jpg"><img src="images/en/live-delivered.jpg" width="100%" alt="打开交付物"></a>

## 复盘决策

### 09 · 第 9 步 · 更便宜的报价无法按时送达

书展示例需要在 48 小时内收到 600 份指南。低价方案耗时 72 小时，右侧有两条反对意见。

<a href="images/en/returned.jpg"><img src="images/en/returned.jpg" width="100%" alt="第 9 步 · 更便宜的报价无法按时送达"></a>

### 10 · 第 10 步 · 新版重新计票

选择 View revision 对比两个版本。新版兼顾预算和交付期限，投票从零开始。

<a href="images/en/revision.jpg"><img src="images/en/revision.jpg" width="100%" alt="第 10 步 · 新版重新计票"></a>

### 11 · 第 13 步 · 核对通过记录

两名评审均支持新版，写入裁定记录后才显示通过。点 Save PNG 可保存这一步的本地图片。

<a href="images/en/approved.jpg"><img src="images/en/approved.jpg" width="100%" alt="第 13 步 · 核对通过记录"></a>

## 多任务管理

### 12 · 回到最近任务

在工作空间查看近期任务、用量和报告入口，并进入模型、授权、工具与知识等页面。

<a href="images/en/workspace-wide.jpg"><img src="images/en/workspace-wide.jpg" width="100%" alt="回到最近任务"></a>

### 13 · 核查工具回执

在 Hive monitor 勾选 Tool calls。图中可见一次文件写入和已完成的出行目标共同关联到已验证的产物。

<a href="images/en/monitor.jpg"><img src="images/en/monitor.jpg" width="100%" alt="核查工具回执"></a>

### 14 · 核查可用工具

浏览能力库和使用要求。工具安装后仍需按任务授权。

<a href="images/en/tools.jpg"><img src="images/en/tools.jpg" width="100%" alt="核查可用工具"></a>

### 15 · 连接 MCP 服务

在 MCP 设置添加可信服务。点 Test and discover 获取工具列表，再选择可供任务使用的工具。

<a href="images/en/mcp.jpg"><img src="images/en/mcp.jpg" width="100%" alt="连接 MCP 服务"></a>

### 16 · 检查工作量

工作大屏汇总当前账号可见的目标、活跃节点和交付状态。进入具体任务可核查状态变化。

<a href="images/en/overview.jpg"><img src="images/en/overview.jpg" width="100%" alt="检查工作量"></a>

## 报告

### 17 · 找回历史成果

按标题或摘要搜索。已完成的蜂群任务可以直接阅读报告或打开复盘。

<a href="images/en/reports.jpg"><img src="images/en/reports.jpg" width="100%" alt="找回历史成果"></a>

### 18 · 核对交付数字

印刷报价表列出决策依据。乙方案花费 1,770 元，提前 12 小时送达。可查看原始数据，下载 Markdown 或 HTML，也可打印为 PDF。

<a href="images/en/report.jpg"><img src="images/en/report.jpg" width="100%" alt="核对交付数字"></a>

## 移动端

### 19 · 输入目标

点击金色按钮输入目标或添加附件，核对 Run 上方的待提交内容。

<a href="images/en/phone-new.jpg"><img src="images/en/phone-new.jpg" width="310" alt="输入目标"></a>

### 20 · 核对交付

打开 Objectives，在已完成任务中选择 View report 或 Replay。

<a href="images/en/phone-objectives.jpg"><img src="images/en/phone-objectives.jpg" width="310" alt="核对交付"></a>

### 21 · 查看最近工作

窄屏工作空间把任务计数和最近的交付入口放在同一页。

<a href="images/en/phone-workspace.jpg"><img src="images/en/phone-workspace.jpg" width="310" alt="查看最近工作"></a>

### 22 · 查看工作大屏

通过搜索框或工作类型筛选缩小查看范围。

<a href="images/en/phone-board.jpg"><img src="images/en/phone-board.jpg" width="310" alt="查看工作大屏"></a>

### 23 · 检索历史报告

通过手机检索交付物，重新查看评审过程。

<a href="images/en/phone-reports.jpg"><img src="images/en/phone-reports.jpg" width="310" alt="检索历史报告"></a>

## 并行编码

### 24 · 先确认执行环境

编码功能会处理独立的源码副本。图中的本机容器执行器尚未就绪。提交前需要配置 Docker 和执行镜像。

<a href="images/en/coding.jpg"><img src="images/en/coding.jpg" width="100%" alt="先确认执行环境"></a>

[部署编码执行器](swarm-integration.zh-CN.md) · [运行原理](runtime.zh-CN.md) · [任务复盘](replay.zh-CN.md)
