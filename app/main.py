from fastapi import FastAPI, Request, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse, Response
from app.database.connection import settings, files_col, create_indexes
from app.streamer.manager import session_manager
from app.streamer.engine import (
    get_streaming_response, get_remux_response, get_fetcher, close_fetcher,
    extract_subtitle, internal_url, claim_ffmpeg_slot, release_ffmpeg_slot,
)
from app.streamer.fetcher import MediaGone
from app.streamer.transfers import registry
from app.streamer.probe import probe_tracks
from app.bot.main import register_handlers
from app.library.commands import create_library, register_library_handlers
from app.library.organize import organize
from app.admin.routes import router as admin_router
from app.security import SecurityHeaders
from fastapi.middleware.gzip import GZipMiddleware
from collections import OrderedDict
import datetime
import uvicorn
import asyncio
import logging
import sys

# Configure Windows Event Loop Policy for subprocess support
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# Configure Logging
logging.basicConfig(level=logging.INFO)
logging.getLogger("telethon").setLevel(logging.WARNING)  # one line per request otherwise
logger = logging.getLogger(__name__)

from contextlib import asynccontextmanager

probes = {}
subtitle_jobs = {}
subtitle_cache = OrderedDict()
MAX_PROBES = 4  # each one is an ffprobe process


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup logic
    await create_indexes()
    await session_manager.start()
    if settings.BOT_UPDATES:
        register_handlers(session_manager.bot_client)
    catch_up = None
    if settings.BOT_UPDATES:
        library = create_library()
        if library.channel_id:
            try:
                await library.create_indexes()
            except Exception as e:
                logger.error("Could not create the library index: %s", type(e).__name__)
        register_library_handlers(session_manager.bot_client, library)
        if library.channel_id:
            catch_up = asyncio.create_task(library.catch_up())
    logger.info("Application started")
    yield
    # Shutdown logic: stop background FFmpeg work, then close Telegram connections
    jobs = [*subtitle_jobs.values(), *probes.values(), *([catch_up] if catch_up else [])]
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)
    await close_fetcher()
    await session_manager.stop()
    logger.info("Application stopped")

app = FastAPI(title="Telegram Direct Media Link Generator", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)

# Include Routers
app.include_router(admin_router)


# Compress pages and JSON only. Gzipping media burns CPU, gains nothing and removes
# Content-Length, which breaks progress bars, ETA, seeking and resume.
class PageGZipMiddleware(GZipMiddleware):
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(("/dl/", "/stream/", "/remux/", "/static/")):
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)

app.add_middleware(PageGZipMiddleware, minimum_size=1000)
app.add_middleware(SecurityHeaders)

# Mount Static Files & Templates
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    client = session_manager.bot_client
    if not client or not client.is_connected():
        return JSONResponse({"status": "telegram disconnected"}, status_code=503)
    return {"status": "ok", "active_transfers": len(registry.active)}


async def find_file(short_code: str) -> dict:
    """The file behind a link, refusing links that have expired."""
    file_data = await files_col.find_one({"short_code": short_code})
    if not file_data or file_data.get("deleted"):
        raise HTTPException(status_code=404, detail="Link not found or expired")
    expiry = file_data.get("expiry_time")
    if expiry and expiry < datetime.datetime.utcnow():
        raise HTTPException(status_code=410, detail="Link expired")
    return file_data


@app.get("/")
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/watch/{short_code}")
async def watch_page(request: Request, short_code: str):
    file_data = await find_file(short_code)
    await files_col.update_one({"short_code": short_code}, {"$inc": {"access_count": 1}})
    return templates.TemplateResponse("watch.html", {
        "request": request,
        "file": file_data,
        "base_url": settings.BASE_URL,
        "playlist": await playlist_for(file_data),
    })


async def playlist_for(file_data: dict):
    """The other videos of this library folder, in channel order."""
    if not file_data.get("library"):
        return None
    library = create_library()
    library.channel_id = file_data["chat_id"]
    folders, _ = organize(await library.items(), await library.rules())
    for folder in folders:
        codes = [v["short_code"] for v in folder["videos"]]
        if file_data["short_code"] in codes:
            at = codes.index(file_data["short_code"])
            return {"name": folder["name"], "videos": folder["videos"], "current": file_data["short_code"],
                    "previous": folder["videos"][at - 1] if at else None,
                    "next": folder["videos"][at + 1] if at + 1 < len(codes) else None}
    return None


async def load_media(file_data):
    """Look up the Telegram media behind a link (cached and shared between requests)."""
    fetcher = get_fetcher(session_manager.bot_client)
    try:
        return fetcher, await fetcher.media(file_data['chat_id'], file_data['message_id'])
    except MediaGone:
        raise HTTPException(status_code=404, detail="Media no longer available on Telegram")
    except Exception as e:
        logger.error(f"Error fetching file: {e}")
        raise HTTPException(status_code=500, detail="Error retrieving file from Telegram")


