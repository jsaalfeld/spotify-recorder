import copy
from http.client import HTTPConnection
import io
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from mutagen.id3 import ID3
import requests

from api import sp_instance
from authorize import create_server


def track(name="Example"):
    return {
        "type": "track",
        "id": "synthetic",
        "uri": "spotify:track:synthetic",
        "name": name,
        "duration_ms": 1000,
        "artists": [{"name": "Example Artist"}],
        "track_number": 1,
        "album": {
            "name": "Example Album",
            "album_type": "album",
            "release_date": "2026",
            "images": [],
        },
    }


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.client = sp_instance.__new__(sp_instance)
        self.client.verbose = False

    def test_regional_and_standard_links(self):
        for link in (
            "https://open.spotify.com/intl-de/track/abc?si=example",
            "https://open.spotify.com/track/abc",
            "spotify:track:abc",
            "abc",
        ):
            self.assertEqual(self.client.link_to_id(link), ("track", "abc"))

    def test_reject_unrelated_or_unsupported_links(self):
        for link in ("https://example.org/track/abc", "spotify:episode:abc", "spotify:track"):
            with self.assertRaises(ValueError):
                self.client.link_to_id(link)

    def test_new_playlist_schema_and_pagination(self):
        self.client.sp = SimpleNamespace(
            playlist=lambda _: {
                "items": {"items": [{"item": track("First")}], "total": 2, "next": "page2"}
            },
            next=lambda _: {"items": [{"item": track("Second")}], "total": 2, "next": None},
        )
        result = self.client.type_by_id("playlist", "synthetic")
        self.assertEqual(
            [i["track"]["name"] for i in result["tracks"]["items"]], ["First", "Second"]
        )

    def test_legacy_playlist_schema(self):
        self.client.sp = SimpleNamespace(
            playlist=lambda _: {"tracks": {"items": [{"track": track()}], "next": None, "total": 1}}
        )
        self.assertEqual(self.client.type_by_id("playlist", "synthetic")["tracks"]["total"], 1)

    def test_metadata_only_playlist_fetches_items(self):
        self.client.sp = SimpleNamespace(
            playlist=lambda _: {"name": "Example"},
            _get=lambda *args, **kwargs: {"items": [{"item": track()}], "next": None, "total": 1},
        )
        self.assertEqual(len(self.client.type_by_id("playlist", "synthetic")["tracks"]["items"]), 1)

    def test_album_tracks_inherit_album_on_all_pages(self):
        item = track()
        del item["album"]
        album = {
            "name": "Album",
            "artists": [{"name": "Album Artist"}],
            "tracks": {"items": [copy.deepcopy(item)], "next": "page2", "total": 2},
        }
        self.client.sp = SimpleNamespace(
            album=lambda _: copy.deepcopy(album),
            next=lambda _: {"items": [copy.deepcopy(item)], "next": None, "total": 2},
        )
        result = self.client.type_by_id("album", "synthetic")
        for item in result["tracks"]["items"]:
            self.assertEqual(item["album"]["artists"][0]["name"], "Album Artist")
            self.assertNotIn("tracks", item["album"])

    def test_id3_missing_album_artists_cover_and_isrc(self):
        with tempfile.TemporaryDirectory() as temp:
            filename = str(Path(temp) / "example.mp3")
            ID3().save(filename)
            self.client.edit_metadata(filename, track())
            tags = ID3(filename)
            self.assertEqual(str(tags["TIT2"]), "Example")
            self.assertEqual(str(tags["TPE2"]), "Example Artist")

    def test_cover_failure_preserves_text_tags(self):
        item = track()
        item["album"]["images"] = [{"url": "https://example.org/cover.jpg"}]
        with tempfile.TemporaryDirectory() as temp:
            filename = str(Path(temp) / "example.mp3")
            ID3().save(filename)
            with patch("api.requests.get", side_effect=requests.Timeout):
                self.client.edit_metadata(filename, item)
            self.assertEqual(str(ID3(filename)["TIT2"]), "Example")

    def test_lyrics_are_saved(self):
        response = SimpleNamespace(
            status_code=200,
            headers={"Content-Type": "application/json"},
            json=lambda: {"lines": [{"words": "Example text", "timeTag": "00:00.00"}]},
        )
        with tempfile.TemporaryDirectory() as temp:
            filename = str(Path(temp) / "example.mp3")
            ID3().save(filename)
            with patch("api.requests.get", return_value=response):
                self.client.add_lyrics("unsynced", filename, track())
            self.assertEqual(ID3(filename).getall("USLT")[0].text, "Example text")

    def test_dry_run_never_starts_recorder(self):
        with patch("api.subprocess.run") as run, patch("sys.stdout", new=io.StringIO()):
            self.client.record_manager(track(), ".", record=False)
            run.assert_not_called()


