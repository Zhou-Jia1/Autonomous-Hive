"""Clean-install the locked UI dependencies and build both original Hive interfaces."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def up_to_date(root: Path = ROOT) -> bool:
    """Reuse a complete build unless a frontend source has changed."""
    for app, folder in (("console", "dist-hive"), ("web", "dist")):
        project = root / app
        entries = [*project.glob("*.html")]
        if app == "console":
            entries.append(project / "zh/index.html")
        outputs = [project / folder / entry.relative_to(project) for entry in entries]
        if not outputs or any(not page.is_file() for page in outputs):
            return False
        built = min(page.stat().st_mtime_ns for page in outputs)
        inputs = [*entries, *project.glob("package*.json"), *project.glob("tsconfig*.json"),
                  *project.glob("vite.config.*"), *(project / "src").rglob("*"), *(project / "public").rglob("*")]
        if any(path.is_file() and path.stat().st_mtime_ns > built for path in inputs):
            return False
    return True


def build(*, offline=False, test=False, if_needed=False):
    if if_needed and not test and up_to_date():
        print("Both frontends are up to date.")
        return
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
    parser.add_argument("--if-needed", action="store_true", help="reuse current builds if all entries exist")
    args = parser.parse_args()
    try:
        build(offline=args.offline, test=args.test, if_needed=args.if_needed)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Frontend build failed: {exc}")

