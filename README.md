# Spotify Recorder

Record Spotify playback on Linux as individual MP3 files with ID3 tags. Supports
native Spotify installations and the Spotify Flatpak, including use from Toolbx.
Audio is captured in real time from an isolated virtual output, keeping other
applications and desktop notifications out of the recording.

## Run with rootless Podman

Spotify stays on the host desktop. Start it before running the recorder. The
container handles recording, encoding and tags; it shares the current user's
PulseAudio/PipeWire socket and session D-Bus socket. No systemd unit or autostart
is installed.

```bash
./run-container.sh build
./run-container.sh --help
./run-container.sh --from-playlist-json songs/PLAYLIST_DIRECTORY/playlist.json --no-record
./run-container.sh --detach --from-playlist-json songs/PLAYLIST_DIRECTORY/playlist.json
podman logs -f spotify-recorder
podman stop spotify-recorder
```

Without `--detach`, the job runs in the terminal. With `--detach`, Podman runs it
in the background until completion; the container is removed automatically.
Logs persist under `.local/container/`; `latest-run.log` points to the latest
recorder invocation, even after automatic container removal. `latest-verify.log`
and `latest-capture.log` cover verification and direct capture commands.
Closing the terminal does not stop a detached job. Keep the desktop session
logged in and awake. Existing tracks are skipped, so the same saved playlist can
be used to retry missing entries. Failures produce a nonzero job exit status.

Output persists in the checkout's `songs/` directory. `.env` is mounted read-only,
`.cache` remains writable for token refresh, and neither is copied into the image.
`example.env` provides the configuration template. A new authorization can be run
with `./run-container.sh authorize`; the browser callback binds to loopback only.

Verify all files, tags, durations, full MP3 decoding and audio presence:

```bash
./run-container.sh verify songs/PLAYLIST_DIRECTORY/playlist.json --report /state/verification.json
```

The report persists at `.local/container/verification.json`. Verification returns
nonzero for missing, invalid or silent tracks. It does not prove sample-accurate
track boundaries or replace listening checks.

The image uses official Fedora packages and runs with the current user's UID,
a read-only root filesystem and no added capabilities. SELinux separation is
disabled for this container because it deliberately connects to existing desktop
sockets; those sockets are not relabeled. Access to session D-Bus means this is a
trusted desktop helper. Audio-output isolation keeps other applications out of
the recording; it is not isolation from the user's desktop session.

Set `SPOTIFY_RECORDER_IMAGE` or `SPOTIFY_RECORDER_CONTAINER_NAME` to override the
local image or container name. The default name prevents accidentally launching
two recording jobs at once. The host startup script uses Podman directly.

## Requirements

- Python 3.10 or newer.
- A running desktop audio session with PulseAudio or PipeWire's PulseAudio server.
- Spotify, installed natively or as `com.spotify.Client` from Flathub.
- `ffmpeg` and `ffprobe`, with PulseAudio input and the `libmp3lame` encoder.
- `pactl` (pulseaudio-utils) and `playerctl`.
- A Spotify Developer app and a Spotify account eligible for development-mode API access.

No system audio configuration files need to be edited. `mp3splt` is no longer required.

## Installation

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp example.env .env
chmod 600 .env
```

For Fedora Atomic, keep Spotify as a Flatpak and install CLI dependencies inside
an existing Toolbx container:

```bash
toolbox run -c fedora-toolbox-43 sudo dnf install ffmpeg-free pulseaudio-utils playerctl
toolbox run -c fedora-toolbox-43 python3 -m venv .venv
toolbox run -c fedora-toolbox-43 .venv/bin/python -m pip install -r requirements.txt
```

`bash run-toolbox.sh ...` runs the CLI in `fedora-toolbox-43`. Set
`SPOTIFY_RECORDER_TOOLBOX` to use a different container. Toolbx must share the
host's audio and session D-Bus sockets; Spotify continues running on the host.

## Configuration and authorization

Create an app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard),
select Web API and register `http://127.0.0.1:8000/callback` as a redirect URI.
Enter the app's Client ID and Client Secret in your local `.env` file, then run:

```bash
.venv/bin/python authorize.py
```

