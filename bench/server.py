"""
Runs the real app against a SIMULATED Telegram (no credentials, no MongoDB).
Telethon itself is real; only the network request underneath it is faked, with
a configurable round trip, per-connection bandwidth and failure injection.

    python bench/server.py <app_dir> <port>
    env: RTT_MS (170), DC_MBPS (40), FILE_MB (64), FAIL_EVERY (0 = never), FILE (serve this file)
"""
import asyncio
import datetime
import os
import sys

app_dir, port = sys.argv[1], int(sys.argv[2])
os.chdir(app_dir)
sys.path.insert(0, os.getcwd())
# Override anything a local .env holds: this never talks to real services
os.environ.update(API_ID="1", API_HASH="x", BOT_TOKEN="x", OWNER_ID="1", CHANNEL_ID="1", PORT=str(port),
                  MONGODB_URI="mongodb://127.0.0.1:1", REDIS_URL="redis://127.0.0.1:1", SESSIONS="", BOT_UPDATES="0")
os.environ.setdefault("CHUNK_CACHE_MB", "0")  # otherwise repeat runs measure the cache, not the engine

import uvicorn
from telethon import TelegramClient, errors
from telethon.sessions import MemorySession
from telethon.tl import types

import app.main as main
from app.streamer.manager import session_manager

RTT = float(os.getenv("RTT_MS", "170")) / 1000
BANDWIDTH = float(os.getenv("DC_MBPS", "40")) * 1024 * 1024
FAIL_EVERY = int(os.getenv("FAIL_EVERY", "0"))
if os.getenv("FILE"):
    DATA = open(os.environ["FILE"], "rb").read()
else:
    DATA = bytes(os.urandom(1024 * 1024)) * int(os.getenv("FILE_MB", "64"))  # incompressible enough for gzip

def make_message(file_id):
    document = types.Document(id=file_id, access_hash=1, file_reference=b"r", date=datetime.datetime.now(),
                              mime_type="video/mp4", size=len(DATA), dc_id=4, attributes=[])
    return types.Message(id=file_id, peer_id=types.PeerUser(1), date=None, message="",
                         media=types.MessageMediaDocument(document=document))


link_free = 0.0
calls = 0


async def fake_call(sender, request, *args, **kwargs):
    global link_free, calls
    calls += 1
    offset, limit = request.offset, request.limit
    # the same constraints upload.getFile enforces
    assert offset % 4096 == 0 and limit % 4096 == 0 and 0 < limit <= 512 * 1024, (offset, limit)
    assert offset // (1024 * 1024) == (offset + limit - 1) // (1024 * 1024), (offset, limit)
    if FAIL_EVERY and calls % FAIL_EVERY == 0:
        await asyncio.sleep(RTT)
        raise ConnectionError("injected network failure")
    data = DATA[offset:offset + limit]
    loop = asyncio.get_running_loop()
    link_free = max(loop.time() + RTT / 2, link_free) + len(data) / BANDWIDTH
    await asyncio.sleep(link_free + RTT / 2 - loop.time())
    return types.upload.File(type=types.storage.FileUnknown(), mtime=0, bytes=data)


class Files:
    async def find_one(self, query):
        if query["short_code"].startswith("missing"):
            return None
        expiry = datetime.datetime.utcnow() - datetime.timedelta(hours=1) if query["short_code"].startswith("expired") else None
        file_id = int.from_bytes(query["short_code"].encode(), "big")  # one Telegram file per link
        return {"short_code": query["short_code"], "chat_id": 1, "message_id": file_id, "file_size": len(DATA),
                "expiry_time": expiry, "filename": os.getenv("NAME", "video ünïcode.mp4"),
                "mime_type": os.getenv("MIME", "video/mp4"),
                "created_at": datetime.datetime.now(), "access_count": 0}

    async def update_one(self, *args):
        pass


async def nothing(*args, **kwargs):
    pass


async def get_messages(chat_id, ids):
    await asyncio.sleep(RTT)
    return make_message(ids)


async def start():
    client = TelegramClient(MemorySession(), 1, "x")
    client.session.set_dc(4, "127.0.0.1", 443)
    client._call = fake_call
    client._sender = type("Sender", (), {"is_connected": lambda self: True})()
    client.get_messages = get_messages
    session_manager.bot_client = client
    session_manager.clients = [client]


session_manager.start = start
session_manager.stop = nothing
main.create_indexes = nothing
main.register_handlers = lambda client: None
main.files_col = Files()
with open(f"/tmp/bench-{port}.sha", "w") as f:
    import hashlib
    f.write(hashlib.sha256(DATA).hexdigest())
uvicorn.run(main.app, host=os.getenv("HOST", "127.0.0.1"), port=port, log_level="warning", access_log=False)
