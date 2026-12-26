#!/usr/bin/env python3
"""Record only Spotify through a temporary PipeWire-Pulse sink."""

import argparse
import fcntl
import json
import shutil
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile
import time


def run(*args, check=True):
    return sp.run(
        args, check=check, text=True, stdout=sp.PIPE, stderr=sp.PIPE, timeout=30
    ).stdout.strip()


def player(*args, check=True):
    return run("playerctl", "-p", "spotify", *args, check=check)


def inputs():
    return [
        s
        for s in json.loads(run("pactl", "-f", "json", "list", "sink-inputs"))
        if "spotify" in s.get("properties", {}).get("application.name", "").lower()
    ]


def interrupted(signum, frame):
    raise KeyboardInterrupt


def ensure_track_repeat():
    """Spotify may briefly report Playlist after receiving the Track request."""
    player("loop", "Track")
    deadline = time.monotonic() + 5
    while player("loop") != "Track":
        if time.monotonic() > deadline:
            raise RuntimeError("Spotify did not enable single-track repeat")
        time.sleep(0.2)
        player("loop", "Track")


def seek_to_start():
    """Retry asynchronous pause/seek requests before capturing the beginning."""
    deadline = time.monotonic() + 10
    while True:
        player("pause")
        player("position", "0")
        time.sleep(0.2)
        if player("status") == "Paused" and float(player("position")) <= 0.1:
            return
        if time.monotonic() > deadline:
            raise RuntimeError("Spotify did not seek to the beginning")


def capture_duration(wav):
    return float(
        run(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            wav,
        )
    )


def wait_for_playback_start(uri, recorder, wav):
    deadline = time.monotonic() + 5
    while True:
        if recorder.poll() is not None:
            raise RuntimeError("Recorder exited unexpectedly")
        current = player("metadata", "xesam:url", check=False)
        if uri.split(":")[-1] not in current:
            raise RuntimeError("Spotify changed track before playback started")
        status = player("status")
        position_query_started = time.monotonic()
        position = float(player("position"))
        if status == "Playing":
            captured = capture_duration(wav)
            # Do not trim away audio captured while querying position and duration.
            query_time = time.monotonic() - position_query_started
            return max(0, captured - position - query_time), position
        if status != "Paused":
            raise RuntimeError(f"Spotify playback did not start (status={status!r})")
        if time.monotonic() >= deadline:
            raise RuntimeError("Spotify playback did not start within 5 seconds")
        time.sleep(0.055)


