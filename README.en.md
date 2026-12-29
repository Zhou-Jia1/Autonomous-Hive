<h1 align="center"><img src="docs/images/hive.svg" width="100%" alt="Autonomous Hive · Multi-agent runtime"></h1>

<p align="center"><strong>Give the colony a goal. Follow the evidence, the objections and the final report.</strong></p>

<p align="center">
  <a href="https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/Hive-replay.zip"><b>Download mission replay</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/Zhou-Jia1/Autonomous-Hive/releases/tag/v0.2.0"><b>Full release v0.2.0</b></a> &nbsp;·&nbsp;
  <a href="README.md"><b>简体中文</b></a><br>
  <a href="docs/tour.en.md"><b>15 screenshots</b></a> &nbsp;·&nbsp;
  <a href="docs/features.en.md"><b>42 features</b></a> &nbsp;·&nbsp;
  <a href="#quick-start"><b>Quick start</b></a>
</p>

<a href="docs/images/alveary.png"><img src="docs/images/alveary.png" width="100%" alt="The live colony investigates transport options for a community trip"></a>

<p align="center"><sub>Alveary on a local run. A script supplies the model responses. The backend schedules the work, writes files and records votes.</sub></p>

- **Try a simulated colony.** [Download the offline demo](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-offline-demo.zip) (1.2 MB). Extract and open `Hive-demo.html`, then select **验证蜂** (Reviewer). The intro is bilingual and the console is in Chinese. No login or API key is required.
- **Explore the screens.** [Download the v0.1.0 guide](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.1.0/Hive-visual-guide.zip) (5.3 MB). Extract and open `Hive-guide.html`. Zoom in on 15 screenshots and search 37 features in English or Chinese.
- **Run your own tasks.** See [Quick start](#quick-start) to set up the full runtime, models and tools. Reopen a colony mission from its card, task detail or report library.

## v0.2.0 · Why did reviewers reject a proposal that saved ¥180?

[Download the replay](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/Hive-replay.zip), unzip it and open `Hive-replay.html`. Inspect two objections at step 9, choose **View revision**, then save the final card at step 13. No account, API key or network required. [Explore the 13 steps](docs/replay.en.md)

<a href="docs/replay.en.md"><img src="docs/images/replay-en.png" width="100%" alt="Book fair replay card. Seven workers contributed and a second proposal solved the delivery problem."></a>

The sign-in screen also links to the example. For your own colony missions, replay reads recorded contributions without making another model call.

## Who sent the draft back?

> Plan a community trip, compare travel arrangements and propose a backup plan.

The first proposal skipped a risk the colony had identified. **The author cannot vote for their own proposal.** Other workers recorded objections. The builder added a risk assessment and the second version passed. [See the accepted revision](docs/images/revised.png) or [run the exercise](docs/rehearsal.md).

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/vote.png"><img src="docs/images/vote.png" width="100%" alt="Votes on the right show why reviewers rejected the first draft"></a><br>
      <b>01 · The first draft fails review</b><br>The activity feed records the proposal and each objection.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/worker.png"><img src="docs/images/worker.png" width="100%" alt="A scout’s recent activity records the reason for its dissent"></a><br>
      <b>02 · Inspect a voter</b><br>The scout is idle now. Its recent activity still shows why it objected.
    </td>
  </tr>
</table>

## From a goal to a report

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/workspace.png"><img src="docs/images/workspace.png" width="100%" alt="Workspace with task modes, live events and tool settings"></a><br>
      <b>Workspace</b><br>Manage goals, workflows, sources, models and MCP connections.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/overview.png"><img src="docs/images/overview.png" width="100%" alt="Work screen with six local rehearsals, task nodes and reports"></a><br>
      <b>Work screen</b><br>Track goals, worker activity, outstanding issues and deliverables.
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/reports.png"><img src="docs/images/reports.png" width="100%" alt="Searchable archive of completed reports"></a><br>
      <b>Report center</b><br>Search titles and summaries, then reopen a previous delivery.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/report.png"><img src="docs/images/report.png" width="100%" alt="The stargazing report shows the added risk section and export actions"></a><br>
      <b>Report and evidence</b><br>Inspect the raw data, download Markdown or HTML, or print to PDF.
    </td>
  </tr>
</table>

### Follow work on a phone

Tap the gold button to enter a goal, open **任务目标** to follow concurrent tasks and select **查看报告** on a finished task. These narrow browser views show separate stages of a local rehearsal.

<p align="center">
  <a href="docs/images/phone-new.png"><img src="docs/images/phone-new.png" width="30%" alt="Narrow view of the goal form and attachments"></a>
  <a href="docs/images/phone-queue.png"><img src="docs/images/phone-queue.png" width="30%" alt="Two active goals in the mobile queue"></a>
  <a href="docs/images/phone-done.png"><img src="docs/images/phone-done.png" width="30%" alt="Completed goal with a link to the report on mobile"></a>
</p>

[Browse 15 screenshots](docs/tour.en.md) · [Connect a model](docs/tour.en.md#connect-a-model) · [Mobile views](docs/tour.en.md#mobile-views) · [Parallel coding](docs/tour.en.md#parallel-coding)

## Choose how work proceeds

| Mode | When to use it |
| --- | --- |
| `colony` | Several workers investigate, write and review. They claim open work on a shared blackboard. Text goals submitted in Alveary use this mode. |
| `hive` | The scope becomes clearer as work proceeds. Each turn can generate actions or split work into child tasks based on evidence and acceptance criteria. |
| `orchestrated` | The order of operations is known. The runtime follows the plan and executes steps when their dependencies are ready. |
| `hybrid` | A fixed process includes an open problem. Dependencies stay in place while individual steps allow local decisions. This is the default for the ordinary task API. |

Workers start as coordinators, scouts, foragers, builders, reviewers or keepers. Backlog and idle time affect roster size. Feedback changes which work a worker tends to claim. Roster size, active workers and concurrent model calls are separate measurements. [Read the runtime notes](docs/runtime.md) (Chinese).

## Explore by task

| Question | Where to look |
| --- | --- |
| Which source supports this claim? | [Sources and evidence](docs/features.en.md#sources-and-evidence) covers attachments, cited passages, tool receipts and raw artifacts. |
| How can I reuse good work? | [Memory and reuse](docs/features.en.md#memory-and-reuse) covers scoped experience cards and parameterized templates. |
| Which model was selected and what did it cost? | [Models and billing](docs/features.en.md#models-and-billing) includes discovery, connection checks, routing previews and invoice matching. |
| Can agents use my tools? | [Tools and permissions](docs/features.en.md#tools-and-permissions) covers MCP, OpenAPI, custom tools and grants. |
| What happens when a worker stops? | [Execution and recovery](docs/features.en.md#execution-and-recovery) covers recurring goals, isolation, supervision and checkpoint handoff. |
| Can I work on code? | [Swarm integration](docs/swarm-integration.md) runs on a separate copy and requires a configured Docker environment. |

## Quick start

[Download with prebuilt UI](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/Hive-with-ui.zip) · [Source ZIP](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/Hive-source.zip) · [Archive checksums](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.2.0/SHA256SUMS)

Use **Python 3.11+** (3.12 recommended). A source ZIP or Git checkout also needs **Node.js 22.14+** and npm. First launch installs dependencies. With uv installed, the launcher uses the frozen lockfile.

1. In the extracted `Hive` folder or the repository root, run the following command. On Windows, you can also double-click `Start-Hive.cmd`.

   ```sh
   python scripts/start.py
   ```

2. Open [Alveary](http://127.0.0.1:8000/console/) and select **创建账户** to create an account. The launcher listens on localhost and stores data in `.hive/`. To change the port, use `python scripts/start.py --port 8080` and adjust the links below.
3. Press <kbd>S</kbd>. In **模型**, add an OpenAI-compatible model. In **授权**, grant only the tools the job needs. External providers may charge for requests. To rehearse with scripted responses, follow the instructions below instead.
4. Press <kbd>K</kbd> to submit a goal. Click a cell to inspect a worker, or double-click to center it. <kbd>D</kbd> toggles camera tracking and <kbd>T</kbd> opens visual settings. Select **查看报告** on a finished task.

<details>
<summary><b>Run a local exercise without a paid model</b></summary>

Leave the first terminal running. In another terminal in the same directory, run one of the following commands.

```powershell
.\.venv\Scripts\python.exe scripts/rehearsal_model.py --port 8010
```

```sh
.venv/bin/python scripts/rehearsal_model.py --port 8010
```

In **系统设置 → 模型**, enter `http://127.0.0.1:8010/v1`, model `rehearsal-scripted` and an arbitrary non-secret placeholder for the key. Test and save it. In **授权**, allow `files.read` and `files.write`. Submit a text goal in Alveary, such as “Plan a stargazing night and include a weather contingency.” The script deliberately omits a risk in the first draft. Watch for objections, a revision and a final report. The fixture supports colony turns and connection tests only. Switch to your own provider for real questions.

</details>

**Local views after startup**　[3D console](http://127.0.0.1:8000/console/) · [Workspace](http://127.0.0.1:8000/legacy/) · [Work screen](http://127.0.0.1:8000/work-screen/) · [Reports](http://127.0.0.1:8000/report/) · [Coding](http://127.0.0.1:8000/coding/) · [API](http://127.0.0.1:8000/docs)

## How it works

```mermaid
flowchart LR
    A[Goal and grant] --> B[(Blackboard)]
    B --> C[Workers claim tasks]
    C -->|Evidence and drafts| B
    B --> D{Review}
    D -->|Revise| B
    D -->|Accept| E[Report]
    E -.-> F[Experience]
    F -.-> C
```

The blackboard holds structured contributions. The console shows permitted actions, evidence and review comments. Internal reasoning stays private. Experience cards are retrieved by scope and applicability. Model weights stay unchanged.

[Runtime and troubleshooting](docs/runtime.md) · [Colony design](docs/COLONY.md) · [Feature and code index](docs/features.en.md) · [Optional search services](docs/local-search-stack.md) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/Zhou-Jia1/Autonomous-Hive/issues)

<details>
<summary><b>Verify the source and check the license</b></summary>

The public tree contains the original Python runtime, Alveary console and workspace. Separate enterprise, security testing and assistant products, deployment data, accounts and credentials are excluded. Optional services have their own setup.

In a fresh Git clone, run `python scripts/verify_release.py` and `git status --short`. Use `python scripts/verify_release.py --strict` only on a freshly extracted runtime or source ZIP before installation. `SOURCE_MAP.json` records the provenance of each file. `SHA256SUMS` records its digest. The v0.1.0 dashboard demo has its own inventory and [archive digest](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/tag/v0.1.0).

Original material is licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE), [third-party terms](THIRD_PARTY.md) and [security guidance](SECURITY.md). The Swarm integration retains its [MIT license](integrations/swarm/LICENSE).

</details>
