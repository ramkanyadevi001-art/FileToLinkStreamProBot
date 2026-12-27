# 🚀 CantarellaBots Media Streamer

A high-performance Telegram media streaming and direct link generator bot built with FastAPI and Telethon. Designed for extreme speed.

![Video Background Preview](https://img.shields.io/badge/Aesthetic-Wuthering_Waves-blueviolet?style=for-the-badge)
![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=for-the-badge&logo=fastapi)
![Telethon](https://img.shields.io/badge/Telethon-26A5E4?style=for-the-badge&logo=telegram)

## ✨ Features

- ⚡ **Ultra High-Speed Streaming**: Optimized multi-worker engine with adaptive chunking and sequential fallbacks for stability.
- 🔄 **Multi-Session Load Balancing**: Distributes download tasks across multiple Telegram user sessions to bypass rate limits.
- 🎨 **Premium UI**: Modern web interface featuring a cinematic **Wuthering Waves video background**, glassmorphism, and responsive design.
- 🔒 **Force Subscribe (FSUB)**: Gated access ensuring users join your Telegram channels before using the bot.
- 🛡️ **Rate Limiting**: Redis-powered (with memory fallback) rate limiting to prevent spam and abuse.
- 📊 **Admin Dashboard**: Built-in logging for new users and file uploads.
- 📁 **Adaptive Content-Type**: Supports streaming for video, audio, and high-quality photo previews.

## 🛠️ Tech Stack

- **Backend**: Python 3.10+, FastAPI, Uvicorn
- **Telegram Logic**: Telethon (MTProto)
- **Database**: MongoDB (Motor)
- **Cache**: Redis (optional, falls back to memory)
- **Frontend**: HTML5, Vanilla CSS, TailwindCSS, Jinja2 Templates

## 🚀 Quick Start

### 1. Clone the repository
```bash
git clone https://github.com/abhinai2244/FILE-TO-LINK-BOT.git
cd FILE-TO-LINK-BOT
```

### 2. Install Dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure Environment Variables
Copy `.env.example` to `.env` and fill it in. `.env` is ignored by git; never commit it.
In production set the same names as service variables.

| Variable | Purpose |
| --- | --- |
| `API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID` | required |
| `MONGODB_URI`, `BASE_URL`, `CHANNEL_ID`, `FORCE_SUB_CHANNELS` | database, links, logging |
| `ADMIN_PASSWORD` (`ADMIN_USERNAME`) | the `/admin` panel stays disabled until this is set |
| `TG_CONNECTIONS` | parallel Telegram connections per data center, 1-8 (default 1) |
| `STREAM_PARALLEL`, `MAX_TG_REQUESTS`, `CHUNK_CACHE_MB` | download engine tuning |
| `MAX_ACTIVE_STREAMS`, `MAX_STREAMS_PER_IP`, `MAX_REMUX` | load limits |

### Tests
```bash
pytest tests                      # app over a simulated Telegram, needs ffmpeg
python tests/e2e.py <url> <file>  # watch page in Google Chrome (see the file header)
bench/run.sh                      # before/after on a simulated Telegram
bench/real.sh . label             # real Telegram, with a separate test bot
```
`GET /health` reports readiness; `GET /admin/stats` shows active transfers, memory and CPU.

### 4. Run the Application
```bash
py -m app.main
```

## 🤖 BotFather Commands

Copy and paste these to [@BotFather](https://t.me/BotFather) to set up your bot's menu:

```text
start - Start the bot
stats - View bot statistics (Admin Only)
broadcast - Broadcast message (Admin Only)
ban - Ban a user (Admin Only)
unban - Unban a user (Admin Only)
```

## 📂 Project Structure

```text
├── app/
│   ├── bot/            # Telegram bot handlers
│   ├── cache/          # Redis and rate limit logic
│   ├── database/       # MongoDB connections and models
│   ├── streamer/       # Core streaming & multi-session engine
│   ├── static/         # CSS, JS, and Background Video
│   ├── templates/      # Jinja2 HTML templates
│   └── main.py         # FastAPI entry point
├── requirements.txt
└── .env.example
```

## 🚀 Deployment

This bot is designed to be easily deployable on modern cloud platforms.

### 🌐 Deploy on Render
1. Create a new **Web Service**.
2. Connect your GitHub repository.
3. Select **Python** as the environment.
4. **Build Command**: `pip install -r requirements.txt`
5. **Start Command**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
6. Add the variables from `.env.example` in the **Environment** tab.

### ☁️ Deploy on Koyeb
1. Create a new **Service**.
2. Choose **GitHub** and select your repository.
3. In the **Build and Run** settings:
   - Choose **Buildpack**.
   - Set the **Run command** to: `uvicorn app.main:app --host 0.0.0.0 --port 8000` (Koyeb handles port mapping).
4. Add your environment variables.

### 🟣 Deploy on Heroku
1. Create a new App.
2. Add a `Procfile` (already included): `web: uvicorn app.main:app --host 0.0.0.0 --port $PORT`
3. Add the **Python Buildpack**.
4. Configure your **Config Vars** in the Settings tab.

> [!TIP]
> **Performance & Keep-Alive**: Most free platforms (like Render or Koyeb) will put your bot to "sleep" after 15-30 minutes of inactivity. To prevent this:
> 1. Go to [UptimeRobot](https://uptimerobot.com/).
> 2. Create a new **HTTP(s) Monitor**.
> 3. Point it to your `BASE_URL` (e.g., `https://your-app.render.com/`).
> 4. Set the interval to **5 minutes**. 
> This will ping your site regularly and keep the bot awake 24/7!

## 🤝 Support & Credits

- **Developer**: [@cantarella_wuwa](https://t.me/cantarella_wuwa)
- **Channel**: [@cantarellabots](https://t.me/cantarellabots)

---
*Built with ❤️ for the community.*
