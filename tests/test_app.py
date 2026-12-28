import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor

from conftest import Server

from app.streamer.engine import parse_range
from app.security import may_render_inline


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def test_download_is_complete_and_named(server, media):
    status, headers, body = server.get("/dl/a")
    assert status == 200 and body == media.read_bytes()
    assert int(headers["content-length"]) == len(body)
    assert headers["accept-ranges"] == "bytes"
    assert headers["content-disposition"].startswith("attachment")
    assert "movie%20%C3%BCn%C3%AF.mkv" in headers["content-disposition"]


def test_head(server, media):
    status, headers, body = server.get("/dl/a", method="HEAD")
    assert status == 200 and body == b"" and int(headers["content-length"]) == media.stat().st_size


def test_ranges(server, media):
    data, size = media.read_bytes(), media.stat().st_size
    for spec, start, end in [("0-0", 0, 0), ("1000-2099999", 1000, min(2099999, size - 1)),
                             (f"{size - 10}-", size - 10, size - 1), ("-500", size - 500, size - 1)]:
        status, headers, body = server.get("/stream/a", {"Range": "bytes=" + spec})
        assert status == 206, spec
        assert headers["content-range"] == f"bytes {start}-{end}/{size}"
        assert body == data[start:end + 1]
    status, headers, _ = server.get("/stream/a", {"Range": f"bytes={size}-"})
    assert status == 416 and headers["content-range"] == f"bytes */{size}"


def test_resume_matches(server, media):
    data = media.read_bytes()
    cut = len(data) // 3
    _, _, head = server.get("/dl/a", {"Range": f"bytes=0-{cut - 1}"})
    status, _, tail = server.get("/dl/a", {"Range": f"bytes={cut}-"})
    assert status == 206 and head + tail == data


def test_concurrent_downloads(server, media):
    data = media.read_bytes()
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda i: server.get(f"/dl/u{i}"), range(8)))
    assert all(status == 200 and body == data for status, _, body in results)


def test_missing_and_expired(server):
    assert server.get("/dl/missing1")[0] == 404
    for path in ("/dl/expired1", "/watch/expired1", "/api/tracks/expired1", "/remux/expired1", "/subs/expired1/0"):
        assert server.get(path)[0] == 410, path


def test_health_and_no_docs(server):
    assert server.get("/health")[0] == 200
    for path in ("/docs", "/openapi.json", "/redoc", "/.env"):
        assert server.get(path)[0] == 404, path


def test_tracks_subtitles_and_remux(server):
    status, _, body = server.get("/api/tracks/a")
    tracks = json.loads(body)
    assert status == 200 and 39 < tracks["duration"] < 41
    assert [t["language"] for t in tracks["audio_tracks"]] == ["hin", "eng"]
    assert tracks["subtitle_tracks"][0]["text"]
    for _ in range(100):
        status, headers, body = server.get("/subs/a/0")
        if status != 202:
            break
        time.sleep(0.2)
    assert status == 200 and body.startswith(b"WEBVTT") and b"Hello from the subtitle" in body
    assert server.get("/subs/a/5")[0] == 404
    status, headers, body = server.get("/remux/a?audio=1&start=30")
    assert status == 200 and headers["content-type"] == "video/mp4" and b"ftyp" in body[:64]
    assert server.get("/remux/a?audio=7")[0] == 400
    assert server.get("/remux/a?audio=0&start=-1")[0] == 400


def test_admin_disabled_without_password(server):
    assert server.get("/admin/stats")[0] == 503


def test_admin_login(media):
    s = Server(FILE=str(media), ADMIN_PASSWORD="test-only-password")
    try:
        assert s.get("/admin/stats")[0] == 401
        assert s.get("/admin/stats", basic("admin", "wrong"))[0] == 401
        status, _, body = s.get("/admin/stats", basic("admin", "test-only-password"))
        assert status == 200 and "active_transfers" in json.loads(body)
        # A cross-site POST that carries the browser's saved login is refused
        cross = {**basic("admin", "test-only-password"), "Origin": "https://evil.example"}
        assert s.get("/admin/files/delete/abc", cross, method="POST")[0] in (403, 405)
    finally:
        s.stop()


def test_per_address_limit(media):
    s = Server(FILE=str(media), MAX_STREAMS_PER_IP="2", DC_MBPS="0.2")
    try:
        import http.client
        held = []
        for i in range(2):
            c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=30)
            c.request("GET", f"/dl/h{i}")
            held.append((c, c.getresponse()))
        assert s.get("/dl/h3")[0] == 429
        for c, response in held:
            response.close()
            c.close()
    finally:
        s.stop()


def test_range_parsing():
    assert parse_range("bytes=0-9", 100) == (0, 9)
    assert parse_range(None, 100) is None


def test_only_media_renders_inline():
    assert may_render_inline("video/mp4") and may_render_inline("image/png")
    assert not may_render_inline("text/html") and not may_render_inline("image/svg+xml")


def test_base_url_and_expiry():
    from app.database.connection import Settings
    from app.utils.helpers import expiry_for
    assert Settings(BASE_URL="example.up.railway.app/").BASE_URL == "https://example.up.railway.app"
    assert Settings(BASE_URL="http://x.test").BASE_URL == "http://x.test"
    assert expiry_for(0) is None and expiry_for(2) is not None


def test_security_headers_and_no_long_cache(server):
    _, headers, _ = server.get("/dl/a", method="HEAD")
    assert headers["cache-control"] == "private, no-cache"
    assert headers["referrer-policy"] == "same-origin"
    _, headers, _ = server.get("/admin/stats")
    assert headers["x-frame-options"] == "DENY"
