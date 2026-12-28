"""
The library end to end: real app, real MongoDB, SIMULATED Telegram channel.
Scans sample posts, publishes the HTML, and serves it at / (demo only).

    python bench/library_demo.py <port> <video.mp4> <notes.pdf>
    env: BASE_URL, TEST_MONGODB_URI, HOST
"""
import asyncio
import datetime
import os
import sys

sys.path.insert(0, os.getcwd())
port, video, pdf = int(sys.argv[1]), open(sys.argv[2], "rb").read(), open(sys.argv[3], "rb").read()
BASE = os.getenv("BASE_URL") or f"http://127.0.0.1:{port}"
os.environ.update(API_ID="1", API_HASH="x", BOT_TOKEN="x", OWNER_ID="7", CHANNEL_ID="-1005", SESSIONS="",
                  BOT_UPDATES="0", REDIS_URL="redis://127.0.0.1:1", BASE_URL=BASE,
                  MONGODB_URI=os.getenv("TEST_MONGODB_URI", "mongodb://127.0.0.1:27017"))

import uvicorn
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute
from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import types

import app.database.connection as database
import app.library.commands as commands
import app.main as main
from app.library.service import Library
from app.streamer.manager import session_manager

db = database.client.get_database(f"library_demo_{port}")
main.files_col = commands.files_col = db.files
commands.settings_col = db.settings

POSTS = [("वर्ण विचार PART 01", "v"), ("वर्ण विचार PART 02", "v"), ("वर्ण विचार PART 03", "v"),
         ("वर्ण विचार PART 04", "v"), ("वर्ण विचार notes", "p"), ("संधि-विच्छेद PART 01", "v"),
         ("संधि-विच्छेद PART 02", "v"), ("संधि-विच्छेद notes", "p"), ("सामान्य हिंदी Class 1", "v"),
         ("सामान्य हिंदी notes", "p")]


def post(message_id, caption, kind):
    data, mime, extension = (video, "video/mp4", "mp4") if kind == "v" else (pdf, "application/pdf", "pdf")
    document = types.Document(id=message_id, access_hash=1, file_reference=b"r", date=datetime.datetime.now(),
                              mime_type=mime, size=len(data), dc_id=4,
                              attributes=[types.DocumentAttributeFilename(f"{caption}.{extension}")])
    return types.Message(id=message_id, peer_id=types.PeerChannel(5), date=datetime.datetime.now(), message=caption,
                         media=types.MessageMediaDocument(document=document))


posts = {n: post(n, *entry) for n, entry in enumerate(POSTS, 1)}


async def fake_call(sender, request, *args, **kwargs):
    message = posts[request.location.id]
    data = video if message.media.document.mime_type == "video/mp4" else pdf
    return types.upload.File(type=types.storage.FileUnknown(), mtime=0,
                             bytes=data[request.offset:request.offset + request.limit])


async def get_messages(chat_id, ids):
    return [posts.get(i) for i in ids] if not isinstance(ids, int) else posts.get(ids)


async def send_file(chat_id, file, **kwargs):
    with open(f"/tmp/lib/{file.name}", "wb") as out:
        out.write(file.read())


async def start():
    client = TelegramClient(MemorySession(), 1, "x")
    client.session.set_dc(4, "127.0.0.1", 443)
    client._call = fake_call
    client._sender = type("Sender", (), {"is_connected": lambda self: True})()
    client.get_messages, client.send_file = get_messages, send_file
    session_manager.bot_client = client
    session_manager.clients = [client]


async def nothing(*args, **kwargs):
    pass


session_manager.start, session_manager.stop, main.create_indexes = start, nothing, nothing


async def library_page():
    saved = await db.settings.find_one({"_id": "html"})
    return HTMLResponse(saved["html"] if saved else "starting, reload in a moment")


main.app.router.routes.insert(0, APIRoute("/", library_page))


async def run():
    server = uvicorn.Server(uvicorn.Config(main.app, host=os.getenv("HOST", "127.0.0.1"), port=port,
                                           log_level="warning", access_log=False))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.1)
    await database.client.drop_database(db.name)
    library = Library(lambda: session_manager.bot_client, db.files, db.settings, base_url=BASE, channel_id=-1005,
                      owner_id=7, delay=0, empty_limit=3)
    await library.create_indexes()
    await library.scan()
    print("published:", await library.publish(), flush=True)
    await serving


asyncio.run(run())