def record(uri, destination, duration, bitrate=320):
    if not uri.startswith("spotify:track:") or not 0 < duration < 86400:
        raise ValueError("Expected Spotify track URI and positive duration")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    sink = "spotify_recorder_" + str(os.getpid())
    module = None
    recorder = None
    previous = {}
    previous_loop = None
    previous_shuffle = None
    try:
        if "spotify" not in run("playerctl", "-l", check=False).splitlines():
            if shutil.which("spotify"):
                command = ["spotify"]
            elif shutil.which("flatpak"):
                command = ["flatpak", "run", "com.spotify.Client"]
            elif shutil.which("flatpak-spawn"):
                command = ["flatpak-spawn", "--host", "flatpak", "run", "com.spotify.Client"]
            else:
                raise RuntimeError(
                    "Start Spotify on the desktop; no Spotify launcher is available in this environment"
                )
            sp.Popen(command, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
            deadline = time.monotonic() + 30
            while "spotify" not in run("playerctl", "-l", check=False).splitlines():
                if time.monotonic() > deadline:
                    raise RuntimeError("Spotify did not start")
                time.sleep(0.2)
        player("pause")
        module = run(
            "pactl",
            "load-module",
            "module-null-sink",
            f"sink_name={sink}",
            "rate=44100",
            "channels=2",
        )
        player("open", uri)
        deadline = time.monotonic() + 30
        while True:
            for stream in inputs():
                previous.setdefault(str(stream["index"]), str(stream["sink"]))
                run("pactl", "move-sink-input", str(stream["index"]), sink)
            url = player("metadata", "xesam:url", check=False)
            if uri.split(":")[-1] in url and inputs():
                break
            if time.monotonic() > deadline:
                raise RuntimeError("Requested Spotify track or audio stream did not appear")
            time.sleep(0.1)
        seek_to_start()
        previous_shuffle = player("shuffle")
        previous_loop = player("loop")
        player("shuffle", "Off")
        # Never let Spotify advance into the album while recording a saved entry.
        ensure_track_repeat()
        # Recording starts while paused, preserving the full beginning.
        with tempfile.TemporaryDirectory(prefix="spotify-recorder-") as temp:
            wav = str(Path(temp) / "capture.wav")
            log = Path(temp) / "ffmpeg.log"
            with log.open("w") as errors:
                recorder = sp.Popen(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "pulse",
                        "-fragment_size",
                        "4096",
                        "-i",
                        sink + ".monitor",
                        "-ar",
                        "44100",
                        "-ac",
                        "2",
                        "-y",
                        wav,
                    ],
                    stdout=sp.DEVNULL,
                    stderr=errors,
                )
                deadline = time.monotonic() + 10
                while not Path(wav).exists() or Path(wav).stat().st_size < 4096:
                    if recorder.poll() is not None:
                        raise RuntimeError("Audio capture failed: " + log.read_text())
                    if time.monotonic() > deadline:
                        raise RuntimeError("Audio capture did not become ready")
                    time.sleep(0.02)
                player("play")
                preroll, position = wait_for_playback_start(uri, recorder, wav)
                started = time.monotonic() - position
                last_stream_check = started
                last_position = position
                print(f"Recording {destination.name} ({duration:.1f} seconds)", flush=True)
                while time.monotonic() - started < duration + 10:
                    if recorder.poll() is not None:
                        raise RuntimeError("Recorder exited unexpectedly")
                    if time.monotonic() - last_stream_check > 0.5:
                        streams = inputs()
                        if not streams:
                            raise RuntimeError("Spotify audio stream disappeared")
                        for stream in streams:
                            previous.setdefault(str(stream["index"]), str(stream["sink"]))
                            run("pactl", "move-sink-input", str(stream["index"]), sink)
                        if player("loop") != "Track":
                            print(
                                "Spotify repeat mode changed; restoring single-track repeat.",
                                flush=True,
                            )
                            ensure_track_repeat()
                        last_stream_check = time.monotonic()
                    current = player("metadata", "xesam:url", check=False)
                    if uri.split(":")[-1] not in current:
                        if last_position < duration - 0.5:
                            raise RuntimeError(
                                f"Spotify changed track at {last_position:.3f}s before expected end {duration:.3f}s"
                            )
                        break
                    status = player("status")
                    position = float(player("position"))
                    if position < last_position - 2 and last_position >= duration - 2:
                        # MPRIS can wrap before buffered output has drained.
                        time.sleep(max(0, duration - (time.monotonic() - started)))
                        break
                    last_position = position
                    if position >= duration - 0.15:
                        player("pause")
                        break
                    if status != "Playing":
                        elapsed = time.monotonic() - started
                        raise RuntimeError(
                            "Spotify playback interrupted; incomplete output discarded "
                            f"(status={status!r}, position={position:.3f}s, "
                            f"elapsed_since_play={elapsed:.3f}s, playing_seen=True)"
                        )
                    time.sleep(0.055)
                else:
                    raise RuntimeError("Spotify playback timed out")
                player("pause", check=False)
                drain_deadline = time.monotonic() + 5
                while True:
                    captured = capture_duration(wav)
                    if captured >= preroll + duration:
                        break
                    if time.monotonic() > drain_deadline:
                        raise RuntimeError("Audio capture ended before the expected duration")
                    time.sleep(0.05)
                recorder.send_signal(signal.SIGINT)
                recorder.wait(timeout=10)
                if recorder.returncode not in (0, 255):
                    raise RuntimeError("Audio capture failed: " + log.read_text())
                recorder = None
            partial = destination.with_name(destination.stem + ".partial.mp3")
            try:
                run(
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    wav,
                    "-ss",
                    str(preroll),
                    "-t",
                    str(duration),
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    f"{bitrate}k",
                    "-y",
                    str(partial),
                )
                measured = float(
                    run(
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_entries",
                        "format=duration",
                        "-of",
                        "csv=p=0",
                        str(partial),
                    )
                )
                if measured < duration - 1 or measured > duration + 3:
                    raise RuntimeError(f"Unexpected recorded duration: {measured:.2f}s")
                partial.replace(destination)
            finally:
                partial.unlink(missing_ok=True)
    finally:
        player("pause", check=False)
        if previous_loop is not None:
            player("loop", previous_loop, check=False)
        if previous_shuffle is not None:
            player("shuffle", previous_shuffle, check=False)
        if recorder is not None and recorder.poll() is None:
            recorder.send_signal(signal.SIGINT)
            try:
                recorder.wait(timeout=10)
            except sp.TimeoutExpired:
                recorder.kill()
                recorder.wait()
        for stream in inputs():
            old = previous.get(str(stream["index"]))
            if old is not None:
                run("pactl", "move-sink-input", str(stream["index"]), old, check=False)
        if module is not None:
            run("pactl", "unload-module", module, check=False)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("uri")
        parser.add_argument("output")
        parser.add_argument("duration", type=float)
        parser.add_argument("--bitrate", type=int, choices=[160, 192, 256, 320], default=320)
        args = parser.parse_args()
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", tempfile.gettempdir()))
        with (runtime / f"spotify-recorder-{os.getuid()}.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Another Spotify recording is already running") from None
            record(args.uri, args.output, args.duration, args.bitrate)
    except (Exception, KeyboardInterrupt) as exc:
        print("Recording stopped: " + (str(exc) or "interrupted"), file=sys.stderr)
        sys.exit(1)
