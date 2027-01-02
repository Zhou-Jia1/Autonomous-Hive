# Alveary · Hive console

[Autonomous Hive](../README.md) · [安装与使用](../README.zh-CN.md) · [All applications](../docs/platform.md)

Start the complete application from the repository root with `python scripts/start.py`.
Open `/console/` or `/console/zh/`. Both consoles use the same authenticated Hive API.
Choose **Apps** to switch between the assistant, operations, enterprise records, reports,
coding, security, workspace and work screen. The menu also switches languages.

| Action | Shortcut |
| --- | --- |
| Open settings for models and grants | S |
| Create an objective with optional attachments | K |
| Follow the busiest cells automatically | D |
| Adjust the display | T |

Type in the chat composer for a direct answer or hand off a task. Select a cell to
inspect its current assignment. Worker details depend on the active account.
The 2D map remains available when the browser cannot render the WebGL scene.

## Development

Use Node.js 22.14+ and npm. Run these commands inside `console/`.

```sh
npm ci --ignore-scripts
npm test
npm run build:hive
```

`dist-hive/` contains the two production entry points. For hot reload, start the API
and run `npm run dev:hive`. Set `HIVE_BACKEND` to the URL of your own local instance if
it uses another port. The development server proxies API calls and the Hive WebSocket
to that instance. Use the combined build to test navigation to other applications.

For a standalone simulation run `npm run build:demo`, then open
`output/demo/Hive-demo.html`. It uses synthetic state and never needs credentials.
See the [runtime](../docs/runtime.md), [conversation guide](../docs/hive-chat.md)
and [license notices](../THIRD_PARTY.md).
