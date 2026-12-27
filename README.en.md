# HIVE · Autonomous Hive

Give the colony a goal and watch workers gather evidence, propose an answer, challenge it and publish the verified result.

[中文](README.md) · [Runtime](docs/runtime.md) · [Local rehearsal](docs/rehearsal.md) · [Contributing](CONTRIBUTING.md) · [Apache-2.0](LICENSE)

![An actual mission in the Alveary console](docs/images/alveary.png)

The image shows a real Hive execution with a scripted local model. Task state, worker activity, file receipts and the consensus process come from the Python backend. The default interface is in Chinese.

## Run locally

Use Python 3.11 or newer (3.12 recommended). The repository and source ZIP also require Node.js 22.14+ with npm. The `Hive-with-ui.zip` release already includes both compiled frontends and their sources. Installation downloads dependencies on first use. With uv installed, the launcher uses the frozen lockfile.

```sh
python scripts/start.py
```

Open [Alveary](http://127.0.0.1:8000/console/) and choose **创建账户** to register a new account. There are no bundled accounts or API credentials. Use `--port 8080` to change the local port. The launcher uses SQLite in this checkout's `.hive/` directory.

1. In **系统设置 → 模型**, configure an OpenAI-compatible model. Real providers may charge for calls.
2. To test without a paid provider, start `.venv/bin/python scripts/rehearsal_model.py --port 8010` in another terminal. On Windows use `.venv\Scripts\python.exe`. Enter `http://127.0.0.1:8010/v1`, `rehearsal-scripted` and an arbitrary, non-secret placeholder as the API key. This scripted endpoint answers colony turns and connection checks only.
3. In **系统设置 → 授权**, select the tools needed for the goal. The rehearsal needs workspace file reads and writes. It uses no external search service.
4. Press **K**, submit a goal and inspect the live workers. When the task completes, click **查看报告** or open the [report center](http://127.0.0.1:8000/report/).

The [workspace](http://127.0.0.1:8000/legacy/) contains task controls, workflows, model routing, budgets, memory, MCP, knowledge and team settings. The [work screen](http://127.0.0.1:8000/work-screen/) summarizes visible goals, execution nodes and deliverables. The optional coding executor requires separate Docker setup.

## Source and license

This is the original Hive runtime, Alveary console and workspace selected from the parent system. Business applications, the security testing product, the separate assistant product and deployment data are outside the public release. Release archives contain a per-file `SOURCE_MAP.json` and an inventory. In a fresh extraction, run `python scripts/verify_release.py --strict` before setup. Compare the downloaded archive with a separately trusted digest as well.

Original project material is distributed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE), [third-party terms](THIRD_PARTY.md) and [security guidance](SECURITY.md). The bundled Swarm integration retains its MIT license. External search services, browser binaries and container images are not bundled.

