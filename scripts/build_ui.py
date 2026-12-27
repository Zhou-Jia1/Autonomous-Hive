"""Clean-install the locked UI dependencies and build both original Hive interfaces."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(*, offline=False, test=False):
    node = shutil.which("node")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not node or not npm:
        raise RuntimeError("Install Node.js 22.14+ with npm, or use the prebuilt Hive-with-ui release.")
    version = tuple(map(int, subprocess.check_output([node, "-p", "process.versions.node"], text=True).strip().split(".")))
    if version < (22, 14, 0):
        raise RuntimeError("Node.js 22.14+ required for the bundled toolchain")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("VITE_", "HIVE_", "NODE_OPTIONS", "NODE_ENV", "NPM_CONFIG_OMIT"))}
    for folder, target in (("console", "build:hive"), ("web", "build")):
        cwd = ROOT / folder
        print(f"[{folder}] Installing locked dependencies", flush=True)
        lock = json.loads((cwd / "package-lock.json").read_text(encoding="utf8"))
        if not lock.get("packages"):
            raise RuntimeError(f"Invalid package-lock.json for {folder}")
        args = [npm, "ci", "--ignore-scripts", "--no-fund", "--no-audit", "--include=dev",
                "--offline" if offline else "--prefer-offline"]
        subprocess.run(args, cwd=cwd, env=env, check=True)
        if test:
            subprocess.run([npm, "test"], cwd=cwd, env=env, check=True)
        subprocess.run([npm, "run", target], cwd=cwd, env=env, check=True)
    print("Built console/dist-hive and web/dist")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="install from the local npm cache only")
    parser.add_argument("--test", action="store_true", help="also run the two Vitest suites")
    args = parser.parse_args()
    try:
        build(offline=args.offline, test=args.test)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Frontend build failed: {exc}")

