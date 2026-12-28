"""The bot commands, driven with a fake bot and fake events."""
import asyncio
import re

from telethon import events

from app.database.connection import Settings, settings
from app.library.commands import create_library, register_library_handlers
from test_library import Channel, lessons, run


class Bot:
    def __init__(self):
        self.handlers = []

    def add_event_handler(self, callback, event):
        self.handlers.append((callback, event))

    async def send(self, text, sender=None, private=True):
        replies = []

        class Status:
            async def edit(self, text, **kwargs):
                replies.append(text)

        class Event:
            is_private = private
            sender_id = sender or settings.OWNER_ID

            async def reply(self, text, **kwargs):
                replies.append(text)
                return Status()

        for callback, builder in self.handlers:
            if isinstance(builder, events.NewMessage) and builder.pattern:
                event = Event()
                event.pattern_match = builder.pattern(text)
                if event.pattern_match:
                    await callback(event)
        for _ in range(100):  # scans run in the background
            await asyncio.sleep(0.02)
        return replies


class Study(Channel):
    title = "Study"

    async def get_entity(self, chat_id):
        assert chat_id == -1005
        return self


def test_source_channel_is_separate_from_storage_channel(monkeypatch):
    configured = Settings(CHANNEL_ID=-1001, SOURCE_CHANNEL_ID=-1002)
    assert (configured.CHANNEL_ID, configured.SOURCE_CHANNEL_ID) == (-1001, -1002)
    monkeypatch.setattr(settings, "CHANNEL_ID", -1001)
    monkeypatch.setattr(settings, "SOURCE_CHANNEL_ID", None)
    assert create_library().channel_id is None  # never falls back to the storage channel
    monkeypatch.setattr(settings, "SOURCE_CHANNEL_ID", -1002)
    assert create_library().channel_id == -1002


def test_scan_command_sends_html_to_owner_and_ignores_others():
    async def check(library, telegram):
        bot = Bot()
        bot.get_entity = telegram.get_entity
        register_library_handlers(bot, library)
        assert await bot.send("/scan", sender=999) == [] and await bot.send("/scan", private=False) == []
        replies = await bot.send("/scan")
        assert replies[0] == "🔎 Scan शुरू: Study" and "Videos: 7" in replies[-1]
        assert [s[0] for s in telegram.sent] == [settings.OWNER_ID]
        assert "Index में कुल: 7 videos, 1 PDFs" in (await bot.send("/scan_status"))[0]
        assert "कुछ नहीं बदला" in (await bot.send("/update_html"))[0]
        await bot.send("/send_html")
        assert len(telegram.sent) == 2
        assert "PART" in (await bot.send("/review"))[0]
        assert (await bot.send("/setfolder 260 सामान्य हिंदी"))[0] == "1 posts बदलीं।"

    async def with_owner(library, telegram):
        library.owner_id = settings.OWNER_ID
        await check(library, telegram)

    run(with_owner, Study(lessons()), debounce=60)


def test_inaccessible_channel_is_explained():
    async def check(library, telegram):
        bot = Bot()

        async def denied(chat_id):
            raise ValueError("no access")

        bot.get_entity = denied
        register_library_handlers(bot, library)
        replies = await bot.send("/scan")
        assert "admin" in replies[0] and not telegram.requests

    run(check, Study(lessons()))
