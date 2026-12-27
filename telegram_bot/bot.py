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
ADMIN_INPUT_STATE: dict[int, str] = {}
PENDING_BROADCAST: dict[int, dict[str, Any]] = {}
DEFAULT_REFERRAL_REWARD: int = max(0, int(os.getenv("REFERRAL_REWARD", "2")))
REQUIRED_CHANNEL_ENV: str = os.getenv("REQUIRED_CHANNEL", "").strip()
REQUIRED_CHANNEL_LINK_ENV: str = os.getenv("REQUIRED_CHANNEL_LINK", "").strip()
BOT_BRAND_NAME: str = os.getenv("BOT_BRAND_NAME", "Drop2link").strip() or "Drop2link"
SUPPORT_USERNAME: str = os.getenv("SUPPORT_USERNAME", "").strip()


def _parse_channel_input(raw_text: str) -> tuple[Optional[str], str]:
    """Parse '@channel', 'https://t.me/channel', or '-1001234567890 [invite_link]'."""
    parts = raw_text.strip().split()
    if not parts:
        return None, ""
    raw_ch = parts[0].strip()
    invite = parts[1].strip() if len(parts) > 1 else ""

    if raw_ch.startswith("https://t.me/") or raw_ch.startswith("http://t.me/"):
        slug = raw_ch.split("t.me/", 1)[1].strip("/").split("?")[0]
        if slug and not slug.startswith("+") and not slug.startswith("joinchat"):
            raw_ch = f"@{slug}"
            invite = invite or f"https://t.me/{slug}"
        else:
            return None, ""
    elif raw_ch.startswith("t.me/"):
        slug = raw_ch.split("t.me/", 1)[1].strip("/").split("?")[0]
        if slug and not slug.startswith("+") and not slug.startswith("joinchat"):
            raw_ch = f"@{slug}"
            invite = invite or f"https://t.me/{slug}"
        else:
            return None, ""

    if raw_ch.startswith("@") and len(raw_ch) >= 4:
        return raw_ch, (invite or f"https://t.me/{raw_ch.lstrip('@')}")
    if re.fullmatch(r"-100\d{6,}", raw_ch):
        return raw_ch, invite
    return None, ""


