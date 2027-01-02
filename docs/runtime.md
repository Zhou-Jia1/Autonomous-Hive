# From a goal to a report

[Project](../README.md) · [Run a rehearsal](rehearsal.md) · [简体中文](runtime.zh-CN.md)

Start a [local rehearsal](rehearsal.md), then open the console, work screen and report center in the same browser. They share a session and task records. The console shows individual decisions, the work screen shows progress across goals, and the report center keeps the results.

## What happens after a message

```mermaid
flowchart TD
  U[Message Hive] --> C[Private chat]
  C -->|Direct or Auto answer| A[Reply in the same thread]
  C -->|Swarm or Auto handoff| R[Hybrid root task]
  R --> B[(Shared task state)]
  B -->|Claim a lease| W[Worker]
  W -->|Independent subproblems| S[Child tasks]
  S -->|Verified outputs| B
  W -->|Change of specialty| H[Scoped handoff]
  H -->|Release lease| B
  W -->|Evidence and candidate| V[Independent verification]
  V -->|Revision| B
  V -->|Verified result| A
  W -.->|Optional scoped tool| M[External MCP service]
  M -.->|Receipt| B
```

**Choosing a route.** [Chat](hive-chat.md) can answer a question without constructing a task tree. The worker handling a hybrid task can decide to [split work](../hive/decomposition.py) or [hand off the current task](../hive/specialist.py). A split creates independent child records. A handoff keeps the current task ID, publishes a summary, evidence references, the next specialty and a narrower or equal set of tools, then releases its lease. An eligible worker can take over without waiting for a planning round. The store still serializes claims, enforces grants and rejects stale leases. A fixed workflow step retains its declared dependencies.

**Charging a run.** For each model dispatch the [router](../hive/model_routing.py) checks eligible models and the [ledger](../hive/run_budget.py) reserves a share of the root's available allowance. Work, children and reviews draw from the same balance. A paused run needs a valid budget before a new charge. To check an outcome later, [evaluate the stored run](hive-chat.md#limit-spend-and-evaluate-a-release). This reads evidence without executing a tool again.

**Adding a business tool.** The [shipment example](../integrations/fulfillment/README.md) runs in its own process. The default installation needs no business server, finance database or shipment data. The [boundary test](../tests/test_runtime_boundary.py) covers independent startup, discovery, an actual MCP receipt and disabling the connection. External services own their business rules and transaction guarantees.

## Choose an execution mode

| Entry point and mode | Who chooses what happens next? | Where to look |
| --- | --- | --- |
| Alveary · `colony` | Workers respond to open questions, evidence and proposals on the blackboard. Several workers can contribute at once. | Cells, reviews and work screen |
| Workspace · `hive` | Each turn can act or split work based on the goal, tools, prior material and acceptance criteria. | Parent and child tasks, tool receipts and verification |
| Workspace · `orchestrated` | A plan fixes steps and dependencies. Each step runs when ready, within the defined workflow. | Workflow and step status |
| Workspace · `hybrid` | A dependency plan leaves room for local decisions within steps. | Task tree, plan and artifacts |

`POST /api/tasks` defaults to `hybrid`. The Alveary goal command submits text goals as `colony`. Message Hive uses the conversation routes above. When the task state allows it, the other three modes can switch at turn boundaries. A colony maintains its own roster, contributions and consensus history. Switching a conventional task cannot create that history retroactively.

## Follow a colony mission

