import asyncio
import logging
import secrets
import time
import unicodedata
from urllib.parse import quote

from fastapi import Request, HTTPException
from fastapi.responses import Response, StreamingResponse

from app.database.connection import settings
from app.security import client_ip, may_render_inline
from app.streamer.fetcher import Fetcher, Media
from app.streamer.transfers import registry

logger = logging.getLogger(__name__)

_fetcher = None
_ffmpeg_active = 0

# Lets this process's own FFmpeg/ffprobe read files over HTTP without using visitor slots
INTERNAL_HEADER = "x-internal-token"
INTERNAL_TOKEN = secrets.token_hex(16)

COPYABLE_AUDIO = {"aac", "mp3", "opus"}
MAX_SUBTITLE_BYTES = 8 * 1024 * 1024


def get_fetcher(client) -> Fetcher:
    global _fetcher
    if _fetcher is None or _fetcher.client is not client:
        _fetcher = Fetcher(
            client,
            max_requests=max(1, min(settings.MAX_TG_REQUESTS, 64)),
            cache_bytes=max(0, settings.CHUNK_CACHE_MB) * 1024 * 1024,
        )
    return _fetcher


def _parallel() -> int:
    return max(1, min(settings.STREAM_PARALLEL, 16))


def safe_content_disposition(filename: str, disposition: str = "attachment") -> str:
    """
    Content-Disposition with an ASCII fallback and an RFC 5987 UTF-8 name.
    """
    ascii_name = unicodedata.normalize('NFKD', filename).encode('ascii', 'ignore').decode('ascii')
    ascii_name = ''.join(c for c in ascii_name if c.isprintable() and c not in '"\\') or "download"
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


# ─── Range Header Parser ────────────────────────────────────────────────────────
def parse_range(header: str, size: int):
    """
    Returns (start, end) for a single satisfiable byte range, None when the header
    should be ignored (absent, malformed, multi-range), and raises 416 otherwise.
    """
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    first, dash, last = header[6:].strip().partition("-")
    if not dash or not (first or last) or not all(v.isdigit() for v in (first, last) if v):
        return None
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
        if last and int(last) < start:
            return None
    else:
        start, end = max(size - int(last), 0), size - 1
    if start >= size or start > end:
        raise HTTPException(status_code=416, detail="Range not satisfiable",
                            headers={"Content-Range": f"bytes */{size}"})
    return start, end


# ─── Streaming Response ─────────────────────────────────────────────────────────
async def close_fetcher():
    if _fetcher:
        await _fetcher.close()


async def _body(fetcher, media, start, end, short_code, tid, ip, internal, kind):
    # FFmpeg's own reads are not visitor transfers
    transfer = None if internal else registry.begin(short_code, tid, start, end, media.size, ip, kind)
    parts = fetcher.iter_range(media, start, end, _parallel())
    try:
        while True:
            waited = time.monotonic()
            try:
                chunk = await parts.__anext__()
            except StopAsyncIteration:
                break
            ready = time.monotonic()
            yield chunk  # resumes once the socket has room (backpressure)
            if transfer:
                transfer.telegram_wait += ready - waited
                transfer.client_wait += time.monotonic() - ready
                transfer.add(len(chunk))
    except Exception:
        if transfer:
            transfer.failed = True
        raise
    finally:
        await parts.aclose()
        if transfer:
            registry.finish(transfer)