# ---------------------------------------------------------------------------
# Persistence Layer (SQLite via asyncio.to_thread)
# ---------------------------------------------------------------------------
class StatsDB:
    """SQLite persistence for users, credits, referrals, settings, blocking, and stats."""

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
                    last_seen TEXT NOT NULL,
                    credits INTEGER NOT NULL DEFAULT 5,
                    is_blocked INTEGER NOT NULL DEFAULT 0,
                    referred_by INTEGER,
                    referral_rewarded INTEGER NOT NULL DEFAULT 0,
                    referral_count INTEGER NOT NULL DEFAULT 0,
                    earned_credits INTEGER NOT NULL DEFAULT 0,
                    total_downloads INTEGER NOT NULL DEFAULT 0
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
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS referrals (
                    referred_user_id INTEGER PRIMARY KEY,
                    referrer_id INTEGER NOT NULL,
                    reward_credits INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            # Backward-compatible migrations for existing databases
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
            }
            migrations = [
                ("credits", f"INTEGER NOT NULL DEFAULT {DAILY_LIMIT}"),
                ("is_blocked", "INTEGER NOT NULL DEFAULT 0"),
                ("referred_by", "INTEGER"),
                ("referral_rewarded", "INTEGER NOT NULL DEFAULT 0"),
                ("referral_count", "INTEGER NOT NULL DEFAULT 0"),
                ("earned_credits", "INTEGER NOT NULL DEFAULT 0"),
                ("total_downloads", "INTEGER NOT NULL DEFAULT 0"),
            ]
            migrated_total_dl = False
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")
                    if col_name == "total_downloads":
                        migrated_total_dl = True
            if migrated_total_dl:
                conn.execute(
                    """
                    UPDATE users
                    SET total_downloads = (
                        SELECT COUNT(*) FROM downloads d WHERE d.user_id = users.user_id
                    )
                    """
                )

            env_channel_parsed, env_link_parsed = (
                _parse_channel_input(REQUIRED_CHANNEL_ENV) if REQUIRED_CHANNEL_ENV else (None, "")
            )
            env_channel = env_channel_parsed or REQUIRED_CHANNEL_ENV
            env_link = REQUIRED_CHANNEL_LINK_ENV or env_link_parsed
            if env_channel and not env_link and env_channel.startswith("@"):
                env_link = f"https://t.me/{env_channel.lstrip('@')}"

            defaults = {
                "default_download_limit": str(DAILY_LIMIT),
                "referral_reward": str(DEFAULT_REFERRAL_REWARD),
                "required_channel": env_channel,
                "required_channel_link": env_link,
            }
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

            # Re-seed empty channel rows from env vars (important on ephemeral Render Free disks)
            if env_channel:
                cur_ch_row = conn.execute(
                    "SELECT value FROM settings WHERE key = 'required_channel'"
                ).fetchone()
                cur_link_row = conn.execute(
                    "SELECT value FROM settings WHERE key = 'required_channel_link'"
                ).fetchone()
                cur_ch = str(cur_ch_row["value"]).strip() if cur_ch_row else ""
                cur_link = str(cur_link_row["value"]).strip() if cur_link_row else ""
                if not cur_ch:
                    conn.execute(
                        "UPDATE settings SET value = ? WHERE key = 'required_channel'",
                        (env_channel,),
                    )
                    if env_link:
                        conn.execute(
                            "UPDATE settings SET value = ? WHERE key = 'required_channel_link'",
                            (env_link,),
                        )
                elif cur_ch == env_channel and not cur_link and env_link:
                    conn.execute(
                        "UPDATE settings SET value = ? WHERE key = 'required_channel_link'",
                        (env_link,),
                    )

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _get_setting_sync(conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    async def get_setting(self, key: str, default: str = "") -> str:
        def _op() -> str:
            with self._connect() as conn:
                return self._get_setting_sync(conn, key, default)

        return await asyncio.to_thread(_op)

    async def set_setting(self, key: str, value: str) -> None:
        def _op() -> None:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, str(value)),
                )

        await asyncio.to_thread(_op)

    async def get_all_settings(self) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            with self._connect() as conn:
                default_limit = int(self._get_setting_sync(conn, "default_download_limit", str(DAILY_LIMIT)) or DAILY_LIMIT)
                ref_reward = int(self._get_setting_sync(conn, "referral_reward", str(DEFAULT_REFERRAL_REWARD)) or DEFAULT_REFERRAL_REWARD)
                channel = self._get_setting_sync(conn, "required_channel", "").strip()
                channel_link = self._get_setting_sync(conn, "required_channel_link", "").strip()
                return {
                    "default_download_limit": max(0, default_limit),
                    "referral_reward": max(0, ref_reward),
                    "required_channel": channel,
                    "required_channel_link": channel_link,
                }

        return await asyncio.to_thread(_op)

    async def register_user(
        self,
        user_id: int,
        username: Optional[str],
        first_name: Optional[str],
        referred_by: Optional[int] = None,
    ) -> dict[str, Any]:
        """Insert a new user (with default credits & optional referrer) or refresh profile fields."""
        def _op() -> dict[str, Any]:
            now = self._now()
            with self._connect() as conn:
                existing = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
                is_new = existing is None
                if is_new:
                    default_limit = max(
                        0,
                        int(self._get_setting_sync(conn, "default_download_limit", str(DAILY_LIMIT)) or DAILY_LIMIT),
                    )
                    valid_ref: Optional[int] = None
                    if referred_by and referred_by != user_id:
                        ref_row = conn.execute(
                            "SELECT user_id FROM users WHERE user_id = ?", (referred_by,)
                        ).fetchone()
                        if ref_row:
                            valid_ref = int(referred_by)
                    conn.execute(
                        """
                        INSERT INTO users (
                            user_id, username, first_name, first_seen, last_seen,
                            credits, is_blocked, referred_by, referral_rewarded,
                            referral_count, earned_credits, total_downloads
                        )
                        VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0, 0, 0, 0)
                        """,
                        (user_id, username, first_name, now, now, default_limit, valid_ref),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE users SET username = ?, first_name = ?, last_seen = ?
                        WHERE user_id = ?
                        """,
                        (username, first_name, now, user_id),
                    )
                row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
                result = dict(row)
                result["is_new"] = is_new
                return result

        return await asyncio.to_thread(_op)

    async def get_user(self, user_id: int) -> Optional[dict[str, Any]]:
        def _op() -> Optional[dict[str, Any]]:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
                return dict(row) if row else None

        return await asyncio.to_thread(_op)

    async def is_blocked(self, user_id: int) -> bool:
        if user_id in ADMIN_IDS:
            return False

        def _op() -> bool:
            with self._connect() as conn:
                row = conn.execute("SELECT is_blocked FROM users WHERE user_id = ?", (user_id,)).fetchone()
                return bool(row and row["is_blocked"])

        return await asyncio.to_thread(_op)

    async def set_blocked(self, user_id: int, blocked: bool) -> bool:
        def _op() -> bool:
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE users SET is_blocked = ? WHERE user_id = ?",
                    (1 if blocked else 0, user_id),
                )
                return cur.rowcount > 0

        return await asyncio.to_thread(_op)

    async def get_credits(self, user_id: int) -> int:
        def _op() -> int:
            with self._connect() as conn:
                row = conn.execute("SELECT credits FROM users WHERE user_id = ?", (user_id,)).fetchone()
                return int(row["credits"]) if row else 0

        return await asyncio.to_thread(_op)

    async def adjust_credits(self, user_id: int, delta: int) -> Optional[int]:
        def _op() -> Optional[int]:
            with self._connect() as conn:
                row = conn.execute("SELECT credits FROM users WHERE user_id = ?", (user_id,)).fetchone()
                if not row:
                    return None
                new_val = max(0, int(row["credits"]) + delta)
                if delta > 0:
                    conn.execute(
                        "UPDATE users SET credits = ?, earned_credits = earned_credits + ? WHERE user_id = ?",
                        (new_val, delta, user_id),
                    )
                else:
                    conn.execute("UPDATE users SET credits = ? WHERE user_id = ?", (new_val, user_id))
                return new_val

        return await asyncio.to_thread(_op)

    async def set_credits(self, user_id: int, amount: int) -> Optional[int]:
        def _op() -> Optional[int]:
            safe_amount = max(0, amount)
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE users SET credits = ? WHERE user_id = ?",
                    (safe_amount, user_id),
                )
                return safe_amount if cur.rowcount > 0 else None

        return await asyncio.to_thread(_op)

    async def award_pending_referral(self, user_id: int) -> Optional[tuple[int, int]]:
        """Atomically credit referrer once for a verified referred user. Returns (referrer_id, reward) or None."""
        def _op() -> Optional[tuple[int, int]]:
            now = self._now()
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT referred_by, referral_rewarded, is_blocked FROM users WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if not row or not row["referred_by"] or row["referral_rewarded"] or row["is_blocked"]:
                    return None
                referrer_id = int(row["referred_by"])
                if referrer_id == user_id:
                    return None
                ref_exists = conn.execute(
                    "SELECT user_id FROM users WHERE user_id = ?", (referrer_id,)
                ).fetchone()
                if not ref_exists:
                    return None
                already = conn.execute(
                    "SELECT referred_user_id FROM referrals WHERE referred_user_id = ?",
                    (user_id,),
                ).fetchone()
                if already:
                    conn.execute("UPDATE users SET referral_rewarded = 1 WHERE user_id = ?", (user_id,))
                    return None

                reward = max(
                    0,
                    int(self._get_setting_sync(conn, "referral_reward", str(DEFAULT_REFERRAL_REWARD)) or DEFAULT_REFERRAL_REWARD),
                )
                cur = conn.execute(
                    "UPDATE users SET referral_rewarded = 1 WHERE user_id = ? AND referral_rewarded = 0",
                    (user_id,),
                )
                if cur.rowcount == 0:
                    return None
                conn.execute(
                    """
                    INSERT INTO referrals (referred_user_id, referrer_id, reward_credits, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (user_id, referrer_id, reward, now),
                )
                conn.execute(
                    """
                    UPDATE users
                    SET credits = credits + ?,
                        earned_credits = earned_credits + ?,
                        referral_count = referral_count + 1
                    WHERE user_id = ?
                    """,
                    (reward, reward, referrer_id),
                )
                return (referrer_id, reward)

        return await asyncio.to_thread(_op)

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
        self, user_id: int, platform: str, quality: str, deduct_credit: bool = True
    ) -> int:
        """Record a completed download, deduct 1 credit atomically, and return remaining credits."""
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
                if deduct_credit:
                    conn.execute(
                        """
                        UPDATE users
                        SET credits = CASE WHEN credits > 0 THEN credits - 1 ELSE 0 END,
                            total_downloads = total_downloads + 1,
                            last_seen = ?
                        WHERE user_id = ?
                        """,
                        (now, user_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET total_downloads = total_downloads + 1,
                            last_seen = ?
                        WHERE user_id = ?
                        """,
                        (now, user_id),
                    )
                row = conn.execute("SELECT credits FROM users WHERE user_id = ?", (user_id,)).fetchone()
                return int(row["credits"]) if row else 0

        return await asyncio.to_thread(_op)

    async def list_recent_users(self, limit: int = 12) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT user_id, username, first_name, credits, total_downloads,
                           referral_count, is_blocked, last_seen
                    FROM users
                    ORDER BY last_seen DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def get_user_download_history(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        def _op() -> list[dict[str, Any]]:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT platform, quality, created_at
                    FROM downloads
                    WHERE user_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_op)

    async def get_broadcast_recipients(self) -> list[int]:
        def _op() -> list[int]:
            with self._connect() as conn:
                rows = conn.execute("SELECT user_id FROM users WHERE is_blocked = 0").fetchall()
                return [int(r["user_id"]) for r in rows]

        return await asyncio.to_thread(_op)

    async def get_admin_stats(self) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            today = self._today()
            from datetime import timedelta

            active_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
            with self._connect() as conn:
                total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                blocked_users = conn.execute("SELECT COUNT(*) FROM users WHERE is_blocked = 1").fetchone()[0]
                active_users = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE is_blocked = 0 AND last_seen >= ?",
                    (active_cutoff,),
                ).fetchone()[0]
                total_dl = conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0]
                today_dl = conn.execute(
                    "SELECT COALESCE(SUM(count), 0) FROM daily_usage WHERE day_utc = ?",
                    (today,),
                ).fetchone()[0]
                total_refs = conn.execute("SELECT COUNT(*) FROM referrals").fetchone()[0]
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
                    "active_users": int(active_users),
                    "blocked_users": int(blocked_users),
                    "total_downloads": int(total_dl),
                    "today_downloads": int(today_dl),
                    "total_referrals": int(total_refs),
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
        f"Credits left: <b>{remaining_quota}</b>"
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
# Telegram Handlers (Async) — Membership, Credits, Referrals, Admin & Media
# ---------------------------------------------------------------------------
# _parse_channel_input is defined above StatsDB so schema initialization can reuse it.


async def _get_bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    username = context.bot.username
    if not username:
        me = await context.bot.get_me()
        username = me.username or ""
    return username


async def _build_referral_link(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> str:
    username = await _get_bot_username(context)
    return f"https://t.me/{username}?start=ref_{user_id}" if username else ""


async def _notify_referrer(
    context: ContextTypes.DEFAULT_TYPE, referrer_id: int, reward: int, new_user_name: str
) -> None:
    if reward <= 0:
        return
    try:
        safe_name = html.escape(new_user_name or "A friend")
        await context.bot.send_message(
            chat_id=referrer_id,
            text=(
                f"🎉 <b>Successful Referral!</b>\n\n"
                f"<b>{safe_name}</b> joined using your referral link.\n"
                f"You earned <b>+{reward} download credit(s)</b>!\n\n"
                "Tap /dashboard to check your updated balance."
            ),
            parse_mode=ParseMode.HTML,
        )
    except TelegramError:
        pass


async def _check_channel_access(
    context: ContextTypes.DEFAULT_TYPE, user_id: int
) -> tuple[bool, str, str, Optional[str]]:
    """Return (allowed, channel, join_url, error_note)."""
    settings = await DB.get_all_settings()
    channel = settings["required_channel"]
    link = settings["required_channel_link"]
    if not channel:
        return True, "", "", None
    if not link and channel.startswith("@"):
        link = f"https://t.me/{channel.lstrip('@')}"
    if user_id in ADMIN_IDS:
        return True, channel, link, None

    try:
        member = await context.bot.get_chat_member(chat_id=channel, user_id=user_id)
        status = str(member.status)
        is_member = status in {"member", "administrator", "creator"} or (
            status == "restricted" and bool(getattr(member, "is_member", False))
        )
        return is_member, channel, link, None
    except TelegramError as exc:
        logger.warning("Channel membership check failed for channel=%s user=%s: %s", channel, user_id, exc)
        return False, channel, link, "verify_error"


async def _check_bot_is_channel_admin(
    context: ContextTypes.DEFAULT_TYPE, channel: str
) -> tuple[bool, str]:
    """Verify whether this bot is an administrator in the configured channel."""
    try:
        member = await context.bot.get_chat_member(chat_id=channel, user_id=context.bot.id)
        status = str(member.status)
        if status in {"administrator", "creator"}:
            return True, "✅ Bot is Admin in this channel."
        return False, f"⚠️ Bot status is '{status}' — promote it to Admin in the channel."
    except TelegramError as exc:
        return False, f"⚠️ Cannot check channel ({exc}) — verify channel username/ID and make the bot an Admin."


def _build_join_keyboard(join_url: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if join_url and (join_url.startswith("https://") or join_url.startswith("http://")):
        rows.append([InlineKeyboardButton("📢 Join Channel", url=join_url)])
    rows.append([InlineKeyboardButton("✅ I Joined — Verify", callback_data="verify_join")])
    return InlineKeyboardMarkup(rows)


async def _send_join_prompt(
    message_or_query: Any, channel: str, join_url: str, error_note: Optional[str] = None, edit: bool = False
) -> None:
    if error_note == "verify_error":
        text = (
            f"📢 <b>Channel verification required</b>\n\n"
            f"Please join <b>{html.escape(channel)}</b> first, then tap <b>Verify</b>.\n"
            f"<i>If you already joined, ask the bot admin to ensure the bot is an admin in the channel.</i>"
        )
    else:
        text = (
            f"📢 <b>Join Required to Continue</b>\n\n"
            f"To use this bot, please join <b>{html.escape(channel)}</b> first.\n"
            f"After joining, tap <b>✅ I Joined — Verify</b> below!"
        )
    kb = _build_join_keyboard(join_url)
    if edit:
        await _respond_callback(message_or_query, text, kb)
    else:
        await message_or_query.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def _ensure_user_allowed(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, edit_target: Any = None
) -> bool:
    """Block check + mandatory channel check + pending referral reward trigger."""
    user = update.effective_user
    if not user:
        return False
    if await DB.is_blocked(user.id):
        msg = "⛔ <b>Access Denied</b>\n\nYour account has been blocked from using this bot."
        if edit_target:
            await _respond_callback(edit_target, msg, InlineKeyboardMarkup([]))
        elif update.message:
            await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
        return False

    allowed, channel, join_url, err_note = await _check_channel_access(context, user.id)
    if not allowed:
        target = edit_target if edit_target else update.message
        if target:
            await _send_join_prompt(target, channel, join_url, err_note, edit=bool(edit_target))
        return False

    reward_info = await DB.award_pending_referral(user.id)
    if reward_info:
        await _notify_referrer(context, reward_info[0], reward_info[1], user.first_name or "A friend")
    return True


def _load_card_font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_welcome_card_png(
    downloads_left: str,
    total_downloads: int,
    total_referrals: int,
    earned_credits: int,
    brand_name: str = BOT_BRAND_NAME,
) -> Optional[bytes]:
    """Render a crisp, high-DPI Drop2link-style Telegram home dashboard card (PNG bytes)."""
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    try:
        W, H = 1600, 960
        img = Image.new("RGBA", (W, H), (225, 236, 255, 255))
        draw = ImageDraw.Draw(img, "RGBA")

        # Soft Telegram-friendly outer gradient backdrop
        for y in range(H):
            t = y / max(1, H - 1)
            r = int(218 + 20 * t)
            g = int(233 + 12 * t)
            b = int(255)
            draw.line([(0, y), (W, y)], fill=(r, g, b, 255))

        # Main rounded white card with subtle border
        pad = 28
        card_box = (pad, pad, W - pad, H - pad)
        draw.rounded_rectangle(
            (pad + 6, pad + 10, W - pad + 6, H - pad + 10),
            radius=58,
            fill=(70, 95, 190, 32),
        )
        draw.rounded_rectangle(
            card_box,
            radius=56,
            fill=(249, 251, 255, 255),
            outline=(192, 210, 250, 255),
            width=4,
        )

        # Clip mask for glossy top-left blue-to-purple wave banner
        hero = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        hd = ImageDraw.Draw(hero, "RGBA")
        wave_w, wave_h = 620, 415
        for x in range(wave_w):
            tx = x / max(1, wave_w - 1)
            r = int(24 + 122 * (tx ** 1.35))
            g = int(132 - 80 * tx)
            b = int(255 - 10 * tx)
            hd.line([(x, 0), (x, wave_h)], fill=(r, g, b, 255))
        # Carve smooth diagonal/organic bottom-right sweep
        hd.ellipse((120, 210, 740, 560), fill=(0, 0, 0, 0))
        hd.ellipse((460, -90, 820, 430), fill=(0, 0, 0, 0))
        # Soft pink-purple bottom ribbon wave
        hd.polygon([(0, 300), (140, 285), (340, 345), (560, 250), (0, 410)], fill=(158, 72, 248, 175))
        hd.ellipse((160, 255, 620, 420), fill=(0, 0, 0, 0))

        card_mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(card_mask).rounded_rectangle(card_box, radius=56, fill=255)
        img = Image.composite(Image.alpha_composite(img, hero), img, card_mask)
        draw = ImageDraw.Draw(img, "RGBA")

        # Cloud + download arrow logo + purple/pink orbital ring
        cx, cy = 285, 222
        # Soft cloud glow shadow
        draw.ellipse((cx - 175, cy - 115, cx + 175, cy + 125), fill=(255, 255, 255, 75))
        # Back orbital swoosh
        draw.arc((cx - 210, cy - 75, cx + 210, cy + 115), start=190, end=340, fill=(104, 152, 255, 235), width=20)
        # Puffy white cloud
        cloud_col = (248, 251, 255, 255)
        draw.ellipse((cx - 140, cy - 30, cx - 25, cy + 92), fill=cloud_col)
        draw.ellipse((cx + 25, cy - 30, cx + 140, cy + 92), fill=cloud_col)
        draw.ellipse((cx - 95, cy - 102, cx + 82, cy + 75), fill=cloud_col)
        draw.rounded_rectangle((cx - 105, cy + 10, cx + 105, cy + 92), radius=38, fill=cloud_col)
        # Arrow inside cloud
        arrow_col = (22, 92, 232, 255)
        draw.rounded_rectangle((cx - 22, cy - 52, cx + 22, cy + 20), radius=10, fill=arrow_col)
        draw.polygon([(cx - 56, cy + 8), (cx + 56, cy + 8), (cx, cy + 68)], fill=arrow_col)
        # Front orbital swoosh (purple -> pink gradient feel)
        draw.arc((cx - 215, cy - 82, cx + 215, cy + 112), start=22, end=168, fill=(154, 62, 245, 245), width=22)
        draw.arc((cx - 205, cy - 72, cx + 205, cy + 106), start=112, end=168, fill=(224, 92, 224, 240), width=16)

        # Sparkle 4-point stars
        def draw_star(sx: int, sy: int, sr: int, col: tuple[int, int, int, int]) -> None:
            pts = [
                (sx, sy - sr),
                (sx + sr // 3, sy - sr // 3),
                (sx + sr, sy),
                (sx + sr // 3, sy + sr // 3),
                (sx, sy + sr),
                (sx - sr // 3, sy + sr // 3),
                (sx - sr, sy),
                (sx - sr // 3, sy - sr // 3),
            ]
            draw.polygon(pts, fill=col)

        draw_star(138, 128, 22, (255, 255, 255, 240))
        draw_star(475, 118, 18, (48, 120, 246, 235))
        draw_star(445, 315, 26, (52, 114, 242, 235))
        draw_star(115, 305, 15, (255, 255, 255, 210))

        # Top-right Online status pill
        online_font = _load_card_font(30, bold=True)
        pill_x1, pill_y1, pill_x2, pill_y2 = 1300, 68, 1515, 134
        draw.rounded_rectangle(
            (pill_x1, pill_y1, pill_x2, pill_y2),
            radius=33,
            fill=(206, 246, 216, 255),
            outline=(152, 226, 174, 255),
            width=3,
        )
        draw.ellipse((pill_x1 + 26, pill_y1 + 20, pill_x1 + 52, pill_y1 + 46), fill=(26, 186, 86, 255))
        draw.text((pill_x1 + 66, pill_y1 + 15), "Online", fill=(20, 74, 42, 255), font=online_font)

        # Headline: "Welcome to" + gradient "Drop2link!"
        title_sm = _load_card_font(62, bold=True)
        title_lg = _load_card_font(104, bold=True)
        sub_font = _load_card_font(32, bold=True)
        draw.text((665, 122), "Welcome to", fill=(18, 26, 48, 255), font=title_sm)

        brand_label = f"{brand_name}!"
        bbox = draw.textbbox((0, 0), brand_label, font=title_lg)
        bw, bh = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
        txt_mask = Image.new("L", (bw + 20, bh + 30), 0)
        ImageDraw.Draw(txt_mask).text((4, 4), brand_label, fill=255, font=title_lg)
        grad = Image.new("RGBA", (bw + 20, bh + 30), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        for gx in range(bw + 20):
            tg = gx / max(1, bw + 19)
            gr = int(28 + 116 * tg)
            gg = int(106 - 58 * tg)
            gb = int(252 - 14 * tg)
            gd.line([(gx, 0), (gx, bh + 30)], fill=(gr, gg, gb, 255))
        img.paste(grad, (662, 188), txt_mask)
        draw = ImageDraw.Draw(img, "RGBA")

        # Subtitle pill
        draw.rounded_rectangle(
            (658, 314, 1485, 396),
            radius=41,
            fill=(230, 239, 255, 255),
            outline=(198, 214, 252, 255),
            width=3,
        )
        draw.text(
            (694, 336),
            "Download your favourite media quickly and easily",
            fill=(26, 36, 62, 255),
            font=sub_font,
        )

        # 2×2 Stat Card Grid
        num_font = _load_card_font(76, bold=True)
        lbl_font = _load_card_font(34, bold=True)

        cards = [
            (72, 442, 774, 626, (226, 240, 255, 255), (168, 206, 252, 255), "arrow", str(downloads_left), "Downloads Left"),
            (826, 442, 1528, 626, (226, 250, 236, 255), (156, 228, 186, 255), "check", str(total_downloads), "Total Downloads"),
            (72, 656, 774, 840, (240, 228, 255, 255), (206, 174, 250, 255), "users", str(total_referrals), "Total Referrals"),
            (826, 656, 1528, 840, (255, 240, 220, 255), (252, 204, 148, 255), "gift", str(earned_credits), "Earned Credits"),
        ]
        for x1, y1, x2, y2, fill_c, border_c, icon_type, val, label in cards:
            draw.rounded_rectangle((x1, y1, x2, y2), radius=38, fill=fill_c, outline=border_c, width=4)
            icx, icy = x1 + 104, (y1 + y2) // 2
            if icon_type == "arrow":
                draw.ellipse((icx - 62, icy - 62, icx + 62, icy + 62), fill=(18, 128, 252, 255))
                draw.rounded_rectangle((icx - 13, icy - 34, icx + 13, icy + 6), radius=6, fill=(255, 255, 255, 255))
                draw.polygon([(icx - 32, icy - 2), (icx + 32, icy - 2), (icx, icy + 36)], fill=(255, 255, 255, 255))
            elif icon_type == "check":
                draw.ellipse((icx - 62, icy - 62, icx + 62, icy + 62), fill=(24, 198, 92, 255))
                draw.line([(icx - 28, icy + 2), (icx - 8, icy + 24), (icx + 32, icy - 22)], fill=(255, 255, 255, 255), width=16, joint="curve")
            elif icon_type == "users":
                pc = (128, 42, 242, 255)
                # Left & right silhouettes
                draw.ellipse((icx - 56, icy - 28, icx - 20, icy + 8), fill=(154, 78, 248, 255))
                draw.pieslice((icx - 74, icy + 8, icx - 2, icy + 76), 180, 360, fill=(154, 78, 248, 255))
                draw.ellipse((icx + 20, icy - 28, icx + 56, icy + 8), fill=(154, 78, 248, 255))
                draw.pieslice((icx + 2, icy + 8, icx + 74, icy + 76), 180, 360, fill=(154, 78, 248, 255))
                # Center hero silhouette
                draw.ellipse((icx - 24, icy - 44, icx + 24, icy + 4), fill=pc)
                draw.pieslice((icx - 48, icy + 2, icx + 48, icy + 84), 180, 360, fill=pc)
            elif icon_type == "gift":
                oc = (255, 118, 0, 255)
                draw.rounded_rectangle((icx - 48, icy - 12, icx + 48, icy + 50), radius=10, fill=oc)
                draw.rounded_rectangle((icx - 56, icy - 30, icx + 56, icy - 6), radius=8, fill=(255, 138, 20, 255))
                draw.rectangle((icx - 9, icy - 30, icx + 9, icy + 50), fill=(255, 232, 200, 255))
                draw.arc((icx - 38, icy - 58, icx + 2, icy - 18), 0, 360, fill=oc, width=10)
                draw.arc((icx - 2, icy - 58, icx + 38, icy - 18), 0, 360, fill=oc, width=10)

            draw.text((x1 + 210, y1 + 26), val, fill=(16, 26, 52, 255), font=num_font)
            draw.text((x1 + 210, y1 + 114), label, fill=(44, 58, 90, 255), font=lbl_font)

        # Bottom footer pill matching "Fast • Simple • Reliable | Powered by Drop2link"
        fx1, fy1, fx2, fy2 = 72, 864, 1528, 916
        draw.rounded_rectangle(
            (fx1, fy1, fx2, fy2),
            radius=26,
            fill=(232, 224, 255, 255),
            outline=(206, 194, 248, 255),
            width=2,
        )
        foot_font = _load_card_font(27, bold=True)
        # Crown icon
        kx, ky = fx1 + 150, (fy1 + fy2) // 2
        draw.polygon(
            [(kx - 18, ky + 12), (kx - 20, ky - 8), (kx - 8, ky + 2), (kx, ky - 14), (kx + 8, ky + 2), (kx + 20, ky - 8), (kx + 18, ky + 12)],
            fill=(132, 56, 238, 255),
        )
        draw.text((fx1 + 195, fy1 + 10), "Fast  •  Simple  •  Reliable", fill=(32, 42, 72, 255), font=foot_font)
        draw.line([(830, fy1 + 10), (830, fy2 - 10)], fill=(158, 146, 214, 255), width=3)
        draw.text((878, fy1 + 10), "Powered by", fill=(32, 42, 72, 255), font=foot_font)
        draw.text((1058, fy1 + 10), brand_name, fill=(102, 46, 228, 255), font=foot_font)

        final = img.resize((800, 480), Image.Resampling.LANCZOS).convert("RGB")
        buf = BytesIO()
        final.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("Failed to render welcome card PNG: %s", exc)
        return None


def _build_home_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    """Drop2link Quick Actions inline keyboard matching the screenshot layout."""
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("📥  Download Media  ›", callback_data="dash:download")],
        [
            InlineKeyboardButton("👤 My Account", callback_data="dash:account"),
            InlineKeyboardButton("🎁 Refer & Earn", callback_data="dash:referral"),
        ],
        [
            InlineKeyboardButton("🕘 Download History", callback_data="dash:history"),
            InlineKeyboardButton("🎧 Help & Support", callback_data="dash:help"),
        ],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton("🛠 Admin Panel", callback_data="adm:menu")])
    return InlineKeyboardMarkup(rows)


def _build_dashboard_keyboard(ref_link: str, is_admin: bool = False) -> InlineKeyboardMarkup:
    from urllib.parse import quote

    rows: list[list[InlineKeyboardButton]] = []
    if ref_link:
        share_text = quote(f"Download YouTube, Instagram, TeraBox & more fast with {BOT_BRAND_NAME}!")
        share_url = f"https://t.me/share/url?url={quote(ref_link, safe='')}&text={share_text}"
        rows.append([InlineKeyboardButton("🚀 Share Referral Link", url=share_url)])
    rows.append(
        [
            InlineKeyboardButton("🎁 Refer & Earn", callback_data="dash:referral"),
            InlineKeyboardButton("🏠 Home Menu", callback_data="dash:home"),
        ]
    )
    if is_admin:
        rows.append([InlineKeyboardButton("🛠 Admin Panel", callback_data="adm:menu")])
    return InlineKeyboardMarkup(rows)


async def _send_home_card(
    target_message: Any,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    prefix_text: str = "",
) -> None:
    row = await DB.get_user(user_id)
    credits = int(row["credits"]) if row else 0
    total_dl = int(row["total_downloads"]) if row else 0
    ref_count = int(row["referral_count"]) if row else 0
    earned = int(row["earned_credits"]) if row else 0
    is_admin = user_id in ADMIN_IDS
    credit_str = "∞" if is_admin else str(credits)
    kb = _build_home_keyboard(is_admin=is_admin)

    caption = (
        (f"{prefix_text}\n\n" if prefix_text else "")
        + f"⚡ <b>Quick Actions</b> — <b>{html.escape(BOT_BRAND_NAME)}</b>\n"
        "Tap a button below or paste any public video/reel link to start downloading!"
    )

    png_bytes = await asyncio.to_thread(
        render_welcome_card_png,
        credit_str,
        total_dl,
        ref_count,
        earned,
        BOT_BRAND_NAME,
    )
    if png_bytes:
        await target_message.reply_photo(
            photo=png_bytes,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    # Fallback text card when Pillow is unavailable
    credit_label = "Unlimited (Admin)" if is_admin else f"<b>{credits}</b>"
    fallback_text = (
        (f"{prefix_text}\n\n" if prefix_text else "")
        + f"☁️ <b>Welcome to {html.escape(BOT_BRAND_NAME)}!</b>  🟢 <i>Online</i>\n"
        "<i>Download your favourite media quickly and easily ✨</i>\n\n"
        f"⬇️ Downloads Left: {credit_label}\n"
        f"✅ Total Downloads: <b>{total_dl}</b>\n"
        f"👥 Total Referrals: <b>{ref_count}</b>\n"
        f"🎁 Earned Credits: <b>{earned}</b>\n\n"
        "⚡ <b>Quick Actions</b> — Tap a button below or send any link!"
    )
    await target_message.reply_text(fallback_text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def _respond_callback(
    query: Any, text: str, kb: InlineKeyboardMarkup, *, prefer_text_message: bool = False
) -> None:
    """Safely update either a text message or a photo card's caption."""
    is_photo = bool(query.message and query.message.photo)
    if is_photo:
        if not prefer_text_message and len(text) <= 980:
            try:
                await query.edit_message_caption(caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
                return
            except BadRequest:
                pass
        if query.message:
            await query.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except BadRequest:
        pass


async def _render_dashboard(
    context: ContextTypes.DEFAULT_TYPE, user_id: int
) -> tuple[str, InlineKeyboardMarkup]:
    row = await DB.get_user(user_id)
    settings = await DB.get_all_settings()
    ref_link = await _build_referral_link(context, user_id)
    credits = int(row["credits"]) if row else 0
    total_dl = int(row["total_downloads"]) if row else 0
    ref_count = int(row["referral_count"]) if row else 0
    earned = int(row["earned_credits"]) if row else 0
    credit_label = "Unlimited (Admin)" if user_id in ADMIN_IDS else f"<b>{credits}</b>"
    uname = f"@{html.escape(row['username'])}" if row and row.get("username") else "—"
    name = html.escape((row.get("first_name") if row else None) or "User")

    text = (
        f"👤 <b>My Account — {html.escape(BOT_BRAND_NAME)}</b>\n\n"
        f"Name: <b>{name}</b> ({uname})\n"
        f"ID: <code>{user_id}</code>\n\n"
        f"⬇️ Downloads Left: {credit_label}\n"
        f"✅ Total Downloads: <b>{total_dl}</b>\n"
        f"👥 Total Referrals: <b>{ref_count}</b>\n"
        f"🎁 Earned Credits: <b>{earned}</b>\n"
        f"💎 Reward/Referral: <b>+{settings['referral_reward']} credit(s)</b>\n\n"
        f"🔗 <code>{html.escape(ref_link or 'Unavailable')}</code>"
    )
    return text, _build_dashboard_keyboard(ref_link, is_admin=user_id in ADMIN_IDS)


async def _render_download_guide() -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"📥 <b>Download Media — {html.escape(BOT_BRAND_NAME)}</b>\n\n"
        "Just <b>paste any public link</b> right into this chat!\n\n"
        "<b>Supported Platforms:</b>\n"
        "• YouTube, Shorts &amp; Music (Best–360p / MP3)\n"
        "• Instagram Reels, Posts &amp; Photo Carousels\n"
        "• TeraBox, TikTok, X (Twitter), Facebook, Reddit &amp; 1,000+ more\n\n"
        f"📦 Max file size: <b>{MAX_FILE_SIZE_MB:.0f} MB</b> (Telegram limit)\n"
        "<i>1 credit is deducted only after a successful download.</i>"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🎁 Earn Free Credits", callback_data="dash:referral")],
            [InlineKeyboardButton("🏠 Home Menu", callback_data="dash:home")],
        ]
    )
    return text, kb


async def _render_history_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    rows = await DB.get_user_download_history(user_id, limit=10)
    if not rows:
        body = "<i>No downloads yet. Paste any link to get started!</i>"
    else:
        lines = []
        for idx, item in enumerate(rows, start=1):
            plat = html.escape(str(item["platform"]))
            qual = html.escape(QUALITY_OPTIONS.get(str(item["quality"]), str(item["quality"])))
            ts = str(item["created_at"])[:16].replace("T", " ")
            lines.append(f"{idx}. <b>{plat}</b> ({qual}) • <code>{ts} UTC</code>")
        body = "\n".join(lines)

    text = f"🕘 <b>Download History (Last 10)</b>\n\n{body}"
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📥 Download Media", callback_data="dash:download")],
            [InlineKeyboardButton("🏠 Home Menu", callback_data="dash:home")],
        ]
    )
    return text, kb


