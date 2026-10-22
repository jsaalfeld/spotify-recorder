#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
container="${SPOTIFY_RECORDER_TOOLBOX:-fedora-toolbox-43}"
exec toolbox run -c "$container" bash -c 'cd -- "$1"; shift; exec .venv/bin/python api.py "$@"' bash "$project_dir" "$@"
