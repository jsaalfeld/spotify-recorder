from spotipy import Spotify
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyClientCredentials, SpotifyOAuth
from dotenv import load_dotenv
from json import dump as json_dump
from json import load as json_load
from os import getenv, makedirs
from pathlib import Path
import sys
from urllib.parse import urlparse
import subprocess
from os.path import exists
from utils import DINFO, DERROR, INFO, ERROR
from argparse import ArgumentParser
import mutagen
from mutagen.id3 import Encoding
import requests
from sys import argv

import signal


def signal_handler(sig, frame):
    raise KeyboardInterrupt


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def run_capture(command):
    """Forward cancellation to the backend so it can restore desktop audio."""
    process = subprocess.Popen(command)
    try:
        code = process.wait()
        if code:
            raise subprocess.CalledProcessError(code, command)
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        raise


load_dotenv(getenv("SPOTIFY_RECORDER_ENV_FILE", str(Path(__file__).with_name(".env"))))

OUT_FOLDER = "songs"


class sp_instance:
    def __init__(self, args=None):
        self.verbose = True if ("verbose" in args and args.verbose) else False
        self.headless = True if ("headless" in args and args.headless) else False
        self.infos = True if ("infos" in args and args.infos) else False
        self.sp = None

        cid = getenv("SPOTIPY_CLIENT_ID")
        secret = getenv("SPOTIPY_CLIENT_SECRET")

        if not cid or cid == "YOUR_CLIENT_ID":
            DERROR(
                "Client ID not set. Please update the .env file with your own Client ID. See README.md for instructions."
            )
            exit(1)
        if not secret or secret == "YOUR_CLIENT_SECRET":
            DERROR(
                "Client Secret not set. Please update the .env file with your own Client Secret. See README.md for instructions."
            )
            exit(1)

        self.client_credentials_manager = SpotifyClientCredentials(
            client_id=cid, client_secret=secret
        )

        self.scope = "playlist-read-private playlist-read-collaborative"

        self.sp = Spotify(
            auth_manager=SpotifyOAuth(
                scope=self.scope,
                open_browser=False,
                cache_path=getenv("SPOTIFY_RECORDER_TOKEN_CACHE", ".cache"),
            ),
            requests_timeout=20,
            retries=0,
        )

    def fix_filename(self, filename: str) -> str:
        filename = (
            filename.replace("/", "_")
            .replace(" ", "_")
            .replace('"', "_")
            .replace("'", "_")
            .replace(",", "_")
            .replace("$", "_")
            .replace(":", "_")
        )
        while "__" in filename:
            filename = filename.replace("__", "_")
        return filename

    def link_to_id(self, link):
        if link.startswith("spotify:"):
            parts = link.split(":")
            if len(parts) != 3:
                raise ValueError("Expected spotify:TYPE:ID")
            kind, identifier = parts[1:]
        elif link.startswith(("https://", "http://")):
            parsed = urlparse(link)
            if parsed.hostname != "open.spotify.com":
                raise ValueError("Expected an open.spotify.com URL")
            parts = [part for part in parsed.path.split("/") if part]
            if parts and parts[0].startswith("intl-"):
                parts.pop(0)
            if len(parts) != 2:
                raise ValueError("Expected a Spotify track, playlist or album URL")
            kind, identifier = parts
        else:
            kind, identifier = "track", link
        if kind not in ("track", "album", "playlist") or not identifier.isalnum():
            raise ValueError("Unsupported Spotify URL or identifier")
        return kind, identifier

    def track_by_id(self, track_id=None, filename=None):
        track = self.sp.track(track_id)

        if filename:
            with open(filename, "w") as fw:
                json_dump(track, fw, indent=2)
        return track

    def type_by_id(self, type=None, id=None, filename=None) -> dict:
        if not id:
            return INFO(f"No {type} specified"), None

        if type == "playlist":
            results = self.sp.playlist(id)
        elif type == "album":
            results = self.sp.album(id)

        else:
            DERROR(f"type {type} not expected here\n")
            exit(1)
        if type == "playlist":
            page = results.get("items") or results.get("tracks")
            if page is None:
                page = self.sp._get(f"playlists/{id}/items", limit=50)
            results["tracks"] = page
            for item in page["items"]:
                if "item" in item:
                    item["track"] = item["item"]
        if type == "album":
            album = {key: value for key, value in results.items() if key != "tracks"}
            for track in results["tracks"]["items"]:
                track.setdefault("album", album)
        tracks = results["tracks"]
        while tracks["next"]:
            tracks = self.sp.next(tracks)
            for item in tracks["items"]:
                if type == "album":
                    item.setdefault("album", album)
                if "item" in item:
                    item["track"] = item["item"]
            results["tracks"]["items"].extend(tracks["items"])

        if filename:
            with open(filename, "w") as fw:
                json_dump(results, fw, indent=2)
        return results

    def record_multiple(self, type, info, args):
        fname, fpath = self.set_fpath(type, info)
        songs_count = len(info["tracks"]["items"])
        makedirs(fpath, exist_ok=True)

        json_path = f"{fpath}/{type}.json"

        new_snapshot_id = None
        if exists(json_path) and type == "playlist":
            fo = open(json_path)
            new_snapshot_id = json_load(fo)["snapshot_id"]
            print(new_snapshot_id, info["snapshot_id"])

        if new_snapshot_id and new_snapshot_id == info["snapshot_id"]:
            print(f"No change in {type}")
            print(f"Total songs : {songs_count}")
        else:
            print(f"Creating {type} or updating {type}")
            with open(json_path, "w") as fw:
                json_dump(info, fw, indent=2)

        self.print_multiple_info(type, info)
        if args.no_record:
            return

        trackinfolist = info["tracks"]["items"]
        if args.order == "random":
            from random import shuffle

            shuffle(trackinfolist)
        elif args.order == "last":
            trackinfolist.reverse()

        failures = []
        for track_info in trackinfolist:
            if type == "playlist":
                track_info = track_info["track"]
            if not track_info or track_info.get("type") != "track":
                raise RuntimeError("Playlist contains unavailable or unsupported entries")
            playlist_name = info["name"]

            filename = f"{track_info['name']} - {', '.join([artist['name'] for artist in track_info['artists']])}"
            print(f"Song : {filename} ... ", end="")
            if track_info.get("is_playable") is False:
                print("It seems this isn't available in any market ... Skipping.")
                continue
            if track_info.get("is_local", False):  # or not track_info['is_playable']:
                continue
            if exists(self.set_track_filename(track_info, fpath)) and not (
                args.overwrite or args.update_metadata
            ):
                print("Track recorded - continue")
                continue

            print("")
            if args.verbose or args.infos:
                if type == "album":
                    track_info = self.sp.track(track_info["id"])
                self.print_track_info(track_info)
            try:
                self.record_manager(
                    track_info,
                    fpath,
                    args,
                    fname=fname,
                    record=(not args.no_record),
                    playlist_name=playlist_name,
                )
            except (RuntimeError, subprocess.CalledProcessError) as exc:
                if not getattr(args, "from_playlist_json", None):
                    raise
                failures.append(track_info["name"])
                print(f"Track failed; continuing with next saved entry: {exc}", file=sys.stderr)
        if failures:
            raise RuntimeError(f"{len(failures)} tracks failed: {', '.join(failures)}")

    def record_manager(
        self, track_info, folder_path, args=None, fname=None, record=True, playlist_name=None
    ):
        uri = track_info["uri"]
        duration_ms = track_info["duration_ms"]

        filepath = self.set_track_filename(track_info, folder_path)
        if not record:
            INFO(f"Would record: {filepath}")
            return filepath

        file_exists = exists(filepath)
        if file_exists:
            DINFO(f"An existing recorded file was found at {filepath}")
            if args.update_metadata:
                self.edit_metadata(filepath, track_info, playlist_name=playlist_name)

        if record:
            if not file_exists or args.overwrite:
                track_info["output_filepath"] = filepath

                run_capture(
                    [
                        sys.executable,
                        str(Path(__file__).with_name("recorder.py")),
                        uri,
                        filepath,
                        str(duration_ms / 1000),
                        "--bitrate",
                        str(args.bitrate),
                    ]
                )

        if not exists(filepath):
            DERROR(f'"{filepath}" : Filepath does not exist. Exiting')
            return False

        if not file_exists or args.overwrite:
            self.edit_metadata(filepath, track_info, playlist_name=playlist_name)
            self.add_lyrics(args.lyrics_mode, filepath, track_info)

        return filepath

    def set_track_filename(self, track_info, folder_path=None):
        filename = f"{track_info['name']} - {','.join([artist['name'] for artist in track_info['artists']])}"
        filename = self.fix_filename(filename)[:110]
        if "_playlist_index" in track_info:
            filename = f"{track_info['_playlist_index']:03d}_" + filename
        filepath = f"{folder_path + '/' if folder_path else ''}{filename}.mp3"
        return filepath

    def set_fpath(self, type, info):
        if type == "playlist":
            author = info["owner"].get("display_name") or info["owner"].get("id", "playlist")
        else:
            author = ", ".join([artist["name"] for artist in info["artists"]])
        name = info["name"]
        fname = self.fix_filename(f"{info['id']} - {author} - {name}")
        fpath = f"{OUT_FOLDER}/{fname}"
        return fname, fpath

    def search_track(self, track_name=None, filename=None):
        if not track_name:
            return DINFO("No track specified")
        results = self.sp.search(q="track:" + track_name, type="track", limit=10)
        results = results["tracks"]
        tracks = results["items"]

        if filename:
            with open(filename, "w") as fw:
                json_dump(tracks, fw, indent=2)
        return tracks

    def print_track_info(self, info=None):
        if not info:
            return DINFO("No track info, exit")

        with open("track.json", "w") as fo:
            json_dump(info, fo)

        duration = int(info["duration_ms"]) // 1000
        print(
            f"{info['name']} — {', '.join(a['name'] for a in info['artists'])} "
            f"({duration // 60}:{duration % 60:02d})"
        )
        print(f"URI: {info['uri']}")

    def print_multiple_info(self, type, info):
        if not info:
            return DINFO(f"No {type} info, exit")

        fname, fpath = self.set_fpath(type, info)

        total_songs = info["tracks"]["total"]

        recorded = [False for x in range(total_songs)]
        print(f"Recorded {'Song':^26s}  | filepath")

        for i, item in enumerate(info["tracks"]["items"]):
            if type == "playlist":
                item = item["track"]
                if item is None:
                    raise RuntimeError("Unavailable playlist entry")
                item["_playlist_index"] = i + 1

            filepath = self.set_track_filename(item, fpath)

            filename = (
                f"{item['name']} - {','.join([artist['name'] for artist in item['artists']])}"
            )
            if len(filename) > 30:
                filename = filename[:29] + "…"

            str_exists = " "
            if exists(filepath):
                recorded[i] = True
                str_exists = "x"

            print(f"  [{str_exists}] {filename[0:30].ljust(30, ' ')} | {filepath}")

        if total_songs == 0:
            raise RuntimeError("Playlist contains no accessible tracks")
        total_recorded = sum(x for x in recorded)
        print(
            f"Songs recorded : {total_recorded} / {total_songs} ({total_recorded / total_songs * 100:.1f}%)"
        )
        print(f'Playlist folder path : "{fpath}"')

    def edit_metadata(self, filepath, track_info, playlist_name=None):
        if self.verbose:
            DINFO("Edit metadata")

        from mutagen.id3 import (
            ID3,
            TIT2,
            TPE1,
            TPE2,
            TALB,
            TPUB,
            TCON,
            APIC,
            TDRC,
            TENC,
            TRCK,
            TSRC,
            WXXX,
            COMM,
        )

        f = ID3(filepath)

        f.setall("TIT2", [TIT2(text=track_info["name"])])

        f.setall(
            "TPE1", [TPE1(text=", ".join([artist["name"] for artist in track_info["artists"]]))]
        )

        f.setall(
            "TPE2",
            [
                TPE2(
                    text=", ".join(
                        artist["name"]
                        for artist in (
                            track_info.get("album", {}).get("artists") or track_info["artists"]
                        )
                    )
                )
            ],
        )

        album = track_info["album"]["name"] + (
            " - single" if track_info["album"]["album_type"] == "single" else ""
        )
        f.setall("TALB", [TALB(text=album)])

        f.setall("TPUB", [TPUB(text="spotify-recorder")])

        f.setall(
            "TSRC", [TSRC(encoding=3, text=track_info.get("external_ids", {}).get("isrc", ""))]
        )

        if "genres" in track_info["artists"]:
            genres = ", ".join(g for g in track_info["artists"]["genres"])
            f.setall("TCON", [TCON(text=genres)])

        f.setall("TDAT", [])
        f.setall("TYER", [])
        f.setall("TDRC", [TDRC(text=track_info["album"]["release_date"])])

        f.setall("TENC", [TENC(text="spotify-recorder with FFmpeg")])

        comm = "Recorded from Spotify"
        if playlist_name:
            comm += f":{playlist_name}"
        f.setall("COMM", [COMM(text=comm)])

        f.setall("TRCK", [TRCK(text=str(track_info["track_number"]))])

        if "spotify_uri" not in [frame.desc for frame in f.getall("WXXX")]:
            f.setall(
                "WXXX", [WXXX(encoding=Encoding.UTF8, desc="spotify_uri", url=track_info["uri"])]
            )

        f.save()

        images = track_info.get("album", {}).get("images", [])
        if images:
            try:
                res = requests.get(images[0]["url"], timeout=15)
                res.raise_for_status()
                audio = mutagen.File(filepath)
                audio.tags.add(
                    APIC(
                        mime=res.headers.get("Content-Type", "image/jpeg"),
                        type=3,
                        desc="Cover",
                        data=res.content,
                    )
                )
                audio.save()
            except requests.RequestException:
                DINFO("Cover unavailable; audio and text tags saved.")

    def add_lyrics(self, mode, filepath, track_info):
        if mode == "none":
            if self.verbose:
                DINFO("Skipped lyrics")
            return

        if self.verbose:
            DINFO("Adding lyrics")

        track_id = track_info["id"]
        url = f"https://spotify-lyric-api.herokuapp.com/?trackid={track_id}&format=lrc"
        try:
            res = requests.get(url, timeout=15)
            if res.status_code == 200 and res.headers.get("Content-Type") == "application/json":
                lrc_lyrics = res.json()
            else:
                DERROR(
                    f"Failed to get lyrics. Status: {res.status_code}, Content-Type: {res.headers.get('Content-Type')}, Response: {res.text}"
                )
                return
        except ValueError:
            return DERROR(f"Failed to download lyrics. Invalid JSON response: {res.text}")
        except Exception as e:
            DERROR(f"Failed to download lyrics. Unexpected error : {e}")
            return

        from mutagen.id3 import ID3, USLT, SYLT, Encoding

        audio = ID3(filepath)

        if mode == "unsynced" or mode == "both":
            uslt_lyrics = "\n".join([a["words"] for a in lrc_lyrics["lines"]])
            audio["USLT::eng"] = USLT(encoding=3, lang="eng", text=uslt_lyrics)

        lrc_data = []
        for item in lrc_lyrics["lines"]:
            text = item["words"]
            timer = item["timeTag"]
            tm = timer.split(":")
            ts = tm[1].split(".")

            min = int(tm[0])
            sec = int(ts[0])
            ms = int(ts[1]) * 10
            timestamp = (min * 60 + sec) * 1000 + ms

            lrc_data.append((text, timestamp))
        if lrc_data and lrc_data[-1][0] == "":
            lrc_data = lrc_data[:-1]

        if mode == "synced" or mode == "both":
            audio.setall(
                "SYLT", [SYLT(encoding=Encoding.UTF8, lang="eng", format=2, type=1, text=lrc_data)]
            )

        if mode == "synced_USLT":
            sylt_lyrics = "".join([f"[{a['timeTag']}]{a['words']}\n" for a in lrc_lyrics["lines"]])
            audio["USLT::eng"] = USLT(encoding=3, lang="eng", text=sylt_lyrics)

        audio.save()

    __search_track = search_track


