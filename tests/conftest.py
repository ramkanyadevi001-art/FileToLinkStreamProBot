"""The real app over a SIMULATED Telegram (bench/server.py): no credentials, no database."""
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# For tests that import app modules directly; never real services
sys.path.insert(0, ROOT)
os.environ.update(API_ID="1", API_HASH="x", BOT_TOKEN="x", OWNER_ID="1", MONGODB_URI="mongodb://127.0.0.1:1")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, **env):
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.process = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "bench", "server.py"), ROOT, str(self.port)],
            env={**os.environ, "RTT_MS": "5", "DC_MBPS": "200", "ADMIN_PASSWORD": "", **env})
        for _ in range(200):
            try:
                self.get("/health")
                return
            except OSError:
                assert self.process.poll() is None, "server exited"
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def get(self, path, headers=None, method="GET"):
        request = urllib.request.Request(self.url + path, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def stop(self):
        self.process.terminate()
        self.process.wait(30)


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """An MKV with two audio tracks and one text subtitle."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    folder = tmp_path_factory.mktemp("media")
    (folder / "s.srt").write_text("1\n00:00:01,000 --> 00:00:04,000\nHello from the subtitle\n")
    path = folder / "movie.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25", "-f", "lavfi", "-i", "sine=frequency=440",
         "-f", "lavfi", "-i", "sine=frequency=880", "-i", str(folder / "s.srt"),
         "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-t", "40",
         "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-c:a", "aac", "-c:s", "srt",
         "-metadata:s:a:0", "language=hin", "-metadata:s:a:1", "language=eng",
         "-metadata:s:s:0", "language=eng", str(path)], check=True)
    return path


@pytest.fixture(scope="session")
def server(media):
    s = Server(FILE=str(media), NAME="movie ünï.mkv", MIME="video/x-matroska")
    yield s
    s.stop()