async def _render_help_view(is_admin: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    support_line = (
        f"\n💬 Support: {html.escape(SUPPORT_USERNAME)}"
        if SUPPORT_USERNAME
        else "\n💬 Need help? Contact the bot admin."
    )
    text = (
        f"🎧 <b>Help &amp; Support — {html.escape(BOT_BRAND_NAME)}</b>\n\n"
        "1. Paste a public video/reel/post link\n"
        "2. Pick your preferred quality or MP3\n"
        "3. Wait for progress to hit 100% and enjoy!\n\n"
        "<b>Commands:</b>\n"
        "• /start — Home card &amp; quick actions\n"
        "• /dashboard — My account &amp; credits\n"
        "• /referral — Your referral link\n"
        "• /history — Recent downloads\n"
        "• /myid — Show your Telegram ID"
        + support_line
    )
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("🏠 Home Menu", callback_data="dash:home")],
    ]
    if SUPPORT_USERNAME.startswith("@"):
        rows.insert(0, [InlineKeyboardButton("💬 Contact Support", url=f"https://t.me/{SUPPORT_USERNAME.lstrip('@')}")])
    if is_admin:
        rows.append([InlineKeyboardButton("🛠 Admin Panel", callback_data="adm:menu")])
    return text, InlineKeyboardMarkup(rows)


