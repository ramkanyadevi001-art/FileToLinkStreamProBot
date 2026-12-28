"""Admin bot commands for the library, and the channel listeners that keep it current."""
import asyncio
import logging
import re
import time

from telethon import events

from app.database.connection import files_col, settings_col, settings
from app.library.service import Library, ScanBusy
from app.streamer.manager import session_manager

logger = logging.getLogger(__name__)

HELP = """📚 Library commands
/scan - पहली बार पूरा scan, बाद में सिर्फ़ नई posts (रुका scan वहीं से)
/scan <आख़िरी post का link> - उस post तक ज़रूर scan करें
/rescan - पूरा दोबारा scan (हटाई/बदली posts भी पकड़ता है)
/stop_scan - scan रोकें
/scan_status - progress और totals
/retry_failed - fail हुए हिस्से दोबारा
/update_html - HTML दोबारा बनाएँ और बदली हो तो भेजें
/send_html - आख़िरी HTML भेजें
/review - जिन posts को जाँचना है
/setfolder 12-20 विषय - posts को folder में रखें (विषय खाली = automatic)
/rule शब्द = विषय - caption/filename में शब्द हो तो उस folder में (विषय खाली = rule हटाएँ)"""


def create_library() -> Library:
    return Library(lambda: session_manager.bot_client, files_col, settings_col, base_url=settings.BASE_URL,
                   channel_id=settings.SOURCE_CHANNEL_ID, owner_id=settings.OWNER_ID)


def describe(state: dict) -> str:
    status = {"running": "चल रहा है", "done": "पूरा", "interrupted": "रुका हुआ"}.get(state.get("status"), "कभी नहीं चला")
    return (f"Scan: {status}\nMessages: {state.get('scanned', 0)} (अगली ID {state.get('next_id', 1)})\n"
            f"🎬 Videos: {state.get('videos', 0)}\n📄 PDFs: {state.get('pdfs', 0)}\n"
            f"🆕 नई: {state.get('new', 0)}  🗑 हटी: {state.get('removed', 0)}\n"
            f"❌ Failed batches: {len(state.get('failed', []))}"
            + (f"\nError: {state['error']}" if state.get("error") else ""))


