"""
Multi-Platform Media Downloader Telegram Bot
--------------------------------------------
Built with python-telegram-bot v21+ (async) and yt-dlp.

Features:
- YouTube, Instagram (Reels, Videos & Photo Carousels), TikTok, X/Twitter,
  Facebook, Reddit, and any site supported by yt-dlp
- Inline keyboard quality selector (Best, 1080p, 720p, 480p, 360p, MP3 Audio)
- Live download progress updates (throttled to respect Telegram rate limits)
- Strict 50 MB Bot API upload guard (configurable via MAX_FILE_SIZE_MB)
- Guaranteed temporary directory cleanup after sending or on error
- Daily per-user download quota persisted in SQLite
- Admin statistics command (/admin)
- Optional lightweight HTTP health endpoint when PORT is set (Render free tier)
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import os
import re
import secrets
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import yt_dlp
from dotenv import load_dotenv
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ---------------------------------------------------------------------------
# Configuration & Logging
# ---------------------------------------------------------------------------
load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)
logger = logging.getLogger("media_bot")
# Avoid leaking bot token in httpx INFO logs
logging.getLogger("httpx").setLevel(logging.WARNING)

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
DAILY_LIMIT: int = max(1, int(os.getenv("DAILY_LIMIT", "5")))
MAX_FILE_SIZE_MB: float = float(os.getenv("MAX_FILE_SIZE_MB", "49.5"))
MAX_FILE_SIZE_BYTES: int = int(MAX_FILE_SIZE_MB * 1024 * 1024)
AUDIO_BITRATE: str = os.getenv("AUDIO_BITRATE", "192")
ENABLE_GALLERY_DL: bool = os.getenv("ENABLE_GALLERY_DL", "true").lower() == "true"
TEMP_DIR: Optional[str] = os.getenv("TEMP_DIR") or None
DB_PATH: str = os.getenv("DB_PATH", "bot_stats.sqlite3")
COOKIES_FILE: Optional[str] = os.getenv("COOKIES_FILE") or None
COOKIES_B64: str = os.getenv("COOKIES_B64", "").strip()
PROXY_URL: Optional[str] = os.getenv("PROXY_URL") or None
TERABOX_COOKIE: str = os.getenv("TERABOX_COOKIE", "").strip()
TERABOX_API_URL: str = os.getenv("TERABOX_API_URL", "").strip()
INSTAGRAM_COOKIE: str = os.getenv("INSTAGRAM_COOKIE", "").strip()
MAX_CONCURRENT_DOWNLOADS: int = max(1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "3")))
PENDING_TTL_SECONDS: int = 900  # 15 minutes
PROGRESS_EDIT_INTERVAL: float = 1.6  # seconds between progress edits

TERABOX_DOMAINS = (
    "terabox.com",
    "1024terabox.com",
    "1024tera.com",
    "teraboxapp.com",
    "teraboxlink.com",
    "teraboxlinke.com",
    "teraboxurl.com",
    "4funbox.com",
    "4funbox.co",
    "mirrobox.com",
    "nephobox.com",
    "momerybox.com",
    "tibibox.com",
    "terasharelink.com",
    "terafileshare.com",
    "freeterabox.com",
)


def inspect_cookies_file(path: Optional[str]) -> tuple[bool, bool, bool]:
    """Return (has_netscape_rows, has_youtube_auth, has_instagram_auth)."""
    if not path or not Path(path).is_file():
        return (False, False, False)
    yt_auth_names = {"LOGIN_INFO", "SAPISID", "__Secure-1PSID", "__Secure-3PSID", "SID"}
    has_rows = False
    yt_auth = False
    ig_auth = False
    try:
        for raw_line in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#") and not line.startswith("#HttpOnly_"):
                continue
            cols = line.split("\t")
            if len(cols) >= 7:
                has_rows = True
                domain = cols[0].lower()
                name = cols[5]
                if "youtube.com" in domain and name in yt_auth_names:
                    yt_auth = True
                if "instagram.com" in domain and name == "sessionid":
                    ig_auth = True
    except OSError:
        return (False, False, False)
    return (has_rows, yt_auth, ig_auth)


def resolve_writable_cookies_file() -> Optional[str]:
    """Locate cookies from COOKIES_FILE, Render Secret File, or COOKIES_B64.

    Copies into a writable temp file (with LF endings) so yt-dlp never fails
    on read-only mounts such as /etc/secrets/cookies.txt on Render.
    """
    import base64

    target = Path(tempfile.gettempdir()) / "tgdl_cookies.txt"

    if COOKIES_B64:
        try:
            decoded = base64.b64decode(COOKIES_B64).replace(b"\r\n", b"\n")
            target.write_bytes(decoded)
            return str(target)
        except Exception as exc:
            logger.warning("Failed to decode COOKIES_B64: %s", exc)

    for candidate in (COOKIES_FILE, "/etc/secrets/cookies.txt", "cookies.txt"):
        if candidate and Path(candidate).is_file():
            try:
                content = Path(candidate).read_bytes().replace(b"\r\n", b"\n")
                target.write_bytes(content)
                return str(target)
            except OSError as exc:
                logger.warning("Could not copy cookies file %s: %s", candidate, exc)
                return candidate
    return None


def resolve_instagram_cookies_file() -> Optional[str]:
    """Return a Netscape cookies file authenticated for Instagram, if available."""
    raw = INSTAGRAM_COOKIE.strip().strip('"').strip("'").replace("\n", "").replace("\r", "")
    if raw and raw.lower() != "sessionid":
        pairs: list[tuple[str, str]] = []
        parts = [p.strip() for p in raw.split(";") if p.strip()]
        is_cookie_header = any(
            re.match(r"^[A-Za-z_][A-Za-z0-9_.-]{0,31}=\S", p) for p in parts
        )
        if is_cookie_header:
            for item in parts:
                if "=" not in item:
                    continue
                name, val = item.split("=", 1)
                name = name.strip()
                val = val.strip().strip('"').strip("'")
                if name and val:
                    pairs.append((name, val))
        else:
            # Treat entire value as raw sessionid (preserves base64 trailing '=' padding)
            pairs.append(("sessionid", raw))

        if pairs:
            normalized_pairs: list[tuple[str, str]] = []
            seen_names: set[str] = set()
            session_val = ""
            for name, val in pairs:
                if name == "sessionid":
                    if ":" in val and "%" not in val:
                        val = val.replace(":", "%3A")
                    session_val = val
                normalized_pairs.append((name, val))
                seen_names.add(name)

            # Instagram API endpoints often require ds_user_id alongside sessionid
            if session_val and "ds_user_id" not in seen_names:
                uid = re.split(r"%3[aA]|:", session_val, maxsplit=1)[0]
                if uid.isdigit() and len(uid) >= 5:
                    normalized_pairs.append(("ds_user_id", uid))

            expiry = int(time.time()) + 30 * 86400
            lines = ["# Netscape HTTP Cookie File"]
            for name, val in normalized_pairs:
                lines.append(f".instagram.com\tTRUE\t/\tTRUE\t{expiry}\t{name}\t{val}")
            target = Path(tempfile.gettempdir()) / "tgdl_ig_cookies.txt"
            try:
                target.write_text("\n".join(lines) + "\n", encoding="utf-8")
                return str(target)
            except OSError as exc:
                logger.warning("Failed to write Instagram cookies temp file: %s", exc)
    elif raw.lower() == "sessionid":
        logger.warning("INSTAGRAM_COOKIE is set to placeholder 'sessionid'; paste the actual cookie value.")

    cookie_path = resolve_writable_cookies_file()
    has_rows, _, ig_auth = inspect_cookies_file(cookie_path)
    if cookie_path and has_rows and ig_auth:
        return cookie_path
    return None


def _is_instagram_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "instagram.com" in host or "instagr.am" in host


def _normalize_instagram_url(url: str) -> str:
    """Strip tracking query params (igsh, utm_*) from Instagram links."""
    if not _is_instagram_url(url):
        return url
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

ADMIN_IDS: set[int] = {
    int(part.strip())
    for part in os.getenv("ADMIN_IDS", "").split(",")
    if part.strip().isdigit()
}

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov"}
GLOBAL_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
ACTIVE_USERS: set[int] = set()

QUALITY_OPTIONS: dict[str, str] = {
    "best": "Best",
    "1080": "1080p",
    "720": "720p",
    "480": "480p",
    "360": "360p",
    "audio": "MP3",
    "terabox": "Original",
}


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------
@dataclass
class PendingRequest:
    token: str
    user_id: int
    url: str
    title: str
    platform: str
    duration: Optional[int]
    is_carousel: bool = False
    item_count: int = 1
    created_at: float = field(default_factory=time.monotonic)


PENDING_REQUESTS: dict[str, PendingRequest] = {}


# ---------------------------------------------------------------------------
# Persistence Layer (SQLite via asyncio.to_thread)
# ---------------------------------------------------------------------------
class StatsDB:
    """Lightweight SQLite tracker for users, daily limits, and download stats."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daily_usage (
                    user_id INTEGER NOT NULL,
                    day_utc TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (user_id, day_utc)
                );
                CREATE TABLE IF NOT EXISTS downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    platform TEXT NOT NULL,
                    quality TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    async def register_user(
        self, user_id: int, username: Optional[str], first_name: Optional[str]
    ) -> None:
        def _op() -> None:
            now = self._now()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO users (user_id, username, first_name, first_seen, last_seen)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        username = excluded.username,
                        first_name = excluded.first_name,
                        last_seen = excluded.last_seen
                    """,
                    (user_id, username, first_name, now, now),
                )

        await asyncio.to_thread(_op)

    async def get_daily_count(self, user_id: int) -> int:
        def _op() -> int:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT count FROM daily_usage WHERE user_id = ? AND day_utc = ?",
                    (user_id, self._today()),
                ).fetchone()
                return int(row["count"]) if row else 0

        return await asyncio.to_thread(_op)

    async def record_download(
        self, user_id: int, platform: str, quality: str
    ) -> int:
        def _op() -> int:
            today = self._today()
            now = self._now()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO daily_usage (user_id, day_utc, count)
                    VALUES (?, ?, 1)
                    ON CONFLICT(user_id, day_utc) DO UPDATE SET count = count + 1
                    """,
                    (user_id, today),
                )
                conn.execute(
                    """
                    INSERT INTO downloads (user_id, platform, quality, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (user_id, platform, quality, now),
                )
                row = conn.execute(
                    "SELECT count FROM daily_usage WHERE user_id = ? AND day_utc = ?",
                    (user_id, today),
                ).fetchone()
                return int(row["count"])

        return await asyncio.to_thread(_op)

    async def get_admin_stats(self) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            today = self._today()
            with self._connect() as conn:
                total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                total_dl = conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0]
                today_dl = conn.execute(
                    "SELECT COALESCE(SUM(count), 0) FROM daily_usage WHERE day_utc = ?",
                    (today,),
                ).fetchone()[0]
                top_platforms = conn.execute(
                    """
                    SELECT platform, COUNT(*) AS cnt
                    FROM downloads
                    GROUP BY platform
                    ORDER BY cnt DESC
                    LIMIT 5
                    """
                ).fetchall()
                return {
                    "total_users": int(total_users),
                    "total_downloads": int(total_dl),
                    "today_downloads": int(today_dl),
                    "top_platforms": [(r["platform"], r["cnt"]) for r in top_platforms],
                }

        return await asyncio.to_thread(_op)


DB = StatsDB(DB_PATH)


# ---------------------------------------------------------------------------
# Security & Formatting Helpers
# ---------------------------------------------------------------------------
def is_safe_public_url(raw_url: str) -> bool:
    """Reject non-HTTP(S) schemes and private/loopback hosts to avoid SSRF."""
    try:
        parsed = urlparse(raw_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        if host in {"localhost", "localhost.localdomain"}:
            return False
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return False
        return True
    except (ValueError, socket.gaierror):
        return False


def is_terabox_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if any(host == d or host.endswith(f".{d}") for d in TERABOX_DOMAINS):
        return True
    return any(key in host for key in ("terabox", "1024tera", "terashare", "terafileshare"))


def detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "youtube.com" in host or "youtu.be" in host:
        return "YouTube"
    if "instagram.com" in host:
        return "Instagram"
    if "tiktok.com" in host:
        return "TikTok"
    if "twitter.com" in host or "x.com" in host:
        return "X / Twitter"
    if "facebook.com" in host or "fb.watch" in host:
        return "Facebook"
    if "reddit.com" in host or "redd.it" in host:
        return "Reddit"
    if is_terabox_url(url):
        return "TeraBox"
    return host.removeprefix("www.") or "Web"


def format_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "Unknown"
    mins, secs = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    return f"{hours}:{mins:02d}:{secs:02d}" if hours else f"{mins}:{secs:02d}"


def format_bytes(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"


def render_progress_bar(percent: float, width: int = 12) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = int(round(width * clamped / 100.0))
    return "█" * filled + "░" * (width - filled)


def prune_pending_requests() -> None:
    now = time.monotonic()
    expired = [k for k, v in PENDING_REQUESTS.items() if now - v.created_at > PENDING_TTL_SECONDS]
    for key in expired:
        PENDING_REQUESTS.pop(key, None)


def friendly_error_message(exc: Exception, is_admin: bool = False) -> str:
    """Convert raw yt-dlp exceptions into clear user-facing explanations."""
    raw = str(exc).lower()
    if "terabox" in raw:
        msg = (
            "☁️ TeraBox blocked or couldn't resolve this link.\n\n"
            "Set TERABOX_COOKIE (your ndus cookie) or TERABOX_API_URL in Render → Environment."
        )
    elif "private" in raw or "this video is private" in raw:
        msg = "🔒 This media is private. Only public posts can be downloaded."
    elif (
        "age-restricted" in raw
        or "age restricted" in raw
        or "confirm your age" in raw
        or "inappropriate for some users" in raw
    ):
        msg = "🔞 This video is age-restricted and requires authenticated cookies."
    elif "geo-blocked" in raw or "not available in your country" in raw or "geo restricted" in raw:
        msg = "🌍 This content is geo-blocked in the bot server's region."
    elif "not a bot" in raw or "confirm you're not a bot" in raw:
        msg = (
            "🤖 YouTube blocked this server's IP with a bot check.\n\n"
            "Fix: export cookies.txt from a logged-in browser and upload it in "
            "Render → Environment → Secret Files as cookies.txt, then redeploy."
        )
    elif "mozilla" in raw or "netscape" in raw or "cookiejar" in raw or "loaderror" in raw:
        msg = "🍪 Your cookies.txt format is invalid (must be tab-separated Netscape format). Re-export it directly without editing."
    elif "no player url" in raw or "javascript runtime" in raw or "deno" in raw or "ejs" in raw or "nsig" in raw or "signature" in raw:
        msg = "⚙️ YouTube player extraction failed. Redeploy using the updated Dockerfile (latest yt-dlp + Deno)."
    elif "requested format is not available" in raw or "no video formats" in raw or "page needs to be reloaded" in raw:
        msg = "🎬 YouTube didn't return playable formats (often caused by expired cookies or an IP check). Try refreshing cookies.txt."
    elif (
        "401" in raw
        or "unauthorized" in raw
        or "empty media response" in raw
        or "login_required" in raw
        or "accounts/login" in raw
        or "redirect to login" in raw
        or (("instagram" in raw or "gallery-dl" in raw) and ("login" in raw or "csrf" in raw or "auth" in raw or "checkpoint" in raw or "rate" in raw))
    ):
        msg = (
            "📸 Instagram blocked this request (login required on cloud servers).\n\n"
            "Fix: add INSTAGRAM_COOKIE (your Instagram sessionid cookie) in Render → Environment, "
            "or include a logged-in instagram.com sessionid in cookies.txt, then redeploy."
        )
    elif "login" in raw or "cookies" in raw or "requested content is not available" in raw:
        msg = "🔐 This platform requires login cookies to access this post. Add cookies.txt in Render → Secret Files."
    elif "live event" in raw or "is live" in raw:
        msg = "📡 Live streams cannot be downloaded while broadcasting."
    elif "unsupported url" in raw:
        msg = "⚠️ This link isn't supported. Try YouTube, Instagram, TikTok, X, Facebook, or Reddit."
    elif "ffmpeg" in raw:
        msg = "🛠️ FFmpeg is missing on the server, so video/MP3 conversion failed."
    elif "429" in raw or "too many requests" in raw:
        msg = "⏳ Rate-limited by the source platform. Please try again in a minute."
    elif "removed" in raw or "deleted" in raw or "404" in raw:
        msg = "🗑️ This media was deleted or is no longer available."
    elif "instagram" in raw or "gallery-dl" in raw:
        msg = (
            "📸 Instagram couldn't extract this post.\n\n"
            "Make sure the post is public, or add INSTAGRAM_COOKIE (your sessionid cookie) in Render → Environment."
        )
    else:
        msg = "❌ Download failed. Please verify the link is public and try again."

    if is_admin:
        detail = str(exc).strip().replace("\n", " ")[:220]
        return f"{msg}\n\n<b>Admin debug:</b> <code>{html.escape(detail)}</code>"
    return msg


def cleanup_temp_dir(path: Path) -> None:
    """Safely remove a temporary download directory."""
    try:
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except OSError as exc:
        logger.warning("Cleanup warning for %s: %s", path, exc)


def base_ydl_opts(url: str = "") -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 25,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 3,
        "geo_bypass": True,
        "restrictfilenames": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        },
    }
    if url and _is_instagram_url(url):
        ig_cookie_path = resolve_instagram_cookies_file()
        if ig_cookie_path:
            opts["cookiefile"] = ig_cookie_path
    else:
        cookie_path = resolve_writable_cookies_file()
        has_rows, yt_auth, ig_auth = inspect_cookies_file(cookie_path)
        if cookie_path and has_rows and (yt_auth or ig_auth):
            opts["cookiefile"] = cookie_path
    if PROXY_URL:
        opts["proxy"] = PROXY_URL
    return opts


YOUTUBE_CLIENT_STRATEGIES: list[Optional[list[str]]] = [
    None,                      # Use yt-dlp built-in default YouTube clients first
    ["web_safari", "mweb"],    # Fallback 1: Safari / mobile web clients
    ["ios", "android"],        # Fallback 2: native mobile clients
    ["web_embedded"],          # Fallback 3: embedded web player
]


def _is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "youtube.com" in host or "youtu.be" in host


def _is_retryable_yt_error(exc: Exception) -> bool:
    low = str(exc).lower()
    return any(
        token in low
        for token in (
            "no player url",
            "not a bot",
            "requested format is not available",
            "no video formats",
            "page needs to be reloaded",
            "nsig",
            "signature",
            "sign in to confirm",
        )
    )


# ---------------------------------------------------------------------------
# Quality Selection & Keyboard Builder
# ---------------------------------------------------------------------------
def build_quality_keyboard(req: PendingRequest) -> InlineKeyboardMarkup:
    if req.platform == "TeraBox":
        buttons = [
            [
                InlineKeyboardButton(
                    "📥 Download Video (Original)",
                    callback_data=f"dl:{req.token}:terabox",
                )
            ],
            [InlineKeyboardButton("✖ Cancel", callback_data=f"cancel:{req.token}")],
        ]
        return InlineKeyboardMarkup(buttons)

    if req.is_carousel:
        buttons = [
            [
                InlineKeyboardButton(
                    f"🖼 Download All ({req.item_count} items)",
                    callback_data=f"dl:{req.token}:carousel",
                )
            ],
            [InlineKeyboardButton("✖ Cancel", callback_data=f"cancel:{req.token}")],
        ]
        return InlineKeyboardMarkup(buttons)

    buttons = [
        [
            InlineKeyboardButton("✨ Best", callback_data=f"dl:{req.token}:best"),
            InlineKeyboardButton("🎬 1080p", callback_data=f"dl:{req.token}:1080"),
            InlineKeyboardButton("📺 720p", callback_data=f"dl:{req.token}:720"),
        ],
        [
            InlineKeyboardButton("📱 480p", callback_data=f"dl:{req.token}:480"),
            InlineKeyboardButton("💾 360p", callback_data=f"dl:{req.token}:360"),
            InlineKeyboardButton("🎵 MP3", callback_data=f"dl:{req.token}:audio"),
        ],
        [InlineKeyboardButton("✖ Cancel", callback_data=f"cancel:{req.token}")],
    ]
    return InlineKeyboardMarkup(buttons)


def build_format_string(quality: str) -> str:
    if quality == "audio":
        return "bestaudio/best"
    if quality == "best":
        return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best"
    height = int(quality)
    return (
        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height}]+bestaudio/"
        f"best[height<={height}][ext=mp4]/best[height<={height}]/best"
    )


# ---------------------------------------------------------------------------
# Core Media Inspection & Download Functions
# ---------------------------------------------------------------------------
def _terabox_headers(referer: str, ajax: bool = False) -> dict[str, str]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "application/json, text/plain, */*"
            if ajax
            else "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
    }
    if ajax:
        headers["X-Requested-With"] = "XMLHttpRequest"
    return headers


def _terabox_cookie_domain(host: str) -> str:
    parts = [p for p in host.lower().split(".") if p]
    if len(parts) >= 2:
        return "." + ".".join(parts[-2:])
    return host.lower()


def _apply_terabox_cookie(client: Any, host: str) -> bool:
    """Inject TERABOX_COOKIE into httpx CookieJar so server cookies stay intact."""
    raw = TERABOX_COOKIE.strip().strip('"').strip("'").replace("\n", "").replace("\r", "")
    if not raw:
        return False
    domain = _terabox_cookie_domain(host)
    if "=" in raw:
        applied = False
        for part in raw.split(";"):
            item = part.strip()
            if "=" not in item:
                continue
            name, val = item.split("=", 1)
            name = name.strip()
            val = val.strip().strip('"').strip("'")
            if name and val:
                client.cookies.set(name, val, domain=domain)
                applied = True
        return applied
    client.cookies.set("ndus", raw, domain=domain)
    return True


def _extract_terabox_surl(url: str) -> Optional[str]:
    parsed = urlparse(url)
    from urllib.parse import parse_qs

    qs = parse_qs(parsed.query)
    if qs.get("surl"):
        return qs["surl"][0]
    match = re.search(r"/(?:s|al|sharing)/1([A-Za-z0-9_-]+)", parsed.path)
    if match:
        return match.group(1)
    match = re.search(r"/(?:s|al|sharing)/([A-Za-z0-9_-]+)", parsed.path)
    return match.group(1).lstrip("1") if match else None


def _extract_js_token(html_body: str) -> Optional[str]:
    patterns = (
        r"fn%28%22([A-Fa-f0-9]+)%22%29",
        r'fn\("([A-Za-z0-9_-]{20,})"\)',
        r"fn\('([A-Za-z0-9_-]{20,})'\)",
        r'jsToken["\']?\s*[:=]\s*["\']([A-Za-z0-9_-]{20,})["\']',
    )
    for pat in patterns:
        m = re.search(pat, html_body)
        if m:
            return m.group(1)
    return None


def _terabox_result_from_item(
    item: dict[str, Any],
    dlink: str,
    mode: str = "direct",
    m3u8_content: str = "",
    referer: str = "",
) -> dict[str, Any]:
    return {
        "title": item.get("server_filename") or "terabox_video.mp4",
        "dlink": dlink,
        "mode": mode,
        "m3u8_content": m3u8_content,
        "referer": referer,
        "size": int(item.get("size") or 0),
        "duration": None,
        "is_carousel": False,
        "item_count": 1,
    }


async def resolve_terabox_media(url: str) -> dict[str, Any]:
    """Resolve a TeraBox share link via TERABOX_API_URL, /share/list, /api/shorturlinfo, or /share/streaming."""
    import httpx
    from urllib.parse import quote

    if TERABOX_API_URL:
        sep = "&" if "?" in TERABOX_API_URL else "?"
        api_url = f"{TERABOX_API_URL}{sep}url={quote(url, safe='')}"
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(api_url)
            resp.raise_for_status()
            data = resp.json()
        dlink = (
            data.get("direct_link")
            or data.get("dlink")
            or data.get("download_url")
            or data.get("url")
        )
        if not dlink:
            raise RuntimeError("TeraBox API returned no direct download URL.")
        filename = data.get("file_name") or data.get("filename") or data.get("title") or "terabox_video.mp4"
        size = int(data.get("size") or data.get("sizebytes") or 0)
        return {
            "title": filename,
            "dlink": dlink,
            "mode": "direct",
            "m3u8_content": "",
            "referer": "",
            "size": size,
            "duration": None,
            "is_carousel": False,
            "item_count": 1,
        }

    surl = _extract_terabox_surl(url)
    candidates: list[str] = []
    if surl:
        # Canonical TeraBox hosts skip ad-wrapper shorteners (e.g. teraboxlinke.com/al/...)
        candidates.extend([
            f"https://www.1024terabox.com/sharing/link?surl={surl}",
            f"https://www.terabox.com/sharing/link?surl={surl}",
            f"https://www.1024tera.com/sharing/link?surl={surl}",
        ])
    candidates.append(url)

    errors: list[str] = []
    has_cookie = bool(TERABOX_COOKIE.strip())
    seen_final_hosts: set[str] = set()

    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        for candidate_url in candidates:
            host = urlparse(candidate_url).hostname or "www.terabox.com"
            try:
                _apply_terabox_cookie(client, host)
                page_resp = await client.get(
                    candidate_url,
                    headers=_terabox_headers(f"https://{host}/"),
                )
                final_url = str(page_resp.url)
                final_host = urlparse(final_url).hostname or host
                if final_host in seen_final_hosts:
                    continue
                seen_final_hosts.add(final_host)
                _apply_terabox_cookie(client, final_host)

                html_body = page_resp.text
                resolved_surl = _extract_terabox_surl(final_url) or surl
                js_token = _extract_js_token(html_body)
                logid_match = re.search(r'dp-logid["\']?\s*[:=]\s*["\']?(\d+)', html_body)

                if not resolved_surl:
                    errors.append(f"{final_host}:no_surl(http={page_resp.status_code})")
                    continue

                # 1) Try /share/list when jsToken is available
                if js_token:
                    list_resp = await client.get(
                        f"https://{final_host}/share/list",
                        params={
                            "app_id": "250528",
                            "web": "1",
                            "channel": "dubox",
                            "clienttype": "0",
                            "jsToken": js_token,
                            "dp-logid": logid_match.group(1) if logid_match else "",
                            "shorturl": resolved_surl,
                            "root": "1",
                        },
                        headers=_terabox_headers(final_url, ajax=True),
                    )
                    if list_resp.status_code == 200:
                        payload = list_resp.json()
                        errno = payload.get("errno")
                        code = payload.get("code")
                        if errno == 0 and payload.get("list"):
                            item = payload["list"][0]
                            if str(item.get("isdir", "0")) == "1":
                                raise RuntimeError("TeraBox folder links aren't supported yet. Send a single video link.")
                            dlink = (item.get("dlink") or "").strip()
                            if dlink:
                                return _terabox_result_from_item(item, dlink, referer=final_url)
                            errors.append(f"{final_host}:share_list_no_dlink")
                        else:
                            err_tag = f"errno={errno}" if errno is not None else f"code={code}"
                            errors.append(f"{final_host}:share_list_{err_tag}")
                    else:
                        errors.append(f"{final_host}:share_list_http={list_resp.status_code}")
                else:
                    errors.append(f"{final_host}:no_jsToken(http={page_resp.status_code})")

                # 2) Query /api/shorturlinfo (works even when /share/list returns code=460020)
                info_payload: Optional[dict[str, Any]] = None
                for short_val in (f"1{resolved_surl}", resolved_surl):
                    info_resp = await client.get(
                        f"https://{final_host}/api/shorturlinfo",
                        params={
                            "app_id": "250528",
                            "shorturl": short_val,
                            "root": "1",
                        },
                        headers=_terabox_headers(final_url, ajax=True),
                    )
                    if info_resp.status_code == 200:
                        candidate_payload = info_resp.json()
                        if candidate_payload.get("errno", -1) == 0 and candidate_payload.get("list"):
                            info_payload = candidate_payload
                            break
                        errors.append(f"{final_host}:shorturlinfo_errno={candidate_payload.get('errno')}")

                if not info_payload:
                    continue

                item = info_payload["list"][0]
                if str(item.get("isdir", "0")) == "1":
                    raise RuntimeError("TeraBox folder links aren't supported yet. Send a single video link.")

                dlink = (item.get("dlink") or "").strip()
                if dlink:
                    return _terabox_result_from_item(item, dlink, referer=final_url)

                # 3) Fallback: /share/streaming HLS M3U8 (works even without dlink or ndus)
                shareid = info_payload.get("shareid")
                uk = info_payload.get("uk")
                sign = info_payload.get("sign")
                timestamp = info_payload.get("timestamp")
                fid = item.get("fs_id")
                if js_token and shareid and uk and sign and timestamp and fid:
                    last_stream_err = "none"
                    for stream_type in ("M3U8_AUTO_1080", "M3U8_AUTO_720", "M3U8_AUTO_480", "M3U8_AUTO_360"):
                        stream_resp = await client.get(
                            f"https://{final_host}/share/streaming",
                            params={
                                "app_id": "250528",
                                "web": "1",
                                "channel": "dubox",
                                "clienttype": "0",
                                "jsToken": js_token,
                                "uk": uk,
                                "shareid": shareid,
                                "type": stream_type,
                                "fid": fid,
                                "sign": sign,
                                "timestamp": timestamp,
                                "isplayer": "1",
                                "check_blue": "1",
                                "adToken": "",
                            },
                            headers=_terabox_headers(final_url),
                        )
                        text = stream_resp.text.strip()
                        if stream_resp.status_code == 200 and text.startswith("#EXTM3U"):
                            has_seg = any(
                                ln.strip() and not ln.strip().startswith("#")
                                for ln in text.splitlines()
                            )
                            if has_seg:
                                return _terabox_result_from_item(
                                    item,
                                    dlink="",
                                    mode="hls",
                                    m3u8_content=text,
                                    referer=final_url,
                                )
                        else:
                            last_stream_err = f"{stream_type}:{text[:40]}"
                    errors.append(f"{final_host}:stream_fail({last_stream_err})")
                else:
                    errors.append(f"{final_host}:missing_stream_params")
            except RuntimeError:
                raise
            except Exception as exc:
                errors.append(f"{host}:{type(exc).__name__}")

    summary = ", ".join(errors[:5]) or "unknown"
    raise RuntimeError(
        f"TeraBox resolution failed (cookie={has_cookie}; {summary})."
    )


async def _download_terabox_hls(
    m3u8_content: str,
    referer: str,
    target_dir: Path,
    out_path: Path,
    progress_callback: Any,
) -> list[Path]:
    """Download HLS .ts segments safely within MAX_FILE_SIZE_BYTES and remux to MP4."""
    import httpx
    from urllib.parse import urljoin

    seg_urls = [
        urljoin(referer, ln.strip())
        for ln in m3u8_content.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not seg_urls:
        raise RuntimeError("TeraBox HLS playlist contained no playable video segments.")

    seg_files: list[Path] = []
    downloaded = 0
    total_segs = len(seg_urls)
    headers = _terabox_headers(referer or "https://www.1024tera.com/")

    async with httpx.AsyncClient(timeout=120, follow_redirects=True, headers=headers) as client:
        for idx, seg_url in enumerate(seg_urls, start=1):
            if not is_safe_public_url(seg_url):
                raise RuntimeError("TeraBox returned an unsafe segment URL.")
            seg_path = target_dir / f"seg_{idx:04d}.ts"
            async with client.stream("GET", seg_url) as resp:
                resp.raise_for_status()
                with seg_path.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=128 * 1024):
                        downloaded += len(chunk)
                        if downloaded > MAX_FILE_SIZE_BYTES:
                            raise RuntimeError(
                                f"TeraBox video exceeded Telegram's {MAX_FILE_SIZE_MB:.0f} MB limit."
                            )
                        fh.write(chunk)
            seg_files.append(seg_path)
            pct = idx / total_segs * 95.0
            await progress_callback(pct, f"Segment {idx}/{total_segs} • {format_bytes(downloaded)}")

    await progress_callback(97.0, "Finalizing MP4...")
    if not out_path.suffix.lower() == ".mp4":
        out_path = out_path.with_suffix(".mp4")

    concat_list = target_dir / "concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.name}'" for p in seg_files) + "\n",
        encoding="utf-8",
    )

    if shutil.which("ffmpeg"):
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-movflags",
            "+faststart",
            str(out_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=120)
        if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            # Retry plain stream copy without ADTS bitstream filter
            proc2 = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(out_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc2.communicate(), timeout=120)

    if not out_path.is_file() or out_path.stat().st_size == 0:
        # Last resort: raw MPEG-TS concat
        out_path = out_path.with_suffix(".ts")
        with out_path.open("wb") as out_fh:
            for p in seg_files:
                out_fh.write(p.read_bytes())

    for p in seg_files:
        p.unlink(missing_ok=True)
    concat_list.unlink(missing_ok=True)

    await progress_callback(100.0, format_bytes(out_path.stat().st_size))
    return [out_path]


async def download_terabox_media(
    url: str,
    target_dir: Path,
    progress_callback: Any,
) -> list[Path]:
    """Download resolved TeraBox media (direct dlink or HLS M3U8) with 50 MB size guard."""
    import httpx

    info = await resolve_terabox_media(url)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", info["title"])[:80].strip("_") or "terabox_video.mp4"
    out_path = target_dir / safe_name

    if info.get("mode") == "hls" and info.get("m3u8_content"):
        return await _download_terabox_hls(
            m3u8_content=info["m3u8_content"],
            referer=info.get("referer") or "https://www.1024tera.com/",
            target_dir=target_dir,
            out_path=out_path,
            progress_callback=progress_callback,
        )

    dlink = info["dlink"]
    if not is_safe_public_url(dlink):
        raise RuntimeError("TeraBox returned an unsafe or invalid download URL.")

    declared_size = int(info.get("size") or 0)
    if declared_size > MAX_FILE_SIZE_BYTES:
        raise RuntimeError(
            f"TeraBox file is {format_bytes(declared_size)}, exceeding Telegram's {MAX_FILE_SIZE_MB:.0f} MB limit."
        )

    referer = info.get("referer") or "https://www.terabox.com/"
    headers = _terabox_headers(referer)
    downloaded = 0
    async with httpx.AsyncClient(timeout=120, follow_redirects=True, headers=headers) as client:
        _apply_terabox_cookie(client, urlparse(referer).hostname or "www.terabox.com")
        async with client.stream("GET", dlink) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or declared_size or 0)
            if total > MAX_FILE_SIZE_BYTES:
                raise RuntimeError(
                    f"TeraBox file is {format_bytes(total)}, exceeding Telegram's {MAX_FILE_SIZE_MB:.0f} MB limit."
                )
            with out_path.open("wb") as fh:
                async for chunk in resp.aiter_bytes(chunk_size=128 * 1024):
                    downloaded += len(chunk)
                    if downloaded > MAX_FILE_SIZE_BYTES:
                        out_path.unlink(missing_ok=True)
                        raise RuntimeError(
                            f"TeraBox file exceeded Telegram's {MAX_FILE_SIZE_MB:.0f} MB limit."
                        )
                    fh.write(chunk)
                    if total:
                        await progress_callback(downloaded / total * 100.0, format_bytes(downloaded))
    await progress_callback(100.0, format_bytes(downloaded))
    return [out_path]


async def extract_media_info(url: str) -> dict[str, Any]:
    """Fetch metadata without downloading media files."""
    if is_terabox_url(url):
        info = await resolve_terabox_media(url)
        return {
            "title": info["title"],
            "duration": info["duration"],
            "is_carousel": False,
            "item_count": 1,
        }

    def _inspect() -> dict[str, Any]:
        target_url = _normalize_instagram_url(url)
        strategies = YOUTUBE_CLIENT_STRATEGIES if _is_youtube_url(url) else [None]
        last_exc: Optional[Exception] = None
        for clients in strategies:
            opts = base_ydl_opts(target_url)
            opts["extract_flat"] = False
            if clients is not None:
                opts["extractor_args"] = {"youtube": {"player_client": clients}}
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(target_url, download=False)
                    if not info:
                        raise ValueError("No media metadata returned")
                    entries = info.get("entries")
                    if entries is not None:
                        items = [e for e in entries if e]
                        return {
                            "title": info.get("title") or "Instagram Carousel",
                            "duration": None,
                            "is_carousel": len(items) > 1,
                            "item_count": max(1, len(items)),
                        }
                    return {
                        "title": info.get("title") or "Untitled Media",
                        "duration": info.get("duration"),
                        "is_carousel": False,
                        "item_count": 1,
                    }
            except yt_dlp.utils.DownloadError as exc:
                last_exc = exc
                if _is_youtube_url(url) and _is_retryable_yt_error(exc):
                    logger.warning("YouTube inspect failed with clients=%s; trying next fallback", clients or "default")
                    continue
                raise exc
        assert last_exc is not None
        raise last_exc

    try:
        return await asyncio.to_thread(_inspect)
    except yt_dlp.utils.DownloadError as exc:
        low = str(exc).lower()
        # Hard auth/privacy/rate-limit errors won't succeed in gallery-dl either without IG cookies.
        auth_blocked = any(
            tok in low
            for tok in ("empty media response", "login_required", "401", "unauthorized", "private", "rate-limit", "429")
        )
        if ENABLE_GALLERY_DL and _is_instagram_url(url) and not (auth_blocked and not resolve_instagram_cookies_file()):
            return {
                "title": "Instagram Post / Carousel",
                "duration": None,
                "is_carousel": True,
                "item_count": 1,
            }
        raise exc


async def download_instagram_carousel(
    url: str,
    target_dir: Path,
    progress_callback: Any,
) -> list[Path]:
    """Fallback downloader using gallery-dl for Instagram photo carousels."""
    if not shutil.which("gallery-dl"):
        raise RuntimeError("gallery-dl is not installed on the server.")

    clean_url = _normalize_instagram_url(url)
    cmd = [
        "gallery-dl",
        "--quiet",
        "--directory",
        str(target_dir),
    ]
    ig_cookie_path = resolve_instagram_cookies_file()
    if ig_cookie_path:
        cmd.extend(["--cookies", ig_cookie_path])
    cmd.append(clean_url)

    await progress_callback(25.0, "Fetching Instagram media...")
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
    if proc.returncode != 0:
        err_text = stderr.decode("utf-8", errors="ignore").strip()
        out_text = stdout.decode("utf-8", errors="ignore").strip()
        detail = err_text or out_text or f"gallery-dl exit {proc.returncode}"
        raise RuntimeError(f"Instagram gallery-dl error: {detail}")

    files = sorted(
        p for p in target_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in (IMAGE_EXTS | VIDEO_EXTS)
    )
    if not files:
        has_ig = bool(ig_cookie_path)
        raise RuntimeError(
            f"Instagram gallery-dl returned no media files (ig_auth={has_ig})."
        )
    await progress_callback(100.0, f"Fetched {len(files)} items")
    return files


async def download_media(
    url: str,
    quality: str,
    target_dir: Path,
    status_message: Any,
    loop: asyncio.AbstractEventLoop,
) -> list[Path]:
    """Download video, MP3 audio, or carousel with throttled progress updates."""
    last_edit_ts = 0.0
    last_pct = -1.0

    async def edit_progress(percent: float, detail: str = "") -> None:
        nonlocal last_edit_ts, last_pct
        now = time.monotonic()
        if percent < 100.0 and (now - last_edit_ts < PROGRESS_EDIT_INTERVAL and abs(percent - last_pct) < 10):
            return
        last_edit_ts = now
        last_pct = percent
        bar = render_progress_bar(percent)
        text = f"⬇️ <b>Downloading...</b>\n<code>[{bar}] {percent:5.1f}%</code>"
        if detail:
            text += f"\n<i>{html.escape(detail)}</i>"
        try:
            await status_message.edit_text(text, parse_mode=ParseMode.HTML)
        except (BadRequest, RetryAfter):
            pass

    if is_terabox_url(url) or quality == "terabox":
        return await download_terabox_media(url, target_dir, edit_progress)

    if quality == "carousel" and ENABLE_GALLERY_DL and "instagram.com" in url.lower():
        return await download_instagram_carousel(url, target_dir, edit_progress)

    def _run_yt_dlp() -> list[Path]:
        target_url = _normalize_instagram_url(url)
        opts = base_ydl_opts(target_url)
        opts["outtmpl"] = str(target_dir / "%(title).60s_%(id)s.%(ext)s")
        opts["noplaylist"] = quality != "carousel"
        opts["format"] = build_format_string("best" if quality == "carousel" else quality)

        if quality == "audio":
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": AUDIO_BITRATE,
                }
            ]
        else:
            opts["merge_output_format"] = "mp4"

        def hook(d: dict[str, Any]) -> None:
            status = d.get("status")
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = (downloaded / total * 100.0) if total else 0.0
                speed = d.get("speed")
                eta = d.get("eta")
                parts = []
                if speed:
                    parts.append(f"{format_bytes(speed)}/s")
                if eta is not None:
                    parts.append(f"ETA {eta}s")
                detail = " • ".join(parts)
                asyncio.run_coroutine_threadsafe(edit_progress(pct, detail), loop)
            elif status == "finished":
                asyncio.run_coroutine_threadsafe(
                    edit_progress(100.0, "Processing / merging file..."),
                    loop,
                )

        opts["progress_hooks"] = [hook]

        strategies = YOUTUBE_CLIENT_STRATEGIES if _is_youtube_url(url) else [None]
        last_exc: Optional[Exception] = None
        for clients in strategies:
            attempt_opts = dict(opts)
            if clients is not None:
                attempt_opts["extractor_args"] = {"youtube": {"player_client": clients}}
            try:
                with yt_dlp.YoutubeDL(attempt_opts) as ydl:
                    ydl.extract_info(target_url, download=True)
                last_exc = None
                break
            except yt_dlp.utils.DownloadError as exc:
                last_exc = exc
                if _is_youtube_url(url) and _is_retryable_yt_error(exc):
                    logger.warning("YouTube download failed with clients=%s; trying next fallback", clients or "default")
                    continue
                raise exc
        if last_exc is not None:
            raise last_exc

        downloaded_files = sorted(
            p for p in target_dir.rglob("*")
            if p.is_file() and not p.name.endswith((".part", ".ytdl", ".temp"))
        )
        return downloaded_files

    return await asyncio.to_thread(_run_yt_dlp)


# ---------------------------------------------------------------------------
# Media Sending Helper (Enforces Telegram 50 MB Limit)
# ---------------------------------------------------------------------------
async def send_downloaded_media(
    update_chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    files: list[Path],
    quality: str,
    title: str,
    platform: str,
    remaining_quota: int,
) -> tuple[bool, Optional[str]]:
    """Send single media or photo/video carousel. Returns (success, warning_msg)."""
    if not files:
        return False, "No output file was produced by the downloader."

    caption = (
        f"<b>{html.escape(title[:180])}</b>\n"
        f"Platform: {html.escape(platform)} • Quality: {QUALITY_OPTIONS.get(quality, 'Carousel')}\n"
        f"Remaining today: <b>{remaining_quota}/{DAILY_LIMIT}</b>"
    )

    valid_files: list[Path] = []
    oversized: list[tuple[str, int]] = []
    for f in files:
        size = f.stat().st_size
        if size > MAX_FILE_SIZE_BYTES:
            oversized.append((f.name, size))
        else:
            valid_files.append(f)

    if not valid_files:
        biggest_size = format_bytes(oversized[0][1])
        return (
            False,
            f"📦 This file is <b>{biggest_size}</b>, which exceeds Telegram's "
            f"{MAX_FILE_SIZE_MB:.0f} MB Bot API upload limit.\n\n"
            f"Try choosing a lower quality (<b>480p</b>, <b>360p</b>, or <b>MP3</b>).",
        )

    # Multi-file carousel / media group (Telegram max 10 items per group)
    if len(valid_files) > 1:
        await context.bot.send_chat_action(update_chat_id, ChatAction.UPLOAD_PHOTO)
        for start in range(0, len(valid_files), 10):
            chunk = valid_files[start : start + 10]
            media_group = []
            open_handles = []
            try:
                for idx, path in enumerate(chunk):
                    fh = path.open("rb")
                    open_handles.append(fh)
                    item_caption = caption if (start == 0 and idx == 0) else None
                    if path.suffix.lower() in VIDEO_EXTS:
                        media_group.append(
                            InputMediaVideo(
                                media=fh,
                                caption=item_caption,
                                parse_mode=ParseMode.HTML if item_caption else None,
                                supports_streaming=True,
                            )
                        )
                    else:
                        media_group.append(
                            InputMediaPhoto(
                                media=fh,
                                caption=item_caption,
                                parse_mode=ParseMode.HTML if item_caption else None,
                            )
                        )
                await context.bot.send_media_group(
                    chat_id=update_chat_id,
                    media=media_group,
                    read_timeout=120,
                    write_timeout=120,
                )
            finally:
                for fh in open_handles:
                    fh.close()
        warn = (
            f"Skipped {len(oversized)} item(s) larger than {MAX_FILE_SIZE_MB:.0f} MB."
            if oversized
            else None
        )
        return True, warn

    # Single file upload
    single = valid_files[0]
    ext = single.suffix.lower()
    with single.open("rb") as fh:
        if quality == "audio" or ext in {".mp3", ".m4a", ".ogg", ".opus"}:
            await context.bot.send_chat_action(update_chat_id, ChatAction.UPLOAD_VOICE)
            await context.bot.send_audio(
                chat_id=update_chat_id,
                audio=fh,
                title=title[:60],
                caption=caption,
                parse_mode=ParseMode.HTML,
                read_timeout=120,
                write_timeout=120,
            )
        elif ext in IMAGE_EXTS:
            await context.bot.send_chat_action(update_chat_id, ChatAction.UPLOAD_PHOTO)
            await context.bot.send_photo(
                chat_id=update_chat_id,
                photo=fh,
                caption=caption,
                parse_mode=ParseMode.HTML,
                read_timeout=120,
                write_timeout=120,
            )
        else:
            await context.bot.send_chat_action(update_chat_id, ChatAction.UPLOAD_VIDEO)
            await context.bot.send_video(
                chat_id=update_chat_id,
                video=fh,
                caption=caption,
                parse_mode=ParseMode.HTML,
                supports_streaming=True,
                read_timeout=120,
                write_timeout=120,
            )

    return True, None


# ---------------------------------------------------------------------------
# Telegram Handlers (Async)
# ---------------------------------------------------------------------------
async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    user = update.effective_user
    if user:
        await DB.register_user(user.id, user.username, user.first_name)

    used = await DB.get_daily_count(user.id) if user else 0
    remaining = max(0, DAILY_LIMIT - used)

    text = (
        "👋 <b>Welcome to Media Downloader Bot!</b>\n\n"
        "Send me any public link and I'll fetch it for you in your chosen quality.\n\n"
        "<b>Supported Platforms:</b>\n"
        "• YouTube, Shorts & Music\n"
        "• Instagram Reels, Videos & Photo Carousels\n"
        "• TikTok, X (Twitter), Facebook, Reddit & 1,000+ more\n\n"
        "<b>How to use:</b>\n"
        "1. Paste a link into this chat\n"
        "2. Pick a quality (Best / 1080p / 720p / 480p / 360p / MP3)\n"
        "3. Wait for progress to hit 100% and receive your file\n\n"
        f"📊 Daily quota: <b>{remaining}/{DAILY_LIMIT}</b> downloads left today\n"
        f"📦 Max file size: <b>{MAX_FILE_SIZE_MB:.0f} MB</b> (Telegram Bot API limit)\n\n"
        "Commands: /quota • /help • /admin"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def handle_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await handle_start(update, context)


async def handle_quota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await DB.register_user(user.id, user.username, user.first_name)
    used = await DB.get_daily_count(user.id)
    remaining = max(0, DAILY_LIMIT - used)
    await update.message.reply_text(
        f"📊 <b>Daily Download Quota</b>\n"
        f"Used today: <b>{used}/{DAILY_LIMIT}</b>\n"
        f"Remaining: <b>{remaining}</b>\n"
        f"<i>Resets automatically at 00:00 UTC.</i>",
        parse_mode=ParseMode.HTML,
    )


async def handle_myid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await update.message.reply_text(
        f"🆔 Your Telegram User ID: <code>{user.id}</code>\n\n"
        f"Paste this number into <code>ADMIN_IDS</code> in Render → Environment to unlock /admin.",
        parse_mode=ParseMode.HTML,
    )


async def handle_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not update.message:
        return
    if not user or user.id not in ADMIN_IDS:
        uid_note = (
            f"\n\nYour Telegram User ID: <code>{user.id}</code>\n"
            f"Set <code>ADMIN_IDS={user.id}</code> in Render → Environment and redeploy."
            if user
            else ""
        )
        await update.message.reply_text(
            f"⛔ This command is restricted to bot admins.{uid_note}",
            parse_mode=ParseMode.HTML,
        )
        return
    stats = await DB.get_admin_stats()
    top_lines = (
        "\n".join(f"  • {html.escape(plat)}: <b>{cnt}</b>" for plat, cnt in stats["top_platforms"])
        or "  • No downloads yet"
    )
    text = (
        "🛠 <b>Bot Admin Dashboard</b>\n\n"
        f"👥 Total users: <b>{stats['total_users']}</b>\n"
        f"📥 Total downloads: <b>{stats['total_downloads']}</b>\n"
        f"📆 Downloads today (UTC): <b>{stats['today_downloads']}</b>\n"
        f"⚙️ Daily limit/user: <b>{DAILY_LIMIT}</b>\n\n"
        f"<b>Top Platforms:</b>\n{top_lines}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not message.text or not user:
        return

    match = URL_PATTERN.search(message.text)
    if not match:
        await message.reply_text(
            "🔗 Send a valid <b>http/https</b> link from YouTube, Instagram, TikTok, X, Facebook, or Reddit.",
            parse_mode=ParseMode.HTML,
        )
        return

    url = match.group(0).rstrip(".,);")
    await DB.register_user(user.id, user.username, user.first_name)

    if not is_safe_public_url(url):
        await message.reply_text("⚠️ That URL points to an unsupported or private address.")
        return

    used = await DB.get_daily_count(user.id)
    if user.id not in ADMIN_IDS and used >= DAILY_LIMIT:
        await message.reply_text(
            f"⏳ You've reached your daily limit of <b>{DAILY_LIMIT}</b> free downloads.\n"
            f"Your quota resets at 00:00 UTC.",
            parse_mode=ParseMode.HTML,
        )
        return

    status = await message.reply_text("🔎 <i>Fetching media details...</i>", parse_mode=ParseMode.HTML)
    platform = detect_platform(url)

    try:
        info = await extract_media_info(url)
    except Exception as exc:
        logger.warning("Metadata error for %s: %s", url, exc)
        await status.edit_text(
            friendly_error_message(exc, is_admin=user.id in ADMIN_IDS),
            parse_mode=ParseMode.HTML,
        )
        return

    prune_pending_requests()
    token = secrets.token_urlsafe(6)
    req = PendingRequest(
        token=token,
        user_id=user.id,
        url=url,
        title=info["title"],
        platform=platform,
        duration=info["duration"],
        is_carousel=info["is_carousel"],
        item_count=info["item_count"],
    )
    PENDING_REQUESTS[token] = req

    meta_line = (
        f"Items: <b>{req.item_count}</b>"
        if req.is_carousel
        else f"Duration: <b>{format_duration(req.duration)}</b>"
    )
    prompt = (
        f"🎬 <b>{html.escape(req.title[:160])}</b>\n"
        f"Platform: <b>{html.escape(platform)}</b> • {meta_line}\n\n"
        f"Choose download quality:"
    )
    await status.edit_text(
        prompt,
        parse_mode=ParseMode.HTML,
        reply_markup=build_quality_keyboard(req),
    )


async def handle_quality_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    parts = query.data.split(":")
    action = parts[0]
    if len(parts) < 2:
        return
    token = parts[1]

    req = PENDING_REQUESTS.get(token)
    if not req:
        await query.edit_message_text("⌛ This request expired. Please send the link again.")
        return

    user = query.from_user
    if user.id != req.user_id:
        await query.answer("This menu belongs to another user.", show_alert=True)
        return

    if action == "cancel":
        PENDING_REQUESTS.pop(token, None)
        await query.edit_message_text("✖ Download cancelled.")
        return

    if action != "dl" or len(parts) != 3:
        return
    quality = parts[2]

    if user.id in ACTIVE_USERS:
        await query.answer("Please wait for your current download to finish.", show_alert=True)
        return

    used = await DB.get_daily_count(user.id)
    if user.id not in ADMIN_IDS and used >= DAILY_LIMIT:
        PENDING_REQUESTS.pop(token, None)
        await query.edit_message_text(
            f"⏳ Daily limit reached (<b>{DAILY_LIMIT}/{DAILY_LIMIT}</b>). Try again after 00:00 UTC.",
            parse_mode=ParseMode.HTML,
        )
        return

    PENDING_REQUESTS.pop(token, None)
    ACTIVE_USERS.add(user.id)
    temp_path = Path(tempfile.mkdtemp(prefix="tgdl_", dir=TEMP_DIR))

    try:
        async with GLOBAL_SEMAPHORE:
            await query.edit_message_text(
                f"⬇️ <b>Preparing {QUALITY_OPTIONS.get(quality, 'media')}...</b>",
                parse_mode=ParseMode.HTML,
            )
            loop = asyncio.get_running_loop()
            files = await download_media(req.url, quality, temp_path, query.message, loop)

            await query.edit_message_text("📤 <b>Uploading to Telegram...</b>", parse_mode=ParseMode.HTML)
            remaining_after = max(0, DAILY_LIMIT - (used + 1))
            ok, note = await send_downloaded_media(
                update_chat_id=query.message.chat_id,
                context=context,
                files=files,
                quality=quality,
                title=req.title,
                platform=req.platform,
                remaining_quota=remaining_after,
            )
            if not ok:
                await query.edit_message_text(note or "❌ Unable to upload media.", parse_mode=ParseMode.HTML)
                return

            await DB.record_download(user.id, req.platform, quality)
            done_text = "✅ <b>Sent!</b>" + (f"\n<i>{html.escape(note)}</i>" if note else "")
            await query.edit_message_text(done_text, parse_mode=ParseMode.HTML)
    except Exception as exc:
        logger.exception("Download/upload failed for user=%s url=%s", user.id, req.url)
        try:
            await query.edit_message_text(
                friendly_error_message(exc, is_admin=user.id in ADMIN_IDS),
                parse_mode=ParseMode.HTML,
            )
        except TelegramError:
            pass
    finally:
        ACTIVE_USERS.discard(user.id)
        cleanup_temp_dir(temp_path)


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, Forbidden):
        logger.info("Bot was blocked by a user.")
        return
    logger.error("Unhandled update error: %s", context.error, exc_info=context.error)


# ---------------------------------------------------------------------------
# Optional Health Check Server (for Render Free Web Service)
# ---------------------------------------------------------------------------
def start_health_server_if_needed() -> None:
    port_str = os.getenv("PORT", "").strip()
    if not port_str.isdigit():
        return
    port = int(port_str)

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health check server listening on port %d", port)


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("ERROR: BOT_TOKEN environment variable is missing.")

    start_health_server_if_needed()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .build()
    )

    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CommandHandler("help", handle_help))
    app.add_handler(CommandHandler("quota", handle_quota))
    app.add_handler(CommandHandler("myid", handle_myid))
    app.add_handler(CommandHandler("admin", handle_admin))
    app.add_handler(CallbackQueryHandler(handle_quality_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    app.add_error_handler(handle_error)

    cookie_path = resolve_writable_cookies_file()
    has_rows, yt_auth, _ = inspect_cookies_file(cookie_path)
    ig_cookie_path = resolve_instagram_cookies_file()
    ig_auth = bool(ig_cookie_path)
    logger.info(
        "Bot started | daily_limit=%d | max_mb=%.1f | admins=%s | cookies=%s | yt_auth=%s | ig_auth=%s | ig_env=%s",
        DAILY_LIMIT,
        MAX_FILE_SIZE_MB,
        sorted(ADMIN_IDS),
        bool(cookie_path and has_rows),
        yt_auth,
        ig_auth,
        bool(INSTAGRAM_COOKIE and INSTAGRAM_COOKIE.strip().lower() != "sessionid"),
    )
    if cookie_path and not yt_auth:
        logger.warning(
            "cookies.txt found, but missing logged-in YouTube cookies (LOGIN_INFO/SAPISID/__Secure-1PSID)."
        )
    if not ig_auth:
        logger.warning(
            "Missing logged-in Instagram cookie (set INSTAGRAM_COOKIE=sessionid or include instagram.com sessionid in cookies.txt)."
        )
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
