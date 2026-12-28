"""
Creates the files bench/real.sh needs: uploads random data with the TEST bot and
saves the returned media. Nothing is posted to any chat.

    TEST_API_ID, TEST_API_HASH, TEST_BOT_TOKEN in the environment
    python bench/upload.py <dir> <size_mb>...
"""
import asyncio
import os
import pickle
import sys

from telethon import TelegramClient
from telethon.tl import functions, types


async def main(folder, sizes):
    os.makedirs(folder, exist_ok=True)
    client = TelegramClient(os.path.join(folder, "testbot"), int(os.environ["TEST_API_ID"]),
                            os.environ["TEST_API_HASH"], receive_updates=False)
    await client.start(bot_token=os.environ["TEST_BOT_TOKEN"])
    for size in sizes:
        path = os.path.join(folder, f"f{size}.bin")
        with open(path, "wb") as f:
            for _ in range(size):
                f.write(os.urandom(1024 * 1024))
        handle = await client.upload_file(path)
        media = await client(functions.messages.UploadMediaRequest(
            types.InputPeerSelf(),
            types.InputMediaUploadedDocument(handle, "application/octet-stream", [], force_file=True)))
        with open(os.path.join(folder, f"m{size}.pkl"), "wb") as f:
            pickle.dump(media, f)
        print(f"uploaded {size} MB to DC {media.document.dc_id}; bot home DC {client.session.dc_id}")
    await client.disconnect()


asyncio.run(main(sys.argv[1], [int(s) for s in sys.argv[2:]]))
