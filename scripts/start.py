"""Local Hive quick start. Uses only the current tree and its own local data directory."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
WEB, CONSOLE = ROOT / "web" / "dist", ROOT / "console" / "dist-hive"
PAGES = (
    CONSOLE / "index.html", CONSOLE / "zh/index.html",
    *(WEB / f"{entry}.html" for entry in (
        "index", "coding", "report", "work-screen", "assistant", "enterprise", "security", "platform",
        "zh-index", "zh-coding", "zh-report", "zh-work-screen",
    )),
)


def local_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("HIVE_", "VITE_", "PYTHONPATH", "PYTHONHOME", "UV_PROJECT_ENVIRONMENT",
                                         "VIRTUAL_ENV", "UV_PROJECT", "OPENAI_API_KEY", "NODE_OPTIONS"))}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", HIVE_WEB_DIR=str(WEB),
               HIVE_CONSOLE_DIR=str(CONSOLE), HIVE_DATA_DIR=str(ROOT / ".hive"))
    return env


def install(env, *, offline=False):
    environment = ROOT / ".venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if uv := shutil.which("uv"):
        cmd = [uv, "sync", "--frozen", "--no-dev", "--python", sys.executable]
        if offline:
            cmd.append("--offline")
        subprocess.run(cmd, env=env, cwd=ROOT, check=True)
    else:
        if offline:
            raise RuntimeError("Offline setup requires uv with a populated cache.")
        if not python.is_file():
            venv.EnvBuilder(with_pip=True).create(environment)
        subprocess.run([str(python), "-m", "pip", "install", "-e", "."], env=env, cwd=ROOT, check=True)
    if not python.is_file():
        raise RuntimeError(f"Missing Python environment at {environment}")
    return python


def run(args):
    if sys.version_info < (3, 11):
        raise RuntimeError("Python 3.11+ is required. Python 3.12 is recommended.")
    if not 1 <= args.port <= 65535:
        raise RuntimeError("Choose a port between 1 and 65535.")
    env = local_env()
    if not args.prepare:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", args.port))
    python = install(env, offline=args.offline)
    if args.rebuild or not all(page.is_file() for page in PAGES):
        cmd = [str(python), "-I", "scripts/build_ui.py"]
        if args.offline:
            cmd.append("--offline")
        subprocess.run(cmd, cwd=ROOT, env=env, check=True)
    if not all(page.is_file() for page in PAGES):
        raise RuntimeError("Missing frontend pages, run python scripts/build_ui.py")
    if args.prepare:
        print("Hive is ready. Run python scripts/start.py to serve it.")
        return 0
    base = f"http://127.0.0.1:{args.port}"
    print(f"Assistant / {base}/assistant/\nOperations / {base}/platform/\nEnterprise / {base}/enterprise/\n"
          f"Security / {base}/security/\nCoding / {base}/coding/\nChinese console / {base}/console/zh/", flush=True)
    print(f"Hive / {base}/console/\nWorkspace / {base}/legacy/\nReports / {base}/report/\n"
          f"Work screen / {base}/work-screen/\nLocal data / {env['HIVE_DATA_DIR']}", flush=True)
    return subprocess.call([str(python), "-m", "hive.cli", "serve", "--port", str(args.port),
                            "--host", "127.0.0.1"], env=env, cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--offline", action="store_true", help="use cached uv and npm artifacts")
    parser.add_argument("--rebuild", action="store_true", help="also rebuild the original frontends")
    parser.add_argument("--prepare", action="store_true", help="only install and build, then exit")
    try:
        return run(parser.parse_args())
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Hive startup failed: {exc}")


if __name__ == "__main__":
    sys.exit(main())

