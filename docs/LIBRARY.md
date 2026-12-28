# Telegram media library

## Audit (before this change)
- Telethon bot (MTProto) with FastAPI. Links live in MongoDB `tg_media_bot.files`; `/watch`, `/dl`, `/stream` serve them.
- Only files sent to the bot were indexed. There was no channel scan.
- The bot answered every media post in its channel with a links reply.
- Redis is optional (rate limit only); without it an in-memory fallback is used.
- Throughput is limited by one Telegram connection (about 5 MB/s per stream).

## How scanning works
Telegram does not let bots list history, but a bot that is an admin of a channel may fetch its
messages by id (`channels.getMessages`). The scanner asks for ids in batches of 100, one batch a
second, and saves a checkpoint after each. It stops after 30 batches in a row (3000 ids) with no
message. If more than 3000 posts in a row were ever deleted, send `/scan <link to the newest post>`.
No user session is needed.

## Channel access
1. Add the bot to the channel as an administrator (reading posts is enough).
2. Set `SOURCE_CHANNEL_ID` to the study channel's `-100…` id. `CHANNEL_ID` stays the bot's log channel
   and is never scanned; without `SOURCE_CHANNEL_ID` the library is off.
3. Press Start in the bot from the `OWNER_ID` account, or it cannot send you files.

## Admin commands (private chat with the bot; OWNER_ID and ADMINS)
| Command | What it does |
|---|---|
| `/scan` | First run: whole history. Later: new posts only. Resumes a stopped scan. |
| `/rescan` | Whole history again. Also notices edits and deletions missed while offline. |
| `/stop_scan`, `/scan_status`, `/retry_failed` | Stop, progress and totals, retry failed batches |
| `/update_html` | Rebuild; sends the file only if it changed |
| `/send_html` | Send the last good file |
| `/review` | Posts with no clear subject, duplicate or missing PART numbers |
| `/setfolder 12-20 विषय` | Put posts in a folder (empty name: automatic again) |
| `/rule शब्द = विषय` | Folder by keyword (empty name: remove) |

New, edited and deleted posts are picked up live. The file is rebuilt 60 seconds after the last
change, once a first full scan has finished. After a restart an incremental scan runs.

## Folders and order
The folder comes from: `/setfolder`, then `/rule`, then the caption's first line, then the filename.
`वर्ण विचार PART 01` goes to `वर्ण विचार`. Anything unclear goes to `अन्य` and appears in `/review`.
Order is always the channel's order; PART numbers never reorder posts.

## The HTML file
One self-contained file. The home page shows only folders; each folder has videos, PDFs, search and
a back button. Links point at this server, so the server must be running. Links are permanent and
anyone who has the file can open them.

## MongoDB (no migration needed)
- `files`: library posts are ordinary link records with `library: true`, plus `media_type`,
  `caption`, `message_date`, `grouped_id`, `deleted`, `folder_override`, `updated_at`.
  `short_code` is set once. A unique index on `(chat_id, message_id)` for library records is
  created at startup.
- `settings`: scan checkpoint (`scan:<channel>`), `rules`, and the last good `html`.
- Watch and download URLs are derived from `BASE_URL` and `short_code`, not stored.

## Deploy on Railway
Merge the pull request; the Dockerfile and `/health` check are unchanged. Keep one replica (two
would run two bots and two scans).

Variables: `API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID`, `MONGODB_URI` (required); `ADMINS`,
`CHANNEL_ID`, `SOURCE_CHANNEL_ID` (needed for the library), `BASE_URL`, `ADMIN_PASSWORD`, `ADMIN_USERNAME`, `JOIN_URL`,
`REDIS_URL`, `FORCE_SUB_CHANNELS`, `DEFAULT_EXPIRY`, `PORT` (optional). `DEFAULT_EXPIRY` does not
apply to library links.

## Tests
    docker run -d -p 127.0.0.1:27017:27017 mongo:7
    python -m pytest tests
    python bench/library_demo.py 8960 video.mp4 notes.pdf    # BASE_URL=http://127.0.0.1:8960
    python tests/e2e_library.py http://127.0.0.1:8960 /tmp

Telegram is simulated in all of these. The scan has not been run against a real channel yet.

## Limitations
- Only the newest copy of the HTML is kept.
- Edits and deletions made while the bot was offline are found by `/rescan` only.
- Before publishing, every post is checked on Telegram and one video and one PDF link are fetched
  over `BASE_URL`; not every link is downloaded.
- Photos, audio, GIFs and other documents are not listed.
- MKV or HEVC videos may not play in every browser; the download link still works.
