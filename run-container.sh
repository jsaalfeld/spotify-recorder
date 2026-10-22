#!/usr/bin/env bash
set -euo pipefail
umask 077
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
image="${SPOTIFY_RECORDER_IMAGE:-localhost/spotify-recorder:latest}"
name="${SPOTIFY_RECORDER_CONTAINER_NAME:-spotify-recorder}"
uid="$(id -u)"
gid="$(id -g)"
runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$uid}"
audio_socket="$runtime_dir/pulse/native"
bus_socket="$runtime_dir/bus"
mode="run"
if [[ "${1:-}" == "build" ]]; then
    shift
    exec podman build -t "$image" -f "$project_dir/Containerfile" "$@" "$project_dir"
fi
if [[ "${1:-}" == "authorize" || "${1:-}" == "verify" || "${1:-}" == "capture" ]]; then
    mode="$1"
    shift
fi
if [[ "${1:-}" == "--detach" ]]; then
    detached=true
    shift
else
    detached=false
fi
if ! podman image exists "$image"; then
    echo "Build the image first: $0 build" >&2
    exit 1
fi
if [[ ! -S "$audio_socket" || ! -S "$bus_socket" ]]; then
    echo "A desktop session with PulseAudio/PipeWire and session D-Bus is required." >&2
    exit 1
fi
mkdir -p "$project_dir/songs" "$project_dir/.local/container"
if [[ ! -f "$project_dir/.env" ]]; then
    cp "$project_dir/example.env" "$project_dir/.env"
    chmod 600 "$project_dir/.env"
    echo "Created .env template; fill it in for Spotify API access. Saved JSON needs no API credentials." >&2
fi
if [[ ! -e "$project_dir/.cache" ]]; then
    (umask 077; touch "$project_dir/.cache")
fi
log_path="$project_dir/.local/container/${mode}-$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
ln -sfn "$(basename -- "$log_path")" "$project_dir/.local/container/latest-$mode.log"
options=(run --rm --log-driver=k8s-file --log-opt="path=$log_path" --stop-timeout 30 --name "$name" --userns=keep-id --user "$uid:$gid"
    --read-only --cap-drop=all --security-opt=no-new-privileges
    --security-opt=label=disable --tmpfs /tmp:rw,nosuid,nodev,mode=1777
    --env "PULSE_SERVER=unix:/run/host/pulse-native"
    --env "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/host/session-bus"
    --env XDG_RUNTIME_DIR=/tmp
    --volume "$audio_socket:/run/host/pulse-native:ro"
    --volume "$bus_socket:/run/host/session-bus:ro"
    --volume "$project_dir/songs:/data/songs:rw"
    --volume "$project_dir/.env:/config/.env:ro"
    --volume "$project_dir/.cache:/config/token.json:rw"
    --volume "$project_dir/.local/container:/state:rw")
if [[ "$detached" == true ]]; then
    options+=(--detach)
fi
if [[ "$mode" == authorize ]]; then
    # Spotify redirects to a loopback-only callback; no other interface is published.
    options+=(--network=host --entrypoint python)
    exec podman "${options[@]}" "$image" /opt/app/authorize.py "$@"
fi
if [[ "$mode" == verify || "$mode" == capture ]]; then
    script=verify.py
    [[ "$mode" == capture ]] && script=recorder.py
    options+=(--entrypoint python)
    exec podman "${options[@]}" "$image" "/opt/app/$script" "$@"
fi
exec podman "${options[@]}" "$image" "$@"
