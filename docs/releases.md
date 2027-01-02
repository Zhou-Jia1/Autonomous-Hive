# Building and checking a Hive release

[Project](../README.md) · [First run](platform.md) · [Security](../SECURITY.md)

## Verify a download

1. Get the checksum file and ZIP from the same [release](https://github.com/sionmodis/Autonomous-Hive/releases). Compare the archive's SHA-256 digest with its entry in the published checksum file. Use `Get-FileHash .\Hive-with-ui.zip -Algorithm SHA256` in PowerShell or `sha256sum Hive-with-ui.zip` on Linux.
2. Extract to a new directory. In the extracted `Hive` folder, run `python scripts/verify_release.py --strict` before installing. A Git checkout has extra files, so use `python scripts/verify_release.py` and `git status --short` there.
3. Start locally with `python scripts/start.py`. Both source archives contain the same tracked inputs. The prebuilt download adds browser bundles and includes their digests in its internal inventory. The demo, replay and guide have their own standalone checksums.
4. A checksum detects changed bytes. Use a release URL and a repository identity you trust. The inventories are unsigned.

## Rebuild from a reviewed checkout

Use Python 3.12, uv, Git, Node.js 22.14+ and npm. Use an isolated checkout with no runtime credentials or local deployment data. Run the following in the repository root.

```sh
uv sync --frozen --extra dev
uv run --frozen python scripts/build_ui.py --test
uv run --frozen python -m pytest -q
node console/scripts/build-demo.mjs output/examples
node web/scripts/build-replay.mjs output/examples
uv run --frozen python scripts/build_guide.py output/examples
```

Use new output directories. The frontend builder reinstalls locked dependencies in `web` and `console`. Some integration tests require local executables. Review [Contributing](../CONTRIBUTING.md) before running them. Never point test database settings at a live cluster.

After reviewing the Git index, refresh the inventories if the tracked inputs have changed. The packaging tool rejects symbolic links, unexpected file types in browser builds and unstaged changes to tracked inputs. Always review changes for private or third-party material independently.

```sh
python scripts/package_release.py --inventory
git diff --stat -- SOURCE_MAP.json SHA256SUMS
python scripts/package_release.py --examples output/examples --output output/downloads
```

The output contains five ZIP archives and `SHA256SUMS`. Inspect their contents and run a secret scan on the exact archives before publication. Run the prebuilt application in a clean directory. Use `web/tests/unified-platform.browser.cjs` with Chromium and Playwright to check the application switcher. Do not import saved accounts or live data. The package tool never pushes commits, updates tags or publishes releases.

ZIP member order, timestamps and permissions are fixed. Identical inputs with the same compressor produce byte-identical archives. Rebuilding browser bundles on a different toolchain can change their hashes. `SOURCE_MAP.json` format 2 records the tracked files and their content digests. Original license and dependency information stays in [NOTICE](../NOTICE), [THIRD_PARTY.md](../THIRD_PARTY.md) and the individual component notices.