class PlaybackModeTests(unittest.TestCase):
    def test_delayed_track_repeat_is_confirmed_before_recording(self):
        from recorder import ensure_track_repeat

        statuses = iter(["Playlist", "Track"])
        calls = []

        def player(*args):
            calls.append(args)
            if len(args) == 1:
                return next(statuses)
            return ""

        with patch("recorder.player", side_effect=player), patch("recorder.time.sleep"):
            ensure_track_repeat()
        self.assertEqual(calls.count(("loop", "Track")), 2)

    def test_refused_track_repeat_fails_instead_of_recording_album(self):
        from recorder import ensure_track_repeat

        with (
            patch("recorder.player", return_value="Playlist"),
            patch("recorder.time.monotonic", side_effect=[0, 6]),
        ):
            with self.assertRaisesRegex(RuntimeError, "single-track repeat"):
                ensure_track_repeat()


class PlaybackStartTests(unittest.TestCase):
    def setUp(self):
        self.recorder = SimpleNamespace(poll=lambda: None)
        self.clock = 0.0

    def sleep(self, seconds):
        self.clock += seconds

    def test_waits_for_playing_and_excludes_delayed_start_from_preroll(self):
        from recorder import wait_for_playback_start

        statuses = iter(["Paused", "Paused", "Playing"])
        positions = iter(["0", "0", "0.12"])

        def player(*args, **kwargs):
            if args == ("metadata", "xesam:url"):
                return "spotify:track:synthetic"
            if args == ("status",):
                return next(statuses)
            if args == ("position",):
                return next(positions)
            raise AssertionError(args)

        with (
            patch("recorder.player", side_effect=player),
            patch("recorder.time.monotonic", side_effect=lambda: self.clock),
            patch("recorder.time.sleep", side_effect=self.sleep),
            patch("recorder.capture_duration", return_value=2.0),
        ):
            preroll, position = wait_for_playback_start(
                "spotify:track:synthetic", self.recorder, "capture.wav"
            )
        self.assertAlmostEqual(preroll, 1.88)
        self.assertEqual(position, 0.12)
        self.assertGreater(self.clock, 0)

    def test_startup_timeout_discards_capture(self):
        from recorder import wait_for_playback_start

        def player(*args, **kwargs):
            if args == ("metadata", "xesam:url"):
                return "spotify:track:synthetic"
            return "Paused" if args == ("status",) else "0"

        with (
            patch("recorder.player", side_effect=player),
            patch("recorder.time.monotonic", side_effect=lambda: self.clock),
            patch("recorder.time.sleep", side_effect=self.sleep),
            self.assertRaisesRegex(RuntimeError, "did not start"),
        ):
            wait_for_playback_start("spotify:track:synthetic", self.recorder, "capture.wav")

    def test_stopped_or_changed_track_fails_during_startup(self):
        from recorder import wait_for_playback_start

        for responses in (
            ["spotify:track:synthetic", "Stopped", "0"],
            ["spotify:track:other"],
        ):
            with (
                self.subTest(responses=responses),
                patch("recorder.player", side_effect=responses),
                self.assertRaises(RuntimeError),
            ):
                wait_for_playback_start("spotify:track:synthetic", self.recorder, "capture.wav")

    def test_pause_after_playing_discards_incomplete_output(self):
        from recorder import record

        statuses = iter(["Paused", "Playing", "Paused"])
        positions = iter(["0", "0.1", "0.2"])

        def player(*args, **kwargs):
            if args == ("metadata", "xesam:url"):
                return "spotify:track:synthetic"
            if args == ("status",):
                return next(statuses)
            if args == ("position",):
                return next(positions)
            if args == ("shuffle",):
                return "Off"
            if args == ("loop",):
                return "Track"
            return ""

        def run(*args, **kwargs):
            if args == ("playerctl", "-l"):
                return "spotify"
            if args[:2] == ("pactl", "load-module"):
                return "42"
            return ""

        process = unittest.mock.Mock()
        process.poll.return_value = None

        def start_recorder(command, **kwargs):
            Path(command[-1]).write_bytes(b"\0" * 4096)
            return process

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output.mp3"
            with (
                patch("recorder.player", side_effect=player),
                patch("recorder.run", side_effect=run),
                patch("recorder.inputs", return_value=[{"index": 1, "sink": 2}]),
                patch("recorder.seek_to_start"),
                patch("recorder.ensure_track_repeat"),
                patch("recorder.capture_duration", return_value=0.5),
                patch("recorder.sp.Popen", side_effect=start_recorder),
                patch("recorder.time.sleep"),
                self.assertRaisesRegex(RuntimeError, "playback interrupted"),
            ):
                record("spotify:track:synthetic", output, 10)
            self.assertFalse(output.exists())
            process.send_signal.assert_called_once()

    def test_delayed_start_is_removed_from_complete_output(self):
        from recorder import record

        statuses = iter(["Paused", "Playing", "Playing"])
        positions = iter(["0", "0.1", "9.9"])
        encoding = []

        def player(*args, **kwargs):
            if args == ("metadata", "xesam:url"):
                return "spotify:track:synthetic"
            if args == ("status",):
                return next(statuses)
            if args == ("position",):
                return next(positions)
            if args == ("shuffle",):
                return "Off"
            if args == ("loop",):
                return "Track"
            return ""

        def run(*args, **kwargs):
            if args == ("playerctl", "-l"):
                return "spotify"
            if args[:2] == ("pactl", "load-module"):
                return "42"
            if args[0] == "ffmpeg":
                encoding.extend(args)
                Path(args[-1]).write_bytes(b"synthetic")
            if args[0] == "ffprobe":
                return "10"
            return ""

        process = unittest.mock.Mock(returncode=0)
        process.poll.return_value = None

        def start_recorder(command, **kwargs):
            Path(command[-1]).write_bytes(b"\0" * 4096)
            return process

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output.mp3"
            with (
                patch("recorder.player", side_effect=player),
                patch("recorder.run", side_effect=run),
                patch("recorder.inputs", return_value=[{"index": 1, "sink": 2}]),
                patch("recorder.seek_to_start"),
                patch("recorder.ensure_track_repeat"),
                patch("recorder.capture_duration", side_effect=[0.5, 10.5]),
                patch("recorder.sp.Popen", side_effect=start_recorder),
                patch("recorder.time.monotonic", return_value=0),
                patch("recorder.time.sleep"),
            ):
                record("spotify:track:synthetic", output, 10)
            self.assertEqual(output.read_bytes(), b"synthetic")
            self.assertAlmostEqual(float(encoding[encoding.index("-ss") + 1]), 0.4)
            self.assertEqual(encoding[encoding.index("-t") + 1], "10")


