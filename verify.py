#!/usr/bin/env python3
"""Verify all saved playlist tracks, including full decoding and audio presence."""

import argparse
import json
from pathlib import Path
import re
import subprocess

from mutagen import MutagenError
from mutagen.id3 import ID3
from mutagen.mp3 import MP3


def verify_playlist(path, decode=True):
    path = Path(path)
    info = json.loads(path.read_text())
    page = info.get("tracks") or info["items"]
    results = []
    for index, item in enumerate(page["items"], 1):
        track = item.get("track", item.get("item"))
        result = {"index": index, "title": track["name"], "status": "missing"}
        files = list(path.parent.glob(f"{index:03d}_*.mp3"))
        if len(files) == 1:
            result["file"] = files[0].name
            try:
                audio = MP3(files[0])
                tags = ID3(files[0])
                result["duration"] = round(audio.info.length, 3)
                result["bitrate"] = audio.info.bitrate
                uri_tags = [t.url for t in tags.getall("WXXX") if t.desc == "spotify_uri"]
                if str(tags.get("TIT2", "")) != track["name"] or track["uri"] not in uri_tags:
                    raise ValueError("Title or source URI tag mismatch")
                if abs(audio.info.length - track["duration_ms"] / 1000) > 3:
                    raise ValueError("Duration differs by more than three seconds")
                if decode:
                    process = subprocess.run(
                        [
                            "ffmpeg",
                            "-nostdin",
                            "-hide_banner",
                            "-v",
                            "info",
                            "-xerror",
                            "-i",
                            str(files[0]),
                            "-af",
                            "volumedetect",
                            "-f",
                            "null",
                            "-",
                        ],
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        check=True,
                        timeout=max(60, audio.info.length),
                    )
                    match = re.search(r"max_volume: ([-\d.]+) dB", process.stderr)
                    if not match or float(match[1]) < -80:
                        raise ValueError("Recording is silent or has no measurable signal")
                    result["max_volume_db"] = float(match[1])
                result["status"] = "ok"
            except (ValueError, OSError, MutagenError, subprocess.SubprocessError) as exc:
                result.update(status="invalid", error=str(exc))
        elif files:
            result.update(status="invalid", error="More than one file for this position")
        results.append(result)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("playlist_json", type=Path)
    parser.add_argument("--metadata-only", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    results = verify_playlist(args.playlist_json, not args.metadata_only)
    for result in results:
        print(f"{result['index']:03d} {result['status'].upper()}: {result['title']}", flush=True)
    good = sum(result["status"] == "ok" for result in results)
    print(f"{good}/{len(results)} tracks verified.", flush=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(results, indent=2) + "\n")
    return 0 if good == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
