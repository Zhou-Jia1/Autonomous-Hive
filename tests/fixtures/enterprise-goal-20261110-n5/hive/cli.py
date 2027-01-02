"""Command line service entry point."""

import argparse
import asyncio
import os


def main():
    parser = argparse.ArgumentParser(description="Autonomous Hive service")
    parser.add_argument("command", choices=["serve", "worker"], nargs="?", default="serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", default=os.environ.get("HIVE_DATA_DIR", ".hive"))
    parser.add_argument("--database-url", default=os.environ.get("HIVE_DATABASE_URL"))
    parser.add_argument("--no-workers", action="store_true", help="Run the API without a local worker")
    args = parser.parse_args()
    os.environ["HIVE_DATA_DIR"] = args.data_dir
    if args.database_url:
        os.environ["HIVE_DATABASE_URL"] = args.database_url
    if args.command == "worker":
        try:
            asyncio.run(run_worker(args.data_dir, args.database_url))
        except KeyboardInterrupt:
            pass
        return
    import uvicorn

    from hive.api import create_app

    uvicorn.run(create_app(run_workers=not args.no_workers), host=args.host, port=args.port)


async def run_worker(data_dir, database_url):
    from hive.auth import SecretVault
    from hive.postgres import open_store
    from hive.runtime import Runtime

    store = open_store(data_dir, database_url)
    runtime = Runtime(store, SecretVault(data_dir), data_dir)
    await runtime.start()
    try:
        await runtime.loop_task
    finally:
        await runtime.stop()
        if hasattr(store, "close"):
            store.close()


if __name__ == "__main__":
    main()
