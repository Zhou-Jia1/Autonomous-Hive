"""Discoverable permissions and contracts for native workspace tools."""

DEFINITIONS = [
    {
        "name": "assistant.desktop",
        "title": "助理执行电脑",
        "category": "development",
        "description": "Create and inspect an isolated task desktop, navigate authorized public websites, read browser state, capture its screen or close it. Current session and grant are rechecked. No host access or terminal control is included.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {
                    "enum": [
                        "create",
                        "status",
                        "browser.navigate",
                        "browser.state",
                        "screen.capture",
                        "close",
                    ]
                },
                "desktop_id": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "assistant.desktop.terminal",
        "title": "执行电脑终端与输入控制",
        "category": "development",
        "description": "Run a command or GUI input inside an owned isolated execution desktop. Requires both desktop and terminal grants. A human takeover lease excludes agent input. This never executes on the host machine.",
        "input_schema": {
            "type": "object",
            "properties": {
                "desktop_id": {"type": "string", "minLength": 1},
                "action": {"enum": ["terminal.exec", "desktop.click", "desktop.type", "desktop.key"]},
                "arguments": {"type": "object"},
            },
            "required": ["desktop_id", "action", "arguments"],
            "additionalProperties": False,
        },
    },
]
