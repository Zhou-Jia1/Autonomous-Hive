# Security and privacy

[Project](README.md) · [简体中文](SECURITY.zh-CN.md)

## Report a problem

Use the hosting platform's private reporting channel if enabled, or contact the maintainer of your version privately. If you have no private contact, open an issue asking for one. Keep credentials, raw logs and details that expose someone else's data out of the issue.

Include the version, time, affected entry point, minimal steps to reproduce, expected and actual behavior, and a test case using synthetic data. Leave out personal accounts, third-party targets and production data.

## Run Hive locally

- Quick start binds to loopback and uses SQLite in `.hive/` under the extracted directory. Registration creates a team unless you accept an invitation. Check the active account when switching tabs.
- The data directory can hold user content, encrypted model settings, workspaces, raw tool receipts and vault keys. Restrict file access and protect recovery keys. Back up the database and files together. Never commit or attach this directory to an issue.
- The [local rehearsal](docs/rehearsal.md) uses a loopback model and task-local files. A live provider or an external tool receives task data and may charge for requests. Grant only the tools and data a task needs. Content from a model, a page or a tool cannot grant additional access.
- MCP stdio servers and coding runners can start processes. Choose trusted implementations and isolate them. Coding containers have dedicated working directories and resource limits. Review network access, images and mounts in your deployment.
- Multiple nodes require dedicated PostgreSQL storage, a trusted shared volume and matching keys. Confirm the node and volume identities and database settings. Use a disposable database for tests. Keep production databases and data directories from other versions separate.
- Before offering a service to other people, configure HTTPS, a trusted reverse proxy, access controls, key management and backups. Verify isolation and recovery under the expected load.