async def _render_referral_view(
    context: ContextTypes.DEFAULT_TYPE, user_id: int
) -> tuple[str, InlineKeyboardMarkup]:
    row = await DB.get_user(user_id)
    settings = await DB.get_all_settings()
    ref_link = await _build_referral_link(context, user_id)
    ref_count = int(row["referral_count"]) if row else 0
    earned = int(row["earned_credits"]) if row else 0
    reward = settings["referral_reward"]

    from urllib.parse import quote

    share_text = quote(f"Download YouTube, Instagram, TeraBox & more easily with {BOT_BRAND_NAME}!")
    share_url = f"https://t.me/share/url?url={quote(ref_link, safe='')}&text={share_text}" if ref_link else ""
    text = (
        "🎁 <b>Refer &amp; Earn Free Download Credits!</b>\n\n"
        f"Invite friends with your unique link and earn <b>+{reward} download credit(s)</b> for every new user who joins!\n\n"
        f"👥 Total referrals: <b>{ref_count}</b>\n"
        f"💰 Earned credits: <b>{earned}</b>\n\n"
        f"🔗 <b>Your Link:</b>\n<code>{html.escape(ref_link or 'Unavailable')}</code>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if share_url:
        rows.append([InlineKeyboardButton("🚀 Share Link on Telegram", url=share_url)])
    rows.append([InlineKeyboardButton("🏠 Home Menu", callback_data="dash:home")])
    return text, InlineKeyboardMarkup(rows)


def _admin_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 Statistics", callback_data="adm:stats"),
                InlineKeyboardButton("📢 Channel", callback_data="adm:channel"),
            ],
            [
                InlineKeyboardButton("⚙️ Default Limit", callback_data="adm:limit"),
                InlineKeyboardButton("🎁 Ref Reward", callback_data="adm:reward"),
            ],
            [
                InlineKeyboardButton("👥 Users List", callback_data="adm:users"),
                InlineKeyboardButton("💳 Manage Credits", callback_data="adm:credits"),
            ],
            [
                InlineKeyboardButton("🚫 Block / Unblock", callback_data="adm:block"),
                InlineKeyboardButton("📣 Broadcast", callback_data="adm:broadcast"),
            ],
            [InlineKeyboardButton("✖ Close", callback_data="adm:close")],
        ]
    )


