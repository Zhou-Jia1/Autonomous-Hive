# 从一条目标到一份报告

[自主蜂巢](../README.md) · [English](tour.en.md) · [功能与代码](features.md) · [下载演示](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-offline-demo.zip) · [离线图解](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-visual-guide.zip)

这里有 15 张原版界面截图。点图可看原尺寸。桌面和窄屏画面来自多次本地演练，演练脚本负责回答模型请求，实际任务由蜂巢后端运行。第 2 到第 5 张追踪同一次社区出行任务。不同画面中的 Token 和耗时仅反映当次演练。

**新版交互演练**　[跟着 7 只工蜂复盘书展报价](replay.md) · [下载单文件播放器](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/Hive-replay.zip)

[连接模型](#连接模型) · [跟进一份提案](#跟进一份提案) · [多任务管理](#多任务管理) · [报告](#报告) · [移动端](#移动端) · [并行编码](#并行编码)

## 连接模型

### 01　先确认能拿到怎样的回答

在三维控制台按 <kbd>S</kbd> 打开「系统设置 → 模型」。填写服务地址后，选择「获取可用模型」，指定模型，再点「测试模型连接」验证响应。工具的可用范围由「授权」单独管理。

第一次使用可以跟着 [本地演练](rehearsal.md) 配置脚本模型，不用提供真实密钥。想直接点选蜂房，可用 [离线演示](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-offline-demo.zip)，浏览器模拟无需经过这一步。

<a href="images/connection.png"><img src="images/connection.png" width="100%" alt="配置模型、获取列表与测试连接"></a>

## 跟进一份提案

### 02　工蜂从哪里开始调查？

在控制台按 <kbd>K</kbd>，提交「规划一次社区文化之旅，比较交通安排并给出备选方案」。左侧是能看到的工蜂，右侧是任务卡片和动态。画面中央亮起的蜂房与名册中的工蜂相对应。

<a href="images/alveary.png"><img src="images/alveary.png" width="100%" alt="三维控制台中，工蜂正在调查社区文化之旅的交通方案"></a>

### 03　第一版为什么没通过？

查看右侧「蜂巢动态」。初稿已经提出，评审指出它没有权衡调查中发现的风险。该版本未获通过，右下角的主目标仍在进行。**一个候选版本被退回，主任务可以继续。**

<a href="images/vote.png"><img src="images/vote.png" width="100%" alt="右侧的投票记录显示初稿因缺少风险分析被退回"></a>

### 04　是谁提出了异议？

单击左侧侦察蜂，或直接点蜂房。右侧「近期活动」显示了它投出的反对票和理由。就算它已经回到空闲状态，仍可从可见记录了解刚才的贡献。双击可以定位工蜂，按 <kbd>0</kbd> 回到全景。

<a href="images/worker.png"><img src="images/worker.png" width="100%" alt="侦察蜂的近期活动中保留了反对理由"></a>

### 05　下一版改了什么？

右上方的事件显示第二版补上风险评估并通过评审。右下角任务卡现在给出「查看报告」。如果要对照评审门槛、迟到投票和封存规则，阅读 [运行原理](runtime.md) 和 [发布测试](../tests/test_swarm_publication.py)。

<a href="images/revised.png"><img src="images/revised.png" width="100%" alt="候选第二版获得支持，社区文化之旅目标已完成"></a>

## 多任务管理

### 06　我还有哪些任务？

从顶部打开「工作空间」。列表展示目标、状态、执行模式和更新时间。用「全部任务」查历史，用「蜂巢观测」看节点和依赖关系。左侧还能管理长期目标、执行流程、经验、知识、工具和团队。

<a href="images/workspace.png"><img src="images/workspace.png" width="100%" alt="工作空间的任务、模式、实时事件与工具入口"></a>

### 07　哪些目标需要关注？

进入「工作大屏」，先看主任务、活跃执行节点、待处理事项和已保存成果，再点某行进入详情。截图中 6 个主任务已经完成。活跃节点为 0 反映当时没有节点持有执行租约。页面遵循登录身份的读取权限。

<a href="images/overview.png"><img src="images/overview.png" width="100%" alt="工作大屏汇总六次本地演练的可见任务、节点与已交付报告"></a>

## 报告

### 08　关闭任务卡后怎么找回成果？

打开「报告中心」，按标题或摘要检索。多次执行相同标题时，结合完成时间和摘要选择对应的交付。临时草稿与最终成果有不同状态。

<a href="images/reports.png"><img src="images/reports.png" width="100%" alt="报告中心按任务标题或摘要检索交付报告"></a>

### 09　查证据、下载和打印

这次观星夜演练的摘要说明已补充风险评估，正文也保留了演练标记。切换到「原始数据」核对结果。可以下载 Markdown、网页版或原始 JSON，也能通过浏览器打印为 PDF。

<a href="images/report.png"><img src="images/report.png" width="100%" alt="观星夜演练报告显示已补充风险说明和多种导出方式"></a>

## 移动端

### 10–12　新建目标、跟进两项并行工作、查看交付

右上角金色按钮打开目标输入框，支持添加资料。底部「任务目标」可以查看每项工作的进度。完成的卡片上有「查看报告」。以下画面来自 390 × 844 的窄屏浏览器。

<p align="center">
  <a href="images/phone-new.png"><img src="images/phone-new.png" width="30%" alt="窄屏命令面板，输入目标或添加附件"></a>
  <a href="images/phone-queue.png"><img src="images/phone-queue.png" width="30%" alt="窄屏显示读书会和观星夜两项活动正在并行推进"></a>
  <a href="images/phone-done.png"><img src="images/phone-done.png" width="30%" alt="窄屏已完成任务的查看报告按钮"></a>
</p>

### 13–14　切换到工作大屏和报告中心

左图看工作量和进度，右图搜索报告。这些页面与桌面版共享登录身份和任务权限。

<p align="center">
  <a href="images/phone-board.png"><img src="images/phone-board.png" width="34%" alt="窄屏工作大屏中的负荷和交付概览"></a>
  <a href="images/phone-reports.png"><img src="images/phone-reports.png" width="34%" alt="窄屏报告搜索与打开入口"></a>
</p>

## 并行编码

### 15　在独立源码副本中执行编码任务

「并行编码」页面用于选择模型和工具授权、上传源码 ZIP、保存快照、填写目标与验收条件。图中执行环境仍待准备，仅展示入口。运行需要单独部署 Docker 执行器，并具备相应授权。如何检查候选源码和差异补丁，见 [Swarm 集成指南](swarm-integration.md)。

<a href="images/coding.png"><img src="images/coding.png" width="100%" alt="并行编码的授权、模型、源码快照与开发目标表单"></a>

---

[回到首页](../README.md) · [按问题找功能](features.md) · [复现一次演练](rehearsal.md) · [下载完整版](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/tag/v0.2.0)
