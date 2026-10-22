#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_bin="${SPOTIFY_RECORDER_PYTHON:-python3}"
if [[ -x "$project_dir/.venv/bin/python" && -z "${SPOTIFY_RECORDER_PYTHON:-}" ]]; then
    python_bin="$project_dir/.venv/bin/python"
fi
exec "$python_bin" "$project_dir/recorder.py" "$@"
