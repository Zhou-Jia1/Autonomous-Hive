"""Command line service entry point."""

import argparse
import asyncio
import os
import signal
from contextlib import AsyncExitStack
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Autonomous Hive service")
    parser.add_argument("command", choices=["serve", "worker"], nargs="?", default="serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", default=os.environ.get("HIVE_DATA_DIR", ".hive"))
    parser.add_argument("--database-url", default=os.environ.get("HIVE_DATABASE_URL"))
    parser.add_argument("--no-workers", action="store_true", help="Run the API without a local worker")
    parser.add_argument("--queues", choices=("general", "tasks"), default="general",
                        help="Worker only. tasks consumes portable ordinary tasks without starting other services")
    parser.add_argument("--drain-file", type=Path, help="Worker only. Stop accepting turns when this file appears")
    args = parser.parse_args()
    if args.command != "worker" and (args.drain_file or args.queues != "general"):
        parser.error("--drain-file and --queues require worker")
    os.environ["HIVE_DATA_DIR"] = args.data_dir
    if args.database_url:
        os.environ["HIVE_DATABASE_URL"] = args.database_url
    if args.command == "worker":
        try:
            asyncio.run(run_worker(args.data_dir, args.database_url, args.queues, args.drain_file))
        except KeyboardInterrupt:
            pass
        return
    import uvicorn

    from hive.api import create_app

    uvicorn.run(create_app(run_workers=not args.no_workers), host=args.host, port=args.port)


async def run_worker(data_dir, database_url, queues="general", drain_file=None):
    from hive.auth import SecretVault
    from hive.postgres import open_store
    from hive.runtime import Runtime

    if drain_file and drain_file.exists():
        return
    store = open_store(data_dir, database_url)
    async with AsyncExitStack() as resources:
        if hasattr(store, "close"):
            resources.callback(store.close)
        runtime = Runtime(store, SecretVault(data_dir), data_dir)
        resources.push_async_callback(runtime.stop)
        if queues == "general":
            from hive.platform_v1.delivery import EventDelivery
            from hive.platform_v1.persistence import PlatformRepository
            runtime.outbox = EventDelivery(PlatformRepository(store))
        loop = asyncio.get_running_loop()
        exiting = asyncio.Event()
        if os.name == "posix":
            loop.add_signal_handler(signal.SIGTERM, exiting.set)
            resources.callback(loop.remove_signal_handler, signal.SIGTERM)
        await runtime.start(tasks_only=queues == "tasks")
        try:
            while not exiting.is_set() and not (drain_file and drain_file.exists()):
                if getattr(store, "cluster", None) and store.cluster.fenced.is_set():
                    raise RuntimeError("工作节点的集群租约已失效，请检查共享目录和数据库连接后重新启动")
                done, _ = await asyncio.wait([runtime.loop_task], timeout=0.25)
                if done:
                    return runtime.loop_task.result()
        finally:
            if not await runtime.drain():
                raise TimeoutError("Worker drain timed out; unfinished leases will expire")


if __name__ == "__main__":
    main()
