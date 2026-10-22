#!/usr/bin/env python3
"""Authorize Spotify playlist access through a local loopback callback."""

import os
from pathlib import Path
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import time
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from spotipy.oauth2 import SpotifyOAuth

SCOPES = "playlist-read-private playlist-read-collaborative"


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    authorized = False

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address


def create_server(auth, state, host="127.0.0.1", port=8000, callback="/callback"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Callback URLs contain one-time authorization codes.

        def respond(self, status, text):
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                self.send_response(302)
                self.send_header("Location", auth.get_authorize_url())
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            params = parse_qs(url.query)
            if url.path != callback or params.get("state", [""])[0] != state:
                self.respond(400, "Invalid authorization state.")
                return
            if "code" not in params:
                self.respond(400, "Authorization declined. You can retry the login page.")
                return
            try:
                auth.get_access_token(params["code"][0], check_cache=False, as_dict=False)
            except Exception:
                self.respond(502, "Authorization failed. Check the app settings and try again.")
                return
            self.respond(200, "Spotify connected. You can close this window.")
            self.server.authorized = True
            print("Authorization completed; token stored locally.", flush=True)

    return LocalServer((host, port), Handler)


def main():
    os.umask(0o077)
    load_dotenv(os.getenv("SPOTIFY_RECORDER_ENV_FILE", str(Path(__file__).with_name(".env"))))
    state = secrets.token_urlsafe(32)
    auth = SpotifyOAuth(
        scope=SCOPES,
        state=state,
        open_browser=False,
        cache_path=os.getenv("SPOTIFY_RECORDER_TOKEN_CACHE", ".cache"),
        requests_timeout=20,
    )
    redirect = urlparse(auth.redirect_uri)
    if redirect.scheme != "http" or redirect.hostname != "127.0.0.1" or not redirect.port:
        raise ValueError("Set SPOTIPY_REDIRECT_URI to http://127.0.0.1:8000/callback")
    server = create_server(auth, state, redirect.hostname, redirect.port, redirect.path)
    server.timeout = 1
    print(f"Open http://127.0.0.1:{redirect.port}/ to authorize playlist access.", flush=True)
    deadline = time.monotonic() + 900
    try:
        while not server.authorized and time.monotonic() < deadline:
            server.handle_request()
        if not server.authorized:
            raise TimeoutError("Authorization timed out after 15 minutes; run authorize.py again.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
