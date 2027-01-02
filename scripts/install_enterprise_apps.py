"""Install business definitions for an explicitly identified existing tenant admin."""

import argparse
import json
from pathlib import Path

from hive.enterprise.apps import APP_BY_KEY, APPS
from hive.enterprise.records import RecordService
from hive.postgres import open_store
from hive.store import AccessError


def main():
    parser = argparse.ArgumentParser(description="为现有团队安装企业业务对象定义，不创建业务交易或模型任务。")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--database-url")
    parser.add_argument("--app", default="all", choices=["all", *APP_BY_KEY])
    args = parser.parse_args()
    directory = Path(args.data_dir).resolve()
    if not directory.is_dir():
        raise ValueError("数据目录必须已存在，不会自动初始化新的工作区。")
    if not args.database_url and not (directory / "hive.db").is_file():
        raise ValueError("现有数据目录缺少hive.db，请检查路径。")
    store = open_store(directory, args.database_url)
    try:
        user = store.principal(args.user_id)
        if user.tenant_id != args.tenant_id or user.role != "admin":
            raise AccessError("目标账户必须是指定团队现有管理员。")
        service = RecordService(store)
        results = [
            service.install(user, app) for app in (APPS if args.app == "all" else [APP_BY_KEY[args.app]])
        ]
        print(
            json.dumps(
                {
                    "tenant_id": user.tenant_id,
                    "apps": [result["app"]["key"] for result in results],
                    "business_objects": sum(len(result["schemas"]) for result in results),
                    "created_business_records": 0,
                    "created_ai_tasks": 0,
                },
                ensure_ascii=False,
            )
        )
    finally:
        if hasattr(store, "close"):
            store.close()


if __name__ == "__main__":
    main()