class ContainerLifecycleTests(unittest.TestCase):
    def test_seek_retries_until_client_confirms_pause_and_position(self):
        from recorder import seek_to_start

        positions = iter(["1.5", "0.0"])
        calls = []

        def player(*args):
            calls.append(args)
            if args == ("status",):
                return "Paused"
            if args == ("position",):
                return next(positions)
            return ""

        with patch("recorder.player", side_effect=player), patch("recorder.time.sleep"):
            seek_to_start()
        self.assertEqual(calls.count(("position", "0")), 2)

    def test_container_stop_is_forwarded_to_capture_backend(self):
        from api import run_capture

        process = SimpleNamespace(
            wait=unittest.mock.Mock(side_effect=[KeyboardInterrupt, 0]),
            poll=lambda: None,
            terminate=unittest.mock.Mock(),
            kill=unittest.mock.Mock(),
        )
        with patch("api.subprocess.Popen", return_value=process):
            with self.assertRaises(KeyboardInterrupt):
                run_capture(["synthetic-backend"])
        process.terminate.assert_called_once()
        process.kill.assert_not_called()

    def test_verifier_reports_missing_saved_entries(self):
        import json
        from verify import verify_playlist

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "playlist.json"
            path.write_text(json.dumps({"tracks": {"items": [{"track": track()}]}}))
            result = verify_playlist(path, decode=False)
            self.assertEqual(result[0]["status"], "missing")

    def test_verifier_rejects_wrong_track_metadata(self):
        import json
        from verify import verify_playlist

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "playlist.json"
            path.write_text(json.dumps({"tracks": {"items": [{"track": track()}]}}))
            (Path(temp) / "001_example.mp3").touch()
            audio = SimpleNamespace(info=SimpleNamespace(length=1.0, bitrate=320000))
            with patch("verify.MP3", return_value=audio), patch("verify.ID3", return_value=ID3()):
                result = verify_playlist(path, decode=False)
            self.assertEqual(result[0]["status"], "invalid")


