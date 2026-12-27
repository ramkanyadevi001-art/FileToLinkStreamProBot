import asyncio
import logging
import time
import unicodedata
from urllib.parse import quote

from fastapi import Request, HTTPException
from fastapi.responses import Response, StreamingResponse

from app.database.connection import settings
from app.streamer.fetcher import Fetcher, Media
from app.streamer.transfers import registry

logger = logging.getLogger(__name__)

_fetcher = None
_remux_active = 0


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
async def _body(fetcher, media, start, end, short_code, tid):
    transfer = registry.begin(short_code, tid, start, end, media.size)
    parts = fetcher.iter_range(media, start, end, _parallel())
    try:
        while True:
            waited = time.monotonic()
            try:
                chunk = await parts.__anext__()
            except StopAsyncIteration:
                break
            ready = time.monotonic()
            transfer.telegram_wait += ready - waited
            yield chunk  # resumes once the socket has room (backpressure)
            transfer.client_wait += time.monotonic() - ready
            transfer.add(len(chunk))
    finally:
        await parts.aclose()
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
    start, end = wanted or (0, size - 1)

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Content-Type": mime_type,
        "Content-Disposition": safe_content_disposition(filename, disposition),
        "ETag": etag,
        "Cache-Control": "public, max-age=31536000",  # 1 year caching for CDN
        "Access-Control-Allow-Origin": "*",
    }
    if wanted:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    status_code = 206 if wanted else 200

    if request.method == "HEAD":
        return Response(status_code=status_code, headers=headers)

    if len(registry.active) >= settings.MAX_ACTIVE_STREAMS:
        raise HTTPException(status_code=503, detail="Server is busy, try again shortly",
                            headers={"Retry-After": "5"})

    return StreamingResponse(
        _body(fetcher, media, start, end, short_code, tid),
        status_code=status_code,
        headers=headers
    )


# ─── FFmpeg Remux Streaming (Audio Track Switching) ───────────────────────────
async def remux_streamer(fetcher: Fetcher, media: Media, audio_track: int = 0):
    """
    Stream media through FFmpeg to select a specific audio track.

    Pipes: Telegram download → FFmpeg stdin → FFmpeg stdout → HTTP response

    FFmpeg remuxes (stream copy, no transcoding) the video + selected audio
    into fragmented MP4 for native browser playback.
    """
    global _remux_active
    ffmpeg_cmd = [
        'ffmpeg',
        '-hide_banner',
        '-loglevel', 'error',
        '-i', 'pipe:0',                    # Read from stdin
        '-map', '0:v:0',                   # First video stream
        '-map', f'0:a:{audio_track}',      # Selected audio track
        '-c', 'copy',                      # No transcoding
        '-f', 'mp4',                       # Output MP4 container
        '-movflags', 'frag_keyframe+empty_moov+default_base_moof',  # Fragmented MP4
        'pipe:1'                           # Write to stdout
    ]

    logger.info(f"Starting FFmpeg remux: audio_track={audio_track}, file_size={media.size/1024/1024:.1f}MB")

    process = feed_task = None
    _remux_active += 1
    try:
        process = await asyncio.create_subprocess_exec(
            *ffmpeg_cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None,  # goes to the service log; an unread pipe would stall FFmpeg
        )

        async def feed_ffmpeg():
            try:
                async for chunk in fetcher.iter_range(media, 0, media.size - 1, _parallel()):
                    process.stdin.write(chunk)
                    await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                logger.error(f"Feed error: {e}")
            finally:
                process.stdin.close()

        feed_task = asyncio.create_task(feed_ffmpeg())

        while True:
            chunk = await process.stdout.read(256 * 1024)
            if not chunk:
                break
            yield chunk

        if await process.wait() != 0:
            logger.error(f"FFmpeg exited with code {process.returncode}")
    finally:
        _remux_active -= 1
        if feed_task:
            feed_task.cancel()
        if process and process.returncode is None:
            process.kill()
            await process.wait()


def get_remux_response(fetcher: Fetcher, media: Media, filename: str, audio_track: int = 0):
    """
    Build a StreamingResponse that remuxes media with a selected audio track.
    
    Returns fragmented MP4 which plays natively in all browsers.
    Note: Content-Length is unknown (remuxed size differs from original).
    """
    if audio_track < 0:
        raise HTTPException(status_code=400, detail="Invalid audio track")
    if _remux_active >= settings.MAX_REMUX:
        raise HTTPException(status_code=503, detail="Too many audio-track streams, try again shortly",
                            headers={"Retry-After": "10"})

    # Force .mp4 extension for the download filename
    base_name = filename.rsplit('.', 1)[0] if '.' in filename else filename
    remux_filename = f"{base_name}.mp4"
    
    # SAFE FILENAME ENCODING - Fixes UnicodeEncodeError
    safe_filename = safe_content_disposition(remux_filename, "inline")
    
    headers = {
        "Content-Type": "video/mp4",
        "Content-Disposition": safe_filename,
        "Cache-Control": "no-cache",  # Don't cache remuxed streams (track-specific)
        "Access-Control-Allow-Origin": "*",
        "Accept-Ranges": "none",  # Seeking not supported in remux mode
    }
    
    return StreamingResponse(
        remux_streamer(fetcher, media, audio_track),
        status_code=200,
        headers=headers,
        media_type="video/mp4"
    )
