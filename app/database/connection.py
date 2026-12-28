from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import model_validator
from pydantic_settings import BaseSettings
from typing import Optional
import os

class Settings(BaseSettings):
    MONGODB_URI: str = "mongodb://localhost:27017/tg_media_bot"
    REDIS_URL: str = "redis://localhost:6379/0"
    API_ID: int
    API_HASH: str
    BOT_TOKEN: str
    OWNER_ID: int
    ADMINS: str = ""
    FORCE_SUB_CHANNELS: str = ""
    BASE_URL: str = "http://localhost:8000"
    DEFAULT_EXPIRY: int = 0   # hours; 0 = links never expire
    CHANNEL_ID: Optional[int] = None
    PORT: int = 8000
    DEBUG: bool = False
    SESSIONS: str = ""
    SOURCE_CHANNEL_ID: Optional[int] = None  # study channel to index (never CHANNEL_ID by default)
    JOIN_URL: str = ""              # shown as a "Join Channel" button when set
    # Admin panel (disabled while ADMIN_PASSWORD is empty)
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = ""
    # Transfer tuning
    STREAM_PARALLEL: int = 8       # 512KB parts fetched ahead per connection (1-16)
    MAX_TG_REQUESTS: int = 24      # Telegram file requests in flight, all users together
    MAX_ACTIVE_STREAMS: int = 48   # simultaneous download/stream responses
    MAX_REMUX: int = 2             # simultaneous FFmpeg audio-track streams
    CHUNK_CACHE_MB: int = 64       # recently fetched parts kept in memory
    MAX_STREAMS_PER_IP: int = 12   # one visitor cannot take every slot
    BOT_UPDATES: bool = True       # False: serve files without answering bot messages
    
    @model_validator(mode="after")
    def normalise_base_url(self):
        """Links need a scheme and no trailing slash; fall back to Railway's domain."""
        url = self.BASE_URL.strip().rstrip("/")
        domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
        if url in ("", "http://localhost:8000") and domain:
            url = domain
        url = url or "http://localhost:8000"
        self.BASE_URL = url if "://" in url else f"https://{url}"
        return self

    @property
    def admin_list(self):
        return [int(x) for x in self.ADMINS.split(",") if x.strip()]
    
    @property
    def fsub_list(self):
        return [int(x) for x in self.FORCE_SUB_CHANNELS.split(",") if x.strip()]

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()

client = AsyncIOMotorClient(settings.MONGODB_URI)
db = client.get_database("tg_media_bot")

# Collections
files_col = db.files
users_col = db.users
settings_col = db.settings
logs_col = db.logs

async def create_indexes():
    await files_col.create_index("short_code", unique=True)
    await files_col.create_index("file_id")
    await users_col.create_index("user_id", unique=True)
    await files_col.create_index("expiry_time")
