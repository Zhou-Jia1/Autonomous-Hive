# Parallel coding with Swarm

[Project](../README.md) · [Runtime](runtime.md) · [简体中文](swarm-integration.zh-CN.md)

Hive handles the account, persistent grants, tasks and model ledger. A separate Swarm container plans the work, coordinates parallel workers, integrates changes with Git and runs acceptance commands.

The [included engine](../integrations/swarm/) uses the [MIT-licensed](../integrations/swarm/LICENSE) source of [swarm-mvp](https://github.com/macong0420/swarm-mvp) at `633eab4696cc977f7a489350544a006a4a725395`. [Upstream hashes](../integrations/swarm/upstream.json) identify the original files.

## Use the bundled CLI in English

The Hive workspace and the optional Swarm CLI have separate settings. For work in Hive, use the workspace steps below. For a standalone checkout, follow the [bundled CLI instructions](../integrations/swarm/README.md#use-the-version-bundled-with-hive).

- `swarm config` opens **Swarm configuration**. Pick a planner, a worker and any task routes. Choose **Check configuration** to run the local checks, then **Save** to write your settings.
- `swarm viz` opens the current run. Read the **Attempt timeline** and **Events** to see which tasks merged, retried or escalated.
- The English labels leave your existing configuration keys, task descriptions, logs and recorded decisions intact. A missing model price counts as zero in the estimate.

## Submit a coding task

Open [Parallel coding](http://127.0.0.1:8000/coding/) from the running workspace. This page uses the active Hive session. Check runner readiness before uploading a project.

1. Connect a model that supports OpenAI Chat Completions and tool calls.
2. Enable parallel coding in a grant, or use the API to grant `coding.run`, `coding.status` and `coding.cancel`. The alias `coding.*` covers these three tools.
3. Upload a source ZIP. Choose a grant and model, describe the change and specify executable acceptance criteria.
4. Generate a plan and review it before execution, or start coding directly. Supply any dependency setup commands one per line.
5. Inspect the plan, worker events, acceptance results and token usage. After acceptance, download the candidate ZIP and patch. Review them before applying changes.

A ZIP can contain up to 10,000 members, 50 MiB compressed and 250 MiB expanded. Import removes `.git`, `.swarm`, dependency and virtual environment directories. It rejects paths outside the extraction root, symlinks and Windows filename collisions. Every run works on a separate copy.

## Native deployment

Use the project Python environment and the normal `web` build. With Docker configured for Linux containers, build the runner from the repository root.

```sh
docker build --tag hive-swarm:633eab4 integrations/swarm
```

Choose a relay address reachable from the container. Match the API port and use a dedicated Hive data directory. This PowerShell example runs the API on port 8001. In that case open `http://127.0.0.1:8001/coding/`.

```powershell
$env:HIVE_CODING_WORKER_ENABLED = 'true'
$env:HIVE_CODING_RELAY_BASE_URL = 'http://host.docker.internal:8001/api/coding/relay'
python -m hive.cli serve --host 127.0.0.1 --port 8001 --data-dir .hive
```

Use the native CLI or an installed `hive serve` command so these environment variables reach the server. Verify that the relay is reachable from the actual container. Desktop forwarding varies. Linux also needs a resolvable host and appropriate permissions. A containerized API needs explicit runner configuration and a host-visible workspace. Its coding queue is off by default.

A native server with workers maintains the coding queue. With `--no-workers`, set `HIVE_CODING_WORKER_ENABLED=true` to enable just this queue. The separate runner can retain execution state while the API is down. On restart, Hive resumes observation from persistent state. Use **Stop task** to terminate the run.

## Data and access

| Record | Contents | Directory relative to the data root |
| --- | --- | --- |
| `coding_sources` | Source index and SHA-256 | `coding/sources/<tenant>/<source>` |
| `coding_runs` | Run status, task binding, generation, lease and model use | `coding/runs/<tenant>/<run>` |

Direct submission atomically creates a `waiting_external` task managed by the coding runner. A worker can also snapshot its own workspace with `coding.run`. The call returns a run ID immediately. Query `coding.status` for progress. Retries with the original idempotency key can recover an existing receipt.

Read, control and download operations check the owner, tenant, current task version, grant validity and model status. Other team members cannot read personal coding resources. The container receives only a capability token for one run. Model credentials stay in the Hive vault. For each request the relay checks access, pins the provider and model, reserves the budget and records actual usage.

Total token and cost limits default to unset. Explicit task and grant limits still apply. Individual output lengths, runtime, retries and container resources have their own bounds.

## Acceptance and recovery

Require a project-wide acceptance command in the plan. Check the baseline strictly and run acceptance again after integration fixes. A successful run publishes a verified artifact and download reference. Partial, failed, stopped or interrupted runs retain their workspace for recovery. Resuming rotates the model capability token and container generation. Invalidating the account, grant or task ends the corresponding execution.

The runner uses a non-root user, read-only image, dropped capabilities and limits on memory, CPU and processes. It mounts only its run directory. It needs network access to download dependencies. Review Docker networking and host isolation for your deployment. The supplied image includes Node, npm, Python 3 and Git. Set `HIVE_SWARM_IMAGE` to supply a custom runtime.

`GET /api/coding/status` checks Docker and the image. The coding routes in OpenAPI cover uploads, tasks, stopping, recovery, events and downloads. Events use cursor pagination. For long events the page displays a length and the full record stays in `output/events.sqlite` in the run directory. Include source files and run state in your retention and backup plans.

See [integration tests](../tests/test_coding_integration.py) and [Docker tests](../tests/test_coding_docker.py). Enable the latter with `HIVE_TEST_CODING_DOCKER=1` in an isolated environment. They exercise Docker, Git, Node acceptance, source download and accounting with a local model stub. Verify tool-call compatibility with your chosen provider separately.

## Local patches

[Local changes](../integrations/swarm/upstream-patches.json) allow `null` for `maxTokens` and `maxCostUsd`. The scheduler, workers and state replay preserve the meaning of an unset cap. Workers wait for process exit after reporting to release file and SQLite handles on Windows. `hive-runner.mjs` and the Dockerfile belong to the Hive adapter. Check upstream hashes, local patches and the container integration test when updating.