class SavedPlaylistTests(unittest.TestCase):
    def test_saved_playlist_bypasses_api_initialization(self):
        import json
        import api

        info = {
            "id": "synthetic",
            "name": "Example",
            "owner": {"display_name": "Example"},
            "snapshot_id": "synthetic",
            "tracks": {"items": [{"track": track()}], "total": 1, "next": None},
        }
        with tempfile.TemporaryDirectory() as temp:
            saved = Path(temp) / "playlist.json"
            saved.write_text(json.dumps(info))
            with (
                patch("sys.argv", ["api.py", "--from-playlist-json", str(saved), "--no-record"]),
                patch.object(
                    sp_instance, "__init__", side_effect=AssertionError("API initialized")
                ),
                patch.object(sp_instance, "record_multiple") as record_multiple,
            ):
                api.main()
                self.assertEqual(record_multiple.call_args.args[1]["tracks"]["total"], 1)

    def test_saved_entries_recorded_separately_in_original_order(self):
        import api

        info = {
            "id": "synthetic",
            "name": "Example",
            "owner": {"display_name": "Example"},
            "snapshot_id": "synthetic",
            "tracks": {
                "items": [{"track": track("First")}, {"track": track("Second")}],
                "total": 2,
                "next": None,
            },
        }
        args = SimpleNamespace(
            no_record=False,
            order="first",
            overwrite=False,
            update_metadata=False,
            verbose=False,
            infos=False,
            from_playlist_json=True,
        )
        client = sp_instance.__new__(sp_instance)
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(api, "OUT_FOLDER", temp),
            patch.object(client, "record_manager") as record,
            patch("sys.stdout", new=io.StringIO()),
        ):
            client.record_multiple("playlist", info, args)
            self.assertEqual(
                [call.args[0]["name"] for call in record.call_args_list], ["First", "Second"]
            )
            self.assertEqual(
                [call.args[0]["_playlist_index"] for call in record.call_args_list], [1, 2]
            )

    def test_failed_saved_track_does_not_skip_remaining_entries(self):
        import api

        info = {
            "id": "synthetic",
            "name": "Example",
            "owner": {"display_name": "Example"},
            "snapshot_id": "synthetic",
            "tracks": {
                "items": [{"track": track("First")}, {"track": track("Second")}],
                "total": 2,
                "next": None,
            },
        }
        args = SimpleNamespace(
            no_record=False,
            order="first",
            overwrite=False,
            update_metadata=False,
            verbose=False,
            infos=False,
            from_playlist_json=True,
        )
        client = sp_instance.__new__(sp_instance)
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(api, "OUT_FOLDER", temp),
            patch.object(
                client, "record_manager", side_effect=[RuntimeError("test failure"), None]
            ) as record,
            patch("sys.stdout", new=io.StringIO()),
            patch("sys.stderr", new=io.StringIO()),
        ):
            with self.assertRaisesRegex(RuntimeError, "1 tracks failed"):
                client.record_multiple("playlist", info, args)
            self.assertEqual(record.call_count, 2)


class AuthorizationTests(unittest.TestCase):
    def test_idle_browser_connection_does_not_block_login(self):
        auth = SimpleNamespace(
            get_authorize_url=lambda: "https://accounts.spotify.com/authorize",
            get_access_token=lambda *args, **kwargs: "not-logged",
        )
        server = create_server(auth, "expected-state", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        idle = socket.create_connection(server.server_address, timeout=2)
        connection = HTTPConnection(*server.server_address, timeout=2)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            self.assertEqual(response.status, 302)
            self.assertEqual(response.getheader("Content-Length"), "0")
            response.read()
            connection.request("GET", "/callback?state=wrong&code=synthetic")
            self.assertEqual(connection.getresponse().status, 400)
            connection.close()
            connection = HTTPConnection(*server.server_address, timeout=2)
            connection.request("GET", "/callback?state=expected-state&code=synthetic")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertNotIn(b"not-logged", response.read())
        finally:
            idle.close()
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