From Toolbx:

```bash
toolbox run -c fedora-toolbox-43 .venv/bin/python authorize.py
```

Open `http://127.0.0.1:8000/` and approve playlist access. The callback server
binds only to loopback, handles browser connections concurrently, checks OAuth
state and stops after authorization or 15 minutes. Credentials and the `.cache`
token file are ignored by Git. Do not publish either file.

`SPOTIFY_RECORDER_ENV_FILE` and `SPOTIFY_RECORDER_TOKEN_CACHE` can override their
locations. Playback control uses local MPRIS, not Spotify's remote playback API.

## Usage

Replace the example identifiers with your own Spotify links or IDs:

```bash
.venv/bin/python api.py --no-record 'https://open.spotify.com/playlist/PLAYLIST_ID'
.venv/bin/python api.py 'https://open.spotify.com/playlist/PLAYLIST_ID'
.venv/bin/python api.py 'https://open.spotify.com/intl-de/track/TRACK_ID'
.venv/bin/python api.py 'spotify:album:ALBUM_ID' --bitrate 192
.venv/bin/python api.py --search 'song title artist'
```

- `--no-record` lists the planned files without starting playback or capture.
- `--bitrate` selects MP3 encoding at 160, 192, 256 or 320 kbit/s (default 320).
- `--order first|last|random` controls processing order; the default is playlist order.
- Existing files are skipped. `--overwrite` replaces them; `--update-metadata`
  refreshes tags on existing files.
- Playlist files have numeric prefixes preserving their original playlist positions.
- Output is stored under `songs/`; temporary/incomplete files are not accepted as successful recordings.

The recorder explicitly opens each requested track. Spotify may show its album
in the interface: this is not a playlist playback context. The script must select
each subsequent requested track itself, rather than trust Spotify's automatic
next track. Do not use Spotify on another device or manually change playback
while recording. Disable crossfade and Automix first. The isolated output is
not forwarded to speakers; silent speakers alone do not indicate a stopped job.

## Validation and current limits

The regression suite covers regional links, old/new playlist responses,
pagination, album tracks without nested album metadata, ID3 fallback, failed
cover downloads, lyrics persistence, dry runs and concurrent OAuth connections.

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

A 24-track saved playlist has been verified after resuming missing entries in
a rootless Podman container: all expected MP3 files passed source/title-tag and
duration checks, full decoding and audio-presence checks. The regular playlist
API lookup and token refresh also work from the container. A separate synthetic
container test confirms that `podman stop` reaches the capture child and permits
cleanup before exit.

Spotify may apply pause, seek and repeat-mode changes asynchronously. The
recorder retries seeking, waits for confirmed single-track repeat and rechecks
repeat mode while capturing. It allows up to five seconds for playback to start;
after playback begins, an unexpected pause still discards the incomplete recording.
Capture preroll accounts for the startup delay and the encoded output is limited
to the requested duration. Unit tests and structural audio checks do not establish
sample-accurate track boundaries.

Native startup and PulseAudio are supported by the implementation but have not
received the same live verification as Flatpak on PipeWire. The client requires
a desktop session; `--headless` reports an explicit unsupported-option error.

Other remaining features:

- Playback and metadata without a Spotify Developer app.
- Recording saved/liked tracks or the currently playing item directly.
- Additional output formats beyond MP3.
- Continuous recording with accurate track-boundary splitting.
- Broader availability/market handling and recovery for unavailable entries.

Optional lyrics retrieval uses an external service and may be unavailable.

## Saved playlist fallback

```bash
.venv/bin/python api.py --from-playlist-json /path/to/playlist.json --no-record
.venv/bin/python api.py --from-playlist-json /path/to/playlist.json
```

This reads the saved metadata without authenticating to the Spotify Web API.
Each entry is opened explicitly by its track URI, recorded separately and tagged
from the saved data. Track repeat is requested and confirmed before capture, preventing Spotify
from advancing to the next album track. Previous repeat/shuffle settings are restored afterwards. Existing files
are skipped. Failed entries are reported while the remaining saved entries are
still attempted; any failures produce a nonzero final exit status. Playback
itself still requires a working Spotify client and access to the requested songs.
