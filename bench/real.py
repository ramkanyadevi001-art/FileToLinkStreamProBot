"""
Serves the app (from any checkout) against REAL Telegram, using a separate test bot.
The database is faked; message lookup returns the media the test bot uploaded earlier,
so file fetching, decryption and the network are all real. Never use the production bot.

    TEST_API_ID, TEST_API_HASH, TEST_BOT_TOKEN in the environment
    python bench/real.py <app_dir> <port> <session_path> <dir with m<name>.pkl>
Links are /dl/<name>.
"""
import asyncio
import datetime
import os
import pickle
import sys

app_dir, port, session, media_dir = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
os.chdir(app_dir)
sys.path.insert(0, os.getcwd())
os.environ.update(API_ID=os.environ["TEST_API_ID"], API_HASH=os.environ["TEST_API_HASH"],
                  BOT_TOKEN=os.environ["TEST_BOT_TOKEN"], OWNER_ID="1", CHANNEL_ID="1", PORT=str(port),
                  MONGODB_URI="mongodb://127.0.0.1:1", REDIS_URL="redis://127.0.0.1:1", SESSIONS="", BOT_UPDATES="0")
os.environ.setdefault("CHUNK_CACHE_MB", "0")  # otherwise repeat runs measure the cache

import uvicorn
from telethon import TelegramClient
from telethon.tl import types

import app.main as main
from app.streamer.manager import session_manager

names, media = [], {}
for entry in sorted(os.listdir(media_dir)):
    if entry.startswith("m") and entry.endswith(".pkl"):
        names.append(entry[1:-4])
        media[len(names)] = pickle.load(open(os.path.join(media_dir, entry), "rb"))


class Files:
    async def find_one(self, query):
        name = query["short_code"].split("-")[0]
        if name not in names:
            return None
        message_id = names.index(name) + 1
        document = media[message_id].document
        return {"short_code": query["short_code"], "chat_id": 1, "message_id": message_id,
                "file_size": document.size, "filename": f"{name}.bin", "mime_type": "application/octet-stream",
                "created_at": datetime.datetime.now(), "access_count": 0}

    async def update_one(self, *args):
        pass


async def nothing(*args, **kwargs):
    pass


async def get_messages(chat_id, ids):
    return types.Message(id=ids, peer_id=types.PeerUser(1), date=None, message="", media=media[ids])


async def start():
    client = TelegramClient(session, int(os.environ["API_ID"]), os.environ["API_HASH"], receive_updates=False)
    await client.start(bot_token=os.environ["BOT_TOKEN"])
    client.get_messages = get_messages
    session_manager.bot_client = client
    session_manager.clients = [client]


async def stop():
    await session_manager.bot_client.disconnect()


session_manager.start = start
session_manager.stop = stop
main.create_indexes = nothing
main.register_handlers = lambda client: None
main.files_col = Files()
uvicorn.run(main.app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