1. **Accept the goal.** The [API](../hive/api.py) and [console protocol](../hive/protocol.py) resolve the current team, model and tool grants. A task ID and goal version identify the work in progress. Results from a previous goal version cannot decide the outcome of a revised goal.
2. **Claim work.** The [engine](../hive/swarm.py) reads the [blackboard](../hive/comb.py) to find work such as decomposition, investigation, proposal, review or revision. The [roster](../hive/colony.py) tracks response thresholds, reputation and availability. An eligible idle worker takes a time-limited lease. The execution resources are released when the turn ends.
3. **Record evidence.** A worker uses the context it can see and the tools it can access. The [tool layer](../hive/tools.py) records actions, summaries and receipts. Task files stay in the workspace. Use evidence references to check the originals. Keep private workspaces and raw receipts out of the public repository.
4. **Review a version.** The author cannot count toward approval. Repeated support from the same reviewer counts once. The default is two supporters, or three with acceptance criteria. An explicit `quorum` changes the base threshold. At candidate creation, reaching 80% of the step budget lowers a threshold greater than one by one vote. The recorded threshold for an existing candidate stays fixed as more steps run. Objections, coverage and evidence still matter.
5. **Close the round.** [Publication](../hive/enterprise/swarm_publication.py) checks the contribution, task generation and current proposal again. If the round has already closed before inference, the worker is released without calling the model. If it closes during inference, a valid late contribution can become `superseded`. Usage remains on record and the vote is excluded. On a sealed goal, a late call leaves only a `recorded` receipt. Its result cannot change the delivery, votes or learning thresholds. Invalid leases and access violations are rejected. After [artifact verification](../hive/enterprise/artifact_proofs.py), the result is available in Reports.
6. **Reuse a method.** [Experience](../hive/experience.py) extracts reusable methods from outcomes with provenance and filters them by visibility, applicability and feedback. For ordinary tasks the [GeneCompiler](../hive/genetics.py) combines the goal, permitted actions and relevant experience. Experience cards do not change model weights or publish another user's private work.

## What scales

A new colony starts with 13 workers. Roles bias the response thresholds. Workers can specialize further. Sustained backlog and idle time drive changes within the configured bounds.

| Role | Initial roster | Default range |
| --- | ---: | ---: |
| Orchestrator | 1 | 1–3 |
| Scout | 3 | 1–10 |
| Forager | 2 | 1–10 |
| Builder | 3 | 1–10 |
| Guard | 3 | 2–10 |
| Keeper | 1 | 1–4 |

Roster size, busy workers and simultaneous model calls measure different things. Ordinary task trees use [dynamic decomposition](../hive/decomposition.py), the [runtime](../hive/runtime.py) and their own resource constraints.

## What each view reads

| URL | Source | Scope |
| --- | --- | --- |
| `/console/` | [WebSocket session](../hive/protocol.py) at `/api/hive/ws` | Snapshots and events for the work, metrics and evidence visible to this identity. Visibility can change with task access. |
| `/legacy/` | [HTTP API](../hive/api.py) | Tasks, models, grants, knowledge, tools and experience in the same runtime. Model keys stay on the server. |
| `/work-screen/` | [Work screen](../hive/work_screen.py) at `/api/platform/v1/work-screen` | Aggregates visible work. This original route works independently of the enterprise suite. |
| `/report/` | Verified artifacts, tasks and evidence | Inspect sources or download results. Drafts still in review may change. |
| `/coding/` | [Parallel coding runner](swarm-integration.md) | Optional container and separate project copy. Ordinary colony work can run without them. |

## Deployment and troubleshooting

Quick start uses local SQLite in `.hive/` and runs the API and workers together. Restart from the same directory with the same command. The launcher isolates inherited deployment settings. For an existing deployment, use `python -m hive.cli --help` directly in its dedicated environment.

- **The screen moves but the task does not.** Confirm the team, model and tool grant. Check the goal card, recent events and last tool receipt. With `serve --no-workers` a separate `worker` process must consume the same queue and data.
- **The connection test succeeds but a turn fails.** Inspect the last schema validation, rate limits, model cooldown, budget and tool failures. The adapter connects directly to explicit loopback addresses. Other endpoints use the environment's proxy settings. Resolve the cause before retrying.
- **A report is missing.** Check whether the colony is gathering evidence, resolving an objection or satisfying an acceptance criterion. For completed work, check the account, task and goal version.
- **The estimate and invoice differ.** [Routing](../hive/model_routing.py) uses recorded observations and configured prices. [Reconciliation](../hive/billing.py) requires supplier statements. Rehearsal data and estimates cannot prove savings.
- **You need multiple nodes.** Native deployments can use PostgreSQL through `HIVE_DATABASE_URL`. Review [node registration](../hive/cluster.py) and [volume checks](../hive/volume_fence.py). `worker --queues tasks` handles eligible ordinary tasks only. [Migration](../hive/placement.py) happens at checkpoints. It leaves in-flight model calls and colony members in place. Validate sharing, versions, recovery and access controls in an isolated environment first.

Read the [contribution guide](../CONTRIBUTING.md), [security guidance](../SECURITY.md) and [colony design](COLONY.md). For the exact API, use the local `/docs` and the source matching your version.