def _admin_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back / Cancel", callback_data="adm:menu")]])


async def _render_admin_home() -> tuple[str, InlineKeyboardMarkup]:
    stats = await DB.get_admin_stats()
    settings = await DB.get_all_settings()
    channel_display = html.escape(settings["required_channel"] or "Not set (OFF)")
    channel_note = " <i>(Admins bypass)</i>" if settings["required_channel"] else ""
    text = (
        "🛠 <b>Admin Control Panel</b>\n\n"
        f"👥 Users: <b>{stats['total_users']}</b> (Active 7d: <b>{stats['active_users']}</b> • Blocked: <b>{stats['blocked_users']}</b>)\n"
        f"📥 Downloads: <b>{stats['total_downloads']}</b> (Today: <b>{stats['today_downloads']}</b>)\n"
        f"🎁 Referrals: <b>{stats['total_referrals']}</b>\n\n"
        f"📢 Required Channel: <code>{channel_display}</code>{channel_note}\n"
        f"⚙️ Default Limit: <b>{settings['default_download_limit']}</b> credits\n"
        f"💎 Referral Reward: <b>+{settings['referral_reward']}</b> credits"
    )
    return text, _admin_menu_keyboard()


async def _render_admin_stats() -> tuple[str, InlineKeyboardMarkup]:
    stats = await DB.get_admin_stats()
    settings = await DB.get_all_settings()
    top_lines = (
        "\n".join(f"  • {html.escape(plat)}: <b>{cnt}</b>" for plat, cnt in stats["top_platforms"])
        or "  • No downloads yet"
    )
    text = (
        "📊 <b>Bot Statistics</b>\n\n"
        f"👥 Total users: <b>{stats['total_users']}</b>\n"
        f"🟢 Active users (7d): <b>{stats['active_users']}</b>\n"
        f"🚫 Blocked users: <b>{stats['blocked_users']}</b>\n"
        f"📥 Total downloads: <b>{stats['total_downloads']}</b>\n"
        f"📆 Downloads today (UTC): <b>{stats['today_downloads']}</b>\n"
        f"🎁 Successful referrals: <b>{stats['total_referrals']}</b>\n\n"
        f"<b>Current Settings:</b>\n"
        f"  • Channel: <code>{html.escape(settings['required_channel'] or 'OFF')}</code>\n"
        f"  • Default limit: <b>{settings['default_download_limit']}</b>\n"
        f"  • Referral reward: <b>+{settings['referral_reward']}</b>\n\n"
        f"<b>Top Platforms:</b>\n{top_lines}"
    )
    return text, InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔄 Refresh", callback_data="adm:stats")],
            [InlineKeyboardButton("⬅ Back to Admin", callback_data="adm:menu")],
        ]
    )


async def _render_user_info(target_id: int) -> str:
    row = await DB.get_user(target_id)
    if not row:
        return f"❓ User <code>{target_id}</code> not found in database."
    status = "🚫 Blocked" if row["is_blocked"] else "✅ Active"
    handle = f"@{html.escape(row['username'])}" if row.get("username") else "—"
    name = html.escape(row.get("first_name") or "User")
    return (
        f"👤 <b>User Details</b>\n\n"
        f"ID: <code>{row['user_id']}</code>\n"
        f"Name: <b>{name}</b> ({handle})\n"
        f"Status: <b>{status}</b>\n"
        f"🎟 Credits: <b>{row['credits']}</b>\n"
        f"📥 Total downloads: <b>{row['total_downloads']}</b>\n"
        f"👥 Referrals: <b>{row['referral_count']}</b> (Earned: <b>{row['earned_credits']}</b>)\n"
        f"Referred by: <code>{row['referred_by'] or 'None'}</code>\n"
        f"Last seen: <code>{str(row['last_seen'])[:19]}</code>\n\n"
        f"Quick commands:\n"
        f"<code>/addcredits {row['user_id']} 5</code>\n"
        f"<code>/setcredits {row['user_id']} 10</code>\n"
        f"<code>/{'unblock' if row['is_blocked'] else 'block'} {row['user_id']}</code>"
    )


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    user = update.effective_user
    if not user:
        return

    referrer_id: Optional[int] = None
    if context.args:
        arg = context.args[0].strip()
        if arg.startswith("ref_") and arg[4:].isdigit():
            referrer_id = int(arg[4:])

    await DB.register_user(user.id, user.username, user.first_name, referred_by=referrer_id)
    if await DB.is_blocked(user.id):
        await update.message.reply_text(
            "⛔ <b>Access Denied</b>\n\nYour account has been blocked from using this bot.",
            parse_mode=ParseMode.HTML,
        )
        return

    if not await _ensure_user_allowed(update, context):
        return

    await _send_home_card(update.message, context, user.id)


