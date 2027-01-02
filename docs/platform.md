# One install, eight applications

[Project](../README.md) · [简体中文](platform.zh-CN.md) · [API comparison](platform-routes.csv)

Run `python scripts/start.py`. Open [Alveary](http://127.0.0.1:8000/console/), create your local account and choose **Apps**. One FastAPI service authenticates the browser. Each application checks its own roles, records and grants.

| Open from Apps | First useful action | Source |
| --- | --- | --- |
| [Digital assistant](http://127.0.0.1:8000/assistant/) | Choose a model and a grant for your assistant. Start a private conversation and inspect its tasks, files and memory. | [Sessions and workers](../hive/assistant/) |
| [Work screen](http://127.0.0.1:8000/work-screen/) | Follow an assignment and open its outcome. | [Projection](../hive/work_screen.py) |
| [Workspace](http://127.0.0.1:8000/legacy/) | Test a model connection, add a tool grant and review its scope. | [Web client](../web/src/App.tsx) |
| [Reports](http://127.0.0.1:8000/report/) | Compare a proposal to the approved result. | [Report view](../web/src/report/) |
| [Operations](http://127.0.0.1:8000/platform/) | Initialize an organization and assign business permissions by job. | [Platform services](../hive/platform_v1/) |
| [Enterprise](http://127.0.0.1:8000/enterprise/) | Install team applications and configure records, approvals and business tools. | [Enterprise services](../hive/enterprise/) |
| [Coding](http://127.0.0.1:8000/coding/) | Check the prerequisites before assigning a repository. | [Swarm integration](swarm-integration.md) |
| [Security](http://127.0.0.1:8000/security/) | Draft a defensive review. Read the local scope summary and inspect evidence. | [Defensive workspace](../hive/security_workbench/README.md) |

## From conversation to a result

Start in the console composer. When the conversation hands work to the hive, open the task, follow progress on the work screen and read the accepted deliverable in Reports. The [chat guide](hive-chat.md) includes a local rehearsal. Check outstanding work and provider usage before retrying a failed call.

The English console uses the [chat service](../hive/dialogue/). The [Chinese console](http://127.0.0.1:8000/console/zh/) and the assistant have their own conversation bindings. Switching consoles does not migrate chat history or memory. The assistant, operations, enterprise and defensive workspaces currently use Chinese labels.

## Try a business flow

1. In **Operations**, choose **创建公司并进入平台** as a team administrator. Bootstrap creates management roles. Grant business permissions explicitly.
2. Use different people for submission and review. Check company, department, assignment and effective permissions. Refresh if the record has changed since the reviewer opened it.
3. Look for the state change, record history and event receipt. For an external integration, confirm the receiver's acknowledgment separately. The [browser scenarios](../web/tests/platform-business.browser.cjs) exercise these boundaries with local fixtures.
4. **Enterprise** maintains its own application installations, records and tool permissions. Bridges connect specific actions to tasks. Matching entity names across applications do not synchronize records. See the [business guides](enterprise/建设与使用.md).

Choose **切换到演示模式** for browser-only simulation. Demo personas and balances stay in the browser. Choose **使用真实账号** to return to the service.

## Verify coverage

The [UI design](../web/src/platform/core/contract.ts) and [backend routes](../hive/platform_v1/api.py) evolve independently. The [route index](platform-routes.csv) compares HTTP verbs and paths only. In v0.5.0, the backend publishes 1,546 OpenAPI operations across 1,156 paths, including services outside the platform contract.

| Of 1,479 planned operations under `/api/platform/v1` | Count |
| --- | ---: |
| Identical verb and path | 342 |
| Only parameter names differ | 432 |
| Matched by a parameterized handler that can still reject specific actions | 324 |
| No matching route | 381 |

After [setup](../README.md#quick-start), use the project's Python environment and Node.js 22.14+ with a new output directory.

```sh
python scripts/export_contracts.py output/contracts
```

The exporter uses a temporary database without starting a listener. Inspect `backend-openapi.json`, `route-comparison.json` and `platform-routes.csv`. Check schemas, permissions, workflows and side effects separately. The [562-item catalog](ai-cop/README.md) and the UI's 243-item matrix are separate planning views. Their counts cannot establish acceptance.

## Operate locally

- The prebuilt archive contains the same source plus both compiled frontends. Installation needs Python dependencies. The three standalone HTML downloads contain synthetic examples.
- Back up the private `.hive/` directory before upgrading. Preserve the database, artifact store and recovery keys together. Use a fresh directory for trials.
- Optional model providers, container runtimes and third-party receivers require separate configuration. Read [security guidance](../SECURITY.md) and [dependency terms](../THIRD_PARTY.md).
- Only review data and systems in your authorized scope. Draft checks work locally. Reports distinguish observations, blocked work and verified evidence.
- The [browser test](../web/tests/unified-platform.browser.cjs) uses a temporary organization and blocks external browser requests. See [sample screens](images/platform/).
