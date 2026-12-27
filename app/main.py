from fastapi import FastAPI, Request, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse
from app.database.connection import settings, files_col, create_indexes
from app.streamer.manager import session_manager
from app.streamer.engine import get_streaming_response, get_remux_response, get_fetcher
from app.streamer.fetcher import MediaGone
from app.streamer.transfers import registry
from app.streamer.probe import probe_tracks, remove_stale_temp_files
from app.bot.main import register_handlers
from app.admin.routes import router as admin_router
from fastapi.middleware.gzip import GZipMiddleware
import uvicorn
import asyncio
import logging
import sys

# Configure Windows Event Loop Policy for subprocess support
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# Configure Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup logic
    remove_stale_temp_files()
    await create_indexes()
    await session_manager.start()
    register_handlers(session_manager.bot_client)
    logger.info("Application started")
    yield
    # Shutdown logic
    await session_manager.stop()
    logger.info("Application stopped")

app = FastAPI(title="Telegram Direct Media Link Generator", lifespan=lifespan)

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

# Mount Static Files & Templates
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

@app.get("/")
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/watch/{short_code}")
async def watch_page(request: Request, short_code: str):
    file_data = await files_col.find_one({"short_code": short_code})
    if not file_data:
        raise HTTPException(status_code=404, detail="Link not found or expired")
    
    return templates.TemplateResponse("watch.html", {
        "request": request,
        "file": file_data,
        "base_url": settings.BASE_URL
    })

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
    file_data = await files_col.find_one({"short_code": short_code})
    if not file_data:
        raise HTTPException(status_code=404, detail="File not found")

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

@app.get("/api/tracks/{short_code}")
async def get_tracks(short_code: str):
    """Return available audio/video/subtitle tracks for a media file."""
    file_data = await files_col.find_one({"short_code": short_code})
    if not file_data:
        raise HTTPException(status_code=404, detail="File not found")
    
    cached = file_data.get('tracks_info')
    if cached and not cached.get('error') and (cached.get('video_tracks') or cached.get('audio_tracks')):
        return JSONResponse(cached)

    # Viewers opening the same page together share one probe
    task = probes.get(short_code)
    if task is None:
        task = probes[short_code] = asyncio.create_task(probe_and_cache(short_code, file_data))
        task.add_done_callback(lambda _: probes.pop(short_code, None))
    return JSONResponse(await asyncio.shield(task))


probes = {}


async def probe_and_cache(short_code: str, file_data: dict) -> dict:
    fetcher, media = await load_media(file_data)

    # Photos don't have audio tracks
    if getattr(media.message.media, 'photo', None):
        return {"video_tracks": [], "audio_tracks": [], "subtitle_tracks": [], "has_multiple_audio": False}

    tracks_info = await probe_tracks(fetcher, media)
    if not tracks_info.get('error'):
        await files_col.update_one({"short_code": short_code}, {"$set": {"tracks_info": tracks_info}})
    return tracks_info


# ─── Remux Streaming (Audio Track Selection) ──────────────────────────────────

@app.get("/remux/{short_code}")
async def remux_file(request: Request, short_code: str, audio: int = 0):
    """
    Stream media remuxed with a selected audio track.
    Uses FFmpeg to remux (no transcoding) into fragmented MP4.
    
    Query params:
        audio: Audio track index (0-based, default 0)
    """
    file_data = await files_col.find_one({"short_code": short_code})
    if not file_data:
        raise HTTPException(status_code=404, detail="File not found")
    
    fetcher, media = await load_media(file_data)
    return get_remux_response(fetcher, media, file_data['filename'], audio_track=audio)


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 8000))
    # use loop="asyncio" to prevent Uvicorn from forcing SelectorEventLoop on Windows,
    # which causes NotImplementedError with asyncio.create_subprocess_exec
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=True, loop="asyncio")
