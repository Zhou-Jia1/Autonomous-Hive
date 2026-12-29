# From a goal to a report

[Autonomous Hive](../README.en.md) · [简体中文](tour.md) · [Feature and code index](features.en.md) · [Offline demo](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-offline-demo.zip) · [Offline guide](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-visual-guide.zip)

These 15 screenshots come from local rehearsals in the original Chinese interface. Select an image to inspect it at full size. A script supplies model answers while the Python backend runs the tasks. Screens 2–5 cover one continuous trip-planning run. Other screens come from separate exercises. Timing and token figures apply only to those runs.

**New interactive example**　[Follow seven workers through a print decision](replay.en.md) · [Download the player](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/Hive-replay.zip)

[Connect a model](#connect-a-model) · [Follow a proposal](#follow-a-proposal) · [Manage work](#manage-work) · [Reports](#reports) · [Mobile views](#mobile-views) · [Parallel coding](#parallel-coding)

## Connect a model

### 01　Confirm the model can respond

In Alveary, press <kbd>S</kbd> for **系统设置** and open **模型**. Enter the endpoint, use **获取可用模型** to list available models and **测试模型连接** to test the selected model. Configure tool access separately under **授权**.

To rehearse without a paid service, see the [English setup instructions](../README.en.md#quick-start). The standalone [offline demo](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-offline-demo.zip) skips setup and simulates work in the browser.

<a href="images/connection.png"><img src="images/connection.png" width="100%" alt="Model endpoint, discovery and connection test"></a>

## Follow a proposal

### 02　Where does the investigation start?

Press <kbd>K</kbd> and give the colony a goal. The example asks for travel arrangements and a backup plan for a community trip. The roster on the left corresponds to the cells in the center. The right side shows events and task cards.

<a href="images/alveary.png"><img src="images/alveary.png" width="100%" alt="The live colony investigates transport options for a community trip"></a>

### 03　Why did the first proposal fail?

Look for **蜂巢动态** in the top right. Reviewers object because the draft does not weigh risks raised during the investigation. The proposal fails review. The goal in the lower right remains in progress, leaving the colony free to revise the proposal.

<a href="images/vote.png"><img src="images/vote.png" width="100%" alt="Votes on the right show why reviewers rejected the first draft"></a>

### 04　Who raised the objection?

Select a scout in the roster or click its cell. **近期活动** shows the vote and the reason it gave. The scout is now idle, but its recent activity remains visible. Double-click a worker to focus it and press <kbd>0</kbd> to return to the full view.

<a href="images/worker.png"><img src="images/worker.png" width="100%" alt="A scout’s recent activity records the reason for its dissent"></a>

### 05　What changed in the revision?

The upper-right feed shows that version two added a risk assessment and reached consensus. The task card now offers **查看报告**. For quorum rules and the treatment of votes that arrive after publication, see the [runtime guide](runtime.md) and [publication tests](../tests/test_swarm_publication.py).

<a href="images/revised.png"><img src="images/revised.png" width="100%" alt="The second proposal reaches consensus and the trip task completes"></a>

## Manage work

### 06　Which tasks are still open?

Use **工作空间** for a list of goals, modes, states and last updates. **全部任务** opens task history. **蜂巢观测** shows nodes and dependencies. The sidebar links to recurring goals, workflows, memory, knowledge, tools and team settings.

<a href="images/workspace.png"><img src="images/workspace.png" width="100%" alt="Workspace with task modes, live events and tool settings"></a>

### 07　What needs attention?

Open **工作大屏** to compare main tasks, active execution nodes, items requiring attention and saved deliverables. All six goals shown here finished, so no node held an active execution lease at the time. The view respects the signed-in account’s access.

<a href="images/overview.png"><img src="images/overview.png" width="100%" alt="Work screen with six local rehearsals, task nodes and reports"></a>

## Reports

### 08　Where does a finished report go?

Search **报告中心** by title or summary. For repeated runs of the same goal, compare completion times and summaries to pick the right delivery. Check its status before relying on the result.

<a href="images/reports.png"><img src="images/reports.png" width="100%" alt="Searchable archive of completed reports"></a>

### 09　Inspect and export the result

The stargazing example shows the added risk assessment and keeps its rehearsal label. Switch to **原始数据** to inspect the structured result. Download Markdown, HTML or raw JSON, or use the browser print dialog to save a PDF.

<a href="images/report.png"><img src="images/report.png" width="100%" alt="The stargazing report shows the added risk section and export actions"></a>

## Mobile views

### 10–12　Submit, follow concurrent tasks and open a delivery

The gold button opens the goal and attachment form. **任务目标** shows work in progress. A finished task links directly to **查看报告**. These captures use a 390 × 844 browser viewport.

<p align="center">
  <a href="images/phone-new.png"><img src="images/phone-new.png" width="30%" alt="Narrow view of the goal form and attachments"></a>
  <a href="images/phone-queue.png"><img src="images/phone-queue.png" width="30%" alt="Two active goals in the mobile queue"></a>
  <a href="images/phone-done.png"><img src="images/phone-done.png" width="30%" alt="Completed goal with a link to the report on mobile"></a>
</p>

### 13–14　Check workload and search reports

The work screen on the left and the report center on the right share the desktop account and task permissions.

<p align="center">
  <a href="images/phone-board.png"><img src="images/phone-board.png" width="34%" alt="Mobile overview of workload and deliveries"></a>
  <a href="images/phone-reports.png"><img src="images/phone-reports.png" width="34%" alt="Report search and reading on mobile"></a>
</p>

## Parallel coding

### 15　Work on a separate source snapshot

Select a model and a tool grant, upload a ZIP, save a source snapshot and define the goal and acceptance criteria. The screenshot shows the setup form with the execution environment still pending. Running a job requires a separate Docker executor and permissions. See the [Swarm integration guide](swarm-integration.md) for setup and reviewing the candidate archive and patch.

<a href="images/coding.png"><img src="images/coding.png" width="100%" alt="Optional coding workspace with grant, model, source snapshot and goal fields"></a>

---

[Back to the project](../README.en.md) · [Feature index](features.en.md) · [Run the exercise](../README.en.md#quick-start) · [Full release](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/tag/v0.2.0)
