<h1 align="center"><img src="docs/images/hive.svg" width="100%" alt="Autonomous Hive · Open-source multi-agent runtime"></h1>

<p align="center"><strong>Give a team of AI agents one goal. Watch them gather evidence, challenge a draft and deliver a report.</strong></p>

<p align="center">
  <a href="https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-offline-demo.zip"><b>Try the 3D demo</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-replay.zip"><b>Replay a decision</b></a> &nbsp;·&nbsp;
  <a href="#quick-start"><b>Run locally</b></a> &nbsp;·&nbsp;
  <a href="README.zh-CN.md"><b>简体中文</b></a>
</p>

<a href="docs/tour.md"><img src="docs/images/en/demo.jpg" width="100%" alt="Alveary shows a simulated colony with a live task list, worker cells and a timeline of activity"></a>

<p align="center"><sub>Alveary · Offline simulation with synthetic activity. Select a worker to see its assignment.</sub></p>

Autonomous Hive is a self-hosted Python runtime for multi-agent work. Workers claim tasks on a shared blackboard, attach evidence and review proposals. Open a finished mission to see **who objected, what changed and which version passed**.

[24 screenshots](docs/tour.md) · [50 features and their source files](docs/features.md) · [Architecture](docs/runtime.md) · [Release v0.5.0](https://github.com/sionmodis/Autonomous-Hive/releases/tag/v0.5.0)

## One platform, from the first message to approval

**v0.5.0** brings the assistant, business workspaces and defensive reviews into this repository. Run one command, create your own account and open **Apps** in the hive. The [source](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-source.zip) and [prebuilt download](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-with-ui.zip) have the same functionality.

| [Choose an application](docs/platform.md) | [Create an assistant](hive/assistant/README.md) |
| --- | --- |
| [![The eight applications in Alveary](docs/images/platform/apps.jpg)](docs/images/platform/apps.jpg) | [![New digital assistant workspace](docs/images/platform/assistant.jpg)](docs/images/platform/assistant.jpg) |
| [**Run an organization**](hive/platform_v1/) | [**Connect work to approvals**](hive/enterprise/) |
| [![Operations, organization and job assignments](docs/images/platform/operations.jpg)](docs/images/platform/operations.jpg) | [![Enterprise apps, cases, records and approvals](docs/images/platform/business.jpg)](docs/images/platform/business.jpg) |

Screens show a fresh local workspace. Both English and Chinese hive consoles are included. The business, assistant and security interfaces currently use Chinese. [First run and data boundaries](docs/platform.md) · [Defensive evidence review](hive/security_workbench/) · [Planned vs. published routes](docs/platform-routes.csv)

## Talk to the hive

Type in **Message Hive** below the colony. **Direct** answers in chat, **Auto** can hand work to the hive, and **Swarm** starts a hybrid task. The same root carries the assignment and its budget through each handoff.

| Try it | Follow the implementation |
| --- | --- |
| Send a message and watch a specialist take over | [Local rehearsal without an API key](docs/hive-chat.md#try-a-handoff-without-an-api-key) |
| Keep approved preferences across private chats | [Memory controls](console/src/ui/chat/MemoryPanel.tsx) |
| Set a token limit or spend ceiling for one run | [Reservations and model routing](docs/hive-chat.md#limit-spend-and-evaluate-a-release) |
| Check saved evidence and stop a release on regression | [Batch evaluation](scripts/evaluate_runs.py) |
| Bring in shipment facts on demand | [Standalone read-only MCP service](integrations/fulfillment/README.md) |

The offline demo uses an in-memory script. Persistent chat and task dispatch require the local runtime. Spend limits use configured rates. Check your provider invoice for actual charges.

## Choose your first run

| What you want to do | Download | After extracting |
| --- | --- | --- |
| Explore a simulated colony | [3D demo](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-offline-demo.zip) | Open `Hive-demo.html`, choose **Try the demo** and select a cell. |
| Inspect a decision step by step | [Mission replay](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-replay.zip) | Open `Hive-replay.html` and jump to step 9. |
| Search the illustrated guide | [Visual guide](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-visual-guide.zip) | Open `Hive-guide.html` to browse screenshots and features. |
| Run your own tasks | [Hive with prebuilt UI](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-with-ui.zip) | Run `python scripts/start.py` and follow [Quick start](#quick-start). |

The first three downloads work offline without an account or API key. The full runtime can use the [scripted local model](docs/rehearsal.md) or your own provider. The interface and docs open in English. The demo introduction, replay and visual guide also offer Chinese. Your own content stays in its original language.

## Why did the cheaper printer lose?

A book fair needs 600 guides in 48 hours. Printer A is ¥180 cheaper but takes 72 hours. Two workers catch the missed deadline. At step 9, read their objections. Select **View revision** to compare the bids. At step 13, see why the team picked B and save the decision as a PNG.

<a href="docs/replay.md"><img src="docs/images/en/returned.jpg" width="100%" alt="At step 9 two reviewers object to a quote that would arrive 24 hours late"></a>

[Compare proposals](docs/images/en/revision.jpg) · [See the recorded verdict](docs/images/en/approved.jpg) · [Read the final report](docs/images/en/report.jpg) · [Replay controls and API](docs/replay.md)

## Who sent the draft back?

> Plan a community trip. Compare two routes and include a backup plan.

In this [local rehearsal](docs/rehearsal.md), a script supplies the model responses. Hive schedules the work, writes a local note and records the votes. The first proposal overlooks a risk. Its author cannot approve it. A Guard objects, a Builder revises the answer and the colony approves the new proposal.

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/en/live-revision.jpg"><img src="docs/images/en/live-revision.jpg" width="100%" alt="A Guard objects to the draft while a Builder works on a replacement"></a><br>
      <b>01 · Follow a rejected draft</b><br>The activity feed records the objection. The goal stays open.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/en/inspector.jpg"><img src="docs/images/en/inspector.jpg" width="100%" alt="The Guard's recent activity records an objection and a later approval"></a><br>
      <b>02 · Inspect a worker</b><br>Open its recent activity to see how it voted on each proposal.
    </td>
  </tr>
</table>

## From a goal to a report

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/en/monitor.jpg"><img src="docs/images/en/monitor.jpg" width="100%" alt="A task and its file write are linked to a verified result"></a><br>
      <b>Task graph</b><br>Trace an artifact back to the task and tool receipt that produced it.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/en/overview.jpg"><img src="docs/images/en/overview.jpg" width="100%" alt="Work screen showing the visible goals and their delivery status"></a><br>
      <b>Work screen</b><br>Track open goals, active workers and completed deliveries.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/en/reports.jpg"><img src="docs/images/en/reports.jpg" width="100%" alt="Searchable report archive"></a><br>
      <b>Report center</b><br>Search titles or summaries, then reopen a report or its replay.
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/en/report.jpg"><img src="docs/images/en/report.jpg" width="100%" alt="Cost and delivery time for each printer in the book fair report"></a><br>
      <b>Report and evidence</b><br>Review source data, download Markdown or HTML, or print to PDF.
    </td>
  </tr>
</table>

### Follow work on a phone

Enter a goal with the gold button, tap **Objectives** to follow it and choose **View report** on a completed mission. These narrow browser views come from separate stages of the rehearsal.

<p align="center">
  <a href="docs/images/en/phone-new.jpg"><img src="docs/images/en/phone-new.jpg" width="30%" alt="Enter a goal and attach files"></a>
  <a href="docs/images/en/phone-objectives.jpg"><img src="docs/images/en/phone-objectives.jpg" width="30%" alt="Open a completed task, report or replay"></a>
  <a href="docs/images/en/phone-reports.jpg"><img src="docs/images/en/phone-reports.jpg" width="30%" alt="Find reports from a phone"></a>
</p>

[Connect a model](docs/tour.md#connect-a-model) · [Workspace](docs/tour.md#manage-work) · [Mobile views](docs/tour.md#mobile-views) · [Parallel coding](docs/tour.md#parallel-coding)

## Choose how work proceeds

| Mode | When to use it |
| --- | --- |
| `colony` | Several workers investigate, write and review. They claim open work on a shared blackboard. Text goals submitted in Alveary use this mode. |
| `hive` | The scope becomes clearer as work proceeds. Each turn can generate actions or split work into child tasks based on evidence and acceptance criteria. |
| `orchestrated` | The order of operations is known. The runtime follows the plan and executes steps when their dependencies are ready. |
| `hybrid` | A fixed process includes an open problem. Dependencies stay in place while individual steps allow local decisions. This is the default for the ordinary task API. |

The roster starts with six roles. Orchestrators plan, Scouts investigate, Foragers gather evidence, Builders draft, Guards check proposals and Keepers record lessons. Backlog and idle time affect roster size. Feedback changes which work a worker tends to claim. Roster size, active workers and concurrent model calls are separate measurements. [Read the runtime notes](docs/runtime.md).

## Explore by task

| Question | Where to look |
| --- | --- |
| Which source supports this claim? | [Sources and evidence](docs/features.md#sources-and-evidence) covers attachments, cited passages, tool receipts and raw artifacts. |
| How can I reuse good work? | [Memory and reuse](docs/features.md#memory-and-reuse) covers scoped experience cards and parameterized templates. |
| Which model was selected and what did it cost? | [Models and billing](docs/features.md#models-and-billing) includes discovery, connection checks, routing previews and invoice matching. |
| Can agents use my tools? | [Tools and permissions](docs/features.md#tools-and-permissions) covers MCP, OpenAPI, custom tools and grants. |
| What happens when a worker stops? | [Execution and recovery](docs/features.md#execution-and-recovery) covers recurring goals, isolation, supervision and checkpoint handoff. |
| Can I work on code? | [Swarm integration](docs/swarm-integration.md) runs on a separate copy and requires a configured Docker environment. |

## Quick start

[Download with prebuilt UI](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-with-ui.zip) · [Source ZIP](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-source.zip) · [Archive checksums](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/SHA256SUMS)

Use **Python 3.11+** (3.12 recommended). A source ZIP or Git checkout also needs **Node.js 22.14+** and npm. First launch installs dependencies. With uv installed, the launcher uses the frozen lockfile.

1. In the extracted `Hive` folder or the repository root, run the following command. On Windows, you can also double-click `Start-Hive.cmd`.

   ```sh
   python scripts/start.py
   ```

2. Open [Alveary](http://127.0.0.1:8000/console/) and select **Create account** to create an account. The launcher listens on localhost and stores data in `.hive/`. To change the port, use `python scripts/start.py --port 8080` and adjust the links below.
3. Press <kbd>S</kbd>. In **Model**, add an OpenAI-compatible model. In **Authorization**, grant only the tools the job needs. External providers may charge for requests. To rehearse with scripted responses, follow the instructions below instead.
4. Press <kbd>K</kbd> to submit a goal. Click a cell to inspect a worker, or double-click to center it. <kbd>D</kbd> toggles camera tracking and <kbd>T</kbd> opens visual settings. Select **View report** on a finished task.

<details>
<summary><b>Run a local exercise without a paid model</b></summary>

Leave the first terminal running. In another terminal in the same directory, run one of the following commands.

```powershell
.\.venv\Scripts\python.exe scripts/rehearsal_model.py --port 8010
```

```sh
.venv/bin/python scripts/rehearsal_model.py --port 8010
```

In **Hive settings → Model**, enter `http://127.0.0.1:8010/v1`, model `rehearsal-scripted` and an arbitrary non-secret placeholder for the key. Use **Test connection** and **Save model**. In **Authorization**, create a grant with only `files.read` and `files.write`. Submit a text goal in Alveary, such as “Plan a stargazing night and include a weather contingency.” The script deliberately omits a risk in the first draft. Watch for objections, a revision and a final report. The fixture supports colony turns and connection tests only. Switch to your own provider for real questions.

</details>

**Local views after startup**

[3D console](http://127.0.0.1:8000/console/) · [Assistant](http://127.0.0.1:8000/assistant/) · [Operations](http://127.0.0.1:8000/platform/) · [Enterprise](http://127.0.0.1:8000/enterprise/) · [Security](http://127.0.0.1:8000/security/) · [Workspace](http://127.0.0.1:8000/legacy/) · [Work screen](http://127.0.0.1:8000/work-screen/) · [Reports](http://127.0.0.1:8000/report/) · [Coding](http://127.0.0.1:8000/coding/) · [API](http://127.0.0.1:8000/docs)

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

[Runtime and troubleshooting](docs/runtime.md) · [Colony design](docs/COLONY.md) · [Feature and code index](docs/features.md) · [Optional search services](docs/local-search-stack.md) · [Contributing](CONTRIBUTING.md) · [Issues](https://github.com/sionmodis/Autonomous-Hive/issues)

<details>
<summary><b>Verify the source and check the license</b></summary>

This repository includes the runtime, both consoles, assistant, orchestration, operations, enterprise applications and defensive security workspace. The release excludes private data, accounts, credentials and external software without redistribution rights. Optional services need their own setup. The [capability guide](docs/platform.md#verify-coverage) distinguishes design targets, actual routes and business acceptance.

In a fresh Git clone, run `python scripts/verify_release.py` and `git status --short`. Use `python scripts/verify_release.py --strict` only on a freshly extracted runtime or source ZIP before installation. `SOURCE_MAP.json` records the source inventory and file digests. `SHA256SUMS` records its digest. See [build and verification instructions](docs/releases.md). The [release checksums](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/SHA256SUMS) cover all five ZIP downloads.

Original material is licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE), [third-party terms](THIRD_PARTY.md) and [security guidance](SECURITY.md). The Swarm integration retains its [MIT license](integrations/swarm/LICENSE).

</details>
