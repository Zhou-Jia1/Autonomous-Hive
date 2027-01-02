# Feature and code index

[Home](../README.md) · [Screenshots](tour.md) · [简体中文](features.zh-CN.md) · [Offline guide](https://github.com/sionmodis/Autonomous-Hive/releases/download/v0.5.0/Hive-visual-guide.zip)

Follow 50 tasks and mechanisms to their UI, implementation or tests. Each reference opens a file in this repository. External models, search engines and Docker executors need separate configuration.

[Chat](#chat-handoffs-and-evaluation) · [Mission replay](#mission-replay) · [Observation and review](#observation-and-review) · [Sources and evidence](#sources-and-evidence) · [Memory and reuse](#memory-and-reuse) · [Models and billing](#models-and-billing) · [Tools and permissions](#tools-and-permissions) · [Execution and recovery](#execution-and-recovery)

## Chat, handoffs and evaluation

| Feature | Usage and source |
| --- | --- |
| **Hive Chat** | Ask a question on the 3D console, open a private thread, or delegate with the same turn ID.<br>[HiveConversation.tsx](../console/src/ui/chat/HiveConversation.tsx) · [runner.py](../hive/dialogue/runner.py) |
| **Preferences** | Save, edit and forget work preferences. Recurring requests can suggest a habit for approval.<br>[preferences.py](../hive/dialogue/preferences.py) · [MemoryPanel.tsx](../console/src/ui/chat/MemoryPanel.tsx) |
| **Live recovery** | Stream a response, recover from a durable cursor and resume after a provider error.<br>[transport.py](../hive/dialogue/transport.py) · [test_dialogue_transport.py](../tests/test_dialogue_transport.py) |
| **Specialist handoffs** | Pass a compact packet to the next lease without expanding tools or forking another objective.<br>[specialist.py](../hive/specialist.py) · [test_specialist.py](../tests/test_specialist.py) |
| **Run budgets** | Reserve tokens and estimated spend across children and reviews. Choose a lower-cost eligible route when the preferred one no longer fits.<br>[run_budget.py](../hive/run_budget.py) · [test_run_budget.py](../tests/test_run_budget.py) |
| **Replay evaluation** | Check delivery, expected fields and regressions against a recorded baseline. No model calls.<br>[replay_eval.py](../hive/replay_eval.py) · [Evaluation.tsx](../web/src/replay/Evaluation.tsx) |
| **Batch evaluation** | Use a failing exit code to stop a release if a saved run fails its checks.<br>[evaluate_runs.py](../scripts/evaluate_runs.py) · [test_eval_batch.py](../tests/test_eval_batch.py) |
| **Optional business adapter** | Connect a standalone MCP service for read-only shipment facts. Verify discovery and removal.<br>[server.py](../integrations/fulfillment/server.py) · [test_runtime_boundary.py](../tests/test_runtime_boundary.py) |

## Mission replay

| Feature | How to use it and where to look |
| --- | --- |
| **Recorded work** | Inspect visible contributions from a card, task or report library and page through a pinned snapshot.<br>[Route](../hive/colony_api.py) · [Provenance checks](../hive/mission_replay.py) |
| **Worker navigation** | Click a node to return to a contribution or filter by worker and event type.<br>[Map](../web/src/replay/SwarmMap.tsx) · [Timeline](../web/src/replay/Timeline.tsx) |
| **Compare proposals** | See what changed, follow independent reviews for each version and wait for the recorded verdict.<br>[Review](../web/src/replay/ReviewPanel.tsx) · [Tests](../web/src/replay/model.test.ts) |
| **Save a replay card** | Export a 1600 × 900 PNG at the current step in your browser.<br>[Export](../web/src/replay/SaveCard.tsx) · [Example](images/replay-en.png) |
| **Offline rehearsal** | Play, pause, scrub and change speed or language in a 13-step example.<br>[Guide](replay.md) · [Builder](../web/scripts/build-replay.mjs) · [Runtime test](../tests/test_mission_replay.py) |

## Observation and review

| Feature | What to try and where to look |
| --- | --- |
| **3D colony** | Click to inspect a worker, double-click to center it, use D for camera tracking and 0 to fit the colony.<br>[HiveStage](../console/src/ui/HiveStage.tsx) · [HelpOverlay](../console/src/ui/HelpOverlay.tsx) |
| **Worker detail** | Inspect assignments, recent activity and tool receipts subject to the current viewer’s permissions.<br>[Inspector](../console/src/ui/Inspector.tsx) · [Tests](../tests/test_public_boundary.py) |
| **Telemetry** | Press B and compare the timeline, communication matrix, throughput and queue activity.<br>[Deck](../console/src/ui/Deck.tsx) · [telemetry](../console/src/state/telemetry.ts) |
| **Task graph** | Filter the execution graph by state and inspect calls, verified artifacts and history.<br>[HiveMonitor](../web/src/pages/HiveMonitor.tsx) · [observability](../hive/observability.py) |
| **Blackboard** | Open questions, evidence, proposals and objections determine which work is available.<br>[comb](../hive/comb.py) · [swarm](../hive/swarm.py) |
| **Independent review** | A proposer cannot vote for their own draft. Duplicate support does not accrue. Coverage and evidence also matter.<br>[swarm](../hive/swarm.py) · [Guide](../docs/runtime.md) |
| **Late responses** | After a goal is sealed, late calls retain their receipt and usage. The result and votes stay fixed.<br>[swarm_publication](../hive/enterprise/swarm_publication.py) · [Tests](../tests/test_swarm_publication.py) |

## Sources and evidence

| Feature | What to try and where to look |
| --- | --- |
| **Attachments** | Select or drop files when creating a goal. Keep original inputs separate from generated files.<br>[missionFiles](../console/src/api/missionFiles.ts) · [materials](../hive/materials.py) |
| **Knowledge library** | Search extracted passages and trace file and page references under current source permissions.<br>[KnowledgeLibrary](../web/src/pages/KnowledgeLibrary.tsx) · [knowledge](../hive/knowledge.py) |
| **Local OCR** | With Windows OCR installed, extract text from permitted images in a task workspace.<br>[ocr](../hive/ocr.py) · [Tests](../tests/test_ocr.py) |
| **Search connectors** | Configure optional search and extraction services. Verify each engine and its credentials before use.<br>[Guide](../docs/local-search-stack.md) · [search_service](../hive/search_service.py) |
| **Source checks** | Web evidence needs a matching successful receipt. A copied URL alone does not prove that a page was read.<br>[evidence](../hive/evidence.py) · [Tests](../tests/test_completion_evidence.py) |
| **Report archive** | Search titles and summaries in the report center. Use completion time to distinguish repeat runs.<br>[main](../web/src/report/main.tsx) · [model](../web/src/report/model.ts) |
| **Report export** | Inspect verification status, sources and raw JSON. Download Markdown or HTML, or print to PDF in the browser.<br>[TaskReport](../web/src/report/TaskReport.tsx) · [artifact_proofs](../hive/enterprise/artifact_proofs.py) |

## Memory and reuse

| Feature | What to try and where to look |
| --- | --- |
| **Specialization** | Six starting roles have different response thresholds. Feedback affects selection. Backlog and idleness influence roster size.<br>[colony](../hive/colony.py) · [Tests](../tests/test_colony.py) |
| **Per-turn instructions** | For ordinary tasks, each turn combines the goal, allowed actions and relevant experience.<br>[genetics](../hive/genetics.py) · [decomposition](../hive/decomposition.py) |
| **Experience cards** | Inspect methods with their source, conditions and feedback. Revocation and visibility determine future reuse.<br>[experience](../hive/experience.py) · [Tests](../tests/test_evolution.py) |
| **Task templates** | Save a task as a template, define parameter types and scope, then reuse the goal with fresh inputs.<br>[TaskTemplates](../web/src/pages/TaskTemplates.tsx) · [templates](../hive/templates.py) |
| **Replanning** | Progress tracking lets the parent reconsider its plan when a child repeatedly reads unchanged material.<br>[progress](../hive/progress.py) · [Tests](../tests/test_convergence.py) |

## Models and billing

| Feature | What to try and where to look |
| --- | --- |
| **Model discovery** | List available models on a compatible endpoint and test the selected model’s structured response.<br>[Setup](../console/src/ui/Setup.tsx) · [Tests](../tests/test_provider_checks.py) |
| **Model routing** | Set priorities, protocols, unit prices and latency goals. Preview routing or pin a model for a task.<br>[ModelRouting](../console/src/ui/ModelRouting.tsx) · [model_routing](../hive/model_routing.py) |
| **Provider recovery** | Inspect availability and cooldowns. Pinned and automatic selection follow different rules. Providers can throttle subsequent calls.<br>[provider](../hive/provider.py) · [Tests](../tests/test_provider_recovery.py) |
| **Usage limits** | Optionally set a task token budget. Leaving it blank removes the task-level cap. Grant and provider limits still apply.<br>[Tasks](../web/src/pages/Tasks.tsx) · [Tests](../tests/test_unlimited_budget.py) |
| **Invoice matching** | Import provider rows with the CSV template and inspect batches and exclusions. Rehearsal counts cannot establish savings.<br>[ModelBilling](../console/src/ui/ModelBilling.tsx) · [billing_runs](../hive/billing_runs.py) |

## Tools and permissions

| Feature | What to try and where to look |
| --- | --- |
| **Tool library** | Filter by source or status, inspect schemas and dependencies and review permitted recent calls.<br>[CapabilityLibrary](../web/src/pages/CapabilityLibrary.tsx) · [Tests](../tests/test_capability_catalog.py) |
| **MCP servers** | Choose Streamable HTTP, SSE or STDIO. Save and test the connection, discover tools, then grant access to the ones you need.<br>[MCPSettings](../web/src/pages/MCPSettings.tsx) · [mcp_client](../hive/mcp_client.py) |
| **OpenAPI import** | Preview operations before importing selected capabilities. Export a capability definition for reuse.<br>[capability_api](../hive/capability_api.py) · [openapi](../hive/openapi.py) |
| **Custom tools** | Define schemas and test cases for HTTP or isolated Python capabilities. Check validation outcomes and receipts.<br>[CapabilityLibrary](../web/src/pages/CapabilityLibrary.tsx) · [capability_catalog](../hive/capability_catalog.py) |
| **Tool grants** | Select tools and scope and inspect expiry. Discovered tools need a valid grant before a task can use them.<br>[Resources](../web/src/pages/Resources.tsx) · [access](../hive/enterprise/tool_read_access.py) |
| **Team visibility** | Choose private or team visibility. Task details, dashboards and event streams respect the current identity and scope.<br>[identity](../hive/identity.py) · [Tests](../tests/test_identity_stream.py) |

## Execution and recovery

| Feature | What to try and where to look |
| --- | --- |
| **Goal and acceptance** | Choose a mode and grant, add one acceptance criterion per line and inspect the plan and child tasks.<br>[Tasks](../web/src/pages/Tasks.tsx) · [task_creation](../hive/task_creation.py) |
| **Workflows** | Review workflow steps and versions. Orchestration respects dependencies. Hybrid mode leaves room for local decisions.<br>[Resources](../web/src/pages/Resources.tsx) · [Tests](../tests/test_runtime_recovery.py) |
| **Recurring goals** | Trigger a goal on an interval or event. Enable, pause or trigger it manually from the workspace.<br>[Resources](../web/src/pages/Resources.tsx) · [runtime](../hive/runtime.py) |
| **Isolation and recovery** | Goal generations and leases fence writes from workers using stale task state.<br>[store](../hive/store.py) · [Tests](../tests/test_distributed_runtime.py) |
| **Runtime supervision** | Check progress, active nodes and maintenance. Distinguish a root goal from a child node or an active lease.<br>[work_screen](../hive/work_screen.py) · [Tests](../tests/test_runtime_supervision.py) |
| **Multi-node handoff** | With PostgreSQL and verified shared storage, ordinary work can move at checkpoints. In-flight calls and colony members stay in place.<br>[cluster_preflight](../scripts/cluster_preflight.py) · [placement](../hive/placement.py) |
| **Parallel coding** | An optional Docker executor works on a separate source copy. Inspect the candidate and patch after acceptance checks pass.<br>[Guide](../docs/swarm-integration.md) · [service](../hive/coding/service.py) |

---

[Local rehearsal](rehearsal.md) · [Runtime](runtime.md) · [Contributing](../CONTRIBUTING.md) · [Security reports](../SECURITY.md)