def register_library_handlers(bot, library: Library):
    admins = {settings.OWNER_ID, *settings.admin_list}
    tasks = set()

    def background(coroutine):
        task = asyncio.create_task(coroutine)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def command(name):
        """Only admins, only in private chat, and the whole command word."""
        def wrap(handler):
            async def guarded(event):
                if event.is_private and event.sender_id in admins:
                    await handler(event, (event.pattern_match.group(1) or "").strip())
            bot.add_event_handler(guarded, events.NewMessage(pattern=rf"(?s)^/{name}(?:@\w+)?(?:\s+(.*))?$"))
            return handler
        return wrap

    async def run_scan(event, mode, argument=""):
        link = re.search(r"(\d+)\s*$", argument)
        if not library.channel_id:
            return await event.reply("SOURCE_CHANNEL_ID set नहीं है, इसलिए scan नहीं हो सकता।")
        try:  # also proves the bot can see the channel, and shows which one it is
            title = (await bot.get_entity(library.channel_id)).title
        except Exception as e:
            logger.error("source channel not accessible: %s", type(e).__name__)
            return await event.reply(f"❌ Source channel {library.channel_id} नहीं खुला ({type(e).__name__})।\n"
                                     "Bot को उस channel में admin बनाएँ, फिर /scan भेजें।", parse_mode=None)
        status = await event.reply(f"🔎 Scan शुरू: {title}", parse_mode=None)
        last_edit = time.monotonic()

        async def progress(stats):
            nonlocal last_edit
            if time.monotonic() - last_edit > 10:
                last_edit = time.monotonic()
                try:
                    await status.edit(f"🔎 Scan चल रहा है… अगली ID {stats['next_id']}\n"
                                      f"🎬 {stats['videos']}  📄 {stats['pdfs']}  ❌ {stats['failed']}")
                except Exception as e:
                    logger.warning("progress edit failed: %s", type(e).__name__)

        try:
            state = await library.scan(mode, top=int(link.group(1)) if link else 0, progress=progress)
        except ScanBusy:
            return await status.edit("एक scan पहले से चल रहा है। /scan_status")
        except Exception as e:
            logger.error("scan failed: %s", type(e).__name__)
            return await status.edit(f"❌ Scan रुक गया: {type(e).__name__}\nजाँचें कि bot channel में admin है, "
                                     "फिर /scan से वहीं से शुरू करें।")
        await status.edit("✅ " + describe(state))
        if state.get("status") == "done" and not await library.items():
            return await event.reply("कोई video या PDF नहीं मिला। SOURCE_CHANNEL_ID और bot का admin access जाँचें।")
        if state.get("status") == "done" and state.get("videos", 0) + state.get("pdfs", 0) + state.get("removed", 0):
            await library.publish_and_report()

    @command("scan")
    async def scan(event, argument):
        background(run_scan(event, "auto", argument))

    @command("rescan")
    async def rescan(event, argument):
        background(run_scan(event, "full", argument))

    @command("stop_scan")
    async def stop_scan(event, argument):
        library.stop_requested = True
        await event.reply("Scan अगले batch पर रुकेगा।")

    @command("scan_status")
    async def scan_status(event, argument):
        items = await library.items()
        videos = sum(i["media_type"] == "video" for i in items)
        await event.reply(f"{describe(await library.state())}\n\nIndex में कुल: {videos} videos, "
                          f"{len(items) - videos} PDFs")

    @command("retry_failed")
    async def retry_failed(event, argument):
        try:
            state = await library.retry_failed()
        except ScanBusy:
            return await event.reply("Scan चल रहा है; बाद में कोशिश करें।")
        await event.reply(describe(state))
        library.schedule_publish()

    @command("update_html")
    async def update_html(event, argument):
        try:
            if not await library.publish():
                await event.reply("कुछ नहीं बदला। पुरानी file के लिए /send_html")
        except Exception as e:
            logger.error("update_html failed: %s", type(e).__name__)
            await event.reply(f"❌ {type(e).__name__}: {str(e)[:200]}\nपिछली HTML सुरक्षित है।")

    @command("send_html")
    async def send_html(event, argument):
        try:
            await library.send(event.sender_id)
        except Exception as e:
            logger.error("send_html failed: %s", type(e).__name__)
            await event.reply(f"❌ {str(e)[:200]}")

    @command("review")
    async def review(event, argument):
        rows = await library.review()
        text = "\n".join(f"• post {message_id}: {why}" for message_id, why in rows[:40])
        more = f"\n…और {len(rows) - 40}" if len(rows) > 40 else ""
        await event.reply(text + more if rows else "✅ जाँचने लायक कुछ नहीं।", parse_mode=None)

    @command("setfolder")
    async def setfolder(event, argument):
        match = re.match(r"(\d+)(?:\s*-\s*(\d+))?(?:\s+(.+))?$", argument)
        if not match:
            return await event.reply("Usage: /setfolder 12-20 विषय")
        first, last, folder = int(match[1]), int(match[2] or match[1]), (match[3] or "").strip()[:80]
        count = await library.set_folder(first, last, folder)
        await event.reply(f"{count} posts बदलीं।")
        if count:
            library.schedule_publish()

    @command("rule")
    async def rule(event, argument):
        keyword, equals, folder = argument.partition("=")
        if not equals:
            rows = "\n".join(f"{r['keyword']} = {r['folder']}" for r in await library.rules())
            return await event.reply(rows or "Usage: /rule शब्द = विषय", parse_mode=None)
        if not keyword.strip():
            return await event.reply("Usage: /rule शब्द = विषय")
        await library.set_rule(keyword.strip()[:80], folder.strip()[:80])
        await event.reply("Rule saved।")
        library.schedule_publish()

    @command("library")
    async def library_help(event, argument):
        await event.reply(HELP, parse_mode=None)

    if not library.channel_id:
        return

    async def on_post(event):
        await library.on_post(event.message)

    async def on_deleted(event):
        if event.chat_id == library.channel_id:
            await library.on_deleted(event.deleted_ids)

    bot.add_event_handler(on_post, events.NewMessage(chats=library.channel_id))
    bot.add_event_handler(on_post, events.MessageEdited(chats=library.channel_id))
    bot.add_event_handler(on_deleted, events.MessageDeleted())