async def handle_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await DB.register_user(user.id, user.username, user.first_name)
    if not await _ensure_user_allowed(update, context):
        return
    text, kb = await _render_help_view(is_admin=user.id in ADMIN_IDS)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await DB.register_user(user.id, user.username, user.first_name)
    if not await _ensure_user_allowed(update, context):
        return
    text, kb = await _render_history_view(user.id)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await DB.register_user(user.id, user.username, user.first_name)
    if not await _ensure_user_allowed(update, context):
        return
    text, kb = await _render_dashboard(context, user.id)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_referral(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await DB.register_user(user.id, user.username, user.first_name)
    if not await _ensure_user_allowed(update, context):
        return
    text, kb = await _render_referral_view(context, user.id)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_quota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await handle_dashboard(update, context)


async def handle_myid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    await update.message.reply_text(
        f"🆔 Your Telegram User ID: <code>{user.id}</code>\n\n"
        f"Paste this number into <code>ADMIN_IDS</code> in Render → Environment to unlock /admin.",
        parse_mode=ParseMode.HTML,
    )


async def handle_cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.message:
        return
    ADMIN_INPUT_STATE.pop(user.id, None)
    PENDING_BROADCAST.pop(user.id, None)
    await update.message.reply_text("✖ Action cancelled.")


async def _require_admin_message(update: Update) -> bool:
    user = update.effective_user
    if not update.message:
        return False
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
        return False
    return True


async def handle_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    user = update.effective_user
    assert user is not None and update.message is not None
    ADMIN_INPUT_STATE.pop(user.id, None)
    text, kb = await _render_admin_home()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_setchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if not context.args:
        await update.message.reply_text(
            "Usage:\n<code>/setchannel @yourchannel</code>\n"
            "or for private channels:\n<code>/setchannel -1001234567890 https://t.me/+invite</code>\n"
            "Use /clearchannel to disable.",
            parse_mode=ParseMode.HTML,
        )
        return
    channel, invite = _parse_channel_input(" ".join(context.args))
    if not channel:
        await update.message.reply_text("⚠️ Invalid channel. Use `@username` or `-100...` with optional invite link.")
        return
    await DB.set_setting("required_channel", channel)
    await DB.set_setting("required_channel_link", invite)
    _, admin_status_msg = await _check_bot_is_channel_admin(context, channel)
    await update.message.reply_text(
        f"✅ Required channel set to <code>{html.escape(channel)}</code>.\n"
        f"{html.escape(admin_status_msg)}\n\n"
        "<i>Admins automatically bypass the join gate. Use /testjoin to preview what regular users see.</i>\n"
        "<i>Tip: Also set <code>REQUIRED_CHANNEL</code> in Render → Environment so it persists across redeploys.</i>",
        parse_mode=ParseMode.HTML,
    )


async def handle_testjoin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    settings = await DB.get_all_settings()
    channel = settings["required_channel"]
    link = settings["required_channel_link"]
    if not channel:
        await update.message.reply_text(
            "⚠️ No required channel is currently set.\n"
            "Use <code>/setchannel @yourchannel</code> (and set <code>REQUIRED_CHANNEL</code> in Render → Environment).",
            parse_mode=ParseMode.HTML,
        )
        return
    if not link and channel.startswith("@"):
        link = f"https://t.me/{channel.lstrip('@')}"
    _, admin_status_msg = await _check_bot_is_channel_admin(context, channel)
    await update.message.reply_text(
        f"🧪 <b>Join Prompt Preview</b>\n"
        f"Channel: <code>{html.escape(channel)}</code>\n"
        f"{html.escape(admin_status_msg)}\n"
        "<i>Below is the exact screen non-admin users see:</i>",
        parse_mode=ParseMode.HTML,
    )
    await _send_join_prompt(update.message, channel, link)


async def handle_clearchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    await DB.set_setting("required_channel", "")
    await DB.set_setting("required_channel_link", "")
    await update.message.reply_text("✅ Mandatory channel join disabled.")


async def handle_setlimit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/setlimit 5</code>", parse_mode=ParseMode.HTML)
        return
    limit = max(0, int(context.args[0]))
    await DB.set_setting("default_download_limit", str(limit))
    await update.message.reply_text(f"✅ Default starting download limit set to <b>{limit}</b>.", parse_mode=ParseMode.HTML)


async def handle_setreward_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/setreward 2</code>", parse_mode=ParseMode.HTML)
        return
    reward = max(0, int(context.args[0]))
    await DB.set_setting("referral_reward", str(reward))
    await update.message.reply_text(f"✅ Referral reward set to <b>+{reward}</b> credit(s).", parse_mode=ParseMode.HTML)


async def handle_user_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/user 123456789</code>", parse_mode=ParseMode.HTML)
        return
    await update.message.reply_text(await _render_user_info(int(context.args[0])), parse_mode=ParseMode.HTML)


async def handle_addcredits_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if len(context.args) != 2 or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/addcredits 123456789 5</code>", parse_mode=ParseMode.HTML)
        return
    try:
        delta = int(context.args[1])
    except ValueError:
        await update.message.reply_text("⚠️ Amount must be an integer (e.g. 5 or -2).")
        return
    target_id = int(context.args[0])
    new_bal = await DB.adjust_credits(target_id, delta)
    if new_bal is None:
        await update.message.reply_text(f"❓ User <code>{target_id}</code> not found.", parse_mode=ParseMode.HTML)
        return
    await update.message.reply_text(
        f"✅ Updated credits for <code>{target_id}</code> ({delta:+d}) → New balance: <b>{new_bal}</b>",
        parse_mode=ParseMode.HTML,
    )
    if delta > 0:
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text=f"🎉 Admin added <b>+{delta} download credit(s)</b> to your account! Balance: <b>{new_bal}</b>.",
                parse_mode=ParseMode.HTML,
            )
        except TelegramError:
            pass


async def handle_setcredits_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if len(context.args) != 2 or not context.args[0].isdigit() or not context.args[1].isdigit():
        await update.message.reply_text("Usage: <code>/setcredits 123456789 10</code>", parse_mode=ParseMode.HTML)
        return
    target_id = int(context.args[0])
    amount = int(context.args[1])
    new_bal = await DB.set_credits(target_id, amount)
    if new_bal is None:
        await update.message.reply_text(f"❓ User <code>{target_id}</code> not found.", parse_mode=ParseMode.HTML)
        return
    await update.message.reply_text(
        f"✅ Credits for <code>{target_id}</code> set to <b>{new_bal}</b>.",
        parse_mode=ParseMode.HTML,
    )