@app.api_route("/dl/{short_code}", methods=["GET", "HEAD"])
@app.api_route("/stream/{short_code}", methods=["GET", "HEAD"])
async def stream_file(request: Request, short_code: str, tid: str = ""):
    file_data = await find_file(short_code)
    fetcher, media = await load_media(file_data)
    return get_streaming_response(
        fetcher, media,
        filename=file_data['filename'],
        mime_type=file_data['mime_type'],
        request=request,
        disposition="attachment" if request.url.path.startswith("/dl/") else "inline",
        short_code=short_code,
        tid=tid[:32],
    )


@app.get("/api/progress/{short_code}")
async def transfer_progress(short_code: str, tid: str):
    """Measured speed, percentage and ETA of the transfer(s) tagged with this id."""
    return JSONResponse(registry.progress(short_code, tid), headers={"Cache-Control": "no-store"})


# ─── Audio Track Discovery API ────────────────────────────────────────────────

async def tracks_for(request: Request, short_code: str) -> dict:
    file_data = await find_file(short_code)
    cached = file_data.get('tracks_info')
    # Results cached before duration was recorded are probed again
    if cached and not cached.get('error') and 'duration' in cached:
        return cached

    # Viewers opening the same page together share one probe
    task = probes.get(short_code)
    if task is None:
        if len(probes) >= MAX_PROBES:
            raise HTTPException(status_code=503, detail="Server is busy, try again shortly",
                                headers={"Retry-After": "5"})
        url = internal_url(request, short_code)
        task = probes[short_code] = asyncio.create_task(probe_and_cache(short_code, url))
        task.add_done_callback(lambda _: probes.pop(short_code, None))
    return await asyncio.shield(task)


async def probe_and_cache(short_code: str, url: str) -> dict:
    tracks_info = await probe_tracks(url)
    if not tracks_info.get('error'):
        await files_col.update_one({"short_code": short_code}, {"$set": {"tracks_info": tracks_info}})
    return tracks_info


@app.get("/api/tracks/{short_code}")
async def get_tracks(request: Request, short_code: str):
    """Return duration and available audio/video/subtitle tracks for a media file."""
    return JSONResponse(await tracks_for(request, short_code))


# ─── Remux Streaming (Audio Track Selection) ──────────────────────────────────

@app.get("/remux/{short_code}")
async def remux_file(request: Request, short_code: str, audio: int = 0, start: float = 0):
    """
    Stream media remuxed with a selected audio track.

    Query params:
        audio: Audio track index (0-based, default 0)
        start: position in seconds to start from
    """
    file_data = await find_file(short_code)
    tracks = (await tracks_for(request, short_code)).get("audio_tracks", [])
    if not 0 <= audio < len(tracks) or not 0 <= start < 10 ** 7:
        raise HTTPException(status_code=400, detail="Invalid audio track or start time")
    return get_remux_response(internal_url(request, short_code), file_data['filename'],
                              audio, tracks[audio].get("codec", ""), start)


# ─── Embedded Subtitles ───────────────────────────────────────────────────────

@app.get("/subs/{short_code}/{index}")
async def subtitles(request: Request, short_code: str, index: int):
    """WebVTT for an embedded text subtitle. Answers 202 while it is being extracted."""
    tracks = (await tracks_for(request, short_code)).get("subtitle_tracks", [])
    if not 0 <= index < len(tracks) or not tracks[index].get("text"):
        raise HTTPException(status_code=404, detail="No such text subtitle")
    key = (short_code, index)
    if key in subtitle_cache:
        return Response(subtitle_cache[key], media_type="text/vtt")

    job = subtitle_jobs.get(key)
    if job and job.done():
        del subtitle_jobs[key]
        if job.exception():
            logger.error(f"Subtitle extraction failed: {job.exception()}")
            raise HTTPException(status_code=500, detail="Could not extract this subtitle")
        job = None
    if job is None:
        claim_ffmpeg_slot()
        url = internal_url(request, short_code)

        async def run():
            subtitle_cache[key] = await extract_subtitle(url, index)
            while len(subtitle_cache) > 16:
                subtitle_cache.popitem(last=False)

        job = subtitle_jobs[key] = asyncio.create_task(run())

        def finished(task):
            release_ffmpeg_slot()
            if not task.cancelled() and not task.exception():
                subtitle_jobs.pop(key, None)

        job.add_done_callback(finished)
    return JSONResponse({"status": "preparing"}, status_code=202)


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 8000))
    # use loop="asyncio" to prevent Uvicorn from forcing SelectorEventLoop on Windows,
    # which causes NotImplementedError with asyncio.create_subprocess_exec
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=True, loop="asyncio")
