"""Export the actual local FastAPI schema and compare it to the UI design.

Run from the repository after installing the Python project. No live service
or user data is required. Route matches say nothing about business acceptance.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
VERBS = frozenset({"get", "post", "put", "patch", "delete", "options", "head", "trace"})


def describe(paths: dict) -> dict:
    """Keep task, business and defensive service boundaries visible."""
    groups = Counter()
    for path, methods in paths.items():
        group = next(
            (
                prefix
                for prefix in (
                    "/api/platform/v1/security/",
                    "/api/platform/v1/ai/",
                    "/api/platform/v1/",
                    "/api/assistant/",
                    "/api/enterprise/",
                    "/api/coding/",
                    "/api/chat/",
                    "/api/",
                )
                if (path.rstrip("/") + "/").startswith(prefix)
            ),
            "other",
        )
        groups[group] += sum(1 for method in methods if method.lower() in VERBS)
    return {"paths": len(paths), "operations": sum(groups.values()), "by_first_matching_prefix": dict(groups)}


def export(output: Path) -> None:
    node = shutil.which("node")
    if not node:
        sys.exit("Node.js 22.14+ is required to generate the UI contract.")
    # The openapi document must never depend on the caller's real installation.
    for key in tuple(os.environ):
        if key.upper().startswith(("HIVE_", "VITE_", "NODE_OPTIONS", "OPENAI_", "ANTHROPIC_", "PYTHONPATH")):
            del os.environ[key]
    sys.path.insert(0, str(ROOT))
    from hive.api import create_app

    output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(prefix="hive-schema-") as scratch:
        app = create_app(Path(scratch), run_workers=False)
        try:
            schema = app.openapi()
        finally:
            if close := getattr(app.state.store, "close", None):
                close()
    target = output / "backend-openapi.json"
    target.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    subprocess.run(
        [
            node,
            "--experimental-transform-types",
            str(ROOT / "web/scripts/export-platform-contract.ts"),
            str(output),
            str(target),
        ],
        cwd=ROOT,
        check=True,
    )
    diff = json.loads((output / "route-comparison.json").read_bytes())
    with (output / "platform-routes.csv").open("w", newline="", encoding="utf-8") as index:
        rows = csv.DictWriter(index, ["method", "requested", "match", "handler"], lineterminator="\n")
        rows.writeheader()
        rows.writerows(diff["checks"])
    info = {"backend": describe(schema["paths"]), "comparison": diff["summary"]}
    (output / "summary.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="a new directory for schemas and the comparison")
    export(parser.parse_args().directory.resolve())