async def handle_block_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/block 123456789</code>", parse_mode=ParseMode.HTML)
        return
    target_id = int(context.args[0])
    if target_id in ADMIN_IDS:
        await update.message.reply_text("⚠️ Cannot block an admin user.")
        return
    ok = await DB.set_blocked(target_id, True)
    msg = (
        f"🚫 User <code>{target_id}</code> has been <b>blocked</b>."
        if ok
        else f"❓ User <code>{target_id}</code> not found."
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


async def handle_unblock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    assert update.message is not None
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: <code>/unblock 123456789</code>", parse_mode=ParseMode.HTML)
        return
    target_id = int(context.args[0])
    ok = await DB.set_blocked(target_id, False)
    msg = (
        f"✅ User <code>{target_id}</code> has been <b>unblocked</b>."
        if ok
        else f"❓ User <code>{target_id}</code> not found."
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


async def _prepare_broadcast_preview(update: Update, user_id: int) -> None:
    assert update.message is not None
    recipients = await DB.get_broadcast_recipients()
    PENDING_BROADCAST[user_id] = {
        "from_chat_id": update.message.chat_id,
        "message_id": update.message.message_id,
        "text": update.message.text_html if update.message.text else None,
        "is_media": bool(update.message.photo or update.message.video or update.message.document or update.message.animation),
        "count": len(recipients),
    }
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"🚀 Send to {len(recipients)} user(s)", callback_data="adm:bc_send"),
                InlineKeyboardButton("✖ Cancel", callback_data="adm:menu"),
            ]
        ]
    )
    await update.message.reply_text(
        f"📣 <b>Confirm Broadcast</b>\n\nReady to send this message to <b>{len(recipients)}</b> active user(s)?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def handle_broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin_message(update):
        return
    user = update.effective_user
    assert user is not None and update.message is not None
    raw = update.message.text or ""
    body = raw.partition(" ")[2].strip()
    if not body:
        ADMIN_INPUT_STATE[user.id] = "broadcast"
        await update.message.reply_text(
            "📣 <b>Broadcast Mode</b>\n\nSend the announcement message (text, photo, or video) now, or tap Cancel.",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return
    recipients = await DB.get_broadcast_recipients()
    PENDING_BROADCAST[user.id] = {
        "from_chat_id": update.message.chat_id,
        "message_id": update.message.message_id,
        "text": html.escape(body),
        "is_media": False,
        "count": len(recipients),
    }
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"🚀 Send to {len(recipients)} user(s)", callback_data="adm:bc_send"),
                InlineKeyboardButton("✖ Cancel", callback_data="adm:menu"),
            ]
        ]
    )
    await update.message.reply_text(
        f"📣 <b>Confirm Broadcast</b>\n\nPreview:\n{html.escape(body[:600])}\n\n"
        f"Send to <b>{len(recipients)}</b> active user(s)?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def handle_admin_media_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or user.id not in ADMIN_IDS or not update.message:
        return
    if ADMIN_INPUT_STATE.get(user.id) != "broadcast":
        return
    ADMIN_INPUT_STATE.pop(user.id, None)
    await _prepare_broadcast_preview(update, user.id)


async def _handle_admin_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE, state: str) -> None:
    user = update.effective_user
    assert user is not None and update.message is not None and update.message.text is not None
    raw = update.message.text.strip()

    if state == "broadcast":
        ADMIN_INPUT_STATE.pop(user.id, None)
        await _prepare_broadcast_preview(update, user.id)
        return

    ADMIN_INPUT_STATE.pop(user.id, None)

    if state == "set_channel":
        channel, invite = _parse_channel_input(raw)
        if not channel:
            await update.message.reply_text(
                "⚠️ Invalid channel. Send <code>@username</code> or <code>-1001234567890 https://t.me/+invite</code>.",
                parse_mode=ParseMode.HTML,
                reply_markup=_admin_cancel_keyboard(),
            )
            return
        await DB.set_setting("required_channel", channel)
        await DB.set_setting("required_channel_link", invite)
        _, admin_status_msg = await _check_bot_is_channel_admin(context, channel)
        await update.message.reply_text(
            f"✅ Required channel set to <code>{html.escape(channel)}</code>.\n"
            f"{html.escape(admin_status_msg)}\n\n"
            "<i>Admins bypass the join gate. Use /testjoin to preview it.</i>\n"
            "<i>Tip: Also set <code>REQUIRED_CHANNEL</code> in Render → Environment so it persists across redeploys.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_menu_keyboard(),
        )
    elif state == "set_limit":
        if not raw.isdigit():
            await update.message.reply_text("⚠️ Send a valid non-negative number (e.g. <code>5</code>).", parse_mode=ParseMode.HTML, reply_markup=_admin_menu_keyboard())
            return
        val = max(0, int(raw))
        await DB.set_setting("default_download_limit", str(val))
        await update.message.reply_text(
            f"✅ Default download limit updated to <b>{val}</b> credits.",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_menu_keyboard(),
        )
    elif state == "set_reward":
        if not raw.isdigit():
            await update.message.reply_text("⚠️ Send a valid non-negative number (e.g. <code>2</code>).", parse_mode=ParseMode.HTML, reply_markup=_admin_menu_keyboard())
            return
        val = max(0, int(raw))
        await DB.set_setting("referral_reward", str(val))
        await update.message.reply_text(
            f"✅ Referral reward updated to <b>+{val}</b> credit(s).",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_menu_keyboard(),
        )
    elif state == "credits":
        parts = raw.split()
        if len(parts) != 2 or not parts[0].isdigit():
            await update.message.reply_text(
                "⚠️ Send: <code>USER_ID AMOUNT</code> (e.g. <code>123456789 5</code> or <code>123456789 -2</code>).",
                parse_mode=ParseMode.HTML,
                reply_markup=_admin_menu_keyboard(),
            )
            return
        try:
            delta = int(parts[1])
        except ValueError:
            await update.message.reply_text("⚠️ Amount must be an integer.", reply_markup=_admin_menu_keyboard())
            return
        tid = int(parts[0])
        bal = await DB.adjust_credits(tid, delta)
        if bal is None:
            await update.message.reply_text(f"❓ User <code>{tid}</code> not found.", parse_mode=ParseMode.HTML, reply_markup=_admin_menu_keyboard())
            return
        await update.message.reply_text(
            f"✅ Credits for <code>{tid}</code> updated ({delta:+d}) → Balance: <b>{bal}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_menu_keyboard(),
        )
        if delta > 0:
            try:
                await context.bot.send_message(
                    chat_id=tid,
                    text=f"🎉 You received <b>+{delta} download credit(s)</b>! Balance: <b>{bal}</b>.",
                    parse_mode=ParseMode.HTML,
                )
            except TelegramError:
                pass
    elif state == "block_toggle":
        if not raw.isdigit():
            await update.message.reply_text("⚠️ Send a valid numeric Telegram User ID.", reply_markup=_admin_menu_keyboard())
            return
        tid = int(raw)
        if tid in ADMIN_IDS:
            await update.message.reply_text("⚠️ Cannot block an admin user.", reply_markup=_admin_menu_keyboard())
            return
        row = await DB.get_user(tid)
        if not row:
            await update.message.reply_text(f"❓ User <code>{tid}</code> not found.", parse_mode=ParseMode.HTML, reply_markup=_admin_menu_keyboard())
            return
        new_state = not bool(row["is_blocked"])
        await DB.set_blocked(tid, new_state)
        label = "🚫 <b>blocked</b>" if new_state else "✅ <b>unblocked</b>"
        await update.message.reply_text(
            f"User <code>{tid}</code> is now {label}.",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_menu_keyboard(),
        )


