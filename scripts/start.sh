#!/usr/bin/env sh
set -eu

project_directory=$(CDPATH='' cd -P "$(dirname "$0")/.." && pwd)
cd "$project_directory"

if ! command -v uv >/dev/null 2>&1; then
    printf '%s\n' 'uv is required. Install uv and rerun this script.' >&2
    exit 1
fi
export HIVE_WEB_DIR="$project_directory/web/dist"
export HIVE_CONSOLE_DIR="$project_directory/console/dist-hive"
uv run --frozen python scripts/build_ui.py --if-needed
exec uv run --frozen hive serve "$@"