def main():
    parser = ArgumentParser(description="Spotify Recorder")

    parser.add_argument("links", action="store", nargs="*")  # song / playlist uri
    parser.add_argument("-s", "--search", action="store", nargs=1, help="search for a song")

    parser.add_argument(
        "-v", "--verbose", action="store_true", default=False, help="enable verbose mode"
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="[NOT YET SUPPORTED] enable spotify headless mode (requires xfvb)",
    )
    parser.add_argument("--infos", action="store_true", default=False, help="print infos")
    parser.add_argument(
        "--overwrite", action="store_true", default=False, help="overwrite song if already exist"
    )
    parser.add_argument(
        "--update-metadata",
        action="store_true",
        default=False,
        help="update metadata if file already exists",
    )
    parser.add_argument(
        "--lyrics-mode",
        choices=["none", "synced", "unsynced", "both", "synced_USLT"],
        default="none",
        help="Lyrics writing mode",
    )
    parser.add_argument(
        "--order",
        choices=["first", "last", "random"],
        default="first",
        help="Which song to start with when recording playlist",
    )

    parser.add_argument(
        "--bitrate",
        type=int,
        choices=[160, 192, 256, 320],
        default=320,
        help="MP3 bitrate in kbit/s",
    )
    parser.add_argument(
        "--no-record", action="store_true", default=False, help="don't actually record"
    )
    parser.add_argument("-f", "--file", action="store", nargs=1, help="Input file")

    parser.add_argument(
        "--from-playlist-json",
        type=Path,
        help="Record saved playlist entries without contacting the Spotify API",
    )
    args = parser.parse_args()
    if args.verbose:
        DINFO(f"Arguments : {args}")

    if args.headless:
        parser.error("--headless is not supported; use an existing desktop Spotify session")
    if args.from_playlist_json:
        with args.from_playlist_json.open() as saved:
            info = json_load(saved)
        page = info.get("tracks") or info.get("items")
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            parser.error("Saved playlist needs tracks.items or items.items")
        for entry in page["items"]:
            entry["track"] = entry.get("track", entry.get("item"))
            track = entry["track"]
            if not track or not all(
                key in track for key in ("uri", "name", "artists", "album", "duration_ms")
            ):
                parser.error("Saved playlist contains incomplete track metadata")
            if not track["uri"].startswith("spotify:track:") or track["duration_ms"] <= 0:
                parser.error("Saved playlist contains an unsupported track or duration")
        if page.get("next") and len(page["items"]) < page.get("total", len(page["items"]) + 1):
            parser.error("Saved playlist is incomplete; fetch all pages first")
        page["total"] = len(page["items"])
        info["tracks"] = page
        client = sp_instance.__new__(sp_instance)
        client.verbose = args.verbose
        client.record_multiple("playlist", info, args)
        return
    if not args.links and not args.search:
        parser.print_help()
        return
    sp = sp_instance(args)

    if not args.search and len(args.links) == 0:
        INFO(f"Usage : python3 {argv[0]} <share link> or <query>\n  [options]")
        print(f"Example : python3 {argv[0]} https://open.spotify.com/track/X  [options]")
        print(f"          python3 {argv[0]} https://open.spotify.com/playlist/X  [options]")
        print(f'          python3 {argv[0]} --search "song name author"  [options]')
        return

    if args.search:
        requested = " ".join(args.search)

        if args.verbose:
            DINFO(f"Requested : {requested}")

        tracks = sp.search_track(requested, "tracks.json")

        id = 0
        if len(tracks) == 0:
            return ERROR("No song found.")
        elif len(tracks) > 1:
            INFO(
                "\n".join(
                    [
                        f"{itrack} : {track['name']} - {', '.join([artist['name'] for artist in track['artists']])} [{track['album']['name']}]"
                        for itrack, track in enumerate(tracks)
                    ]
                )
            )
            id = input("Choose id : ")
            if not id.isnumeric() or int(id) < 0 or int(id) > len(tracks) - 1:
                return DERROR(f"Must be an integer from 0 to {len(tracks) - 1}")
        track_info = tracks[int(id)]

        if args.verbose or args.infos:
            sp.print_track_info(track_info)

        sp.record_manager(track_info, ".", args, record=(not args.no_record))

    if args.file:
        filepath = args.file[0]
        if not exists(filepath):
            DERROR(f"--file can't access {filepath}")
            exit()
        args.no_record = True

        link = args.links[0]
        type, id = sp.link_to_id(link)
        if type != "track":
            DERROR('--file requires that URI type must be "track"')

        track_info = sp.track_by_id(id)
        if args.verbose or args.infos:
            sp.print_track_info(track_info)
        sp.edit_metadata(filepath, track_info)
        sp.add_lyrics(args.lyrics_mode, filepath, track_info)
        exit()

    for link in args.links:
        type, id = sp.link_to_id(link)
        if args.verbose:
            DINFO(f"Requested : [{type}] {id}")

        if type == "track":
            track_info = sp.track_by_id(id)

            if args.verbose or args.infos:
                sp.print_track_info(track_info)
            sp.record_manager(track_info, ".", args, record=(not args.no_record))

        elif type == "album" or type == "playlist":
            info = sp.type_by_id(type, id)

            if args.verbose or args.infos:
                sp.print_multiple_info(type, info)

            sp.record_multiple(type, info, args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Recording cancelled; desktop audio restored.", file=sys.stderr)
        sys.exit(130)
    except (ValueError, RuntimeError, SpotifyException, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