def get_streaming_response(fetcher, media: Media, filename: str, mime_type: str,
                           request: Request, disposition: str, short_code: str, tid: str = ""):
    size = media.size
    etag = f'"{media.id}-{size}"'
    range_header = request.headers.get("Range")
    # A resume for a different version of the file must restart from zero
    if request.headers.get("If-Range", etag) != etag:
        range_header = None
    wanted = parse_range(range_header, size)
    if disposition == "inline" and not may_render_inline(mime_type):
        disposition = "attachment"
    start, end = wanted or (0, size - 1)

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Type": mime_type,
        "Content-Disposition": safe_content_disposition(filename, disposition),
        "ETag": etag,
        # Revalidate every time, so a deleted or expired link stops working
        "Cache-Control": "private, no-cache",
        "Access-Control-Allow-Origin": "*",
        "X-Content-Type-Options": "nosniff",
    }
    if wanted:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    status_code = 206 if wanted else 200

    if request.method == "HEAD":
        return Response(status_code=status_code, headers=headers)

    internal = secrets.compare_digest(request.headers.get(INTERNAL_HEADER, "").encode(), INTERNAL_TOKEN.encode())
    ip = client_ip(request)
    if not internal:
        if len(registry.active) >= settings.MAX_ACTIVE_STREAMS:
            raise HTTPException(status_code=503, detail="Server is busy, try again shortly",
                                headers={"Retry-After": "5"})
        if registry.count_for(ip) >= settings.MAX_STREAMS_PER_IP:
            raise HTTPException(status_code=429, detail="Too many simultaneous downloads from your address",
                                headers={"Retry-After": "5"})

    return StreamingResponse(
        _body(fetcher, media, start, end, short_code, tid, ip, internal,
              "download" if request.url.path.startswith("/dl/") else "stream"),
        status_code=status_code,
        headers=headers
    )


# ─── FFmpeg: audio track switching and embedded subtitles ─────────────────────
def internal_url(request: Request, short_code: str) -> str:
    """The same file over loopback, so FFmpeg can seek with Range requests."""
    return f"http://127.0.0.1:{request.scope['server'][1]}/stream/{short_code}"


def ffmpeg_input(url: str) -> list:
    return ["-headers", f"{INTERNAL_HEADER}: {INTERNAL_TOKEN}\r\n", "-rw_timeout", "60000000", "-i", url]


def claim_ffmpeg_slot():
    global _ffmpeg_active
    if _ffmpeg_active >= settings.MAX_REMUX:
        raise HTTPException(status_code=503, detail="Too many audio/subtitle jobs running, try again shortly",
                            headers={"Retry-After": "10"})
    _ffmpeg_active += 1


def release_ffmpeg_slot():
    global _ffmpeg_active
    _ffmpeg_active -= 1


class _RemuxResponse(StreamingResponse):
    """Frees the FFmpeg slot even if the client leaves before the first byte."""

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()
            release_ffmpeg_slot()


async def _kill(process):
    if process and process.returncode is None:
        process.kill()
        await process.wait()


async def _ffmpeg_body(command):
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        )  # stderr goes to the service log; an unread pipe would stall FFmpeg
        while True:
            chunk = await process.stdout.read(256 * 1024)
            if not chunk:
                break
            yield chunk
        if await process.wait() != 0:
            logger.error("FFmpeg exited with code %s", process.returncode)
    finally:
        await _kill(process)


def get_remux_response(url: str, filename: str, audio_track: int, audio_codec: str, start: float):
    """
    Fragmented MP4 with the chosen audio track, starting at `start` seconds.
    Video is copied; audio is copied too unless browsers cannot decode it.
    The output length is unknown, so seeking means asking for a new start time.
    """
    audio = ["-c:a", "copy"] if audio_codec in COPYABLE_AUDIO else ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-noaccurate_seek", "-ss", f"{start:.3f}", *ffmpeg_input(url),
        "-map", "0:v:0?", "-map", f"0:a:{audio_track}", "-c:v", "copy", *audio,
        "-avoid_negative_ts", "make_zero",
        "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1",
    ]
    base_name = filename.rsplit(".", 1)[0]
    claim_ffmpeg_slot()
    return _RemuxResponse(
        _ffmpeg_body(command),
        media_type="video/mp4",
        headers={
            "Content-Disposition": safe_content_disposition(f"{base_name}.mp4", "inline"),
            "Cache-Control": "no-store",
            "Accept-Ranges": "none",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def extract_subtitle(url: str, index: int) -> bytes:
    """One embedded text subtitle as WebVTT. FFmpeg has to read the whole file for this."""
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *ffmpeg_input(url),
        "-map", f"0:s:{index}", "-f", "webvtt", "pipe:1",
    ]
    process = None
    output = bytearray()
    try:
        process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE)
        while chunk := await process.stdout.read(64 * 1024):
            output += chunk
            if len(output) > MAX_SUBTITLE_BYTES:
                raise RuntimeError("subtitle track is too large")
        if await process.wait() != 0:
            raise RuntimeError(f"FFmpeg exited with code {process.returncode}")
        return bytes(output)
    finally:
        await _kill(process)