async def _handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    query = update.callback_query
    assert query is not None
    user = query.from_user
    if user.id not in ADMIN_IDS:
        await query.answer("Admin only.", show_alert=True)
        return

    if action == "adm:close":
        ADMIN_INPUT_STATE.pop(user.id, None)
        PENDING_BROADCAST.pop(user.id, None)
        await query.delete_message()
        return

    if action == "adm:menu":
        ADMIN_INPUT_STATE.pop(user.id, None)
        PENDING_BROADCAST.pop(user.id, None)
        text, kb = await _render_admin_home()
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if action == "adm:stats":
        text, kb = await _render_admin_stats()
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if action == "adm:channel":
        settings = await DB.get_all_settings()
        ch = settings["required_channel"]
        ch_display = ch or "Not set (OFF)"
        rows = [
            [InlineKeyboardButton("✏️ Set / Change Channel", callback_data="adm:set_channel")],
        ]
        status_block = ""
        if ch:
            _, admin_status_msg = await _check_bot_is_channel_admin(context, ch)
            status_block = (
                f"\nStatus: {html.escape(admin_status_msg)}\n"
                "<i>Note: Admins bypass this gate. Tap Preview below to see the user view.</i>\n"
            )
            rows.append([InlineKeyboardButton("🧪 Preview Join Prompt", callback_data="adm:test_join")])
            rows.append([InlineKeyboardButton("🗑 Disable Channel Gate", callback_data="adm:clear_channel")])
        rows.append([InlineKeyboardButton("⬅ Back", callback_data="adm:menu")])
        await query.edit_message_text(
            f"📢 <b>Channel Join Settings</b>\n\n"
            f"Current channel: <code>{html.escape(ch_display)}</code>\n"
            f"{status_block}\n"
            "<i>Tip: Set <code>REQUIRED_CHANNEL</code> in Render → Environment so this setting survives redeploys.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if action == "adm:test_join":
        settings = await DB.get_all_settings()
        ch = settings["required_channel"]
        link = settings["required_channel_link"]
        if not ch:
            await query.answer("No required channel is set yet.", show_alert=True)
            return
        if not link and ch.startswith("@"):
            link = f"https://t.me/{ch.lstrip('@')}"
        if query.message:
            await _send_join_prompt(query.message, ch, link)
        return

    if action == "adm:set_channel":
        ADMIN_INPUT_STATE[user.id] = "set_channel"
        await query.edit_message_text(
            "📢 <b>Set Required Channel</b>\n\n"
            "Send <code>@channelusername</code>\n"
            "or for a private channel:\n<code>-1001234567890 https://t.me/+invite</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return

    if action == "adm:clear_channel":
        await DB.set_setting("required_channel", "")
        await DB.set_setting("required_channel_link", "")
        text, kb = await _render_admin_home()
        await query.edit_message_text(
            "✅ Required channel disabled.\n\n" + text,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "adm:limit":
        ADMIN_INPUT_STATE[user.id] = "set_limit"
        cur = await DB.get_setting("default_download_limit", str(DAILY_LIMIT))
        await query.edit_message_text(
            f"⚙️ <b>Set Default Download Limit</b>\n\n"
            f"Current default for new users: <b>{html.escape(cur)}</b> credits\n\n"
            "Send a new number (e.g. <code>5</code> or <code>10</code>).",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return

    if action == "adm:reward":
        ADMIN_INPUT_STATE[user.id] = "set_reward"
        cur = await DB.get_setting("referral_reward", str(DEFAULT_REFERRAL_REWARD))
        await query.edit_message_text(
            f"🎁 <b>Set Referral Reward</b>\n\n"
            f"Current reward: <b>+{html.escape(cur)}</b> credit(s)\n\n"
            "Send a new number (e.g. <code>2</code> or <code>5</code>).",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return

    if action == "adm:users":
        users = await DB.list_recent_users(12)
        if not users:
            body = "No users registered yet."
        else:
            lines = []
            for u in users:
                st = "🚫" if u["is_blocked"] else "🟢"
                uname = f"@{u['username']}" if u["username"] else (u["first_name"] or "User")
                lines.append(
                    f"{st} <code>{u['user_id']}</code> {html.escape(str(uname)[:18])} • "
                    f"🎟{u['credits']} • 📥{u['total_downloads']} • 👥{u['referral_count']}"
                )
            body = "\n".join(lines)
        await query.edit_message_text(
            f"👥 <b>Recent Users</b>\n\n{body}\n\n"
            "<i>Use <code>/user ID</code>, <code>/addcredits ID N</code>, <code>/block ID</code>, or <code>/unblock ID</code>.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Manage Credits", callback_data="adm:credits")],
                    [InlineKeyboardButton("🚫 Block / Unblock", callback_data="adm:block")],
                    [InlineKeyboardButton("⬅ Back", callback_data="adm:menu")],
                ]
            ),
        )
        return

    if action == "adm:credits":
        ADMIN_INPUT_STATE[user.id] = "credits"
        await query.edit_message_text(
            "💳 <b>Add / Deduct User Credits</b>\n\n"
            "Send: <code>USER_ID AMOUNT</code>\n"
            "Example: <code>123456789 5</code> (add 5)\n"
            "Example: <code>123456789 -2</code> (deduct 2)",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return

    if action == "adm:block":
        ADMIN_INPUT_STATE[user.id] = "block_toggle"
        await query.edit_message_text(
            "🚫 <b>Block / Unblock User</b>\n\n"
            "Send the user's numeric Telegram ID to toggle their blocked status.",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return

    if action == "adm:broadcast":
        ADMIN_INPUT_STATE[user.id] = "broadcast"
        await query.edit_message_text(
            "📣 <b>Broadcast Announcement</b>\n\n"
            "Send the text, photo, or video you want to deliver to all active (unblocked) users.",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_cancel_keyboard(),
        )
        return

    if action == "adm:bc_send":
        payload = PENDING_BROADCAST.pop(user.id, None)
        if not payload:
            await query.edit_message_text("⌛ Broadcast expired. Start again from /admin.")
            return
        recipients = await DB.get_broadcast_recipients()
        await query.edit_message_text(
            f"📤 <b>Broadcasting to {len(recipients)} user(s)...</b>",
            parse_mode=ParseMode.HTML,
        )
        sent = 0
        failed = 0
        for uid in recipients:
            try:
                if payload.get("is_media"):
                    await context.bot.copy_message(
                        chat_id=uid,
                        from_chat_id=payload["from_chat_id"],
                        message_id=payload["message_id"],
                    )
                else:
                    await context.bot.send_message(
                        chat_id=uid,
                        text=payload["text"] or "",
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
                sent += 1
            except RetryAfter as exc:
                await asyncio.sleep(float(exc.retry_after) + 0.5)
                try:
                    if payload.get("is_media"):
                        await context.bot.copy_message(
                            chat_id=uid,
                            from_chat_id=payload["from_chat_id"],
                            message_id=payload["message_id"],
                        )
                    else:
                        await context.bot.send_message(
                            chat_id=uid,
                            text=payload["text"] or "",
                            parse_mode=ParseMode.HTML,
                            disable_web_page_preview=True,
                        )
                    sent += 1
                except TelegramError:
                    failed += 1
            except TelegramError:
                failed += 1
            await asyncio.sleep(0.05)

        await query.edit_message_text(
            f"✅ <b>Broadcast Complete!</b>\n\n"
            f"Sent: <b>{sent}</b>\n"
            f"Failed / Unavailable: <b>{failed}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅ Back to Admin", callback_data="adm:menu")]]),
        )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not message.text or not user:
        return

    # Intercept active admin panel text inputs cleanly without disturbing normal users
    if user.id in ADMIN_IDS and user.id in ADMIN_INPUT_STATE:
        await _handle_admin_text_input(update, context, ADMIN_INPUT_STATE[user.id])
        return

    await DB.register_user(user.id, user.username, user.first_name)
    if not await _ensure_user_allowed(update, context):
        return

    match = URL_PATTERN.search(message.text)
    if not match:
        await message.reply_text(
            "🔗 Send a valid <b>http/https</b> link from YouTube, Instagram, TeraBox, TikTok, X, Facebook, or Reddit.",
            parse_mode=ParseMode.HTML,
        )
        return

    url = match.group(0).rstrip(".,);")

    if not is_safe_public_url(url):
        await message.reply_text("⚠️ That URL points to an unsupported or private address.")
        return

    credits = await DB.get_credits(user.id)
    if user.id not in ADMIN_IDS and credits <= 0:
        ref_link = await _build_referral_link(context, user.id)
        text, kb = (
            "🎟 <b>No Download Credits Left</b>\n\n"
            "Invite friends with your referral link to earn free download credits!",
            _build_dashboard_keyboard(ref_link, is_admin=False),
        )
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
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
    data = query.data
    user = query.from_user

    if data == "verify_join":
        await query.answer()
        await DB.register_user(user.id, user.username, user.first_name)
        if await DB.is_blocked(user.id):
            await query.edit_message_text("⛔ Your account has been blocked from using this bot.")
            return
        allowed, channel, join_url, err_note = await _check_channel_access(context, user.id)
        if not allowed:
            await _send_join_prompt(query, channel, join_url, err_note, edit=True)
            return
        reward_info = await DB.award_pending_referral(user.id)
        if reward_info:
            await _notify_referrer(context, reward_info[0], reward_info[1], user.first_name or "A friend")
        if query.message:
            await _send_home_card(query.message, context, user.id, prefix_text="✅ <b>Membership Verified!</b>")
        return

    if data.startswith("dash:"):
        await query.answer()
        await DB.register_user(user.id, user.username, user.first_name)
        if not await _ensure_user_allowed(update, context, edit_target=query):
            return
        if data == "dash:home":
            if query.message:
                await _send_home_card(query.message, context, user.id)
            return
        if data == "dash:download":
            text, kb = await _render_download_guide()
        elif data == "dash:history":
            text, kb = await _render_history_view(user.id)
        elif data == "dash:help":
            text, kb = await _render_help_view(is_admin=user.id in ADMIN_IDS)
        elif data == "dash:referral":
            text, kb = await _render_referral_view(context, user.id)
        else:
            text, kb = await _render_dashboard(context, user.id)
        await _respond_callback(query, text, kb)
        return

    if data.startswith("adm:"):
        await query.answer()
        if query.message and query.message.photo:
            if user.id not in ADMIN_IDS:
                await query.answer("Admin only.", show_alert=True)
                return
            text, kb = await _render_admin_home()
            await query.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        await _handle_admin_callback(update, context, data)
        return

    await query.answer()
    parts = data.split(":")
    action = parts[0]
    if len(parts) < 2:
        return
    token = parts[1]

    req = PENDING_REQUESTS.get(token)
    if not req:
        await query.edit_message_text("⌛ This request expired. Please send the link again.")
        return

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

    if not await _ensure_user_allowed(update, context, edit_target=query):
        return

    if user.id in ACTIVE_USERS:
        await query.answer("Please wait for your current download to finish.", show_alert=True)
        return

    credits = await DB.get_credits(user.id)
    if user.id not in ADMIN_IDS and credits <= 0:
        PENDING_REQUESTS.pop(token, None)
        ref_link = await _build_referral_link(context, user.id)
        await query.edit_message_text(
            "🎟 <b>No Download Credits Left</b>\n\n"
            "Invite friends with your referral link to earn free download credits!",
            parse_mode=ParseMode.HTML,
            reply_markup=_build_dashboard_keyboard(ref_link, is_admin=False),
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
            is_admin_user = user.id in ADMIN_IDS
            remaining_after = credits if is_admin_user else max(0, credits - 1)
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

            new_credits = await DB.record_download(
                user.id, req.platform, quality, deduct_credit=not is_admin_user
            )
            credit_note = "Unlimited (Admin)" if is_admin_user else f"{new_credits} credits left"
            done_text = f"✅ <b>Sent!</b> • <i>{credit_note}</i>" + (f"\n<i>{html.escape(note)}</i>" if note else "")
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

    async def _post_init(application: Application) -> None:
        from telegram import BotCommand

        try:
            await application.bot.set_my_commands(
                [
                    BotCommand("start", "Open Drop2link home menu"),
                    BotCommand("dashboard", "My account & credits"),
                    BotCommand("referral", "Refer & earn free credits"),
                    BotCommand("history", "Recent download history"),
                    BotCommand("help", "Help & support"),
                    BotCommand("myid", "Show your Telegram ID"),
                    BotCommand("admin", "Admin control panel"),
                ]
            )
        except TelegramError as exc:
            logger.warning("Could not set bot commands menu: %s", exc)

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .post_init(_post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", handle_start))
    app.add_handler(CommandHandler("help", handle_help))
    app.add_handler(CommandHandler("history", handle_history))
    app.add_handler(CommandHandler("dashboard", handle_dashboard))
    app.add_handler(CommandHandler("referral", handle_referral))
    app.add_handler(CommandHandler("quota", handle_quota))
    app.add_handler(CommandHandler("myid", handle_myid))
    app.add_handler(CommandHandler("cancel", handle_cancel_cmd))
    app.add_handler(CommandHandler("admin", handle_admin))
    app.add_handler(CommandHandler("setchannel", handle_setchannel_cmd))
    app.add_handler(CommandHandler("clearchannel", handle_clearchannel_cmd))
    app.add_handler(CommandHandler("testjoin", handle_testjoin_cmd))
    app.add_handler(CommandHandler("setlimit", handle_setlimit_cmd))
    app.add_handler(CommandHandler("setreward", handle_setreward_cmd))
    app.add_handler(CommandHandler("user", handle_user_cmd))
    app.add_handler(CommandHandler("addcredits", handle_addcredits_cmd))
    app.add_handler(CommandHandler("setcredits", handle_setcredits_cmd))
    app.add_handler(CommandHandler("block", handle_block_cmd))
    app.add_handler(CommandHandler("unblock", handle_unblock_cmd))
    app.add_handler(CommandHandler("broadcast", handle_broadcast_cmd))
    app.add_handler(CallbackQueryHandler(handle_quality_callback))
    app.add_handler(
        MessageHandler(
            (filters.PHOTO | filters.VIDEO | filters.Document.ALL | filters.ANIMATION) & ~filters.COMMAND,
            handle_admin_media_input,
        )
    )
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
