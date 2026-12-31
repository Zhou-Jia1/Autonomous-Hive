# Contributing to Hive

[Project](README.md) · [简体中文](CONTRIBUTING.zh-CN.md)

Try the [local rehearsal](docs/rehearsal.md) and follow a task through the [runtime](docs/runtime.md). Reproducible bug reports, documentation fixes and tested changes are welcome. For issues involving credentials, access boundaries or someone else's data, follow the [private reporting guidance](SECURITY.md).

## Set up an isolated checkout

Use a separate checkout, Python 3.12, uv, Node.js 22.14 or newer and npm. Check that your environment points to no production database or data directory. To verify an extracted release, run `python scripts/verify_release.py --strict` before installing anything. The release manifest describes the published files and will differ after you edit them.

```sh
uv sync --frozen --extra dev
uv run --frozen --extra dev python scripts/build_ui.py --test
uv run --frozen --extra dev python -m pytest -q
```

- `build_ui.py` runs `npm ci` separately in `console/` and `web/`, replacing each `node_modules` directory. It then tests, type-checks and builds the frontends. For individual changes, run `npm test` or `npm run build` in the affected package.
- Python tests use temporary directories. PostgreSQL tests normally use `pgserver`. If you set `HIVE_TEST_DATABASE_URL`, point it to a dedicated disposable database. Tests create and remove database structures. Use `pytest -rs` to review skipped cases.
- Quick start syncs the environment for normal use. Specify `--extra dev` again when returning to development. For a native launch, check that all `HIVE_*` variables refer to development resources, then run `uv run --frozen --extra dev python -m hive.cli serve`.
- From the root, run `node --test integrations/search/bridge.test.mjs integrations/search/dns-compat.test.cjs` to check the search adapters without external accounts.
- For the optional [coding engine](docs/swarm-integration.md), run `npm ci`, `npm run typecheck` and `npm test` inside `integrations/swarm/`. Supply Git and either a local compiler toolchain or a compatible native SQLite module. Engine unit tests do not exercise a container deployment. Set `HIVE_TEST_CODING_DOCKER=1` only in a dedicated Docker test environment.
- Prefer local fixtures and synthetic data when reporting a bug. Real providers, integrations and external tools can transfer data and incur costs.

## Temporary PostgreSQL on Windows

If `pgserver` reports `invalid byte sequence for encoding "UTF8"` during `initdb`, check the full paths to the interpreter, virtual environment and temporary directory. Some local PostgreSQL tools use a system encoding other than UTF-8. Put the environment and temporary database under a dedicated, writable ASCII path. The source can stay in a directory with non-ASCII characters. SQLite quick start is independent of this test dependency.

Choose a writable directory with no other data. Adjust the path in a new PowerShell window. Closing that window restores the previous environment.

```powershell
$testRoot = Join-Path $env:SystemDrive 'HiveDevTest'
[void][IO.Directory]::CreateDirectory($testRoot)
$env:UV_PROJECT_ENVIRONMENT = Join-Path $testRoot 'venv'
$env:TEMP = $testRoot
$env:TMP = $testRoot
uv sync --frozen --extra dev --no-install-project --python 3.12
$testPython = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts/python.exe'
& $testPython -m pytest -q
```

## What to verify

| Area | Checks |
| --- | --- |
| Tasks and review | Goal versions, concurrent claims, expired leases, duplicate submissions, late results, cancellation and recovery. Check that costs and accepted outputs are recorded separately. |
| Access and experience | Different users and teams, revoked grants and hidden sources. Check the same boundary across events, summaries, search and downloads. |
| Console protocol | Compare [server frames](hive/protocol.py) and [client code](console/src/). Exercise snapshots, incremental events, reconnects and empty states. |
| Models and tools | Use a local stub to reproduce timeouts, malformed responses and partial success. Exclude keys, private prompts and third-party content from logs. |
| Third-party changes | Preserve upstream notices, pinned versions and patch records. Review [third-party terms](THIRD_PARTY.md) when changing frontend dependencies. |
| User-facing text | Use English for the default interface. Keep input, filenames, citations and account data in the original language. Test narrow layouts and long labels. |

Describe the problem, scope, reproduction steps, test results and remaining unknowns. Keep `.hive/`, secrets, private workspaces, installed dependencies, real customer data and production screenshots out of the repository. Contribute original work under [Apache-2.0](LICENSE) and make sure you have the right to submit it.

## Offline examples and replay

1. Run `python -m pytest tests/test_mission_replay.py` to check worker turns, votes, versions and the fixture against a scripted rehearsal. This test needs no paid model.
2. With locked dependencies installed, run `npm test` and `npm run build` in each frontend. In `web/`, run `npm run build:replay`. The replay builder preserves existing files. For a second build, choose a fresh directory with `node scripts/build-replay.mjs output/replay-next`.
3. Open the HTML and check the return at step 9, reset votes at step 10 and approval at step 13. Try both export languages. Check signed-in and signed-out behavior. If a private mission fails to load, the example must never replace it.
4. In `console/`, run `npm run build:demo`. Open `output/demo/Hive-demo.html` without a server. Check the introduction, simulated cells and local objectives. From the repository root, run `python scripts/build_guide.py` to rebuild the offline visual guide.
5. Use only the scripted example and synthetic screenshots for public builds. Keep live tasks, accounts, credentials and grants out of the fixtures. See [Mission replay](docs/replay.md).
