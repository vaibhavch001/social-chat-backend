"""CC Checker X — Consolidated single-file application."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import math
import os
import random
import re
import sqlite3
import sys
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
import aiosqlite
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)
from dotenv import load_dotenv

logger = logging.getLogger("cc_checker_x")


async def _safe_edit(
    callback: CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup,
    disable_web_page_preview: bool = False,
) -> None:
    try:
        if callback.message:
            await callback.message.edit_text(
                text,
                reply_markup=reply_markup,
                parse_mode="HTML",
                disable_web_page_preview=disable_web_page_preview,
            )
    except TelegramBadRequest:
        pass


# ==========================================================================
# Config
# ==========================================================================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_id: int
    db_path: Path
    backup_dir: Path
    log_dir: Path
    log_level: str
    gen_api_url: str
    gen_api_key: str
    payment_enabled: bool = False
    payment_provider: str = "stripe_test"
    payment_api_base_url: str = "https://api.stripe.com/v1"
    payment_api_key: str = ""
    payment_webhook_secret: str = ""
    payment_timeout_sec: float = 10.0
    payment_success_url: str = "https://t.me"
    payment_cancel_url: str = "https://t.me"


def _resolve_path(raw: str, default: str) -> Path:
    val = (raw or default).strip()
    p = Path(val)
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    raw_owner = os.getenv("OWNER_ID", "0").strip()
    try:
        owner_id = int(raw_owner)
    except ValueError:
        owner_id = 0

    db_path = _resolve_path(os.getenv("DB_PATH", ""), "data/cc_checker_x.db")
    backup_dir = _resolve_path(os.getenv("BACKUP_DIR", ""), "backups")
    log_dir = _resolve_path(os.getenv("LOG_DIR", ""), "logs")
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"
    gen_api_url = os.getenv("GEN_API_URL", "").strip()
    gen_api_key = os.getenv("GEN_API_KEY", "").strip()

    payment_enabled = os.getenv("PAYMENT_ENABLED", "false").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    payment_provider = os.getenv("PAYMENT_PROVIDER", "stripe_test").strip() or "stripe_test"
    payment_api_base_url = (
        os.getenv("PAYMENT_API_BASE_URL", "https://api.stripe.com/v1").strip().rstrip("/")
        or "https://api.stripe.com/v1"
    )
    payment_api_key = os.getenv("PAYMENT_API_KEY", "").strip()
    payment_webhook_secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "").strip()
    try:
        payment_timeout_sec = max(2.0, min(60.0, float(os.getenv("PAYMENT_TIMEOUT_SEC", "10.0").strip())))
    except ValueError:
        payment_timeout_sec = 10.0
    payment_success_url = os.getenv("PAYMENT_SUCCESS_URL", "https://t.me").strip() or "https://t.me"
    payment_cancel_url = os.getenv("PAYMENT_CANCEL_URL", "https://t.me").strip() or "https://t.me"

    db_path.parent.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    return Config(
        bot_token=token,
        owner_id=owner_id,
        db_path=db_path,
        backup_dir=backup_dir,
        log_dir=log_dir,
        log_level=log_level,
        gen_api_url=gen_api_url,
        gen_api_key=gen_api_key,
        payment_enabled=payment_enabled,
        payment_provider=payment_provider,
        payment_api_base_url=payment_api_base_url,
        payment_api_key=payment_api_key,
        payment_webhook_secret=payment_webhook_secret,
        payment_timeout_sec=payment_timeout_sec,
        payment_success_url=payment_success_url,
        payment_cancel_url=payment_cancel_url,
    )


DEFAULT_SETTINGS: dict[str, str] = {
    "signup_bonus": "25",
    "daily_bonus_amount": "25",
    "daily_bonus_enabled": "1",
    "referral_reward": "10",
    "single_check_cost": "1",
    "bulk_check_cost_per_item": "1",
    "bulk_max_batch": "20",
    "vip_daily_bonus_amount": "50",
    "vip_check_discount_pct": "50",
    "vip_max_bulk_batch": "50",
    "leaderboard_metric": "balance",
    "maintenance_mode": "0",
    "support_contact": "@dcrmf",
    "backup_interval_hours": "6",
    "backup_retention_count": "10",
    "gen_enabled": "1",
    "gen_daily_bonus_amount": "10",
    "gen_daily_bonus_enabled": "1",
    "gen_referral_reward": "5",
    "gen_operation_cost": "1",
    "gen_max_batch": "10",
    "gen_vip_discount_pct": "50",
    "gen_vip_access_only": "0",
    "gen_api_url": "",
    "gen_api_key": "",
}

ADMIN_PERMISSIONS: dict[str, str] = {
    "view_stats": "📊 View Statistics",
    "search_users": "🔍 Search Users",
    "manage_credits": "💰 Manage Credits",
    "manage_gen": "✨ Manage CC Gen",
    "manage_vip": "👑 Manage VIP",
    "ban_users": "🚫 Ban/Unban Users",
    "broadcast": "📢 Broadcast",
    "manage_codes": "🎟 Manage Redeem Codes",
    "manage_settings": "⚙️ Manage Settings",
    "manage_admins": "🛡 Manage Admins",
}


# ==========================================================================
# Utils: Helpers
# ==========================================================================

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%d %H:%M:%S")


def parse_iso(dt_str: str | None) -> datetime | None:
    if not dt_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def display_name(user_row: dict) -> str:
    if user_row.get("username"):
        return f"@{user_row['username']}"
    if user_row.get("first_name"):
        return str(user_row["first_name"])
    return f"User {user_row.get('telegram_id', '')}"


# ==========================================================================
# Utils: Security
# ==========================================================================

def esc(text: object) -> str:
    """Safely escape any user-provided string for Telegram HTML parse_mode."""
    if text is None:
        return ""
    return html.escape(str(text), quote=False)


def parse_positive_int(raw: str, *, min_val: int = 1, max_val: int = 1_000_000_000) -> int | None:
    """Parse an integer within bounds, returning None if invalid."""
    raw = (raw or "").strip()
    if not re.fullmatch(r"-?\d+", raw):
        return None
    try:
        val = int(raw)
    except ValueError:
        return None
    if val < min_val or val > max_val:
        return None
    return val


def parse_telegram_id(raw: str) -> int | None:
    """Validate numeric Telegram user ID (positive integer)."""
    return parse_positive_int(raw, min_val=1, max_val=9_999_999_999_999)


def sanitize_code(raw: str) -> str | None:
    """Validate and normalize a redeem code (alphanumeric, dash, underscore, 3-32 chars)."""
    code = (raw or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{3,32}", code):
        return None
    return code


class SlidingWindowRateLimiter:
    """Simple in-memory per-user sliding-window rate limiter for anti-spam."""

    def __init__(self, max_events: int = 12, window_seconds: float = 10.0) -> None:
        self.max_events = max_events
        self.window_seconds = window_seconds
        self._events: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, user_id: int) -> bool:
        now = time.monotonic()
        q = self._events[user_id]
        cutoff = now - self.window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.max_events:
            return False
        q.append(now)
        return True


# ==========================================================================
# Utils: Logging
# ==========================================================================

class TokenRedactingFilter(logging.Filter):
    """Redacts Telegram bot tokens and payment secrets from log records."""

    _TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b")
    _PAYMENT_SECRET_RE = re.compile(r"\b(?:sk|rk|pk|whsec)_(?:test|live)_[A-Za-z0-9]{10,}\b")

    def __init__(self, bot_token: str = "", extra_secrets: list[str] | None = None) -> None:
        super().__init__()
        self._bot_token = bot_token
        self._extra_secrets = [s for s in (extra_secrets or []) if s]

    def _redact(self, text: str) -> str:
        if self._bot_token and self._bot_token in text:
            text = text.replace(self._bot_token, "[REDACTED_TOKEN]")
        for secret in self._extra_secrets:
            if secret in text:
                text = text.replace(secret, "[REDACTED_SECRET]")
        text = self._TOKEN_RE.sub("[REDACTED_TOKEN]", text)
        return self._PAYMENT_SECRET_RE.sub("[REDACTED_SECRET]", text)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._redact(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    self._redact(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: self._redact(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def setup_logging(
    log_dir: Path,
    log_level: str = "INFO",
    bot_token: str = "",
    extra_secrets: list[str] | None = None,
) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "bot.log"

    level = getattr(logging, log_level.upper(), logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    redactor = TokenRedactingFilter(bot_token=bot_token, extra_secrets=extra_secrets)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redactor)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(redactor)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(console_handler)

    # Reduce noisy HTTP logs from aiogram/aiohttp
    logging.getLogger("aiogram.event").setLevel(logging.INFO)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


# ==========================================================================
# Database
# ==========================================================================

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT NOT NULL,
    balance INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    is_vip INTEGER NOT NULL DEFAULT 0,
    vip_expires_at TEXT,
    vip_is_permanent INTEGER NOT NULL DEFAULT 0,
    referral_count INTEGER NOT NULL DEFAULT 0,
    referred_by INTEGER,
    last_daily_bonus_at TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    gen_balance INTEGER NOT NULL DEFAULT 0 CHECK (gen_balance >= 0),
    gen_last_daily_bonus_at TEXT,
    gen_referral_count INTEGER NOT NULL DEFAULT 0,
    gen_total_earned INTEGER NOT NULL DEFAULT 0,
    gen_total_spent INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    tx_type TEXT NOT NULL,
    description TEXT NOT NULL,
    ref_key TEXT UNIQUE,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS referrals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    referrer_id INTEGER NOT NULL,
    referred_id INTEGER NOT NULL UNIQUE,
    reward_amount INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (referrer_id) REFERENCES users(telegram_id) ON DELETE CASCADE,
    FOREIGN KEY (referred_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS vip_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    duration_days INTEGER,
    expires_at TEXT,
    granted_by INTEGER,
    note TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS redeem_codes (
    code TEXT PRIMARY KEY,
    reward_amount INTEGER NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 1,
    per_user_limit INTEGER NOT NULL DEFAULT 1,
    used_count INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS redeem_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    reward_amount INTEGER NOT NULL,
    redeemed_at TEXT NOT NULL,
    FOREIGN KEY (code) REFERENCES redeem_codes(code) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS banned_users (
    user_id INTEGER PRIMARY KEY,
    reason TEXT,
    banned_by INTEGER NOT NULL,
    banned_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY,
    added_by INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_permissions (
    user_id INTEGER NOT NULL,
    permission TEXT NOT NULL,
    PRIMARY KEY (user_id, permission),
    FOREIGN KEY (user_id) REFERENCES admins(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS admin_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target_user_id INTEGER,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sandbox_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    mode TEXT NOT NULL,
    total_items INTEGER NOT NULL,
    success_count INTEGER NOT NULL,
    fail_count INTEGER NOT NULL,
    credits_charged INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gen_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    amount INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    tx_type TEXT NOT NULL,
    description TEXT NOT NULL,
    ref_key TEXT UNIQUE,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gen_referrals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    referrer_id INTEGER NOT NULL,
    referred_id INTEGER NOT NULL UNIQUE,
    reward_amount INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (referrer_id) REFERENCES users(telegram_id) ON DELETE CASCADE,
    FOREIGN KEY (referred_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gen_usage_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    network TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    points_charged INTEGER NOT NULL,
    status TEXT NOT NULL,
    details TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gen_api_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint TEXT NOT NULL,
    status_code INTEGER,
    response_time_ms REAL,
    success INTEGER NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    session_id TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    currency TEXT NOT NULL,
    credits_amount INTEGER NOT NULL CHECK (credits_amount > 0),
    status TEXT NOT NULL DEFAULT 'pending',
    checkout_url TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    fulfilled_at TEXT,
    payment_intent_id TEXT,
    FOREIGN KEY (user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
CREATE INDEX IF NOT EXISTS idx_users_vip ON users(is_vip, vip_expires_at);
CREATE INDEX IF NOT EXISTS idx_tx_user_created ON transactions(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_vip_records_user ON vip_records(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_redeem_history_code_user ON redeem_history(code, user_id);
CREATE INDEX IF NOT EXISTS idx_audit_created ON admin_audit_logs(id DESC);
CREATE INDEX IF NOT EXISTS idx_sandbox_user_created ON sandbox_activity(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_gen_tx_user ON gen_transactions(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_gen_referrals_ref ON gen_referrals(referrer_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_gen_usage_user ON gen_usage_history(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_gen_api_logs_id ON gen_api_logs(id DESC);
CREATE INDEX IF NOT EXISTS idx_payment_sessions_user ON payment_sessions(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_payment_sessions_status ON payment_sessions(status);
"""


class Database:
    """Thread/coroutine-safe async SQLite wrapper."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._initialize_schema()
        logger.info("Database connected and initialized at %s", self.db_path)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
            logger.info("Database connection closed.")

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call connect() first.")
        return self._conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialize write transactions and guarantee commit/rollback."""
        async with self._lock:
            await self.conn.execute("BEGIN IMMEDIATE;")
            try:
                yield self.conn
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise

    async def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
            return dict(row) if row is not None else None

    async def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def execute(self, sql: str, params: tuple = ()) -> int:
        async with self.transaction() as conn:
            cur = await conn.execute(sql, params)
            return cur.lastrowid

    async def _initialize_schema(self) -> None:
        async with self._lock:
            await self.conn.executescript(SCHEMA_SQL)
            now = utc_now_iso()
            # Record initial migration v1 if not present
            async with self.conn.execute(
                "SELECT version FROM schema_migrations WHERE version = 1"
            ) as cur:
                if await cur.fetchone() is None:
                    await self.conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (1, ?)",
                        (now,),
                    )
            # Apply migration v2: add gen columns to users table if missing
            async with self.conn.execute(
                "SELECT version FROM schema_migrations WHERE version = 2"
            ) as cur:
                if await cur.fetchone() is None:
                    async with self.conn.execute("PRAGMA table_info(users)") as pcur:
                        cols = {row["name"] for row in await pcur.fetchall()}
                    if "gen_balance" not in cols:
                        await self.conn.execute(
                            "ALTER TABLE users ADD COLUMN gen_balance INTEGER NOT NULL DEFAULT 0"
                        )
                    if "gen_last_daily_bonus_at" not in cols:
                        await self.conn.execute(
                            "ALTER TABLE users ADD COLUMN gen_last_daily_bonus_at TEXT"
                        )
                    if "gen_referral_count" not in cols:
                        await self.conn.execute(
                            "ALTER TABLE users ADD COLUMN gen_referral_count INTEGER NOT NULL DEFAULT 0"
                        )
                    if "gen_total_earned" not in cols:
                        await self.conn.execute(
                            "ALTER TABLE users ADD COLUMN gen_total_earned INTEGER NOT NULL DEFAULT 0"
                        )
                    if "gen_total_spent" not in cols:
                        await self.conn.execute(
                            "ALTER TABLE users ADD COLUMN gen_total_spent INTEGER NOT NULL DEFAULT 0"
                        )
                    await self.conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (2, ?)",
                        (now,),
                    )
            # Apply migration v3: record payment_sessions table schema version
            async with self.conn.execute(
                "SELECT version FROM schema_migrations WHERE version = 3"
            ) as cur:
                if await cur.fetchone() is None:
                    await self.conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (3, ?)",
                        (now,),
                    )
            # Migration v4: persist Stripe PaymentIntent IDs for failure webhooks.
            async with self.conn.execute("SELECT version FROM schema_migrations WHERE version = 4") as cur:
                if await cur.fetchone() is None:
                    async with self.conn.execute("PRAGMA table_info(payment_sessions)") as pcur:
                        payment_cols = {row["name"] for row in await pcur.fetchall()}
                    if "payment_intent_id" not in payment_cols:
                        await self.conn.execute("ALTER TABLE payment_sessions ADD COLUMN payment_intent_id TEXT")
                    await self.conn.execute("CREATE INDEX IF NOT EXISTS idx_payment_sessions_intent ON payment_sessions(payment_intent_id)")
                    await self.conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (4, ?)", (now,))
            # Seed default bot settings without overwriting existing values
            for key, value in DEFAULT_SETTINGS.items():
                await self.conn.execute(
                    "INSERT OR IGNORE INTO bot_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, now),
                )
            # Update empty legacy support_contact to default @dcrmf
            await self.conn.execute(
                "UPDATE bot_settings SET value = ?, updated_at = ? WHERE key = 'support_contact' AND value = ''",
                (DEFAULT_SETTINGS["support_contact"], now),
            )
            await self.conn.commit()

    async def get_setting(self, key: str, default: str = "") -> str:
        row = await self.fetchone("SELECT value FROM bot_settings WHERE key = ?", (key,))
        if row is None:
            return DEFAULT_SETTINGS.get(key, default)
        return str(row["value"])

    async def get_int_setting(self, key: str, default: int = 0) -> int:
        val = await self.get_setting(key, str(default))
        try:
            return int(val)
        except ValueError:
            return default

    async def get_bool_setting(self, key: str, default: bool = False) -> bool:
        val = await self.get_setting(key, "1" if default else "0")
        return val in ("1", "true", "True", "yes")

    async def set_setting(self, key: str, value: str) -> None:
        now = utc_now_iso()
        await self.execute(
            """
            INSERT INTO bot_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, str(value), now),
        )

    async def get_all_settings(self) -> dict[str, str]:
        rows = await self.fetchall("SELECT key, value FROM bot_settings")
        result = dict(DEFAULT_SETTINGS)
        for r in rows:
            result[r["key"]] = r["value"]
        return result

    async def create_backup_file(self, dest_path: Path) -> None:
        """Create a consistent hot backup using SQLite's online backup API."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock:
            async with aiosqlite.connect(dest_path) as backup_conn:
                await self.conn.backup(backup_conn)


# ==========================================================================
# Service: User
# ==========================================================================

class UserService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_user(self, telegram_id: int) -> dict | None:
        return await self.db.fetchone(
            "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
        )

    async def is_banned(self, telegram_id: int) -> bool:
        row = await self.db.fetchone(
            "SELECT status FROM users WHERE telegram_id = ?", (telegram_id,)
        )
        return bool(row and row["status"] == "banned")

    async def register_or_update_user(
        self,
        telegram_id: int,
        username: str | None,
        first_name: str,
        referrer_id: int | None = None,
    ) -> tuple[dict, bool, bool]:
        """Register a new user or update profile fields.

        Returns (user_row, is_new_user, referral_credited).
        """
        now = utc_now_iso()
        clean_username = (username or "").lstrip("@").strip() or None
        clean_first = (first_name or "User").strip()[:64] or "User"

        signup_bonus = await self.db.get_int_setting("signup_bonus", 25)
        referral_reward = await self.db.get_int_setting("referral_reward", 10)
        gen_referral_reward = await self.db.get_int_setting("gen_referral_reward", 5)

        is_new = False
        referral_credited = False

        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
            ) as cur:
                existing = await cur.fetchone()

            if existing is not None:
                await conn.execute(
                    """
                    UPDATE users
                    SET username = ?, first_name = ?, updated_at = ?
                    WHERE telegram_id = ?
                    """,
                    (clean_username, clean_first, now, telegram_id),
                )
            else:
                is_new = True
                valid_referrer: int | None = None
                if referrer_id and referrer_id != telegram_id:
                    async with conn.execute(
                        "SELECT telegram_id, status FROM users WHERE telegram_id = ?",
                        (referrer_id,),
                    ) as cur:
                        ref_row = await cur.fetchone()
                    if ref_row is not None and ref_row["status"] == "active":
                        valid_referrer = int(ref_row["telegram_id"])

                await conn.execute(
                    """
                    INSERT INTO users (
                        telegram_id, username, first_name, balance,
                        is_vip, vip_expires_at, vip_is_permanent,
                        referral_count, referred_by, last_daily_bonus_at,
                        status, created_at, updated_at,
                        gen_balance, gen_last_daily_bonus_at, gen_referral_count,
                        gen_total_earned, gen_total_spent
                    ) VALUES (?, ?, ?, ?, 0, NULL, 0, 0, ?, NULL, 'active', ?, ?, 0, NULL, 0, 0, 0)
                    """,
                    (
                        telegram_id,
                        clean_username,
                        clean_first,
                        max(0, signup_bonus),
                        valid_referrer,
                        now,
                        now,
                    ),
                )

                if signup_bonus > 0:
                    await conn.execute(
                        """
                        INSERT INTO transactions (
                            user_id, amount, balance_after, tx_type, description, ref_key, created_at
                        ) VALUES (?, ?, ?, 'signup_bonus', 'Welcome signup bonus', ?, ?)
                        """,
                        (
                            telegram_id,
                            signup_bonus,
                            signup_bonus,
                            f"signup:{telegram_id}",
                            now,
                        ),
                    )

                if valid_referrer is not None and referral_reward >= 0:
                    try:
                        await conn.execute(
                            """
                            INSERT INTO referrals (referrer_id, referred_id, reward_amount, created_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (valid_referrer, telegram_id, referral_reward, now),
                        )
                        await conn.execute(
                            """
                            UPDATE users
                            SET referral_count = referral_count + 1,
                                balance = balance + ?,
                                updated_at = ?
                            WHERE telegram_id = ?
                            """,
                            (referral_reward, now, valid_referrer),
                        )
                        async with conn.execute(
                            "SELECT balance FROM users WHERE telegram_id = ?",
                            (valid_referrer,),
                        ) as cur:
                            ref_bal_row = await cur.fetchone()
                        ref_bal = int(ref_bal_row["balance"]) if ref_bal_row else 0

                        if referral_reward > 0:
                            await conn.execute(
                                """
                                INSERT INTO transactions (
                                    user_id, amount, balance_after, tx_type, description, ref_key, created_at
                                ) VALUES (?, ?, ?, 'referral_reward', ?, ?, ?)
                                """,
                                (
                                    valid_referrer,
                                    referral_reward,
                                    ref_bal,
                                    f"Referral reward for inviting user {telegram_id}",
                                    f"referral:{telegram_id}",
                                    now,
                                ),
                            )

                        if gen_referral_reward >= 0:
                            await conn.execute(
                                """
                                INSERT INTO gen_referrals (referrer_id, referred_id, reward_amount, created_at)
                                VALUES (?, ?, ?, ?)
                                """,
                                (valid_referrer, telegram_id, gen_referral_reward, now),
                            )
                            await conn.execute(
                                """
                                UPDATE users
                                SET gen_referral_count = gen_referral_count + 1,
                                    gen_balance = gen_balance + ?,
                                    gen_total_earned = gen_total_earned + ?,
                                    updated_at = ?
                                WHERE telegram_id = ?
                                """,
                                (gen_referral_reward, gen_referral_reward, now, valid_referrer),
                            )
                            async with conn.execute(
                                "SELECT gen_balance FROM users WHERE telegram_id = ?",
                                (valid_referrer,),
                            ) as cur:
                                gen_bal_row = await cur.fetchone()
                            gen_bal = int(gen_bal_row["gen_balance"]) if gen_bal_row else 0

                            if gen_referral_reward > 0:
                                await conn.execute(
                                    """
                                    INSERT INTO gen_transactions (
                                        user_id, amount, balance_after, tx_type, description, ref_key, created_at
                                    ) VALUES (?, ?, ?, 'gen_referral_reward', ?, ?, ?)
                                    """,
                                    (
                                        valid_referrer,
                                        gen_referral_reward,
                                        gen_bal,
                                        f"Gen referral reward for inviting user {telegram_id}",
                                        f"gen_referral:{telegram_id}",
                                        now,
                                    ),
                                )
                        referral_credited = True
                    except sqlite3.IntegrityError:
                        logger.warning(
                            "Duplicate referral prevented for referred_id=%s", telegram_id
                        )

        user_row = await self.get_user(telegram_id)
        assert user_row is not None
        return user_row, is_new, referral_credited

    async def get_leaderboard(self, metric: str = "balance", limit: int = 10) -> list[dict]:
        order_col = "referral_count" if metric == "referrals" else "balance"
        return await self.db.fetchall(
            f"""
            SELECT telegram_id, username, first_name, balance, referral_count, is_vip
            FROM users
            WHERE status = 'active'
            ORDER BY {order_col} DESC, created_at ASC
            LIMIT ?
            """,
            (limit,),
        )

    async def ban_user(self, user_id: int, admin_id: int, reason: str = "Banned by admin") -> bool:
        now = utc_now_iso()
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT telegram_id FROM users WHERE telegram_id = ?", (user_id,)
            ) as cur:
                if await cur.fetchone() is None:
                    return False
            await conn.execute(
                "UPDATE users SET status = 'banned', updated_at = ? WHERE telegram_id = ?",
                (now, user_id),
            )
            await conn.execute(
                """
                INSERT INTO banned_users (user_id, reason, banned_by, banned_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    reason = excluded.reason,
                    banned_by = excluded.banned_by,
                    banned_at = excluded.banned_at
                """,
                (user_id, reason[:200], admin_id, now),
            )
        return True

    async def unban_user(self, user_id: int) -> bool:
        now = utc_now_iso()
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT telegram_id FROM users WHERE telegram_id = ?", (user_id,)
            ) as cur:
                if await cur.fetchone() is None:
                    return False
            await conn.execute(
                "UPDATE users SET status = 'active', updated_at = ? WHERE telegram_id = ?",
                (now, user_id),
            )
            await conn.execute("DELETE FROM banned_users WHERE user_id = ?", (user_id,))
        return True

    async def get_all_active_user_ids(self) -> list[int]:
        rows = await self.db.fetchall(
            "SELECT telegram_id FROM users WHERE status = 'active'"
        )
        return [int(r["telegram_id"]) for r in rows]


# ==========================================================================
# Service: Credit
# ==========================================================================

class CreditService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def add_credits(
        self,
        user_id: int,
        amount: int,
        tx_type: str,
        description: str,
        ref_key: str | None = None,
    ) -> tuple[bool, int]:
        """Atomically add credits to a user. Returns (success, new_balance)."""
        if amount <= 0:
            return False, 0
        now = utc_now_iso()
        try:
            async with self.db.transaction() as conn:
                async with conn.execute(
                    "SELECT balance FROM users WHERE telegram_id = ?", (user_id,)
                ) as cur:
                    row = await cur.fetchone()
                if row is None:
                    return False, 0

                new_balance = int(row["balance"]) + amount
                await conn.execute(
                    "UPDATE users SET balance = ?, updated_at = ? WHERE telegram_id = ?",
                    (new_balance, now, user_id),
                )
                await conn.execute(
                    """
                    INSERT INTO transactions (
                        user_id, amount, balance_after, tx_type, description, ref_key, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, amount, new_balance, tx_type, description, ref_key, now),
                )
                return True, new_balance
        except sqlite3.IntegrityError:
            logger.warning("Duplicate ref_key blocked: %s", ref_key)
            return False, 0

    async def deduct_credits(
        self,
        user_id: int,
        amount: int,
        tx_type: str,
        description: str,
    ) -> tuple[bool, int]:
        """Atomically deduct credits, preventing negative balances. Returns (success, new_balance)."""
        if amount < 0:
            return False, 0
        if amount == 0:
            row = await self.db.fetchone(
                "SELECT balance FROM users WHERE telegram_id = ?", (user_id,)
            )
            return (row is not None), (int(row["balance"]) if row else 0)

        now = utc_now_iso()
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT balance FROM users WHERE telegram_id = ?", (user_id,)
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False, 0

            current = int(row["balance"])
            if current < amount:
                return False, current

            new_balance = current - amount
            await conn.execute(
                "UPDATE users SET balance = ?, updated_at = ? WHERE telegram_id = ?",
                (new_balance, now, user_id),
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, amount, balance_after, tx_type, description, ref_key, created_at
                ) VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (user_id, -amount, new_balance, tx_type, description, now),
            )
            return True, new_balance

    async def claim_daily_bonus(self, user_id: int) -> tuple[bool, int, int, str]:
        """Attempt to claim daily bonus.

        Returns (success, amount_or_0, remaining_seconds, status_code).
        status_code in {'claimed', 'disabled', 'cooldown', 'not_found'}.
        """
        enabled = await self.db.get_bool_setting("daily_bonus_enabled", True)
        if not enabled:
            return False, 0, 0, "disabled"

        base_amount = await self.db.get_int_setting("daily_bonus_amount", 25)
        vip_amount = await self.db.get_int_setting("vip_daily_bonus_amount", 50)
        now_dt = utc_now()
        now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT balance, is_vip, vip_is_permanent, vip_expires_at, last_daily_bonus_at FROM users WHERE telegram_id = ?",
                (user_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False, 0, 0, "not_found"

            last_dt = parse_iso(row["last_daily_bonus_at"])
            if last_dt is not None:
                next_dt = last_dt + timedelta(hours=24)
                if now_dt < next_dt:
                    remaining = int((next_dt - now_dt).total_seconds())
                    return False, 0, max(1, remaining), "cooldown"

            # Check active VIP
            is_vip_active = bool(row["is_vip"])
            if is_vip_active and not row["vip_is_permanent"]:
                exp = parse_iso(row["vip_expires_at"])
                if exp is not None and now_dt >= exp:
                    is_vip_active = False

            reward = vip_amount if is_vip_active else base_amount
            reward = max(0, reward)
            new_balance = int(row["balance"]) + reward

            await conn.execute(
                """
                UPDATE users
                SET balance = ?, last_daily_bonus_at = ?, updated_at = ?
                WHERE telegram_id = ?
                """,
                (new_balance, now_iso, now_iso, user_id),
            )
            tx_type = "vip_reward" if is_vip_active else "daily_bonus"
            desc = (
                f"VIP Daily Bonus (+{reward} credits)"
                if is_vip_active
                else f"Daily Bonus (+{reward} credits)"
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, amount, balance_after, tx_type, description, ref_key, created_at
                ) VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (user_id, reward, new_balance, tx_type, desc, now_iso),
            )
            return True, reward, 0, "claimed"

    async def get_transactions(
        self, user_id: int, limit: int = 8, offset: int = 0
    ) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT * FROM transactions
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (user_id, limit, offset),
        )

    async def count_transactions(self, user_id: int) -> int:
        row = await self.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM transactions WHERE user_id = ?", (user_id,)
        )
        return int(row["cnt"]) if row else 0


# ==========================================================================
# Service: Referral
# ==========================================================================

class ReferralService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get_referral_summary(self, user_id: int) -> dict:
        row = await self.db.fetchone(
            """
            SELECT COUNT(*) AS total_count,
                   COALESCE(SUM(reward_amount), 0) AS total_earned
            FROM referrals
            WHERE referrer_id = ?
            """,
            (user_id,),
        )
        recent = await self.db.fetchall(
            """
            SELECT r.referred_id, r.reward_amount, r.created_at, u.username, u.first_name
            FROM referrals r
            LEFT JOIN users u ON u.telegram_id = r.referred_id
            WHERE r.referrer_id = ?
            ORDER BY r.id DESC
            LIMIT 10
            """,
            (user_id,),
        )
        return {
            "total_count": int(row["total_count"]) if row else 0,
            "total_earned": int(row["total_earned"]) if row else 0,
            "recent": recent,
        }


# ==========================================================================
# Service: VIP
# ==========================================================================

class VipService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def grant_vip(
        self,
        user_id: int,
        granted_by: int,
        duration_days: int | None = None,
        note: str = "",
    ) -> tuple[bool, str | None]:
        """Grant permanent (duration_days=None) or temporary VIP. Returns (ok, expires_at)."""
        now_dt = utc_now()
        now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        is_perm = 1 if duration_days is None else 0
        expires_at: str | None = None
        if duration_days is not None:
            expires_at = (now_dt + timedelta(days=duration_days)).strftime("%Y-%m-%d %H:%M:%S")

        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT telegram_id FROM users WHERE telegram_id = ?", (user_id,)
            ) as cur:
                if await cur.fetchone() is None:
                    return False, None

            await conn.execute(
                """
                UPDATE users
                SET is_vip = 1, vip_is_permanent = ?, vip_expires_at = ?, updated_at = ?
                WHERE telegram_id = ?
                """,
                (is_perm, expires_at, now_iso, user_id),
            )
            action = "grant_perm" if is_perm else "grant_temp"
            await conn.execute(
                """
                INSERT INTO vip_records (
                    user_id, action, duration_days, expires_at, granted_by, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, action, duration_days, expires_at, granted_by, note, now_iso),
            )
        return True, expires_at

    async def revoke_vip(self, user_id: int, admin_id: int, note: str = "") -> bool:
        now_iso = utc_now_iso()
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT telegram_id FROM users WHERE telegram_id = ?", (user_id,)
            ) as cur:
                if await cur.fetchone() is None:
                    return False
            await conn.execute(
                """
                UPDATE users
                SET is_vip = 0, vip_is_permanent = 0, vip_expires_at = NULL, updated_at = ?
                WHERE telegram_id = ?
                """,
                (now_iso, user_id),
            )
            await conn.execute(
                """
                INSERT INTO vip_records (
                    user_id, action, duration_days, expires_at, granted_by, note, created_at
                ) VALUES (?, 'revoke', NULL, NULL, ?, ?, ?)
                """,
                (user_id, admin_id, note, now_iso),
            )
        return True

    async def expire_due_vips(self) -> int:
        """Expire all temporary VIPs whose expiration timestamp has passed."""
        now_iso = utc_now_iso()
        expired_count = 0
        async with self.db.transaction() as conn:
            async with conn.execute(
                """
                SELECT telegram_id, vip_expires_at
                FROM users
                WHERE is_vip = 1 AND vip_is_permanent = 0 AND vip_expires_at IS NOT NULL AND vip_expires_at <= ?
                """,
                (now_iso,),
            ) as cur:
                rows = await cur.fetchall()

            for row in rows:
                uid = int(row["telegram_id"])
                await conn.execute(
                    """
                    UPDATE users
                    SET is_vip = 0, vip_expires_at = NULL, updated_at = ?
                    WHERE telegram_id = ?
                    """,
                    (now_iso, uid),
                )
                await conn.execute(
                    """
                    INSERT INTO vip_records (
                        user_id, action, duration_days, expires_at, granted_by, note, created_at
                    ) VALUES (?, 'expired', NULL, ?, NULL, 'Automatic VIP expiration', ?)
                    """,
                    (uid, row["vip_expires_at"], now_iso),
                )
                expired_count += 1

        if expired_count:
            logger.info("Expired %d temporary VIP memberships.", expired_count)
        return expired_count

    async def is_vip_active(self, user_id: int) -> bool:
        row = await self.db.fetchone(
            "SELECT is_vip, vip_is_permanent, vip_expires_at FROM users WHERE telegram_id = ?",
            (user_id,),
        )
        if not row or not row["is_vip"]:
            return False
        if row["vip_is_permanent"]:
            return True
        exp = parse_iso(row["vip_expires_at"])
        if exp is None or utc_now() >= exp:
            await self.expire_due_vips()
            return False
        return True

    async def list_vip_users(self, limit: int = 20, offset: int = 0) -> list[dict]:
        await self.expire_due_vips()
        return await self.db.fetchall(
            """
            SELECT telegram_id, username, first_name, vip_is_permanent, vip_expires_at
            FROM users
            WHERE is_vip = 1
            ORDER BY vip_is_permanent DESC, vip_expires_at ASC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )

    async def get_vip_history(self, user_id: int, limit: int = 10) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT * FROM vip_records
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, limit),
        )


# ==========================================================================
# Service: Redeem
# ==========================================================================

class RedeemService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def create_code(
        self,
        code: str,
        reward_amount: int,
        max_uses: int,
        per_user_limit: int,
        expires_at: str | None,
        created_by: int,
    ) -> tuple[bool, str]:
        norm = sanitize_code(code)
        if not norm:
            return False, "Invalid code format. Use 3-32 alphanumeric characters, '-' or '_'."
        if reward_amount <= 0 or max_uses <= 0 or per_user_limit <= 0:
            return False, "Reward, max uses, and per-user limit must be positive."

        existing = await self.db.fetchone(
            "SELECT code FROM redeem_codes WHERE code = ?", (norm,)
        )
        if existing is not None:
            return False, f"Code {norm} already exists."

        now = utc_now_iso()
        await self.db.execute(
            """
            INSERT INTO redeem_codes (
                code, reward_amount, max_uses, per_user_limit, used_count,
                expires_at, is_active, created_by, created_at
            ) VALUES (?, ?, ?, ?, 0, ?, 1, ?, ?)
            """,
            (norm, reward_amount, max_uses, per_user_limit, expires_at, created_by, now),
        )
        return True, norm

    async def set_code_active(self, code: str, active: bool) -> bool:
        norm = sanitize_code(code)
        if not norm:
            return False
        existing = await self.db.fetchone(
            "SELECT code FROM redeem_codes WHERE code = ?", (norm,)
        )
        if existing is None:
            return False
        await self.db.execute(
            "UPDATE redeem_codes SET is_active = ? WHERE code = ?",
            (1 if active else 0, norm),
        )
        return True

    async def list_codes(self, limit: int = 20, offset: int = 0) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT * FROM redeem_codes
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )

    async def get_code(self, code: str) -> dict | None:
        norm = sanitize_code(code)
        if not norm:
            return None
        return await self.db.fetchone("SELECT * FROM redeem_codes WHERE code = ?", (norm,))

    async def redeem_code(self, user_id: int, raw_code: str) -> tuple[bool, str, int]:
        """Atomically redeem a code. Returns (success, message, reward_amount)."""
        norm = sanitize_code(raw_code)
        if not norm:
            return False, "Invalid code format.", 0

        now_dt = utc_now()
        now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM redeem_codes WHERE code = ?", (norm,)
            ) as cur:
                code_row = await cur.fetchone()

            if code_row is None:
                return False, "Redeem code not found.", 0

            if not code_row["is_active"]:
                return False, "This redeem code has been disabled.", 0

            exp = parse_iso(code_row["expires_at"])
            if exp is not None and now_dt >= exp:
                return False, "This redeem code has expired.", 0

            if int(code_row["used_count"]) >= int(code_row["max_uses"]):
                return False, "This redeem code has reached its maximum usage limit.", 0

            async with conn.execute(
                "SELECT COUNT(*) AS cnt FROM redeem_history WHERE code = ? AND user_id = ?",
                (norm, user_id),
            ) as cur:
                user_uses_row = await cur.fetchone()
            user_uses = int(user_uses_row["cnt"]) if user_uses_row else 0

            if user_uses >= int(code_row["per_user_limit"]):
                return False, "You have already reached the redemption limit for this code.", 0

            async with conn.execute(
                "SELECT balance FROM users WHERE telegram_id = ?", (user_id,)
            ) as cur:
                user_row = await cur.fetchone()
            if user_row is None:
                return False, "User account not found.", 0

            reward = int(code_row["reward_amount"])
            new_balance = int(user_row["balance"]) + reward

            await conn.execute(
                "UPDATE redeem_codes SET used_count = used_count + 1 WHERE code = ?",
                (norm,),
            )
            await conn.execute(
                """
                INSERT INTO redeem_history (code, user_id, reward_amount, redeemed_at)
                VALUES (?, ?, ?, ?)
                """,
                (norm, user_id, reward, now_iso),
            )
            await conn.execute(
                "UPDATE users SET balance = ?, updated_at = ? WHERE telegram_id = ?",
                (new_balance, now_iso, user_id),
            )
            await conn.execute(
                """
                INSERT INTO transactions (
                    user_id, amount, balance_after, tx_type, description, ref_key, created_at
                ) VALUES (?, ?, ?, 'redeem_code', ?, NULL, ?)
                """,
                (user_id, reward, new_balance, f"Redeemed code {norm}", now_iso),
            )
            return True, f"Successfully redeemed {norm} for +{reward} credits!", reward


# ==========================================================================
# Service: Sandbox
# ==========================================================================

# Synthetic record patterns ONLY (e.g. TEST-1001, SIM-ABCD-99, MOCK-ITEM1)
# Explicitly excludes real payment-card numbers.
SYNTHETIC_PATTERN = re.compile(r"^(TEST|SIM|MOCK)-[A-Z0-9-]{3,32}$")


def is_safe_synthetic_record(value: object) -> bool:
    """Accept only short, explicitly synthetic identifiers, never card-like numbers."""
    if not isinstance(value, str):
        return False
    cleaned = value.strip().upper()
    return bool(SYNTHETIC_PATTERN.fullmatch(cleaned)) and len(re.sub(r"\D", "", cleaned)) < 13


@dataclass
class SandboxItemResult:
    label: str
    valid_format: bool
    outcome: str  # 'SIM_PASS', 'SIM_DECLINE', 'SIM_TIMEOUT', 'INVALID_FORMAT'
    detail: str
    billable: bool


class SandboxService:
    """Runs purely local, synthetic sandbox simulations with zero external network calls."""

    def __init__(
        self,
        db: Database,
        credit_service: CreditService,
        vip_service: VipService,
    ) -> None:
        self.db = db
        self.credit_service = credit_service
        self.vip_service = vip_service

    @staticmethod
    def validate_synthetic_record(raw: str) -> tuple[bool, str]:
        cleaned = (raw or "").strip().upper()
        if not cleaned:
            return False, "Empty record."
        # Reject anything that looks like a 13-19 digit sequence to ensure no real PANs
        digits_only = re.sub(r"\D", "", cleaned)
        if len(digits_only) >= 13:
            return False, "Real or 13+ digit card-like sequences are strictly prohibited. Use synthetic IDs like TEST-1001 or SIM-ALPHA."
        if not SYNTHETIC_PATTERN.match(cleaned):
            return False, "Invalid synthetic format. Expected TEST-XXXX, SIM-XXXX, or MOCK-XXXX."
        return True, cleaned

    async def get_effective_cost(self, user_id: int, base_cost: int) -> int:
        if base_cost <= 0:
            return 0
        if await self.vip_service.is_vip_active(user_id):
            return 0
        return base_cost

    async def simulate_single(self, raw_record: str) -> SandboxItemResult:
        valid, msg_or_clean = self.validate_synthetic_record(raw_record)
        if not valid:
            return SandboxItemResult(
                label=raw_record.strip()[:24] or "N/A",
                valid_format=False,
                outcome="INVALID_FORMAT",
                detail=msg_or_clean,
                billable=False,
            )

        # Short local async delay to simulate processing without blocking
        await asyncio.sleep(0.15)

        # Deterministic-friendly yet varied simulation:
        # Records ending in 'ERR' or 'TIMEOUT' always simulate a timeout/error (0 credits)
        if msg_or_clean.endswith("ERR") or msg_or_clean.endswith("TIMEOUT"):
            return SandboxItemResult(
                label=msg_or_clean,
                valid_format=True,
                outcome="SIM_TIMEOUT",
                detail="SIMULATED: Sandbox timeout / gateway error (0 credits charged)",
                billable=False,
            )

        # Hash + slight randomness for realistic simulation distribution
        digest = int(hashlib.sha256(msg_or_clean.encode("utf-8")).hexdigest()[:8], 16)
        roll = (digest + random.randint(0, 99)) % 100
        if roll < 10:
            return SandboxItemResult(
                label=msg_or_clean,
                valid_format=True,
                outcome="SIM_TIMEOUT",
                detail="SIMULATED: Local sandbox timeout (0 credits charged)",
                billable=False,
            )
        if roll < 65:
            return SandboxItemResult(
                label=msg_or_clean,
                valid_format=True,
                outcome="SIM_PASS",
                detail="SIMULATED: Synthetic record passed local sandbox validation",
                billable=True,
            )
        return SandboxItemResult(
            label=msg_or_clean,
            valid_format=True,
            outcome="SIM_DECLINE",
            detail="SIMULATED: Synthetic record declined by local sandbox rule",
            billable=True,
        )

    async def run_single_check(
        self, user_id: int, raw_record: str
    ) -> tuple[SandboxItemResult, int, int]:
        """Run a single sandbox simulation and charge credits only if billable.

        VIP users have unlimited Checker Credits and are never blocked or charged.
        Returns (result, credits_charged, new_balance).
        """
        is_vip = await self.vip_service.is_vip_active(user_id)
        base_cost = await self.db.get_int_setting("single_check_cost", 1)
        unit_cost = 0 if is_vip else await self.get_effective_cost(user_id, base_cost)

        user_row = await self.db.fetchone(
            "SELECT balance FROM users WHERE telegram_id = ?", (user_id,)
        )
        balance = int(user_row["balance"]) if user_row else 0
        if not is_vip and unit_cost > 0 and balance < unit_cost:
            raise ValueError(f"Insufficient credits. Need {unit_cost}, have {balance}.")

        result = await self.simulate_single(raw_record)
        charged = 0
        new_balance = balance

        if not is_vip and result.billable and unit_cost > 0:
            ok, new_balance = await self.credit_service.deduct_credits(
                user_id,
                unit_cost,
                "sandbox_single",
                f"Single sandbox simulation ({result.outcome})",
            )
            if ok:
                charged = unit_cost

        await self.log_sandbox_activity(
            user_id=user_id,
            mode="single",
            total_items=1,
            success_count=1 if result.outcome == "SIM_PASS" else 0,
            fail_count=0 if result.outcome == "SIM_PASS" else 1,
            credits_charged=charged,
        )
        return result, charged, new_balance

    async def log_sandbox_activity(
        self,
        user_id: int,
        mode: str,
        total_items: int,
        success_count: int,
        fail_count: int,
        credits_charged: int,
    ) -> None:
        await self.db.execute(
            """
            INSERT INTO sandbox_activity (
                user_id, mode, total_items, success_count, fail_count, credits_charged, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, mode, total_items, success_count, fail_count, credits_charged, utc_now_iso()),
        )

    async def get_user_sandbox_history(self, user_id: int, limit: int = 8) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT * FROM sandbox_activity
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, limit),
        )


# ==========================================================================
# Service: Admin
# ==========================================================================

class AdminService:
    def __init__(self, db: Database, owner_id: int) -> None:
        self.db = db
        self.owner_id = owner_id

    def is_owner(self, user_id: int) -> bool:
        return self.owner_id > 0 and user_id == self.owner_id

    async def is_admin(self, user_id: int) -> bool:
        if self.is_owner(user_id):
            return True
        row = await self.db.fetchone(
            "SELECT user_id FROM admins WHERE user_id = ?", (user_id,)
        )
        return row is not None

    async def has_permission(self, user_id: int, permission: str) -> bool:
        if self.is_owner(user_id):
            return True
        if not await self.is_admin(user_id):
            return False
        row = await self.db.fetchone(
            "SELECT permission FROM admin_permissions WHERE user_id = ? AND permission = ?",
            (user_id, permission),
        )
        return row is not None

    async def get_permissions(self, user_id: int) -> set[str]:
        if self.is_owner(user_id):
            return set(ADMIN_PERMISSIONS.keys())
        rows = await self.db.fetchall(
            "SELECT permission FROM admin_permissions WHERE user_id = ?", (user_id,)
        )
        return {str(r["permission"]) for r in rows}

    async def add_admin(self, target_id: int, added_by: int) -> tuple[bool, str]:
        if self.is_owner(target_id):
            return False, "Owner already has full control."
        existing = await self.db.fetchone(
            "SELECT user_id FROM admins WHERE user_id = ?", (target_id,)
        )
        if existing is not None:
            return False, f"User {target_id} is already an admin."

        now = utc_now_iso()
        await self.db.execute(
            "INSERT INTO admins (user_id, added_by, created_at) VALUES (?, ?, ?)",
            (target_id, added_by, now),
        )
        await self.log_audit(added_by, "add_admin", target_id, "Added new admin")
        return True, f"User {target_id} added as admin."

    async def remove_admin(self, target_id: int, removed_by: int) -> tuple[bool, str]:
        if self.is_owner(target_id):
            return False, "The Owner cannot be removed or demoted."
        existing = await self.db.fetchone(
            "SELECT user_id FROM admins WHERE user_id = ?", (target_id,)
        )
        if existing is None:
            return False, f"User {target_id} is not an admin."

        await self.db.execute("DELETE FROM admins WHERE user_id = ?", (target_id,))
        await self.log_audit(removed_by, "remove_admin", target_id, "Removed admin")
        return True, f"Admin {target_id} removed."

    async def toggle_permission(
        self, target_id: int, permission: str, actor_id: int
    ) -> tuple[bool, bool]:
        """Toggle a permission for an admin. Returns (ok, new_enabled_state)."""
        if self.is_owner(target_id) or permission not in ADMIN_PERMISSIONS:
            return False, False
        if not await self.is_admin(target_id):
            return False, False

        row = await self.db.fetchone(
            "SELECT permission FROM admin_permissions WHERE user_id = ? AND permission = ?",
            (target_id, permission),
        )
        if row is not None:
            await self.db.execute(
                "DELETE FROM admin_permissions WHERE user_id = ? AND permission = ?",
                (target_id, permission),
            )
            await self.log_audit(
                actor_id, "revoke_permission", target_id, f"Revoked {permission}"
            )
            return True, False

        await self.db.execute(
            "INSERT INTO admin_permissions (user_id, permission) VALUES (?, ?)",
            (target_id, permission),
        )
        await self.log_audit(
            actor_id, "grant_permission", target_id, f"Granted {permission}"
        )
        return True, True

    async def list_admins(self) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT a.user_id, a.added_by, a.created_at, u.username, u.first_name
            FROM admins a
            LEFT JOIN users u ON u.telegram_id = a.user_id
            ORDER BY a.created_at ASC
            """
        )

    async def log_audit(
        self,
        admin_id: int,
        action: str,
        target_user_id: int | None = None,
        details: str = "",
    ) -> None:
        await self.db.execute(
            """
            INSERT INTO admin_audit_logs (admin_id, action, target_user_id, details, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (admin_id, action, target_user_id, details[:300], utc_now_iso()),
        )

    async def get_audit_logs(self, limit: int = 12, offset: int = 0) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT * FROM admin_audit_logs
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )

    async def get_dashboard_stats(self) -> dict:
        row = await self.db.fetchone(
            """
            SELECT
                COUNT(*) AS total_users,
                SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) AS active_users,
                SUM(CASE WHEN status = 'banned' THEN 1 ELSE 0 END) AS banned_users,
                SUM(CASE WHEN is_vip = 1 THEN 1 ELSE 0 END) AS vip_users,
                COALESCE(SUM(balance), 0) AS total_credits,
                COALESCE(SUM(referral_count), 0) AS total_referrals,
                SUM(CASE WHEN date(created_at) = date('now') THEN 1 ELSE 0 END) AS new_today
            FROM users
            """
        )
        sandbox_row = await self.db.fetchone(
            "SELECT COUNT(*) AS total_runs, COALESCE(SUM(total_items), 0) AS total_items FROM sandbox_activity"
        )
        return {
            "total_users": int(row["total_users"] or 0) if row else 0,
            "active_users": int(row["active_users"] or 0) if row else 0,
            "banned_users": int(row["banned_users"] or 0) if row else 0,
            "vip_users": int(row["vip_users"] or 0) if row else 0,
            "total_credits": int(row["total_credits"] or 0) if row else 0,
            "total_referrals": int(row["total_referrals"] or 0) if row else 0,
            "new_today": int(row["new_today"] or 0) if row else 0,
            "sandbox_runs": int(sandbox_row["total_runs"] or 0) if sandbox_row else 0,
            "sandbox_items": int(sandbox_row["total_items"] or 0) if sandbox_row else 0,
        }


# ==========================================================================
# Service: Backup
# ==========================================================================

class BackupService:
    def __init__(self, db: Database, backup_dir: Path) -> None:
        self.db = db
        self.backup_dir = backup_dir

    async def create_backup(self) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        dest = self.backup_dir / f"cc_checker_x_{stamp}.db"
        await self.db.create_backup_file(dest)
        logger.info("SQLite backup created: %s", dest.name)
        await self.rotate_backups()
        return dest

    async def rotate_backups(self) -> None:
        keep = await self.db.get_int_setting("backup_retention_count", 10)
        keep = max(1, keep)
        backups = sorted(
            self.backup_dir.glob("cc_checker_x_*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old_file in backups[keep:]:
            try:
                old_file.unlink()
                logger.info("Rotated old backup: %s", old_file.name)
            except OSError as exc:
                logger.warning("Failed to remove old backup %s: %s", old_file, exc)

    async def run_periodic_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            interval_hours = await self.db.get_int_setting("backup_interval_hours", 6)
            interval_secs = max(300, interval_hours * 3600)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_secs)
                break
            except asyncio.TimeoutError:
                try:
                    await self.create_backup()
                except Exception as exc:
                    logger.exception("Scheduled backup failed: %s", exc)


# ==========================================================================
# Service: Gen API
# ==========================================================================

NETWORK_PREFIXES = {
    "visa": "VISA",
    "mastercard": "MC",
    "amex": "AMEX",
    "discover": "DISC",
    "other": "OTHER",
}


class GenApiService:
    """Handles external sandbox test-data API calls with graceful fallback to local simulation."""

    def __init__(self, db: Database, default_url: str = "", default_key: str = "") -> None:
        self.db = db
        self.default_url = default_url
        self.default_key = default_key

    async def get_config(self) -> tuple[str, str]:
        setting_url = await self.db.get_setting("gen_api_url", "")
        setting_key = await self.db.get_setting("gen_api_key", "")
        url = (setting_url or self.default_url).strip()
        key = (setting_key or self.default_key).strip()
        return url, key

    @staticmethod
    def validate_url(url: str) -> bool:
        """Reject malformed, credential-bearing, local and literal private-network URLs."""
        if not url or len(url) > 2048:
            return False
        try:
            parsed = urlparse(url.strip())
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                return False
            host = parsed.hostname.rstrip(".").lower()
            if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal")):
                return False
            try:
                ip = ipaddress.ip_address(host)
                if not ip.is_global:
                    return False
            except ValueError:
                if not re.fullmatch(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", host):
                    return False
            return parsed.port in (None, 443)
        except ValueError:
            return False

    @staticmethod
    def generate_local_synthetic_records(network: str, quantity: int) -> list[str]:
        """Generate strictly fictional sandbox test identifiers (never real card credentials)."""
        net_tag = NETWORK_PREFIXES.get(network.lower(), "OTHER")
        records: list[str] = []
        now_year = utc_now().year % 100
        for _ in range(quantity):
            rand_code = f"{random.randint(1000, 9999)}"
            exp_m = f"{random.randint(1, 12):02d}"
            exp_y = f"{now_year + random.randint(2, 6):02d}"
            records.append(f"SIM-{net_tag}-{rand_code}")
        return records

    async def fetch_test_records(
        self, network: str, quantity: int, timeout_sec: float = 5.0
    ) -> tuple[bool, str, list[str]]:
        """Fetch test records from authorized sandbox API or local generator.

        Returns (success, message, records_list).
        On error, timeout, or invalid response, charges 0 points and returns failure.
        """
        api_url, api_key = await self.get_config()
        quantity = max(1, min(quantity, 50))

        # If no external API is configured, use the built-in local synthetic sandbox provider
        if not api_url:
            await asyncio.sleep(0.1)  # Simulate brief processing delay
            records = self.generate_local_synthetic_records(network, quantity)
            return True, "Generated via local sandbox simulator", records

        # External sandbox API configured
        if not self.validate_url(api_url):
            return False, "Invalid sandbox API URL configured.", []

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "network": network.lower(),
            "quantity": quantity,
            "mode": "sandbox_synthetic",
        }

        start_time = time.monotonic()
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_sec)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(api_url, json=payload, headers=headers, allow_redirects=False) as resp:
                    elapsed_ms = (time.monotonic() - start_time) * 1000
                    if resp.status != 200:
                        err_msg = f"HTTP {resp.status}"
                        await self._log_api_call(api_url, resp.status, elapsed_ms, False, err_msg)
                        return False, f"Sandbox API returned {err_msg}", []

                    try:
                        if resp.content_length is not None and resp.content_length > 1_000_000:
                            await self._log_api_call(api_url, resp.status, elapsed_ms, False, "Response too large")
                            return False, "Sandbox API response is too large", []
                        raw_body = await resp.content.read(1_000_001)
                        if len(raw_body) > 1_000_000:
                            await self._log_api_call(api_url, resp.status, elapsed_ms, False, "Response too large")
                            return False, "Sandbox API response is too large", []
                        data = json.loads(raw_body.decode("utf-8"))
                    except Exception:
                        await self._log_api_call(api_url, resp.status, elapsed_ms, False, "Invalid JSON")
                        return False, "Sandbox API returned invalid JSON", []

                    # Require an explicit success response and validated synthetic IDs.
                    if not isinstance(data, dict) or str(data.get("status", "")).lower() not in {"success", "ok"}:
                        await self._log_api_call(api_url, resp.status, elapsed_ms, False, "Unexpected response status")
                        return False, "Sandbox API returned an unexpected response status", []
                    raw_records = data.get("records")
                    if isinstance(raw_records, list) and len(raw_records) >= quantity:
                        records = [item.strip().upper() for item in raw_records if isinstance(item, str)]
                        if len(records) < quantity or any(not is_safe_synthetic_record(item) for item in records):
                            await self._log_api_call(api_url, resp.status, elapsed_ms, False, "Invalid synthetic record data")
                            return False, "Sandbox API returned invalid synthetic records", []
                        records = records[:quantity]
                        await self._log_api_call(api_url, resp.status, elapsed_ms, True, None)
                        return True, "Success", records
                    else:
                        await self._log_api_call(api_url, resp.status, elapsed_ms, False, "Empty or unexpected records format")
                        return False, "Sandbox API returned empty or unrecognized format", []

        except asyncio.TimeoutError:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            await self._log_api_call(api_url, None, elapsed_ms, False, "Request timed out")
            return False, "Sandbox API request timed out.", []
        except aiohttp.ClientError as exc:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            await self._log_api_call(api_url, None, elapsed_ms, False, f"Client error: {type(exc).__name__}")
            return False, f"Sandbox API connection error ({type(exc).__name__})", []
        except Exception as exc:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            await self._log_api_call(api_url, None, elapsed_ms, False, f"Unexpected: {type(exc).__name__}")
            return False, "Unexpected error communicating with sandbox API.", []

    async def test_connection(self, url: str, key: str, timeout_sec: float = 4.0) -> tuple[bool, str, float]:
        """Test reachability of an authorized sandbox API. Returns (success, details, response_time_ms)."""
        if not self.validate_url(url):
            return False, "Invalid URL scheme or format. Must be http:// or https://", 0.0

        headers = {"Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"

        start_time = time.monotonic()
        try:
            timeout = aiohttp.ClientTimeout(total=timeout_sec)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=headers, allow_redirects=False) as resp:
                    elapsed_ms = (time.monotonic() - start_time) * 1000
                    await self._log_api_call(url, resp.status, elapsed_ms, resp.status < 500, None)
                    return True, f"Connected successfully (HTTP {resp.status})", round(elapsed_ms, 2)
        except asyncio.TimeoutError:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            return False, "Connection timed out", round(elapsed_ms, 2)
        except Exception as exc:
            elapsed_ms = (time.monotonic() - start_time) * 1000
            return False, f"Connection failed: {type(exc).__name__}", round(elapsed_ms, 2)

    async def _log_api_call(
        self,
        endpoint: str,
        status_code: int | None,
        response_time_ms: float,
        success: bool,
        error_message: str | None,
    ) -> None:
        try:
            await self.db.execute(
                """
                INSERT INTO gen_api_logs (endpoint, status_code, response_time_ms, success, error_message, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    endpoint[:150],
                    status_code,
                    round(response_time_ms, 2),
                    1 if success else 0,
                    (error_message or "")[:200],
                    utc_now_iso(),
                ),
            )
        except Exception as exc:
            logger.warning("Failed to log API call: %s", exc)


# ==========================================================================
# Service: Gen
# ==========================================================================

class GenService:
    def __init__(
        self,
        db: Database,
        api_service: GenApiService,
        vip_service: VipService,
    ) -> None:
        self.db = db
        self.api_service = api_service
        self.vip_service = vip_service

    async def get_gen_user_data(self, user_id: int) -> dict | None:
        return await self.db.fetchone(
            """
            SELECT telegram_id, username, first_name, is_vip, vip_is_permanent, vip_expires_at,
                   gen_balance, gen_last_daily_bonus_at, gen_referral_count,
                   gen_total_earned, gen_total_spent, status, created_at
            FROM users
            WHERE telegram_id = ?
            """,
            (user_id,),
        )

    async def add_points(
        self,
        user_id: int,
        amount: int,
        tx_type: str,
        description: str,
        ref_key: str | None = None,
    ) -> tuple[bool, int]:
        """Atomically add Gen Points to a user. Returns (success, new_balance)."""
        if amount <= 0:
            return False, 0
        now = utc_now_iso()
        try:
            async with self.db.transaction() as conn:
                async with conn.execute(
                    "SELECT gen_balance, gen_total_earned FROM users WHERE telegram_id = ?",
                    (user_id,),
                ) as cur:
                    row = await cur.fetchone()
                if row is None:
                    return False, 0

                new_balance = int(row["gen_balance"]) + amount
                new_earned = int(row["gen_total_earned"]) + amount
                await conn.execute(
                    """
                    UPDATE users
                    SET gen_balance = ?, gen_total_earned = ?, updated_at = ?
                    WHERE telegram_id = ?
                    """,
                    (new_balance, new_earned, now, user_id),
                )
                await conn.execute(
                    """
                    INSERT INTO gen_transactions (
                        user_id, amount, balance_after, tx_type, description, ref_key, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, amount, new_balance, tx_type, description, ref_key, now),
                )
                return True, new_balance
        except sqlite3.IntegrityError:
            logger.warning("Duplicate ref_key blocked in gen_transactions: %s", ref_key)
            return False, 0

    async def deduct_points(
        self,
        user_id: int,
        amount: int,
        tx_type: str,
        description: str,
        ref_key: str | None = None,
    ) -> tuple[bool, int]:
        """Atomically deduct Gen Points, strictly preventing negative balances."""
        if amount < 0:
            return False, 0
        if amount == 0:
            user = await self.get_gen_user_data(user_id)
            return (user is not None), (int(user["gen_balance"]) if user else 0)

        now = utc_now_iso()
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT gen_balance, gen_total_spent FROM users WHERE telegram_id = ?",
                (user_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False, 0

            current = int(row["gen_balance"])
            if current < amount:
                return False, current

            new_balance = current - amount
            new_spent = int(row["gen_total_spent"]) + amount
            await conn.execute(
                """
                UPDATE users
                SET gen_balance = ?, gen_total_spent = ?, updated_at = ?
                WHERE telegram_id = ?
                """,
                (new_balance, new_spent, now, user_id),
            )
            await conn.execute(
                """
                INSERT INTO gen_transactions (
                    user_id, amount, balance_after, tx_type, description, ref_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, -amount, new_balance, tx_type, description, ref_key, now),
            )
            return True, new_balance

    async def claim_daily_bonus(self, user_id: int) -> tuple[bool, int, int, str]:
        """Claim Daily Gen Bonus (default 10 Gen Points).

        Returns (success, amount, remaining_seconds, status_code).
        status_code in {'claimed', 'disabled', 'cooldown', 'not_found'}.
        """
        enabled = await self.db.get_bool_setting("gen_daily_bonus_enabled", True)
        if not enabled:
            return False, 0, 0, "disabled"

        reward = await self.db.get_int_setting("gen_daily_bonus_amount", 10)
        reward = max(0, reward)
        now_dt = utc_now()
        now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT gen_balance, gen_total_earned, gen_last_daily_bonus_at FROM users WHERE telegram_id = ?",
                (user_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False, 0, 0, "not_found"

            last_claim_str = row["gen_last_daily_bonus_at"]
            last_dt = parse_iso(last_claim_str)
            if last_dt is not None:
                next_dt = last_dt + timedelta(hours=24)
                if now_dt < next_dt:
                    remaining = int((next_dt - now_dt).total_seconds())
                    return False, 0, max(1, remaining), "cooldown"

            new_balance = int(row["gen_balance"]) + reward
            new_earned = int(row["gen_total_earned"]) + reward

            await conn.execute(
                """
                UPDATE users
                SET gen_balance = ?, gen_total_earned = ?, gen_last_daily_bonus_at = ?, updated_at = ?
                WHERE telegram_id = ?
                """,
                (new_balance, new_earned, now_iso, now_iso, user_id),
            )
            await conn.execute(
                """
                INSERT INTO gen_transactions (
                    user_id, amount, balance_after, tx_type, description, ref_key, created_at
                ) VALUES (?, ?, ?, 'gen_daily_bonus', ?, NULL, ?)
                """,
                (user_id, reward, new_balance, f"Daily Gen Bonus (+{reward} pts)", now_iso),
            )
            return True, reward, 0, "claimed"

    async def get_effective_cost(self, user_id: int, quantity: int) -> int:
        unit_cost = await self.db.get_int_setting("gen_operation_cost", 1)
        raw_total = unit_cost * quantity
        if raw_total <= 0:
            return 0
        if await self.vip_service.is_vip_active(user_id):
            return 0
        return raw_total

    async def generate_records(
        self, user_id: int, network: str, quantity: int
    ) -> tuple[bool, str, list[str], int, int]:
        """Run sandbox test generation. Charges 0 points on failure/timeout.

        Returns (success, message, records, points_charged, remaining_balance).
        """
        # 1. Check if generator is enabled
        enabled = await self.db.get_bool_setting("gen_enabled", True)
        user_row = await self.get_gen_user_data(user_id)
        balance = int(user_row["gen_balance"]) if user_row else 0
        if not enabled:
            return False, "CC Gen is currently disabled by administrator.", [], 0, balance

        # 2. Check VIP access restriction
        is_vip = await self.vip_service.is_vip_active(user_id)
        vip_only = await self.db.get_bool_setting("gen_vip_access_only", False)
        if vip_only and not is_vip:
            return False, "CC Gen is currently reserved for VIP members.", [], 0, balance

        # 3. Batch limits
        max_batch = await self.db.get_int_setting("gen_max_batch", 10)
        quantity = max(1, min(quantity, max_batch))

        # 4. Check points balance (VIPs have unlimited Gen Points)
        cost = 0 if is_vip else await self.get_effective_cost(user_id, quantity)
        if not is_vip and balance < cost:
            return False, f"Insufficient Gen Points. Need {cost}, you have {balance}.", [], 0, balance

        # 5. Call API service (or local sandbox fallback)
        ok, msg, records = await self.api_service.fetch_test_records(network, quantity)

        # 6. If failed or timed out: charge 0 points!
        if not ok or not records:
            await self._record_usage(
                user_id=user_id,
                network=network,
                quantity=quantity,
                points_charged=0,
                status="failed",
                details=f"Provider error: {msg}",
            )
            return False, f"Generation failed: {msg}. (0 Gen Points charged)", [], 0, balance

        # 7. Deduct points atomically (bypass deduction for VIPs)
        if is_vip or cost == 0:
            new_bal = balance
        else:
            ref_key = f"gen_run:{user_id}:{utc_now().timestamp()}"
            charged_ok, new_bal = await self.deduct_points(
                user_id=user_id,
                amount=cost,
                tx_type="gen_usage",
                description=f"Generated {quantity} {network.title()} sandbox record(s)",
                ref_key=ref_key,
            )
            if not charged_ok:
                return False, "Failed to deduct Gen Points. Operation cancelled.", [], 0, balance

        await self._record_usage(
            user_id=user_id,
            network=network,
            quantity=len(records),
            points_charged=cost,
            status="success",
            details=f"Generated {len(records)} test records",
        )
        return True, "Success", records, cost, new_bal

    async def _record_usage(
        self,
        user_id: int,
        network: str,
        quantity: int,
        points_charged: int,
        status: str,
        details: str,
    ) -> None:
        try:
            await self.db.execute(
                """
                INSERT INTO gen_usage_history (
                    user_id, network, quantity, points_charged, status, details, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, network, quantity, points_charged, status, details[:200], utc_now_iso()),
            )
        except Exception as exc:
            logger.warning("Failed to record gen usage: %s", exc)

    async def get_gen_referral_summary(self, user_id: int) -> dict:
        row = await self.db.fetchone(
            """
            SELECT COUNT(*) AS total_count, COALESCE(SUM(reward_amount), 0) AS total_earned
            FROM gen_referrals
            WHERE referrer_id = ?
            """,
            (user_id,),
        )
        recent = await self.db.fetchall(
            """
            SELECT r.referred_id, r.reward_amount, r.created_at, u.username, u.first_name
            FROM gen_referrals r
            LEFT JOIN users u ON u.telegram_id = r.referred_id
            WHERE r.referrer_id = ?
            ORDER BY r.id DESC
            LIMIT 5
            """,
            (user_id,),
        )
        return {
            "total_count": int(row["total_count"]) if row else 0,
            "total_earned": int(row["total_earned"]) if row else 0,
            "recent": recent,
        }

    async def get_transactions(self, user_id: int, limit: int = 6, offset: int = 0) -> list[dict]:
        return await self.db.fetchall(
            """
            SELECT * FROM gen_transactions
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (user_id, limit, offset),
        )

    async def count_transactions(self, user_id: int) -> int:
        row = await self.db.fetchone(
            "SELECT COUNT(*) AS cnt FROM gen_transactions WHERE user_id = ?", (user_id,)
        )
        return int(row["cnt"]) if row else 0

    async def get_stats(self) -> dict:
        row = await self.db.fetchone(
            """
            SELECT
                COUNT(CASE WHEN gen_balance > 0 THEN 1 END) AS active_gen_users,
                COALESCE(SUM(gen_balance), 0) AS circulation,
                COALESCE(SUM(gen_total_earned), 0) AS total_earned,
                COALESCE(SUM(gen_total_spent), 0) AS total_spent
            FROM users
            """
        )
        usage_row = await self.db.fetchone(
            """
            SELECT
                COUNT(*) AS total_operations,
                COALESCE(SUM(quantity), 0) AS total_records_generated,
                COALESCE(SUM(points_charged), 0) AS total_points_spent
            FROM gen_usage_history
            WHERE status = 'success'
            """
        )
        ref_row = await self.db.fetchone(
            "SELECT COUNT(*) AS total_refs, COALESCE(SUM(reward_amount), 0) AS total_ref_points FROM gen_referrals"
        )
        return {
            "active_gen_users": int(row["active_gen_users"] or 0) if row else 0,
            "circulation": int(row["circulation"] or 0) if row else 0,
            "total_earned": int(row["total_earned"] or 0) if row else 0,
            "total_spent": int(row["total_spent"] or 0) if row else 0,
            "total_operations": int(usage_row["total_operations"] or 0) if usage_row else 0,
            "total_records_generated": int(usage_row["total_records_generated"] or 0) if usage_row else 0,
            "total_refs": int(ref_row["total_refs"] or 0) if ref_row else 0,
            "total_ref_points": int(ref_row["total_ref_points"] or 0) if ref_row else 0,
        }


# ==========================================================================
# Service: Payment
# ==========================================================================

# Predefined sandbox test packages: key -> (label, amount_cents, currency, credits_amount)
PAYMENT_PACKAGES: dict[str, tuple[str, int, str, int]] = {
    "starter": ("Starter (100 Credits — $5.00)", 500, "usd", 100),
    "pro": ("Pro (300 Credits — $12.00)", 1200, "usd", 300),
    "max": ("Max (750 Credits — $25.00)", 2500, "usd", 750),
}

VALID_STATUSES = {"pending", "paid", "failed", "cancelled", "expired"}


@dataclass(frozen=True)
class PaymentResult:
    ok: bool
    message: str
    session_id: str = ""
    checkout_url: str = ""
    status: str = ""
    credits_awarded: int = 0


class PaymentService:
    """Async Stripe-compatible Sandbox/Test Payment API service."""

    def __init__(
        self,
        db: Database,
        credit_service: CreditService,
        *,
        enabled: bool = False,
        provider: str = "stripe_test",
        api_base_url: str = "https://api.stripe.com/v1",
        api_key: str = "",
        webhook_secret: str = "",
        timeout_sec: float = 10.0,
        success_url: str = "https://t.me",
        cancel_url: str = "https://t.me",
        max_retries: int = 2,
    ) -> None:
        self.db = db
        self.credit_service = credit_service
        self.enabled = enabled
        self.provider = provider
        self.api_base_url = api_base_url.rstrip("/")
        self.api_key = api_key
        self.webhook_secret = webhook_secret
        self.timeout_sec = timeout_sec
        self.success_url = success_url
        self.cancel_url = cancel_url
        self.max_retries = max(0, max_retries)

    def is_enabled(self) -> bool:
        return bool(self.enabled)

    def is_configured(self) -> bool:
        if not self.enabled or not self.api_key:
            return False
        parsed = urlparse(self.api_base_url)
        if parsed.scheme != "https" or not parsed.netloc:
            return False
        # Enforce test/sandbox key prefix to prevent accidental live-mode usage
        return self.api_key.startswith(("sk_test_", "rk_test_"))

    def get_public_status(self) -> dict[str, Any]:
        """Return non-sensitive status metadata for authorized admins."""
        return {
            "enabled": self.enabled,
            "configured": self.is_configured(),
            "provider": self.provider,
            "api_base_url": self.api_base_url,
            "has_api_key": bool(self.api_key),
            "has_webhook_secret": bool(self.webhook_secret),
            "timeout_sec": self.timeout_sec,
        }

    async def _request_with_retry(
        self,
        method: str,
        endpoint: str,
        *,
        data: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[bool, int, dict[str, Any] | None, str]:
        """Execute an async HTTP request with safe retries on 429/5xx/network/timeout."""
        url = f"{self.api_base_url}/{endpoint.lstrip('/')}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        if idempotency_key and method.upper() == "POST":
            headers["Idempotency-Key"] = idempotency_key

        timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
        last_err = "Unknown error"

        for attempt in range(self.max_retries + 1):
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.request(
                        method.upper(), url, data=data, headers=headers
                    ) as resp:
                        status_code = resp.status
                        try:
                            body = await resp.json(content_type=None)
                        except Exception:
                            body = None

                        if 200 <= status_code < 300:
                            if not isinstance(body, dict):
                                return False, status_code, None, "Invalid response format from payment provider."
                            return True, status_code, body, "OK"

                        if status_code == 429 or 500 <= status_code < 600:
                            last_err = (
                                "Payment provider rate limit reached."
                                if status_code == 429
                                else f"Payment provider temporary error (HTTP {status_code})."
                            )
                            logger.warning(
                                "Payment API %s %s returned HTTP %s (attempt %d/%d)",
                                method,
                                endpoint,
                                status_code,
                                attempt + 1,
                                self.max_retries + 1,
                            )
                            if attempt < self.max_retries:
                                await asyncio.sleep(0.5 * (2**attempt))
                                continue
                            return False, status_code, body if isinstance(body, dict) else None, last_err

                        # Non-retryable 4xx error — extract safe error message
                        err_msg = f"Payment request rejected (HTTP {status_code})."
                        if isinstance(body, dict) and isinstance(body.get("error"), dict):
                            provider_type = str(body["error"].get("type", "")).strip()
                            if provider_type:
                                err_msg = f"Payment request rejected ({provider_type})."
                        logger.warning("Payment API %s %s rejected: HTTP %s", method, endpoint, status_code)
                        return False, status_code, body if isinstance(body, dict) else None, err_msg

            except asyncio.TimeoutError:
                last_err = "Payment provider request timed out."
                logger.warning(
                    "Payment API %s %s timed out (attempt %d/%d)",
                    method,
                    endpoint,
                    attempt + 1,
                    self.max_retries + 1,
                )
            except aiohttp.ClientError as exc:
                last_err = "Network error communicating with payment provider."
                logger.warning(
                    "Payment API %s %s network error (%s) (attempt %d/%d)",
                    method,
                    endpoint,
                    type(exc).__name__,
                    attempt + 1,
                    self.max_retries + 1,
                )

            if attempt < self.max_retries:
                await asyncio.sleep(0.5 * (2**attempt))

        return False, 0, None, last_err

    async def create_test_payment_session(
        self,
        user_id: int,
        amount_cents: int,
        currency: str,
        credits_amount: int,
        idempotency_key: str | None = None,
    ) -> PaymentResult:
        """Create a sandbox checkout session and record it in SQLite."""
        if not self.is_enabled():
            return PaymentResult(ok=False, message="Payments are currently disabled.")
        if not self.is_configured():
            return PaymentResult(
                ok=False,
                message="Payment sandbox is not properly configured.",
            )
        if amount_cents <= 0 or credits_amount <= 0:
            return PaymentResult(ok=False, message="Invalid payment amount or credit quantity.")

        clean_currency = (currency or "usd").strip().lower()
        idem_key = (idempotency_key or f"pay_{user_id}_{uuid.uuid4().hex}").strip()

        # Prevent duplicate session creation for the same idempotency_key
        existing = await self.db.fetchone(
            "SELECT * FROM payment_sessions WHERE idempotency_key = ?", (idem_key,)
        )
        if existing is not None:
            return PaymentResult(
                ok=True,
                message="Existing payment session retrieved.",
                session_id=existing["session_id"],
                checkout_url=existing.get("checkout_url") or "",
                status=existing["status"],
            )

        payload = {
            "mode": "payment",
            "success_url": self.success_url,
            "cancel_url": self.cancel_url,
            "client_reference_id": str(user_id),
            "line_items[0][price_data][currency]": clean_currency,
            "line_items[0][price_data][unit_amount]": str(amount_cents),
            "line_items[0][price_data][product_data][name]": f"CC Checker X Sandbox ({credits_amount} Credits)",
            "line_items[0][quantity]": "1",
            "metadata[user_id]": str(user_id),
            "metadata[credits_amount]": str(credits_amount),
            "metadata[environment]": "sandbox",
            "metadata[local_idempotency_key]": idem_key,
        }

        ok, _, body, msg = await self._request_with_retry(
            "POST",
            "/checkout/sessions",
            data=payload,
            idempotency_key=idem_key,
        )
        if not ok or body is None:
            return PaymentResult(ok=False, message=msg)

        session_id = str(body.get("id", "")).strip()
        checkout_url = str(body.get("url", "")).strip()
        if not session_id or not checkout_url:
            logger.error("Payment API returned incomplete session payload (missing id or url).")
            return PaymentResult(
                ok=False,
                message="Payment provider returned an incomplete session response.",
            )

        now = utc_now_iso()
        await self.db.execute(
            """
            INSERT INTO payment_sessions (
                user_id, provider, session_id, idempotency_key,
                amount_cents, currency, credits_amount, status,
                checkout_url, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (
                user_id,
                self.provider,
                session_id,
                idem_key,
                amount_cents,
                clean_currency,
                credits_amount,
                checkout_url,
                now,
                now,
            ),
        )
        logger.info("Created sandbox payment session %s for user %s", session_id, user_id)
        return PaymentResult(
            ok=True,
            message="Test payment session created.",
            session_id=session_id,
            checkout_url=checkout_url,
            status="pending",
        )

    @staticmethod
    def _map_provider_status(body: dict[str, Any]) -> str:
        status = str(body.get("status", "")).lower()
        payment_status = str(body.get("payment_status", "")).lower()
        if payment_status == "paid" or status == "complete" and payment_status == "paid":
            return "paid"
        if status == "expired":
            return "expired"
        if payment_status in ("unpaid", "no_payment_required") and status == "open":
            return "pending"
        if status in ("canceled", "cancelled"):
            return "cancelled"
        return "pending"

    async def _fulfill_session_if_paid(
        self, session_id: str, new_status: str, payment_intent_id: str | None = None
    ) -> tuple[bool, int]:
        """Atomically update session status and award credits once if paid."""
        if new_status not in VALID_STATUSES:
            new_status = "pending"

        now = utc_now_iso()
        awarded = 0
        user_id: int | None = None

        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM payment_sessions WHERE session_id = ?", (session_id,)
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return False, 0

            row_dict = dict(row)
            user_id = int(row_dict["user_id"])
            already_fulfilled = row_dict["fulfilled_at"] is not None

            if new_status == "paid" and not already_fulfilled:
                credits_amt = int(row_dict["credits_amount"])
                # Session state, balance and ledger commit or roll back together.
                async with conn.execute("SELECT balance FROM users WHERE telegram_id = ?", (user_id,)) as cur:
                    user_row = await cur.fetchone()
                if user_row is None:
                    return False, 0
                new_balance = int(user_row["balance"]) + credits_amt
                await conn.execute("UPDATE users SET balance = ?, updated_at = ? WHERE telegram_id = ?", (new_balance, now, user_id))
                await conn.execute(
                    """INSERT INTO transactions
                    (user_id, amount, balance_after, tx_type, description, ref_key, created_at)
                    VALUES (?, ?, ?, 'payment_sandbox', ?, ?, ?)""",
                    (user_id, credits_amt, new_balance, f"Sandbox top-up ({session_id[:16]})", f"payment:{session_id}", now),
                )
                await conn.execute(
                    """UPDATE payment_sessions SET status = 'paid', updated_at = ?, fulfilled_at = ?,
                    payment_intent_id = COALESCE(?, payment_intent_id)
                    WHERE session_id = ? AND fulfilled_at IS NULL""",
                    (now, now, payment_intent_id, session_id),
                )
                awarded = credits_amt
            elif row_dict["status"] != "paid":
                await conn.execute(
                    """UPDATE payment_sessions SET status = ?, updated_at = ?,
                    payment_intent_id = COALESCE(?, payment_intent_id) WHERE session_id = ?""",
                    (new_status, now, payment_intent_id, session_id),
                )
        if awarded > 0:
            logger.info("Fulfilled %d credits for session %s (user %s)", awarded, session_id, user_id)

        return True, awarded

    async def check_payment_status(self, user_id: int, session_id: str) -> PaymentResult:
        """Query provider for current session status and fulfill credits if paid."""
        if not self.is_enabled():
            return PaymentResult(ok=False, message="Payments are currently disabled.")
        if not self.is_configured():
            return PaymentResult(ok=False, message="Payment sandbox is not properly configured.")

        row = await self.db.fetchone(
            "SELECT * FROM payment_sessions WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        )
        if row is None:
            return PaymentResult(ok=False, message="Payment session not found.")

        if row["status"] == "paid" and row["fulfilled_at"] is not None:
            return PaymentResult(
                ok=True,
                message="Payment already completed.",
                session_id=session_id,
                checkout_url=row.get("checkout_url") or "",
                status="paid",
            )

        ok, _, body, msg = await self._request_with_retry(
            "GET", f"/checkout/sessions/{session_id}"
        )
        if not ok or body is None:
            return PaymentResult(ok=False, message=msg, session_id=session_id, status=row["status"])

        mapped = self._map_provider_status(body)
        _, awarded = await self._fulfill_session_if_paid(session_id, mapped)

        return PaymentResult(
            ok=True,
            message=f"Payment status: {mapped}",
            session_id=session_id,
            checkout_url=row.get("checkout_url") or "",
            status=mapped,
            credits_awarded=awarded,
        )

    def verify_webhook_signature(
        self, payload: bytes, signature_header: str, tolerance_sec: int = 300
    ) -> bool:
        """Verify Stripe-style HMAC-SHA256 webhook signature (t=...,v1=...)."""
        if not self.webhook_secret or not signature_header:
            return False

        timestamp: int | None = None
        signatures: list[str] = []
        for part in signature_header.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k, v = k.strip(), v.strip()
            if k == "t":
                try:
                    timestamp = int(v)
                except ValueError:
                    return False
            elif k == "v1":
                signatures.append(v)

        if timestamp is None or not signatures:
            return False

        if abs(int(time.time()) - timestamp) > tolerance_sec:
            return False

        signed_payload = f"{timestamp}.".encode("utf-8") + payload
        expected = hmac.new(
            self.webhook_secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()

        return any(hmac.compare_digest(expected, sig) for sig in signatures)

    async def process_signed_webhook(
        self, payload: bytes, signature_header: str
    ) -> tuple[bool, str]:
        """Validate webhook signature and process payment lifecycle events."""
        if not self.is_enabled():
            return False, "Payments are disabled."
        if not self.verify_webhook_signature(payload, signature_header):
            logger.warning("Rejected webhook with invalid or expired signature.")
            return False, "Invalid webhook signature."

        try:
            event = json.loads(payload.decode("utf-8"))
        except Exception:
            return False, "Invalid JSON payload."

        if not isinstance(event, dict):
            return False, "Invalid event structure."

        event_type = str(event.get("type", "")).strip()
        data_obj = (event.get("data") or {}).get("object") or {}
        if not isinstance(data_obj, dict):
            return False, "Missing event object."

        session_id = str(data_obj.get("id", "")).strip()
        if not session_id:
            return False, "Missing session identifier."

        if event_type == "checkout.session.completed":
            payment_status = str(data_obj.get("payment_status", "paid")).lower()
            target_status = "paid" if payment_status == "paid" else "pending"
            pi_id = str(data_obj.get("payment_intent") or "").strip() or None
            found, _ = await self._fulfill_session_if_paid(session_id, target_status, pi_id)
            return (True, "Processed completed session.") if found else (False, "Unknown session.")

        if event_type == "checkout.session.async_payment_failed":
            found, _ = await self._fulfill_session_if_paid(session_id, "failed")
            return (True, "Processed failed payment.") if found else (False, "Unknown session.")

        if event_type == "payment_intent.payment_failed":
            metadata = data_obj.get("metadata") or {}
            local_key = str(metadata.get("local_idempotency_key") or "").strip() if isinstance(metadata, dict) else ""
            async with self.db.conn.execute(
                """SELECT session_id FROM payment_sessions
                WHERE payment_intent_id = ? OR (? != '' AND idempotency_key = ?)
                LIMIT 1""",
                (session_id, local_key, local_key),
            ) as cur:
                linked = await cur.fetchone()
            if linked is None:
                return False, "PaymentIntent is not linked to a checkout session."
            found, _ = await self._fulfill_session_if_paid(str(linked["session_id"]), "failed")
            return (True, "Processed failed payment.") if found else (False, "Unknown session.")

        if event_type == "checkout.session.expired":
            found, _ = await self._fulfill_session_if_paid(session_id, "expired")
            return (True, "Processed expired session.") if found else (False, "Unknown session.")

        return True, f"Ignored unhandled event type: {event_type}"

    async def get_user_sessions(self, user_id: int, limit: int = 5) -> list[dict]:
        return await self.db.fetchall(
            "SELECT * FROM payment_sessions WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        )


# ==========================================================================
# Middleware: Throttle
# ==========================================================================

class ThrottleMiddleware(BaseMiddleware):
    def __init__(self, max_events: int = 12, window_seconds: float = 10.0) -> None:
        self.limiter = SlidingWindowRateLimiter(max_events, window_seconds)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None and not self.limiter.allow(user.id):
            if isinstance(event, CallbackQuery):
                await event.answer("⏳ Slow down! Too many requests.", show_alert=False)
            elif isinstance(event, Message):
                await event.answer("⏳ You are sending messages too fast. Please wait a moment.")
            return None
        return await handler(event, data)


# ==========================================================================
# Middleware: Auth
# ==========================================================================

class AccessControlMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)

        db = data["db"]
        user_service = data["user_service"]
        admin_service = data["admin_service"]

        is_admin = await admin_service.is_admin(user.id)

        if not is_admin and await user_service.is_banned(user.id):
            msg = "🚫 Your account has been suspended. Contact support if you believe this is a mistake."
            if isinstance(event, CallbackQuery):
                await event.answer(msg, show_alert=True)
            elif isinstance(event, Message):
                await event.answer(msg)
            return None

        if not is_admin and await db.get_bool_setting("maintenance_mode", False):
            msg = "🛠 <b>CC Checker X</b> is currently under maintenance. Please check back shortly!"
            if isinstance(event, CallbackQuery):
                await event.answer("🛠 Bot is under maintenance.", show_alert=True)
            elif isinstance(event, Message):
                await event.answer(msg, parse_mode="HTML")
            return None

        return await handler(event, data)


# ==========================================================================
# Keyboards: Inline
# ==========================================================================

def back_home_kb(back_cb: str = "menu:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⬅️ Back", callback_data=back_cb),
                InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home"),
            ]
        ]
    )


def cancel_kb(cancel_cb: str = "menu:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data=cancel_cb)]
        ]
    )


def pagination_kb(
    prefix: str, page: int, total_pages: int, back_cb: str = "menu:home"
) -> InlineKeyboardMarkup:
    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(text="⬅️ Prev", callback_data=f"{prefix}:{page - 1}")
        )
    nav_row.append(
        InlineKeyboardButton(text=f"📄 {page + 1}/{max(1, total_pages)}", callback_data="noop")
    )
    if page + 1 < total_pages:
        nav_row.append(
            InlineKeyboardButton(text="Next ➡️", callback_data=f"{prefix}:{page + 1}")
        )

    rows = [nav_row] if total_pages > 1 else []
    rows.append([InlineKeyboardButton(text="🏠 Main Menu", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_kb(yes_cb: str, no_cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Confirm", callback_data=yes_cb),
                InlineKeyboardButton(text="❌ Cancel", callback_data=no_cb),
            ]
        ]
    )


# ==========================================================================
# Keyboards: Main Menu
# ==========================================================================

def main_menu_kb(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="👤 Profile", callback_data="menu:profile"),
            InlineKeyboardButton(text="💰 Balance", callback_data="menu:balance"),
        ],
        [
            InlineKeyboardButton(text="🔍 Single Check", callback_data="menu:single_check"),
            InlineKeyboardButton(text="📂 Bulk Check", callback_data="menu:bulk_check"),
        ],
        [
            InlineKeyboardButton(text="✨ CC Gen", callback_data="menu:gen"),
            InlineKeyboardButton(text="🎁 Daily Bonus", callback_data="menu:bonus"),
        ],
        [
            InlineKeyboardButton(text="🤝 Refer & Earn", callback_data="menu:referral"),
            InlineKeyboardButton(text="🏆 Leaderboard", callback_data="menu:leaderboard"),
        ],
        [
            InlineKeyboardButton(text="🎟 Redeem Code", callback_data="menu:redeem"),
            InlineKeyboardButton(text="📜 History", callback_data="menu:history:0"),
        ],
    ]
    if is_admin:
        rows.append(
            [
                InlineKeyboardButton(text="💬 Support", callback_data="menu:support"),
                InlineKeyboardButton(text="👑 Admin Panel", callback_data="admin:home"),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(text="💬 Support", callback_data="menu:support"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ==========================================================================
# Keyboards: Gen Menu
# ==========================================================================

def gen_menu_kb() -> InlineKeyboardMarkup:
    """CC Gen submenu keyboard."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💳 Visa", callback_data="gen:net:visa"),
                InlineKeyboardButton(text="💳 Mastercard", callback_data="gen:net:mastercard"),
            ],
            [
                InlineKeyboardButton(text="💳 American Express", callback_data="gen:net:amex"),
                InlineKeyboardButton(text="💳 Discover", callback_data="gen:net:discover"),
            ],
            [
                InlineKeyboardButton(text="🪪 Other Networks", callback_data="gen:net:other"),
                InlineKeyboardButton(text="💰 Gen Balance", callback_data="gen:balance"),
            ],
            [
                InlineKeyboardButton(text="🎁 Daily Gen Bonus", callback_data="gen:bonus"),
                InlineKeyboardButton(text="🤝 Refer & Earn", callback_data="gen:referral"),
            ],
            [
                InlineKeyboardButton(text="⬅️ Back to Main Menu", callback_data="menu:home"),
            ],
        ]
    )


def gen_network_kb(net_key: str, unit_cost: int, max_batch: int) -> InlineKeyboardMarkup:
    """Network-specific quantity selection keyboard."""
    batch_options = [1, 3, 5, 10]
    batch_options = [b for b in batch_options if b <= max_batch]
    if not batch_options:
        batch_options = [1]

    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []
    for qty in batch_options:
        cost = unit_cost * qty
        lbl = f"⚡ {qty} ({cost} pt{'s' if cost != 1 else ''})"
        current_row.append(
            InlineKeyboardButton(text=lbl, callback_data=f"gen:run:{net_key}:{qty}")
        )
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)

    rows.append(
        [
            InlineKeyboardButton(text="⬅️ Back to CC Gen", callback_data="menu:gen"),
            InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def gen_balance_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📜 Gen History", callback_data="gen:history:0"),
                InlineKeyboardButton(text="🎁 Daily Gen Bonus", callback_data="gen:bonus"),
            ],
            [
                InlineKeyboardButton(text="🤝 Gen Refer & Earn", callback_data="gen:referral"),
                InlineKeyboardButton(text="⬅️ Back to CC Gen", callback_data="menu:gen"),
            ],
        ]
    )


def gen_result_kb(net_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚡ Generate More", callback_data=f"gen:net:{net_key}"),
                InlineKeyboardButton(text="💰 Gen Balance", callback_data="gen:balance"),
            ],
            [
                InlineKeyboardButton(text="⬅️ CC Gen Menu", callback_data="menu:gen"),
                InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home"),
            ],
        ]
    )


# ==========================================================================
# Keyboards: Admin Menu
# ==========================================================================

def admin_home_kb(perms: set[str], is_owner: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    row1: list[InlineKeyboardButton] = []
    if is_owner or "view_stats" in perms:
        row1.append(InlineKeyboardButton(text="📊 Refresh Stats", callback_data="admin:home"))
    if is_owner or "search_users" in perms:
        row1.append(InlineKeyboardButton(text="🔍 Search User", callback_data="admin:search_user"))
    if row1:
        rows.append(row1)

    row2: list[InlineKeyboardButton] = []
    if is_owner or "manage_codes" in perms:
        row2.append(InlineKeyboardButton(text="🎟 Redeem Codes", callback_data="admin:codes"))
    if is_owner or "manage_vip" in perms:
        row2.append(InlineKeyboardButton(text="👑 VIP Members", callback_data="admin:vip_list"))
    if row2:
        rows.append(row2)

    row3: list[InlineKeyboardButton] = []
    if is_owner or "broadcast" in perms:
        row3.append(InlineKeyboardButton(text="📢 Broadcast", callback_data="admin:broadcast"))
    if is_owner or "manage_settings" in perms:
        row3.append(InlineKeyboardButton(text="⚙️ Settings", callback_data="admin:settings"))
    if row3:
        rows.append(row3)

    row4: list[InlineKeyboardButton] = []
    if is_owner or "view_stats" in perms:
        row4.append(InlineKeyboardButton(text="📜 Audit Logs", callback_data="admin:audit:0"))
    if is_owner or "manage_admins" in perms:
        row4.append(InlineKeyboardButton(text="🛡 Admin Mgmt", callback_data="admin:admins"))
    if row4:
        rows.append(row4)

    if is_owner or "manage_settings" in perms:
        rows.append(
            [InlineKeyboardButton(text="💾 Backup DB Now", callback_data="admin:backup_now")]
        )

    if is_owner or "manage_gen" in perms:
        rows.append(
            [InlineKeyboardButton(text="✨ Gen Management", callback_data="admin:gen_home")]
        )

    rows.append([InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_user_actions_kb(
    target_id: int, is_banned: bool, is_vip: bool, perms: set[str], is_owner: bool
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if is_owner or "manage_credits" in perms:
        rows.append(
            [
                InlineKeyboardButton(
                    text="➕ Add Credits", callback_data=f"admin:u_add_cr:{target_id}"
                ),
                InlineKeyboardButton(
                    text="➖ Remove Credits", callback_data=f"admin:u_rem_cr:{target_id}"
                ),
            ]
        )
    if is_owner or "manage_vip" in perms:
        vip_row = [
            InlineKeyboardButton(
                text="⏳ Grant Temp VIP", callback_data=f"admin:u_vip_temp:{target_id}"
            ),
            InlineKeyboardButton(
                text="♾ Grant Perm VIP", callback_data=f"admin:u_vip_perm:{target_id}"
            ),
        ]
        rows.append(vip_row)
        if is_vip:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="❌ Revoke VIP", callback_data=f"admin:u_vip_rev:{target_id}"
                    )
                ]
            )
    if is_owner or "ban_users" in perms:
        if is_banned:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="✅ Unban User", callback_data=f"admin:u_unban:{target_id}"
                    )
                ]
            )
        else:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="🚫 Ban User", callback_data=f"admin:u_ban:{target_id}"
                    )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(text="🔍 Search Another", callback_data="admin:search_user"),
            InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_mgmt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Add Admin", callback_data="admin:adm_add"),
                InlineKeyboardButton(text="➖ Remove Admin", callback_data="admin:adm_rem"),
            ],
            [
                InlineKeyboardButton(text="📋 Admin List", callback_data="admin:adm_list"),
                InlineKeyboardButton(text="🔐 Admin Permissions", callback_data="admin:adm_perms"),
            ],
            [InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home")],
        ]
    )


def admin_perms_kb(target_id: int, current_perms: set[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key, label in ADMIN_PERMISSIONS.items():
        mark = "✅" if key in current_perms else "❌"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {label}",
                    callback_data=f"admin:perm_tgl:{target_id}:{key}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data="admin:admins")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_settings_kb(settings: dict[str, str]) -> InlineKeyboardMarkup:
    daily_on = settings.get("daily_bonus_enabled", "1") == "1"
    maint_on = settings.get("maintenance_mode", "0") == "1"
    lb_metric = settings.get("leaderboard_metric", "balance")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🎁 Daily Bonus: {'ON' if daily_on else 'OFF'}",
                    callback_data="admin:set_tgl:daily_bonus_enabled",
                ),
                InlineKeyboardButton(
                    text=f"🛠 Maintenance: {'ON' if maint_on else 'OFF'}",
                    callback_data="admin:set_tgl:maintenance_mode",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"🏆 Leaderboard: {lb_metric.upper()}",
                    callback_data="admin:set_tgl:leaderboard_metric",
                ),
                InlineKeyboardButton(
                    text="💬 Support Contact",
                    callback_data="admin:set_edit:support_contact",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎉 Signup Bonus", callback_data="admin:set_edit:signup_bonus"
                ),
                InlineKeyboardButton(
                    text="🎁 Daily Amount", callback_data="admin:set_edit:daily_bonus_amount"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🤝 Referral Reward", callback_data="admin:set_edit:referral_reward"
                ),
                InlineKeyboardButton(
                    text="👑 VIP Daily Bonus", callback_data="admin:set_edit:vip_daily_bonus_amount"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔍 Single Cost", callback_data="admin:set_edit:single_check_cost"
                ),
                InlineKeyboardButton(
                    text="📂 Bulk Cost/Item", callback_data="admin:set_edit:bulk_check_cost_per_item"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📦 Bulk Max Batch", callback_data="admin:set_edit:bulk_max_batch"
                ),
                InlineKeyboardButton(
                    text="👑 VIP Discount %", callback_data="admin:set_edit:vip_check_discount_pct"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💳 Payment API Status", callback_data="admin:payment_info"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home")],
        ]
    )


def admin_codes_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="➕ Create Code", callback_data="admin:code_create"),
                InlineKeyboardButton(text="📋 List Codes", callback_data="admin:code_list"),
            ],
            [
                InlineKeyboardButton(text="🚫 Disable Code", callback_data="admin:code_disable"),
            ],
            [InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home")],
        ]
    )


def admin_gen_kb(settings: dict[str, str]) -> InlineKeyboardMarkup:
    gen_on = settings.get("gen_enabled", "1") == "1"
    gen_bonus_on = settings.get("gen_daily_bonus_enabled", "1") == "1"
    vip_only = settings.get("gen_vip_access_only", "0") == "1"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✨ Gen: {'ON' if gen_on else 'OFF'}",
                    callback_data="admin:gen_tgl:gen_enabled",
                ),
                InlineKeyboardButton(
                    text=f"🎁 Gen Bonus: {'ON' if gen_bonus_on else 'OFF'}",
                    callback_data="admin:gen_tgl:gen_daily_bonus_enabled",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"👑 VIP Only: {'ON' if vip_only else 'OFF'}",
                    callback_data="admin:gen_tgl:gen_vip_access_only",
                ),
                InlineKeyboardButton(
                    text="📊 Gen Stats", callback_data="admin:gen_stats"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎁 Gen Bonus Amount", callback_data="admin:gen_edit:gen_daily_bonus_amount"
                ),
                InlineKeyboardButton(
                    text="🤝 Gen Referral Reward", callback_data="admin:gen_edit:gen_referral_reward"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⚡ Gen Op Cost", callback_data="admin:gen_edit:gen_operation_cost"
                ),
                InlineKeyboardButton(
                    text="📦 Gen Max Batch", callback_data="admin:gen_edit:gen_max_batch"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="👑 VIP Discount %", callback_data="admin:gen_edit:gen_vip_discount_pct"
                ),
                InlineKeyboardButton(
                    text="📜 Gen TX Logs", callback_data="admin:gen_tx_logs:0"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔗 Configure Sandbox API", callback_data="admin:gen_api_cfg"
                ),
                InlineKeyboardButton(
                    text="🧪 Test API Connection", callback_data="admin:gen_api_test"
                ),
            ],
            [InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home")],
        ]
    )


# ==========================================================================
# Handler: Start
# ==========================================================================

start_router = Router()


def _welcome_text(first_name: str, is_new: bool, bonus: int, ref_credited: bool) -> str:
    safe_name = esc(first_name)
    lines = [f"👋 Welcome, <b>{safe_name}</b>!"]
    if is_new:
        lines.append(f"\n🎉 Account created — <b>+{bonus} credits</b> added to your balance.")
        if ref_credited:
            lines.append("🤝 Your referrer has been rewarded.")
    lines.append("\n<b>CC Checker X</b> — Use the menu below to get started.")
    return "\n".join(lines)


@start_router.message(CommandStart())
async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    user_service: UserService,
    admin_service: AdminService,
    db,
) -> None:
    await state.clear()
    tg_user = message.from_user
    if tg_user is None:
        return

    referrer_id: int | None = None
    if command.args:
        parsed = parse_telegram_id(command.args.strip())
        if parsed and parsed != tg_user.id:
            referrer_id = parsed

    user_row, is_new, ref_credited = await user_service.register_or_update_user(
        telegram_id=tg_user.id,
        username=tg_user.username,
        first_name=tg_user.first_name or "User",
        referrer_id=referrer_id,
    )
    signup_bonus = await db.get_int_setting("signup_bonus", 25)
    is_admin = await admin_service.is_admin(tg_user.id)

    text = _welcome_text(user_row["first_name"], is_new, signup_bonus, ref_credited)
    await message.answer(
        text, reply_markup=main_menu_kb(is_admin=is_admin), parse_mode="HTML"
    )


@start_router.callback_query(F.data == "menu:home")
async def cb_main_menu(
    callback: CallbackQuery,
    state: FSMContext,
    user_service: UserService,
    admin_service: AdminService,
) -> None:
    await state.clear()
    tg_user = callback.from_user
    user_row, _, _ = await user_service.register_or_update_user(
        telegram_id=tg_user.id,
        username=tg_user.username,
        first_name=tg_user.first_name or "User",
    )
    is_admin = await admin_service.is_admin(tg_user.id)
    safe_name = esc(user_row["first_name"])
    text = f"🏠 <b>Main Menu</b>\n\nWelcome back, <b>{safe_name}</b>! Choose an option below."
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=main_menu_kb(is_admin=is_admin), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


@start_router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


# ==========================================================================
# Handler: Profile
# ==========================================================================

profile_router = Router()


@profile_router.callback_query(F.data == "menu:profile")
async def cb_profile(
    callback: CallbackQuery,
    user_service: UserService,
    vip_service: VipService,
) -> None:
    tg_user = callback.from_user
    await vip_service.expire_due_vips()
    user = await user_service.get_user(tg_user.id)
    if user is None:
        user, _, _ = await user_service.register_or_update_user(
            tg_user.id, tg_user.username, tg_user.first_name or "User"
        )

    if user["is_vip"]:
        if user["vip_is_permanent"]:
            vip_text = "👑 VIP (Permanent)"
        else:
            vip_text = f"👑 VIP (Expires: {user['vip_expires_at']} UTC)"
    else:
        vip_text = "Standard Member"

    is_vip = bool(user["is_vip"])
    credits_disp = "Unlimited" if is_vip else f"{user['balance']} credits"
    gen_disp = "Unlimited" if is_vip else f"{user.get('gen_balance', 0)} pts"

    username_disp = f"@{esc(user['username'])}" if user["username"] else "<i>Not set</i>"
    status_disp = "🟢 Active" if user["status"] == "active" else "🔴 Banned"

    text = (
        "👤 <b>User Profile</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>Telegram ID:</b> <code>{user['telegram_id']}</code>\n"
        f"📛 <b>First Name:</b> {esc(user['first_name'])}\n"
        f"🔗 <b>Username:</b> {username_disp}\n"
        f"💰 <b>Balance:</b> <code>{credits_disp}</code>\n"
        f"✨ <b>Gen Points:</b> <code>{gen_disp}</code>\n"
        f"⭐ <b>Membership:</b> {vip_text}\n"
        f"🤝 <b>Referrals:</b> <code>{user['referral_count']}</code>\n"
        f"📊 <b>Status:</b> {status_disp}\n"
        f"📅 <b>Joined:</b> <code>{user['created_at']} UTC</code>"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=back_home_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Balance
# ==========================================================================

balance_router = Router()


@balance_router.callback_query(F.data == "menu:balance")
async def cb_balance(
    callback: CallbackQuery,
    user_service: UserService,
    credit_service: CreditService,
    vip_service: VipService,
    db,
    payment_service=None,
) -> None:
    uid = callback.from_user.id
    user = await user_service.get_user(uid)
    if user is None:
        await callback.answer("Please send /start first.", show_alert=True)
        return

    is_vip = await vip_service.is_vip_active(uid)
    single_cost = await db.get_int_setting("single_check_cost", 1)

    recent = await credit_service.get_transactions(uid, limit=3, offset=0)
    recent_lines = []
    for tx in recent:
        sign = "+" if tx["amount"] >= 0 else ""
        recent_lines.append(
            f"• <code>{sign}{tx['amount']}</code> — {esc(tx['description'])}"
        )
    recent_block = "\n".join(recent_lines) if recent_lines else "<i>No transactions yet.</i>"

    bal_disp = "Unlimited" if is_vip else str(user["balance"])
    cost_disp = "<code>0</code> (👑 VIP)" if is_vip else f"<code>{single_cost}</code> credit(s)"

    text = (
        "💰 <b>Credit Balance</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💳 <b>Credits:</b> <code>{bal_disp}</code>\n"
        f"🔍 <b>Single Check Cost:</b> {cost_disp}\n\n"
        f"<b>Recent Activity:</b>\n{recent_block}"
    )
    rows = [
        [
            InlineKeyboardButton(text="🎁 Daily Bonus", callback_data="menu:bonus"),
            InlineKeyboardButton(text="📜 Full History", callback_data="menu:history:0"),
        ],
    ]
    if payment_service is not None and payment_service.is_enabled():
        rows.append([InlineKeyboardButton(text="💳 Top Up (Test)", callback_data="pay:menu")])
    rows.append([InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home")])
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    try:
        if callback.message:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Bonus
# ==========================================================================

bonus_router = Router()


@bonus_router.callback_query(F.data == "menu:bonus")
async def cb_daily_bonus(
    callback: CallbackQuery,
    credit_service: CreditService,
) -> None:
    uid = callback.from_user.id
    ok, amount, remaining, status = await credit_service.claim_daily_bonus(uid)

    if status == "disabled":
        text = (
            "🎁 <b>Daily Bonus</b>\n\n"
            "⚠️ Daily bonuses are currently <b>disabled</b> by the administrator."
        )
    elif ok:
        text = (
            "🎁 <b>Daily Bonus Claimed!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"✅ You received <b>+{amount} credits</b>!\n"
            "⏳ Come back in <b>24 hours</b> for your next reward."
        )
    elif status == "cooldown":
        text = (
            "🎁 <b>Daily Bonus</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⏳ You have already claimed your daily bonus.\n"
            f"🕒 Next claim available in: <b>{format_duration(remaining)}</b>"
        )
    else:
        text = "❌ Account not found. Please send /start first."

    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=back_home_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Referral
# ==========================================================================

referral_router = Router()


@referral_router.callback_query(F.data == "menu:referral")
async def cb_referral(
    callback: CallbackQuery,
    bot: Bot,
    referral_service: ReferralService,
    db,
) -> None:
    uid = callback.from_user.id
    me = await bot.get_me()
    bot_username = me.username or "Bot"
    ref_link = f"https://t.me/{bot_username}?start={uid}"

    reward = await db.get_int_setting("referral_reward", 10)
    summary = await referral_service.get_referral_summary(uid)

    recent_lines = []
    for r in summary["recent"][:5]:
        name = f"@{esc(r['username'])}" if r.get("username") else esc(r.get("first_name") or f"User {r['referred_id']}")
        recent_lines.append(f"• {name} (<code>+{r['reward_amount']}</code> credits)")
    recent_block = "\n".join(recent_lines) if recent_lines else "<i>No referrals yet. Share your link!</i>"

    text = (
        "🤝 <b>Refer & Earn</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🎁 Earn <b>{reward} credits</b> for every friend who joins via your link!\n\n"
        f"🔗 <b>Your Referral Link:</b>\n<code>{esc(ref_link)}</code>\n\n"
        f"👥 <b>Total Referrals:</b> <code>{summary['total_count']}</code>\n"
        f"💰 <b>Total Earned:</b> <code>{summary['total_earned']}</code> credits\n\n"
        f"<b>Recent Referrals:</b>\n{recent_block}"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=back_home_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Leaderboard
# ==========================================================================

leaderboard_router = Router()

MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


@leaderboard_router.callback_query(F.data == "menu:leaderboard")
async def cb_leaderboard(
    callback: CallbackQuery,
    user_service: UserService,
    db,
) -> None:
    metric = await db.get_setting("leaderboard_metric", "balance")
    if metric not in ("balance", "referrals"):
        metric = "balance"

    top_users = await user_service.get_leaderboard(metric=metric, limit=10)
    metric_label = "Referrals" if metric == "referrals" else "Credits"

    lines = []
    for idx, row in enumerate(top_users, start=1):
        medal = MEDALS.get(idx, f"<b>{idx}.</b>")
        vip_badge = " 👑" if row["is_vip"] else ""
        name = esc(display_name(row))
        val = row["referral_count"] if metric == "referrals" else row["balance"]
        unit = "refs" if metric == "referrals" else "credits"
        lines.append(f"{medal} {name}{vip_badge} — <code>{val}</code> {unit}")

    body = "\n".join(lines) if lines else "<i>No users ranked yet.</i>"
    text = (
        f"🏆 <b>Top 10 Leaderboard ({metric_label})</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{body}"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=back_home_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Redeem
# ==========================================================================

redeem_router = Router()


class RedeemStates(StatesGroup):
    waiting_for_code = State()


@redeem_router.callback_query(F.data == "menu:redeem")
async def cb_redeem_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(RedeemStates.waiting_for_code)
    text = (
        "🎟 <b>Redeem Code</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Please send your redeem code below:"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=cancel_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


@redeem_router.message(RedeemStates.waiting_for_code)
async def msg_redeem_code(
    message: Message,
    state: FSMContext,
    redeem_service: RedeemService,
) -> None:
    if not message.text or not message.from_user:
        await message.answer("Please send a valid text code.", reply_markup=cancel_kb())
        return

    ok, msg, _ = await redeem_service.redeem_code(message.from_user.id, message.text)
    await state.clear()
    icon = "✅" if ok else "❌"
    await message.answer(
        f"{icon} {esc(msg)}", reply_markup=back_home_kb(), parse_mode="HTML"
    )


# ==========================================================================
# Handler: History
# ==========================================================================

history_router = Router()

PAGE_SIZE = 7


@history_router.callback_query(F.data.startswith("menu:history:"))
async def cb_history(
    callback: CallbackQuery,
    credit_service: CreditService,
    sandbox_service: SandboxService,
) -> None:
    uid = callback.from_user.id
    try:
        page = max(0, int(callback.data.split(":")[2]))
    except (IndexError, ValueError):
        page = 0

    total = await credit_service.count_transactions(uid)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(page, total_pages - 1)
    offset = page * PAGE_SIZE

    rows = await credit_service.get_transactions(uid, limit=PAGE_SIZE, offset=offset)
    lines = []
    for tx in rows:
        sign = "+" if tx["amount"] >= 0 else ""
        lines.append(
            f"• <code>{sign}{tx['amount']}</code> (Bal: <code>{tx['balance_after']}</code>) | "
            f"{esc(tx['description'])}\n  <i>{tx['created_at']} UTC</i>"
        )
    tx_block = "\n".join(lines) if lines else "<i>No transaction history yet.</i>"

    sb_rows = await sandbox_service.get_user_sandbox_history(uid, limit=3)
    sb_lines = []
    for s in sb_rows:
        sb_lines.append(
            f"• [{s['mode'].upper()}] Total: {s['total_items']} | "
            f"Pass: {s['success_count']} | Fail: {s['fail_count']} | "
            f"Charged: {s['credits_charged']}"
        )
    sb_block = "\n".join(sb_lines) if sb_lines else "<i>No sandbox runs yet.</i>"

    text = (
        f"📜 <b>Account History</b> (Page {page + 1}/{total_pages})\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{tx_block}\n\n"
        f"🧪 <b>Recent Sandbox Summaries:</b>\n{sb_block}"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text,
                reply_markup=pagination_kb("menu:history", page, total_pages),
                parse_mode="HTML",
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Support
# ==========================================================================

support_router = Router()


def _resolve_support_target(raw: str) -> tuple[str, str | None]:
    """Return (display_label, url_or_none) for a support contact string."""
    val = (raw or "").strip()
    if not val:
        return "@dcrmf", "https://t.me/dcrmf"
    if val.startswith("https://t.me/") or val.startswith("http://t.me/"):
        handle = "@" + val.rstrip("/").split("/")[-1]
        return handle, val
    if val.startswith("@") and len(val) > 1:
        username = val.lstrip("@")
        return f"@{username}", f"https://t.me/{username}"
    return val, None


@support_router.callback_query(F.data == "menu:support")
async def cb_support(callback: CallbackQuery, db) -> None:
    raw_contact = (await db.get_setting("support_contact", "@dcrmf")).strip()
    label, url = _resolve_support_target(raw_contact)

    if url:
        contact_line = (
            f"📩 <b>Telegram:</b> <a href=\"{esc(url)}\">{esc(label)}</a>\n"
            f"🔗 <b>Direct Link:</b> <a href=\"{esc(url)}\">{esc(url)}</a>"
        )
    else:
        contact_line = f"📩 <b>Contact Support:</b> {esc(label)}"

    text = (
        "💬 <b>Support Center</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Need help with your account, credits, Gen Points, or VIP?\n\n"
        f"{contact_line}"
    )

    rows: list[list[InlineKeyboardButton]] = []
    if url:
        rows.append([InlineKeyboardButton(text="💬 Contact Support", url=url)])
    rows.append([InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home")])
    kb = InlineKeyboardMarkup(inline_keyboard=rows)

    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


# ==========================================================================
# Handler: Sandbox
# ==========================================================================

sandbox_router = Router()

_active_bulk_users: set[int] = set()
_cancelled_bulk_users: set[int] = set()


class SandboxStates(StatesGroup):
    waiting_single = State()
    waiting_bulk = State()


@sandbox_router.callback_query(F.data == "menu:single_check")
async def cb_single_check(
    callback: CallbackQuery,
    state: FSMContext,
    sandbox_service: SandboxService,
    vip_service: VipService,
    db,
) -> None:
    uid = callback.from_user.id
    is_vip = await vip_service.is_vip_active(uid)
    base_cost = await db.get_int_setting("single_check_cost", 1)
    cost = await sandbox_service.get_effective_cost(uid, base_cost)
    cost_disp = "Unlimited (VIP — 0)" if is_vip else f"{cost} credit(s)"

    await state.set_state(SandboxStates.waiting_single)
    text = (
        "🔍 <b>Single Check</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💳 <b>Cost:</b> <code>{cost_disp}</code>\n"
        "🛡 <i>Invalid records or timeouts cost 0 credits.</i>\n\n"
        "Send a record (e.g. <code>TEST-1001</code> or <code>SIM-ALPHA</code>):"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=cancel_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


@sandbox_router.message(SandboxStates.waiting_single)
async def msg_single_check(
    message: Message,
    state: FSMContext,
    sandbox_service: SandboxService,
    vip_service: VipService,
) -> None:
    if not message.text or not message.from_user:
        await message.answer("Please send a synthetic test record.", reply_markup=cancel_kb())
        return

    uid = message.from_user.id
    await state.clear()
    status_msg = await message.answer("⏳ Running local sandbox simulation...")

    try:
        result, charged, new_bal = await sandbox_service.run_single_check(uid, message.text)
    except ValueError as exc:
        await status_msg.edit_text(
            f"❌ {esc(str(exc))}", reply_markup=back_home_kb(), parse_mode="HTML"
        )
        return

    is_vip = await vip_service.is_vip_active(uid)
    bal_disp = "Unlimited" if is_vip else str(new_bal)

    badge = {
        "SIM_PASS": "✅ SIMULATED PASS",
        "SIM_DECLINE": "❌ SIMULATED DECLINE",
        "SIM_TIMEOUT": "⚠️ SIMULATED TIMEOUT",
        "INVALID_FORMAT": "🚫 INVALID FORMAT",
    }.get(result.outcome, result.outcome)

    text = (
        "🧪 <b>Check Result</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏷 <b>Record:</b> <code>{esc(result.label)}</code>\n"
        f"📊 <b>Outcome:</b> <b>{badge}</b>\n"
        f"📝 <b>Detail:</b> {esc(result.detail)}\n"
        f"💳 <b>Charged:</b> <code>{charged}</code> | "
        f"💰 <b>Balance:</b> <code>{bal_disp}</code>"
    )
    await status_msg.edit_text(text, reply_markup=back_home_kb(), parse_mode="HTML")


@sandbox_router.callback_query(F.data == "menu:bulk_check")
async def cb_bulk_check(
    callback: CallbackQuery,
    state: FSMContext,
    sandbox_service: SandboxService,
    vip_service: VipService,
    db,
) -> None:
    uid = callback.from_user.id
    if uid in _active_bulk_users:
        await callback.answer("⚠️ You already have a bulk simulation running.", show_alert=True)
        return

    is_vip = await vip_service.is_vip_active(uid)
    max_batch = await db.get_int_setting(
        "vip_max_bulk_batch" if is_vip else "bulk_max_batch",
        50 if is_vip else 20,
    )
    base_cost = await db.get_int_setting("bulk_check_cost_per_item", 1)
    unit_cost = await sandbox_service.get_effective_cost(uid, base_cost)
    cost_disp = "Unlimited (VIP — 0)" if is_vip else f"{unit_cost} credit(s)"

    await state.set_state(SandboxStates.waiting_bulk)
    text = (
        "📂 <b>Bulk Check</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>Max Batch:</b> <code>{max_batch}</code> lines\n"
        f"💳 <b>Cost:</b> <code>{cost_disp}</code>\n"
        "🛡 <i>Timeouts & invalid lines cost 0 credits.</i>\n\n"
        "Send records, <b>one per line</b>:"
    )
    try:
        if callback.message:
            await callback.message.edit_text(
                text, reply_markup=cancel_kb(), parse_mode="HTML"
            )
    except TelegramBadRequest:
        pass
    await callback.answer()


@sandbox_router.callback_query(F.data == "sandbox:cancel_bulk")
async def cb_cancel_bulk(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if uid in _active_bulk_users:
        _cancelled_bulk_users.add(uid)
        await callback.answer("🛑 Cancellation requested...")
    else:
        await callback.answer("No active bulk job found.")


@sandbox_router.message(SandboxStates.waiting_bulk)
async def msg_bulk_check(
    message: Message,
    state: FSMContext,
    sandbox_service: SandboxService,
    credit_service: CreditService,
    vip_service: VipService,
    db,
) -> None:
    if not message.text or not message.from_user:
        await message.answer("Please send synthetic records, one per line.", reply_markup=cancel_kb())
        return

    uid = message.from_user.id
    if uid in _active_bulk_users:
        await message.answer("⚠️ A bulk simulation is already running for your account.")
        return

    lines = [ln.strip() for ln in message.text.splitlines() if ln.strip()]
    if not lines:
        await message.answer("No records found. Send one per line.", reply_markup=cancel_kb())
        return

    is_vip = await vip_service.is_vip_active(uid)
    max_batch = await db.get_int_setting(
        "vip_max_bulk_batch" if is_vip else "bulk_max_batch",
        50 if is_vip else 20,
    )
    if len(lines) > max_batch:
        await message.answer(
            f"❌ Batch size ({len(lines)}) exceeds your limit of {max_batch} lines.",
            reply_markup=cancel_kb(),
        )
        return

    await state.clear()
    _active_bulk_users.add(uid)
    _cancelled_bulk_users.discard(uid)

    cancel_btn = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛑 Cancel Bulk", callback_data="sandbox:cancel_bulk")]
        ]
    )
    progress_msg = await message.answer(
        f"⏳ Starting bulk sandbox simulation for <b>{len(lines)}</b> record(s)...",
        reply_markup=cancel_btn,
        parse_mode="HTML",
    )

    asyncio.create_task(
        _run_bulk_job(
            uid=uid,
            lines=lines,
            progress_msg=progress_msg,
            cancel_btn=cancel_btn,
            sandbox_service=sandbox_service,
            credit_service=credit_service,
            db=db,
        )
    )


async def _run_bulk_job(
    uid: int,
    lines: list[str],
    progress_msg: Message,
    cancel_btn: InlineKeyboardMarkup,
    sandbox_service: SandboxService,
    credit_service: CreditService,
    db,
) -> None:
    try:
        is_vip = await sandbox_service.vip_service.is_vip_active(uid)
        base_cost = await db.get_int_setting("bulk_check_cost_per_item", 1)
        unit_cost = 0 if is_vip else await sandbox_service.get_effective_cost(uid, base_cost)

        total = len(lines)
        processed = 0
        sim_pass = 0
        sim_decline = 0
        sim_fail_free = 0
        credits_used = 0
        cancelled = False

        for idx, raw in enumerate(lines, start=1):
            if uid in _cancelled_bulk_users:
                cancelled = True
                break

            if not is_vip and unit_cost > 0:
                user_row = await db.fetchone(
                    "SELECT balance FROM users WHERE telegram_id = ?", (uid,)
                )
                balance = int(user_row["balance"]) if user_row else 0
                if balance < unit_cost:
                    break

            res = await sandbox_service.simulate_single(raw)
            processed += 1

            if res.outcome == "SIM_PASS":
                sim_pass += 1
            elif res.outcome == "SIM_DECLINE":
                sim_decline += 1
            else:
                sim_fail_free += 1

            if not is_vip and res.billable and unit_cost > 0:
                ok, _ = await credit_service.deduct_credits(
                    uid,
                    unit_cost,
                    "sandbox_bulk",
                    f"Bulk sandbox item ({res.outcome})",
                )
                if ok:
                    credits_used += unit_cost

            if idx % 3 == 0 or idx == total:
                try:
                    await progress_msg.edit_text(
                        f"⏳ <b>Bulk Sandbox Processing</b> ({idx}/{total})\n"
                        f"✅ Pass: {sim_pass} | ❌ Decline: {sim_decline} | ⚠️ Free/Invalid: {sim_fail_free}",
                        reply_markup=cancel_btn,
                        parse_mode="HTML",
                    )
                except TelegramBadRequest:
                    pass

        await sandbox_service.log_sandbox_activity(
            user_id=uid,
            mode="bulk",
            total_items=processed,
            success_count=sim_pass,
            fail_count=sim_decline + sim_fail_free,
            credits_charged=credits_used,
        )

        status_label = "🛑 Cancelled" if cancelled else "✅ Completed"
        final_text = (
            f"📂 <b>Bulk Check — {status_label}</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>Processed:</b> <code>{processed}/{total}</code>\n"
            f"✅ <b>Pass:</b> <code>{sim_pass}</code> | "
            f"❌ <b>Decline:</b> <code>{sim_decline}</code> | "
            f"⚠️ <b>Free/Invalid:</b> <code>{sim_fail_free}</code>\n"
            f"💳 <b>Credits Used:</b> <code>{credits_used}</code>"
        )
        try:
            await progress_msg.edit_text(
                final_text, reply_markup=back_home_kb(), parse_mode="HTML"
            )
        except TelegramBadRequest:
            pass
    except Exception as exc:
        logger.exception("Bulk sandbox job error for user %s: %s", uid, exc)
        try:
            await progress_msg.edit_text(
                "❌ Bulk simulation encountered an unexpected error.",
                reply_markup=back_home_kb(),
            )
        except TelegramBadRequest:
            pass
    finally:
        _active_bulk_users.discard(uid)
        _cancelled_bulk_users.discard(uid)


# ==========================================================================
# Handler: Gen
# ==========================================================================

gen_router = Router()

NETWORK_TITLES = {
    "visa": "💳 Visa",
    "mastercard": "💳 Mastercard",
    "amex": "💳 American Express",
    "discover": "💳 Discover",
    "other": "🪪 Other Networks",
}





@gen_router.callback_query(F.data == "menu:gen")
async def cb_gen_home(callback: CallbackQuery, gen_service: GenService) -> None:
    """Main CC Gen Menu."""
    uid = callback.from_user.id
    is_vip = await gen_service.vip_service.is_vip_active(uid)
    user_data = await gen_service.get_gen_user_data(uid)
    points = user_data["gen_balance"] if user_data else 0
    points_disp = "Unlimited" if is_vip else f"{points} Gen Points"

    text = (
        "✨ <b>CC Gen</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Gen Balance:</b> <code>{points_disp}</code>\n\n"
        "Select a network below to generate test records."
    )
    await _safe_edit(callback, text, gen_menu_kb())
    await callback.answer()


@gen_router.callback_query(F.data.startswith("gen:net:"))
async def cb_gen_network(
    callback: CallbackQuery,
    gen_service: GenService,
    vip_service: VipService,
    db,
) -> None:
    """Network-specific sandbox submenu."""
    net_key = callback.data.split(":")[2]
    net_title = NETWORK_TITLES.get(net_key, "💳 Test Network")

    uid = callback.from_user.id
    user_data = await gen_service.get_gen_user_data(uid)
    points = user_data["gen_balance"] if user_data else 0

    is_vip = await vip_service.is_vip_active(uid)
    max_batch = await db.get_int_setting("gen_max_batch", 10)
    unit_cost = await gen_service.get_effective_cost(uid, 1)

    points_disp = "Unlimited" if is_vip else f"{points} Gen Points"
    cost_disp = "<code>0</code> (👑 Unlimited VIP)" if is_vip else f"<code>{unit_cost}</code> Gen Point(s) per record"

    text = (
        f"{net_title}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Gen Balance:</b> <code>{points_disp}</code>\n"
        f"⚡ <b>Cost:</b> {cost_disp}\n\n"
        "Select quantity:"
    )
    await _safe_edit(callback, text, gen_network_kb(net_key, unit_cost, max_batch))
    await callback.answer()


@gen_router.callback_query(F.data.startswith("gen:run:"))
async def cb_gen_run(callback: CallbackQuery, gen_service: GenService) -> None:
    """Execute sandbox generation."""
    parts = callback.data.split(":")
    net_key = parts[2]
    qty = int(parts[3])
    uid = callback.from_user.id

    net_title = NETWORK_TITLES.get(net_key, net_key.title())
    await callback.answer("⏳ Generating synthetic test records...")

    ok, msg, records, cost, new_bal = await gen_service.generate_records(uid, net_key, qty)

    if not ok:
        err_text = (
            "❌ <b>Generation Failed</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ {esc(msg)}\n"
            "🛡 <b>0 Gen Points charged.</b>"
        )
        await _safe_edit(callback, err_text, gen_result_kb(net_key))
        return

    is_vip = await gen_service.vip_service.is_vip_active(uid)
    bal_disp = "Unlimited" if is_vip else f"{new_bal} Gen Points"
    record_lines = "\n".join(f"<code>{esc(r)}</code>" for r in records)

    text = (
        f"✨ <b>{esc(net_title)}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>Qty:</b> <code>{len(records)}</code> | "
        f"💰 <b>Cost:</b> <code>{cost}</code> | "
        f"💳 <b>Balance:</b> <code>{bal_disp}</code>\n\n"
        f"{record_lines}"
    )
    await _safe_edit(callback, text, gen_result_kb(net_key))


@gen_router.callback_query(F.data == "gen:balance")
async def cb_gen_balance(callback: CallbackQuery, gen_service: GenService) -> None:
    """Gen Points Balance overview."""
    uid = callback.from_user.id
    user = await gen_service.get_gen_user_data(uid)
    if user is None:
        await callback.answer("User profile not found.", show_alert=True)
        return

    is_vip = await gen_service.vip_service.is_vip_active(uid)
    bal_disp = "Unlimited" if is_vip else str(user["gen_balance"])

    txs = await gen_service.get_transactions(uid, limit=3, offset=0)
    tx_lines = []
    for tx in txs:
        sign = "+" if tx["amount"] >= 0 else ""
        tx_lines.append(f"• <code>{sign}{tx['amount']}</code> — {esc(tx['description'])}")
    tx_block = "\n".join(tx_lines) if tx_lines else "<i>No Gen transactions yet.</i>"

    ref_summary = await gen_service.get_gen_referral_summary(uid)

    text = (
        "💰 <b>Gen Points Balance</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💳 <b>Available Gen Points:</b> <code>{bal_disp}</code>\n"
        f"📈 <b>Total Points Earned:</b> <code>{user['gen_total_earned']}</code>\n"
        f"📉 <b>Total Points Spent:</b> <code>{user['gen_total_spent']}</code>\n"
        f"🤝 <b>Referral Points Earned:</b> <code>{ref_summary['total_earned']}</code>\n\n"
        "<b>Recent Gen Transactions:</b>\n"
        f"{tx_block}"
    )
    await _safe_edit(callback, text, gen_balance_kb())
    await callback.answer()


@gen_router.callback_query(F.data == "gen:bonus")
async def cb_gen_daily_bonus(callback: CallbackQuery, gen_service: GenService) -> None:
    """Claim Daily Gen Bonus."""
    uid = callback.from_user.id
    ok, amount, remaining, status = await gen_service.claim_daily_bonus(uid)

    if status == "disabled":
        text = (
            "🎁 <b>Daily Gen Bonus</b>\n\n"
            "⚠️ Daily Gen Bonus is currently <b>disabled</b> by the administrator."
        )
    elif ok:
        is_vip = await gen_service.vip_service.is_vip_active(uid)
        user = await gen_service.get_gen_user_data(uid)
        new_bal = user["gen_balance"] if user else amount
        bal_disp = "Unlimited" if is_vip else f"{new_bal} Gen Points"
        text = (
            "🎁 <b>Daily Gen Bonus Claimed!</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"✅ You received <b>+{amount} Gen Points</b>!\n"
            f"💰 New Gen Balance: <code>{bal_disp}</code>\n"
            "⏳ Come back in <b>24 hours</b> for your next Gen reward."
        )
    elif status == "cooldown":
        text = (
            "🎁 <b>Daily Gen Bonus</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⏳ You have already claimed your Daily Gen Bonus.\n"
            f"🕒 Next claim available in: <b>{format_duration(remaining)}</b>"
        )
    else:
        text = "❌ User account not found. Please send /start first."

    await _safe_edit(callback, text, back_home_kb("menu:gen"))
    await callback.answer()


@gen_router.callback_query(F.data == "gen:referral")
async def cb_gen_referral(
    callback: CallbackQuery,
    bot: Bot,
    gen_service: GenService,
    db,
) -> None:
    """Gen referral information page."""
    uid = callback.from_user.id
    me = await bot.get_me()
    bot_username = me.username or "Bot"
    ref_link = f"https://t.me/{bot_username}?start={uid}"

    reward = await db.get_int_setting("gen_referral_reward", 5)
    summary = await gen_service.get_gen_referral_summary(uid)

    recent_lines = []
    for r in summary["recent"]:
        uname = f"@{esc(r['username'])}" if r.get("username") else esc(r.get("first_name") or f"User {r['referred_id']}")
        recent_lines.append(f"• {uname} (<code>+{r['reward_amount']}</code> pts)")
    recent_block = "\n".join(recent_lines) if recent_lines else "<i>No referrals yet. Share your link!</i>"

    text = (
        "🤝 <b>Gen Refer & Earn</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🎁 Earn <b>+{reward} Gen Points</b> (plus checker credits) for every friend who joins via your link!\n\n"
        f"🔗 <b>Your Referral Link:</b>\n<code>{esc(ref_link)}</code>\n\n"
        f"👥 <b>Total Gen Referrals:</b> <code>{summary['total_count']}</code>\n"
        f"💰 <b>Total Gen Points Earned:</b> <code>{summary['total_earned']}</code> pts\n\n"
        f"<b>Recent Gen Referrals:</b>\n{recent_block}"
    )
    await _safe_edit(callback, text, back_home_kb("menu:gen"))
    await callback.answer()


@gen_router.callback_query(F.data.startswith("gen:history:"))
async def cb_gen_history(callback: CallbackQuery, gen_service: GenService) -> None:
    """Paginated Gen transactions history."""
    uid = callback.from_user.id
    try:
        page = max(0, int(callback.data.split(":")[2]))
    except (IndexError, ValueError):
        page = 0

    page_size = 7
    total = await gen_service.count_transactions(uid)
    total_pages = max(1, math.ceil(total / page_size))
    page = min(page, total_pages - 1)
    offset = page * page_size

    rows = await gen_service.get_transactions(uid, limit=page_size, offset=offset)
    lines = []
    for tx in rows:
        sign = "+" if tx["amount"] >= 0 else ""
        lines.append(
            f"• <code>{sign}{tx['amount']}</code> (Bal: <code>{tx['balance_after']}</code>) | "
            f"{esc(tx['description'])}\n  <i>{tx['created_at']} UTC</i>"
        )
    body = "\n".join(lines) if lines else "<i>No Gen transactions yet.</i>"

    text = (
        f"📜 <b>Gen Points History</b> (Page {page + 1}/{total_pages})\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{body}"
    )
    await _safe_edit(callback, text, pagination_kb("gen:history", page, total_pages, "gen:balance"))
    await callback.answer()


# ==========================================================================
# Handler: Payment
# ==========================================================================

payment_router = Router()





def _payment_menu_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key, (label, _, _, _) in PAYMENT_PACKAGES.items():
        rows.append([InlineKeyboardButton(text=f"💳 {label}", callback_data=f"pay:create:{key}")])
    rows.append([InlineKeyboardButton(text="📜 Payment History", callback_data="pay:history")])
    rows.append(
        [
            InlineKeyboardButton(text="💰 Balance", callback_data="menu:balance"),
            InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _payment_menu_text(payment_service: PaymentService) -> str:
    if not payment_service.is_enabled():
        return (
            "💳 <b>Credit Top-Up</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⚠️ Payments are currently disabled."
        )
    if not payment_service.is_configured():
        return (
            "💳 <b>Credit Top-Up (Test Mode)</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "⚠️ Payment sandbox is not configured yet."
        )
    return (
        "💳 <b>Credit Top-Up (Test Mode)</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Select a sandbox credit package below:"
    )


@payment_router.message(Command("pay"))
async def cmd_pay(message: Message, payment_service: PaymentService) -> None:
    text = _payment_menu_text(payment_service)
    kb = _payment_menu_kb() if payment_service.is_configured() else back_home_kb("menu:balance")
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@payment_router.callback_query(F.data == "pay:menu")
async def cb_pay_menu(callback: CallbackQuery, payment_service: PaymentService) -> None:
    text = _payment_menu_text(payment_service)
    kb = _payment_menu_kb() if payment_service.is_configured() else back_home_kb("menu:balance")
    await _safe_edit(callback, text, kb, disable_web_page_preview=True)
    await callback.answer()


@payment_router.callback_query(F.data.startswith("pay:create:"))
async def cb_pay_create(callback: CallbackQuery, payment_service: PaymentService) -> None:
    if not callback.from_user:
        return
    pkg_key = callback.data.split(":")[2]
    pkg = PAYMENT_PACKAGES.get(pkg_key)
    if pkg is None:
        await callback.answer("Invalid package.", show_alert=True)
        return

    label, amount_cents, currency, credits_amt = pkg
    await callback.answer("⏳ Creating test payment session...")

    res = await payment_service.create_test_payment_session(
        user_id=callback.from_user.id,
        amount_cents=amount_cents,
        currency=currency,
        credits_amount=credits_amt,
    )
    if not res.ok:
        await _safe_edit(
            callback,
            f"❌ <b>Payment Unavailable</b>\n━━━━━━━━━━━━━━━━━━\n{esc(res.message)}",
            back_home_kb("pay:menu"),
        )
        return

    text = (
        "💳 <b>Test Payment Session</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>Package:</b> {esc(label)}\n"
        f"🆔 <b>Session:</b> <code>{esc(res.session_id[:24])}...</code>\n"
        f"📊 <b>Status:</b> <code>{esc(res.status.upper())}</code>\n\n"
        "Complete checkout using the button below, then tap <b>Check Status</b>."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💳 Open Checkout (Test)", url=res.checkout_url)],
            [InlineKeyboardButton(text="🔄 Check Status", callback_data=f"pay:status:{res.session_id}")],
            [
                InlineKeyboardButton(text="⬅️ Packages", callback_data="pay:menu"),
                InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home"),
            ],
        ]
    )
    await _safe_edit(callback, text, kb, disable_web_page_preview=True)


@payment_router.callback_query(F.data.startswith("pay:status:"))
async def cb_pay_status(callback: CallbackQuery, payment_service: PaymentService) -> None:
    if not callback.from_user:
        return
    session_id = callback.data.split(":", 2)[2]
    res = await payment_service.check_payment_status(callback.from_user.id, session_id)

    if not res.ok:
        await callback.answer(res.message[:180], show_alert=True)
        return

    badge = {
        "paid": "✅ PAID",
        "pending": "⏳ PENDING",
        "failed": "❌ FAILED",
        "cancelled": "🚫 CANCELLED",
        "expired": "⌛ EXPIRED",
    }.get(res.status, res.status.upper())

    extra = f"\n🎉 <b>Credited:</b> <code>+{res.credits_awarded}</code> credits" if res.credits_awarded > 0 else ""
    text = (
        "💳 <b>Payment Status</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>Session:</b> <code>{esc(session_id[:24])}...</code>\n"
        f"📊 <b>Status:</b> <b>{badge}</b>{extra}"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if res.status == "pending" and res.checkout_url:
        rows.append([InlineKeyboardButton(text="💳 Open Checkout (Test)", url=res.checkout_url)])
        rows.append([InlineKeyboardButton(text="🔄 Refresh Status", callback_data=f"pay:status:{session_id}")])
    rows.append(
        [
            InlineKeyboardButton(text="⬅️ Packages", callback_data="pay:menu"),
            InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu:home"),
        ]
    )
    await _safe_edit(callback, text, InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@payment_router.callback_query(F.data == "pay:history")
async def cb_pay_history(callback: CallbackQuery, payment_service: PaymentService) -> None:
    if not callback.from_user:
        return
    rows = await payment_service.get_user_sessions(callback.from_user.id, limit=5)
    lines = []
    for r in rows:
        amt = r["amount_cents"] / 100
        lines.append(
            f"• <code>{r['credits_amount']}</code> cr (${amt:.2f}) — <b>{esc(r['status'].upper())}</b>"
        )
    body = "\n".join(lines) if lines else "<i>No payment sessions yet.</i>"
    text = f"📜 <b>Recent Test Payments</b>\n━━━━━━━━━━━━━━━━━━\n{body}"
    await _safe_edit(callback, text, back_home_kb("pay:menu"))
    await callback.answer()


@payment_router.callback_query(F.data == "admin:payment_info")
async def cb_admin_payment_info(
    callback: CallbackQuery,
    admin_service: AdminService,
    payment_service: PaymentService,
) -> None:
    uid = callback.from_user.id
    if not await admin_service.is_admin(uid) or not await admin_service.has_permission(uid, "manage_settings"):
        await callback.answer("🚫 Unauthorized.", show_alert=True)
        return

    st = payment_service.get_public_status()
    text = (
        "💳 <b>Payment API Status</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🔌 <b>Enabled (.env):</b> {'🟢 YES' if st['enabled'] else '🔴 NO'}\n"
        f"✅ <b>Configured (Test Key):</b> {'🟢 YES' if st['configured'] else '🔴 NO'}\n"
        f"🏷 <b>Provider:</b> <code>{esc(st['provider'])}</code>\n"
        f"🌐 <b>Base URL:</b> <code>{esc(st['api_base_url'])}</code>\n"
        f"🔑 <b>API Key Set:</b> {'🟢 YES' if st['has_api_key'] else '🔴 NO'}\n"
        f"🛡 <b>Webhook Secret Set:</b> {'🟢 YES' if st['has_webhook_secret'] else '🔴 NO'}\n"
        f"⏱ <b>Timeout:</b> <code>{st['timeout_sec']}s</code>"
    )
    await _safe_edit(callback, text, back_home_kb("admin:settings"))
    await callback.answer()


# ==========================================================================
# Handler: Admin
# ==========================================================================

admin_router = Router()


class AdminStates(StatesGroup):
    search_user = State()
    add_credits_amt = State()
    rem_credits_amt = State()
    grant_temp_vip_days = State()
    broadcast_text = State()
    create_code_input = State()
    disable_code_input = State()
    edit_setting_val = State()
    add_admin_id = State()
    rem_admin_id = State()
    select_perm_admin_id = State()
    gen_edit_setting_val = State()
    gen_api_url_input = State()
    gen_api_key_input = State()


async def _check_perm_cb(
    callback: CallbackQuery, admin_service: AdminService, perm: str | None = None
) -> bool:
    uid = callback.from_user.id
    if not await admin_service.is_admin(uid):
        await callback.answer("🚫 Unauthorized.", show_alert=True)
        return False
    if perm and not await admin_service.has_permission(uid, perm):
        await callback.answer("🚫 Missing required admin permission.", show_alert=True)
        return False
    return True


async def _check_perm_msg(
    message: Message, admin_service: AdminService, perm: str | None = None
) -> bool:
    if not message.from_user:
        return False
    uid = message.from_user.id
    if not await admin_service.is_admin(uid):
        await message.answer("🚫 Unauthorized.")
        return False
    if perm and not await admin_service.has_permission(uid, perm):
        await message.answer("🚫 Missing required admin permission.")
        return False
    return True





# ── Dashboard Home ───────────────────────────────────────────────────────────

@admin_router.callback_query(F.data == "admin:home")
async def cb_admin_home(
    callback: CallbackQuery,
    state: FSMContext,
    admin_service: AdminService,
) -> None:
    await state.clear()
    if not await _check_perm_cb(callback, admin_service):
        return

    uid = callback.from_user.id
    is_owner = admin_service.is_owner(uid)
    perms = await admin_service.get_permissions(uid)

    if is_owner or "view_stats" in perms:
        stats = await admin_service.get_dashboard_stats()
        stats_block = (
            f"👥 <b>Total Users:</b> <code>{stats['total_users']}</code> "
            f"(🟢 Active: <code>{stats['active_users']}</code> | 🔴 Banned: <code>{stats['banned_users']}</code>)\n"
            f"🆕 <b>New Today:</b> <code>{stats['new_today']}</code>\n"
            f"👑 <b>VIP Users:</b> <code>{stats['vip_users']}</code>\n"
            f"💰 <b>Credits in Circulation:</b> <code>{stats['total_credits']}</code>\n"
            f"🤝 <b>Total Referrals:</b> <code>{stats['total_referrals']}</code>\n"
            f"🧪 <b>Sandbox Runs:</b> <code>{stats['sandbox_runs']}</code> "
            f"(<code>{stats['sandbox_items']}</code> items)"
        )
    else:
        stats_block = "<i>Select an admin tool below.</i>"

    role_label = "👑 Owner" if is_owner else "🛡 Admin"
    text = (
        f"👑 <b>Admin Dashboard</b> ({role_label})\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{stats_block}"
    )
    await _safe_edit(callback, text, admin_home_kb(perms, is_owner))
    await callback.answer()


# ── Search & Manage User ─────────────────────────────────────────────────────

@admin_router.callback_query(F.data == "admin:search_user")
async def cb_search_user(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "search_users"):
        return
    await state.set_state(AdminStates.search_user)
    await _safe_edit(
        callback,
        "🔍 <b>Search User</b>\n\nSend the user's numeric <b>Telegram ID</b>:",
        cancel_kb("admin:home"),
    )
    await callback.answer()


@admin_router.message(AdminStates.search_user)
async def msg_search_user(
    message: Message,
    state: FSMContext,
    admin_service: AdminService,
    user_service: UserService,
    vip_service: VipService,
) -> None:
    if not await _check_perm_msg(message, admin_service, "search_users"):
        await state.clear()
        return
    tid = parse_telegram_id(message.text or "")
    if tid is None:
        await message.answer("❌ Invalid numeric Telegram ID.", reply_markup=cancel_kb("admin:home"))
        return

    await vip_service.expire_due_vips()
    user = await user_service.get_user(tid)
    if user is None:
        await message.answer("❌ User not found in database.", reply_markup=cancel_kb("admin:home"))
        return

    await state.clear()
    await _send_user_card(message, user, admin_service, message.from_user.id)


async def _send_user_card(
    target: Message | CallbackQuery,
    user: dict,
    admin_service: AdminService,
    actor_id: int,
) -> None:
    is_owner = admin_service.is_owner(actor_id)
    perms = await admin_service.get_permissions(actor_id)
    vip_str = (
        "👑 Permanent"
        if user["vip_is_permanent"]
        else (f"👑 Until {user['vip_expires_at']}" if user["is_vip"] else "No")
    )
    uname = f"@{esc(user['username'])}" if user["username"] else "None"
    text = (
        "👤 <b>User Details</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>ID:</b> <code>{user['telegram_id']}</code>\n"
        f"📛 <b>Name:</b> {esc(user['first_name'])}\n"
        f"🔗 <b>Username:</b> {uname}\n"
        f"💰 <b>Balance:</b> <code>{user['balance']}</code>\n"
        f"⭐ <b>VIP:</b> {vip_str}\n"
        f"🤝 <b>Referrals:</b> <code>{user['referral_count']}</code>\n"
        f"📊 <b>Status:</b> <code>{user['status']}</code>\n"
        f"📅 <b>Joined:</b> <code>{user['created_at']}</code>"
    )
    kb = admin_user_actions_kb(
        int(user["telegram_id"]),
        is_banned=(user["status"] == "banned"),
        is_vip=bool(user["is_vip"]),
        perms=perms,
        is_owner=is_owner,
    )
    if isinstance(target, Message):
        await target.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await _safe_edit(target, text, kb)


# ── User Credit Actions ──────────────────────────────────────────────────────

@admin_router.callback_query(F.data.startswith("admin:u_add_cr:"))
async def cb_add_credits_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_credits"):
        return
    tid = int(callback.data.split(":")[2])
    await state.set_state(AdminStates.add_credits_amt)
    await state.update_data(target_id=tid)
    await _safe_edit(
        callback,
        f"➕ <b>Add Credits</b> for <code>{tid}</code>\n\nSend amount to add:",
        cancel_kb("admin:home"),
    )
    await callback.answer()


@admin_router.message(AdminStates.add_credits_amt)
async def msg_add_credits(
    message: Message,
    state: FSMContext,
    admin_service: AdminService,
    credit_service: CreditService,
    user_service: UserService,
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_credits"):
        await state.clear()
        return
    amt = parse_positive_int(message.text or "", min_val=1, max_val=1_000_000)
    if amt is None:
        await message.answer("❌ Enter a valid positive integer.", reply_markup=cancel_kb("admin:home"))
        return
    data = await state.get_data()
    tid = int(data["target_id"])
    await state.clear()

    ok, new_bal = await credit_service.add_credits(
        tid, amt, "admin_add", f"Added by admin {message.from_user.id}"
    )
    if ok:
        await admin_service.log_audit(message.from_user.id, "add_credits", tid, f"+{amt}")
        await message.answer(f"✅ Added <b>+{amt}</b> credits to <code>{tid}</code>. New balance: <code>{new_bal}</code>", parse_mode="HTML")
        user = await user_service.get_user(tid)
        if user:
            await _send_user_card(message, user, admin_service, message.from_user.id)
    else:
        await message.answer("❌ Failed to add credits.")


@admin_router.callback_query(F.data.startswith("admin:u_rem_cr:"))
async def cb_rem_credits_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_credits"):
        return
    tid = int(callback.data.split(":")[2])
    await state.set_state(AdminStates.rem_credits_amt)
    await state.update_data(target_id=tid)
    await _safe_edit(
        callback,
        f"➖ <b>Remove Credits</b> from <code>{tid}</code>\n\nSend amount to deduct:",
        cancel_kb("admin:home"),
    )
    await callback.answer()


@admin_router.message(AdminStates.rem_credits_amt)
async def msg_rem_credits(
    message: Message,
    state: FSMContext,
    admin_service: AdminService,
    credit_service: CreditService,
    user_service: UserService,
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_credits"):
        await state.clear()
        return
    amt = parse_positive_int(message.text or "", min_val=1, max_val=1_000_000)
    if amt is None:
        await message.answer("❌ Enter a valid positive integer.", reply_markup=cancel_kb("admin:home"))
        return
    data = await state.get_data()
    tid = int(data["target_id"])
    await state.clear()

    ok, new_bal = await credit_service.deduct_credits(
        tid, amt, "admin_remove", f"Removed by admin {message.from_user.id}"
    )
    if ok:
        await admin_service.log_audit(message.from_user.id, "remove_credits", tid, f"-{amt}")
        await message.answer(f"✅ Removed <b>-{amt}</b> credits from <code>{tid}</code>. New balance: <code>{new_bal}</code>", parse_mode="HTML")
    else:
        await message.answer(f"❌ Insufficient balance (current: {new_bal}). Negative balances are prevented.")
    user = await user_service.get_user(tid)
    if user:
        await _send_user_card(message, user, admin_service, message.from_user.id)


# ── VIP Actions ──────────────────────────────────────────────────────────────

@admin_router.callback_query(F.data.startswith("admin:u_vip_temp:"))
async def cb_vip_temp_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_vip"):
        return
    tid = int(callback.data.split(":")[2])
    await state.set_state(AdminStates.grant_temp_vip_days)
    await state.update_data(target_id=tid)
    await _safe_edit(
        callback,
        f"⏳ <b>Grant Temporary VIP</b> to <code>{tid}</code>\n\nSend duration in <b>days</b> (e.g. 7, 30):",
        cancel_kb("admin:home"),
    )
    await callback.answer()


@admin_router.message(AdminStates.grant_temp_vip_days)
async def msg_vip_temp_days(
    message: Message,
    state: FSMContext,
    admin_service: AdminService,
    vip_service: VipService,
    user_service: UserService,
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_vip"):
        await state.clear()
        return
    days = parse_positive_int(message.text or "", min_val=1, max_val=3650)
    if days is None:
        await message.answer("❌ Enter valid days (1-3650).", reply_markup=cancel_kb("admin:home"))
        return
    data = await state.get_data()
    tid = int(data["target_id"])
    await state.clear()

    ok, exp = await vip_service.grant_vip(tid, message.from_user.id, duration_days=days)
    if ok:
        await admin_service.log_audit(message.from_user.id, "grant_temp_vip", tid, f"{days}d until {exp}")
        await message.answer(f"👑 Granted {days}-day VIP to <code>{tid}</code> (expires {exp} UTC).", parse_mode="HTML")
    user = await user_service.get_user(tid)
    if user:
        await _send_user_card(message, user, admin_service, message.from_user.id)


@admin_router.callback_query(F.data.startswith("admin:u_vip_perm:"))
async def cb_vip_perm_confirm(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_vip"):
        return
    tid = int(callback.data.split(":")[2])
    await _safe_edit(
        callback,
        f"♾ Confirm granting <b>Permanent VIP</b> to <code>{tid}</code>?",
        confirm_kb(f"admin:u_vip_perm_yes:{tid}", "admin:home"),
    )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("admin:u_vip_perm_yes:"))
async def cb_vip_perm_exec(
    callback: CallbackQuery,
    admin_service: AdminService,
    vip_service: VipService,
    user_service: UserService,
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_vip"):
        return
    tid = int(callback.data.split(":")[2])
    await vip_service.grant_vip(tid, callback.from_user.id, duration_days=None)
    await admin_service.log_audit(callback.from_user.id, "grant_perm_vip", tid, "Permanent VIP")
    user = await user_service.get_user(tid)
    if user:
        await _send_user_card(callback, user, admin_service, callback.from_user.id)
    await callback.answer("👑 Permanent VIP granted!")


@admin_router.callback_query(F.data.startswith("admin:u_vip_rev:"))
async def cb_vip_revoke(
    callback: CallbackQuery,
    admin_service: AdminService,
    vip_service: VipService,
    user_service: UserService,
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_vip"):
        return
    tid = int(callback.data.split(":")[2])
    await vip_service.revoke_vip(tid, callback.from_user.id)
    await admin_service.log_audit(callback.from_user.id, "revoke_vip", tid, "Revoked VIP")
    user = await user_service.get_user(tid)
    if user:
        await _send_user_card(callback, user, admin_service, callback.from_user.id)
    await callback.answer("❌ VIP revoked.")


@admin_router.callback_query(F.data == "admin:vip_list")
async def cb_vip_list(
    callback: CallbackQuery, admin_service: AdminService, vip_service: VipService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_vip"):
        return
    vips = await vip_service.list_vip_users(limit=25)
    lines = []
    for v in vips:
        exp = "Permanent" if v["vip_is_permanent"] else f"Until {v['vip_expires_at']}"
        uname = f"@{esc(v['username'])}" if v["username"] else esc(v["first_name"])
        lines.append(f"• <code>{v['telegram_id']}</code> ({uname}) — {exp}")
    body = "\n".join(lines) if lines else "<i>No active VIP members.</i>"
    await _safe_edit(
        callback,
        f"👑 <b>VIP Members</b>\n━━━━━━━━━━━━━━━━━━\n{body}",
        InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home")]]
        ),
    )
    await callback.answer()


# ── Ban / Unban ──────────────────────────────────────────────────────────────

@admin_router.callback_query(F.data.startswith("admin:u_ban:"))
async def cb_ban_confirm(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "ban_users"):
        return
    tid = int(callback.data.split(":")[2])
    if admin_service.is_owner(tid):
        await callback.answer("🚫 Cannot ban the Owner.", show_alert=True)
        return
    await _safe_edit(
        callback,
        f"🚫 Confirm banning user <code>{tid}</code>?",
        confirm_kb(f"admin:u_ban_yes:{tid}", "admin:home"),
    )
    await callback.answer()


@admin_router.callback_query(F.data.startswith("admin:u_ban_yes:"))
async def cb_ban_exec(
    callback: CallbackQuery,
    admin_service: AdminService,
    user_service: UserService,
) -> None:
    if not await _check_perm_cb(callback, admin_service, "ban_users"):
        return
    tid = int(callback.data.split(":")[2])
    if admin_service.is_owner(tid):
        await callback.answer("🚫 Cannot ban the Owner.", show_alert=True)
        return
    await user_service.ban_user(tid, callback.from_user.id)
    await admin_service.log_audit(callback.from_user.id, "ban_user", tid, "Banned user")
    user = await user_service.get_user(tid)
    if user:
        await _send_user_card(callback, user, admin_service, callback.from_user.id)
    await callback.answer("🚫 User banned.")


@admin_router.callback_query(F.data.startswith("admin:u_unban:"))
async def cb_unban_exec(
    callback: CallbackQuery,
    admin_service: AdminService,
    user_service: UserService,
) -> None:
    if not await _check_perm_cb(callback, admin_service, "ban_users"):
        return
    tid = int(callback.data.split(":")[2])
    await user_service.unban_user(tid)
    await admin_service.log_audit(callback.from_user.id, "unban_user", tid, "Unbanned user")
    user = await user_service.get_user(tid)
    if user:
        await _send_user_card(callback, user, admin_service, callback.from_user.id)
    await callback.answer("✅ User unbanned.")


# ── Broadcast ────────────────────────────────────────────────────────────────

@admin_router.callback_query(F.data == "admin:broadcast")
async def cb_broadcast_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "broadcast"):
        return
    await state.set_state(AdminStates.broadcast_text)
    await _safe_edit(
        callback,
        "📢 <b>Broadcast Message</b>\n\nSend the message text to broadcast to all active users:",
        cancel_kb("admin:home"),
    )
    await callback.answer()


@admin_router.message(AdminStates.broadcast_text)
async def msg_broadcast_confirm(
    message: Message, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_msg(message, admin_service, "broadcast"):
        await state.clear()
        return
    if not message.text:
        await message.answer("Please send text.", reply_markup=cancel_kb("admin:home"))
        return
    await state.update_data(broadcast_msg=message.text)
    await message.answer(
        f"📢 <b>Confirm Broadcast?</b>\n\nPreview:\n{esc(message.text)}",
        reply_markup=confirm_kb("admin:broadcast_yes", "admin:home"),
        parse_mode="HTML",
    )


@admin_router.callback_query(F.data == "admin:broadcast_yes")
async def cb_broadcast_send(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    admin_service: AdminService,
    user_service: UserService,
) -> None:
    if not await _check_perm_cb(callback, admin_service, "broadcast"):
        return
    data = await state.get_data()
    text = data.get("broadcast_msg", "")
    await state.clear()
    if not text:
        await callback.answer("Nothing to broadcast.", show_alert=True)
        return

    user_ids = await user_service.get_all_active_user_ids()
    await _safe_edit(
        callback,
        f"📢 Broadcasting to <code>{len(user_ids)}</code> users...",
        InlineKeyboardMarkup(inline_keyboard=[]),
    )

    sent = 0
    failed = 0
    for uid in user_ids:
        try:
            await bot.send_message(uid, f"📢 <b>Announcement</b>\n\n{esc(text)}", parse_mode="HTML")
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.04)

    await admin_service.log_audit(
        callback.from_user.id, "broadcast", None, f"Sent={sent}, Failed={failed}"
    )
    await _safe_edit(
        callback,
        f"✅ <b>Broadcast Complete</b>\nSent: <code>{sent}</code> | Failed: <code>{failed}</code>",
        InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Admin Panel", callback_data="admin:home")]]
        ),
    )
    await callback.answer()


# ── Redeem Codes ─────────────────────────────────────────────────────────────

@admin_router.callback_query(F.data == "admin:codes")
async def cb_codes_menu(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_codes"):
        return
    await _safe_edit(
        callback,
        "🎟 <b>Redeem Code Management</b>\n━━━━━━━━━━━━━━━━━━",
        admin_codes_kb(),
    )
    await callback.answer()


@admin_router.callback_query(F.data == "admin:code_create")
async def cb_code_create(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_codes"):
        return
    await state.set_state(AdminStates.create_code_input)
    await _safe_edit(
        callback,
        "➕ <b>Create Redeem Code</b>\n\n"
        "Send in format:\n<code>CODE REWARD MAX_USES PER_USER_LIMIT [DAYS_VALID]</code>\n\n"
        "Example: <code>WELCOME50 50 100 1 7</code> (or omit days for no expiry)",
        cancel_kb("admin:codes"),
    )
    await callback.answer()


@admin_router.message(AdminStates.create_code_input)
async def msg_code_create(
    message: Message,
    state: FSMContext,
    admin_service: AdminService,
    redeem_service: RedeemService,
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_codes"):
        await state.clear()
        return
    parts = (message.text or "").strip().split()
    if len(parts) not in (4, 5):
        await message.answer(
            "❌ Invalid format. Use: CODE REWARD MAX_USES PER_USER_LIMIT [DAYS_VALID]",
            reply_markup=cancel_kb("admin:codes"),
        )
        return

    code = parts[0]
    reward = parse_positive_int(parts[1], min_val=1, max_val=1_000_000)
    max_uses = parse_positive_int(parts[2], min_val=1, max_val=1_000_000)
    per_user = parse_positive_int(parts[3], min_val=1, max_val=1000)
    expires_at: str | None = None
    if len(parts) == 5:
        days = parse_positive_int(parts[4], min_val=1, max_val=3650)
        if days is None:
            await message.answer("❌ Invalid DAYS_VALID.", reply_markup=cancel_kb("admin:codes"))
            return
        from datetime import timedelta
        expires_at = (utc_now() + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    if reward is None or max_uses is None or per_user is None:
        await message.answer("❌ Numeric arguments must be positive integers.", reply_markup=cancel_kb("admin:codes"))
        return

    ok, res = await redeem_service.create_code(
        code, reward, max_uses, per_user, expires_at, message.from_user.id
    )
    await state.clear()
    if ok:
        await admin_service.log_audit(message.from_user.id, "create_code", None, f"{res} (+{reward})")
        await message.answer(f"✅ Created code <code>{res}</code> (+{reward} credits).", reply_markup=admin_codes_kb(), parse_mode="HTML")
    else:
        await message.answer(f"❌ {esc(res)}", reply_markup=admin_codes_kb(), parse_mode="HTML")


@admin_router.callback_query(F.data == "admin:code_list")
async def cb_code_list(
    callback: CallbackQuery, admin_service: AdminService, redeem_service: RedeemService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_codes"):
        return
    codes = await redeem_service.list_codes(limit=20)
    lines = []
    for c in codes:
        st = "🟢" if c["is_active"] else "🔴"
        exp = c["expires_at"] or "Never"
        lines.append(
            f"{st} <code>{c['code']}</code> | +{c['reward_amount']}cr | "
            f"{c['used_count']}/{c['max_uses']} | Exp: {exp}"
        )
    body = "\n".join(lines) if lines else "<i>No redeem codes created yet.</i>"
    await _safe_edit(
        callback,
        f"🎟 <b>Redeem Codes</b>\n━━━━━━━━━━━━━━━━━━\n{body}",
        admin_codes_kb(),
    )
    await callback.answer()


@admin_router.callback_query(F.data == "admin:code_disable")
async def cb_code_disable(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_codes"):
        return
    await state.set_state(AdminStates.disable_code_input)
    await _safe_edit(
        callback,
        "🚫 Send the <b>Code</b> to disable:",
        cancel_kb("admin:codes"),
    )
    await callback.answer()


@admin_router.message(AdminStates.disable_code_input)
async def msg_code_disable(
    message: Message,
    state: FSMContext,
    admin_service: AdminService,
    redeem_service: RedeemService,
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_codes"):
        await state.clear()
        return
    ok = await redeem_service.set_code_active(message.text or "", False)
    await state.clear()
    if ok:
        await admin_service.log_audit(message.from_user.id, "disable_code", None, (message.text or "").upper())
        await message.answer("✅ Code disabled.", reply_markup=admin_codes_kb())
    else:
        await message.answer("❌ Code not found.", reply_markup=admin_codes_kb())


# ── Settings ─────────────────────────────────────────────────────────────────

@admin_router.callback_query(F.data == "admin:settings")
async def cb_settings(
    callback: CallbackQuery, admin_service: AdminService, db
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_settings"):
        return
    settings = await db.get_all_settings()
    text = (
        "⚙️ <b>Bot Settings</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🎉 Signup Bonus: <code>{settings['signup_bonus']}</code>\n"
        f"🎁 Daily Bonus: <code>{settings['daily_bonus_amount']}</code>\n"
        f"🤝 Referral Reward: <code>{settings['referral_reward']}</code>\n"
        f"👑 VIP Daily Bonus: <code>{settings['vip_daily_bonus_amount']}</code>\n"
        f"🔍 Single Check Cost: <code>{settings['single_check_cost']}</code>\n"
        f"📂 Bulk Cost/Item: <code>{settings['bulk_check_cost_per_item']}</code>\n"
        f"📦 Bulk Max Batch: <code>{settings['bulk_max_batch']}</code>\n"
        f"👑 VIP Discount: <code>{settings['vip_check_discount_pct']}%</code>\n"
        f"💬 Support: <code>{esc(settings['support_contact'] or 'Not set')}</code>"
    )
    await _safe_edit(callback, text, admin_settings_kb(settings))
    await callback.answer()


@admin_router.callback_query(F.data.startswith("admin:set_tgl:"))
async def cb_setting_toggle(
    callback: CallbackQuery, admin_service: AdminService, db
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_settings"):
        return
    key = callback.data.split(":")[2]
    if key in ("daily_bonus_enabled", "maintenance_mode"):
        curr = await db.get_bool_setting(key, False)
        await db.set_setting(key, "0" if curr else "1")
        await admin_service.log_audit(callback.from_user.id, "toggle_setting", None, f"{key}={'0' if curr else '1'}")
    elif key == "leaderboard_metric":
        curr = await db.get_setting(key, "balance")
        nxt = "referrals" if curr == "balance" else "balance"
        await db.set_setting(key, nxt)
        await admin_service.log_audit(callback.from_user.id, "toggle_setting", None, f"{key}={nxt}")
    await cb_settings(callback, admin_service, db)


@admin_router.callback_query(F.data.startswith("admin:set_edit:"))
async def cb_setting_edit_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_settings"):
        return
    key = callback.data.split(":")[2]
    await state.set_state(AdminStates.edit_setting_val)
    await state.update_data(setting_key=key)
    await _safe_edit(
        callback,
        f"✏️ Send new value for <code>{esc(key)}</code>:",
        cancel_kb("admin:settings"),
    )
    await callback.answer()


@admin_router.message(AdminStates.edit_setting_val)
async def msg_setting_edit(
    message: Message, state: FSMContext, admin_service: AdminService, db
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_settings"):
        await state.clear()
        return
    data = await state.get_data()
    key = data["setting_key"]
    raw = (message.text or "").strip()

    if key == "support_contact":
        await db.set_setting(key, raw[:100])
    else:
        max_v = 100 if key == "vip_check_discount_pct" else 100_000
        val = parse_positive_int(raw, min_val=0, max_val=max_v)
        if val is None:
            await message.answer(f"❌ Enter an integer between 0 and {max_v}.", reply_markup=cancel_kb("admin:settings"))
            return
        await db.set_setting(key, str(val))

    await state.clear()
    await admin_service.log_audit(message.from_user.id, "edit_setting", None, f"{key}={raw[:60]}")
    settings = await db.get_all_settings()
    await message.answer(
        f"✅ Updated <code>{esc(key)}</code>.",
        reply_markup=admin_settings_kb(settings),
        parse_mode="HTML",
    )


# ── Admin Management (Owner / manage_admins) ─────────────────────────────────

@admin_router.callback_query(F.data == "admin:admins")
async def cb_admin_mgmt(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_admins"):
        return
    await _safe_edit(
        callback,
        "🛡 <b>Dynamic Admin Management</b>\n━━━━━━━━━━━━━━━━━━\n"
        "Manage bot administrators and their granular permissions.",
        admin_mgmt_kb(),
    )
    await callback.answer()


@admin_router.callback_query(F.data == "admin:adm_add")
async def cb_adm_add(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_admins"):
        return
    await state.set_state(AdminStates.add_admin_id)
    await _safe_edit(
        callback,
        "➕ <b>Add Admin</b>\n\nSend the numeric <b>Telegram ID</b> of the new admin:",
        cancel_kb("admin:admins"),
    )
    await callback.answer()


@admin_router.message(AdminStates.add_admin_id)
async def msg_adm_add(
    message: Message, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_admins"):
        await state.clear()
        return
    tid = parse_telegram_id(message.text or "")
    if tid is None:
        await message.answer("❌ Invalid numeric Telegram ID.", reply_markup=cancel_kb("admin:admins"))
        return
    ok, msg = await admin_service.add_admin(tid, message.from_user.id)
    await state.clear()
    icon = "✅" if ok else "⚠️"
    await message.answer(f"{icon} {esc(msg)}", reply_markup=admin_mgmt_kb(), parse_mode="HTML")


@admin_router.callback_query(F.data == "admin:adm_rem")
async def cb_adm_rem(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_admins"):
        return
    await state.set_state(AdminStates.rem_admin_id)
    await _safe_edit(
        callback,
        "➖ <b>Remove Admin</b>\n\nSend the numeric <b>Telegram ID</b> to remove:",
        cancel_kb("admin:admins"),
    )
    await callback.answer()


@admin_router.message(AdminStates.rem_admin_id)
async def msg_adm_rem(
    message: Message, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_admins"):
        await state.clear()
        return
    tid = parse_telegram_id(message.text or "")
    if tid is None:
        await message.answer("❌ Invalid numeric Telegram ID.", reply_markup=cancel_kb("admin:admins"))
        return
    ok, msg = await admin_service.remove_admin(tid, message.from_user.id)
    await state.clear()
    icon = "✅" if ok else "🚫"
    await message.answer(f"{icon} {esc(msg)}", reply_markup=admin_mgmt_kb(), parse_mode="HTML")


@admin_router.callback_query(F.data == "admin:adm_list")
async def cb_adm_list(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_admins"):
        return
    admins = await admin_service.list_admins()
    lines = [f"👑 Owner: <code>{admin_service.owner_id}</code> (Full Control)"]
    for a in admins:
        perms = await admin_service.get_permissions(int(a["user_id"]))
        uname = f"@{esc(a['username'])}" if a.get("username") else esc(a.get("first_name") or "Unknown")
        lines.append(f"🛡 <code>{a['user_id']}</code> ({uname}) — {len(perms)} perm(s)")
    await _safe_edit(
        callback,
        "📋 <b>Admin List</b>\n━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines),
        admin_mgmt_kb(),
    )
    await callback.answer()


@admin_router.callback_query(F.data == "admin:adm_perms")
async def cb_adm_perms_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_admins"):
        return
    await state.set_state(AdminStates.select_perm_admin_id)
    await _safe_edit(
        callback,
        "🔐 <b>Admin Permissions</b>\n\nSend the numeric <b>Telegram ID</b> of the admin:",
        cancel_kb("admin:admins"),
    )
    await callback.answer()


@admin_router.message(AdminStates.select_perm_admin_id)
async def msg_adm_perms_select(
    message: Message, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_perm_msg(message, admin_service, "manage_admins"):
        await state.clear()
        return
    tid = parse_telegram_id(message.text or "")
    if tid is None:
        await message.answer("❌ Invalid numeric Telegram ID.", reply_markup=cancel_kb("admin:admins"))
        return
    if admin_service.is_owner(tid):
        await state.clear()
        await message.answer("👑 Owner always has all permissions.", reply_markup=admin_mgmt_kb())
        return
    if not await admin_service.is_admin(tid):
        await message.answer("❌ That user is not an admin.", reply_markup=cancel_kb("admin:admins"))
        return
    await state.clear()
    perms = await admin_service.get_permissions(tid)
    await message.answer(
        f"🔐 <b>Permissions for Admin</b> <code>{tid}</code>",
        reply_markup=admin_perms_kb(tid, perms),
        parse_mode="HTML",
    )


@admin_router.callback_query(F.data.startswith("admin:perm_tgl:"))
async def cb_perm_toggle(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_admins"):
        return
    _, _, raw_tid, perm = callback.data.split(":", 3)
    tid = int(raw_tid)
    ok, _ = await admin_service.toggle_permission(tid, perm, callback.from_user.id)
    if not ok:
        await callback.answer("❌ Cannot modify this permission.", show_alert=True)
        return
    perms = await admin_service.get_permissions(tid)
    await _safe_edit(
        callback,
        f"🔐 <b>Permissions for Admin</b> <code>{tid}</code>",
        admin_perms_kb(tid, perms),
    )
    await callback.answer("✅ Permission updated.")


# ── Audit Logs & Backup ──────────────────────────────────────────────────────

@admin_router.callback_query(F.data.startswith("admin:audit:"))
async def cb_audit_logs(callback: CallbackQuery, admin_service: AdminService) -> None:
    if not await _check_perm_cb(callback, admin_service, "view_stats"):
        return
    try:
        page = max(0, int(callback.data.split(":")[2]))
    except (IndexError, ValueError):
        page = 0
    logs = await admin_service.get_audit_logs(limit=10, offset=page * 10)
    lines = []
    for log in logs:
        tgt = f" -> <code>{log['target_user_id']}</code>" if log["target_user_id"] else ""
        lines.append(
            f"• <code>{log['admin_id']}</code> <b>{esc(log['action'])}</b>{tgt}: "
            f"{esc(log['details'])} <i>({log['created_at']})</i>"
        )
    body = "\n".join(lines) if lines else "<i>No audit logs yet.</i>"
    await _safe_edit(
        callback,
        f"📜 <b>Admin Audit Logs</b> (Page {page + 1})\n━━━━━━━━━━━━━━━━━━\n{body}",
        pagination_kb("admin:audit", page, page + (2 if len(logs) == 10 else 1), "admin:home"),
    )
    await callback.answer()


@admin_router.callback_query(F.data == "admin:backup_now")
async def cb_backup_now(
    callback: CallbackQuery, admin_service: AdminService, backup_service: BackupService
) -> None:
    if not await _check_perm_cb(callback, admin_service, "manage_settings"):
        return
    dest = await backup_service.create_backup()
    await admin_service.log_audit(callback.from_user.id, "manual_backup", None, dest.name)
    await callback.answer(f"💾 Backup saved: {dest.name}", show_alert=True)


# ==========================================================================
# Handler: Admin Gen
# ==========================================================================

admin_gen_router = Router()





async def _check_gen_perm_cb(callback: CallbackQuery, admin_service: AdminService) -> bool:
    uid = callback.from_user.id
    if not await admin_service.is_admin(uid):
        await callback.answer("🚫 Unauthorized.", show_alert=True)
        return False
    if not await admin_service.has_permission(uid, "manage_gen"):
        await callback.answer("🚫 Missing gen management permission.", show_alert=True)
        return False
    return True


async def _check_gen_perm_msg(message: Message, admin_service: AdminService) -> bool:
    if not message.from_user:
        return False
    uid = message.from_user.id
    if not await admin_service.is_admin(uid):
        await message.answer("🚫 Unauthorized.")
        return False
    if not await admin_service.has_permission(uid, "manage_gen"):
        await message.answer("🚫 Missing gen management permission.")
        return False
    return True


class GenAdminStates(StatesGroup):
    gen_edit_setting_val = State()
    gen_api_url_input = State()
    gen_api_key_input = State()


# ── Gen Management ──────────────────────────────────────────────────────────

@admin_gen_router.callback_query(F.data == "admin:gen_home")
async def cb_gen_admin_home(
    callback: CallbackQuery,
    state: FSMContext,
    admin_service: AdminService,
    db,
) -> None:
    await state.clear()
    if not await _check_gen_perm_cb(callback, admin_service):
        return
    settings = await db.get_all_settings()
    gen_enabled = settings.get("gen_enabled", "1") == "1"
    gen_bonus_on = settings.get("gen_daily_bonus_enabled", "1") == "1"
    vip_only = settings.get("gen_vip_access_only", "0") == "1"

    text = (
        "✨ <b>Gen Management Panel</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"✨ <b>Gen Enabled:</b> {'🟢 YES' if gen_enabled else '🔴 NO'}\n"
        f"🎁 <b>Daily Gen Bonus:</b> {'🟢 YES' if gen_bonus_on else '🔴 NO'}\n"
        f"👑 <b>VIP Only Access:</b> {'🟢 YES' if vip_only else '🔴 NO'}\n"
        f"⚡ <b>Operation Cost:</b> <code>{settings.get('gen_operation_cost', '1')}</code> pts/record\n"
        f"📦 <b>Max Batch:</b> <code>{settings.get('gen_max_batch', '10')}</code>\n"
        f"🎁 <b>Daily Bonus Amount:</b> <code>{settings.get('gen_daily_bonus_amount', '10')}</code> pts\n"
        f"🤝 <b>Referral Reward:</b> <code>{settings.get('gen_referral_reward', '5')}</code> pts\n"
        f"👑 <b>VIP Discount:</b> <code>{settings.get('gen_vip_discount_pct', '50')}%</code>"
    )
    await _safe_edit(callback, text, admin_gen_kb(settings))
    await callback.answer()


@admin_gen_router.callback_query(F.data.startswith("admin:gen_tgl:"))
async def cb_gen_tgl(callback: CallbackQuery, admin_service: AdminService, db) -> None:
    if not await _check_gen_perm_cb(callback, admin_service):
        return
    key = callback.data.split(":")[2]
    curr = await db.get_bool_setting(key, False)
    await db.set_setting(key, "0" if curr else "1")
    await admin_service.log_audit(callback.from_user.id, "gen_tgl_setting", None, f"{key}={'0' if curr else '1'}")
    await cb_gen_admin_home(callback, type("FakeState", (), {"clear": lambda s: None})(), admin_service, db)


@admin_gen_router.callback_query(F.data.startswith("admin:gen_edit:"))
async def cb_gen_edit_prompt(
    callback: CallbackQuery, state: FSMContext, admin_service: AdminService
) -> None:
    if not await _check_gen_perm_cb(callback, admin_service):
        return
    key = callback.data.split(":")[2]
    await state.set_state(GenAdminStates.gen_edit_setting_val)
    await state.update_data(gen_setting_key=key)
    await _safe_edit(
        callback,
        f"✏️ Send new value for <code>{esc(key)}</code>:",
        cancel_kb("admin:gen_home"),
    )
    await callback.answer()


@admin_gen_router.message(GenAdminStates.gen_edit_setting_val)
async def msg_gen_setting_edit(
    message: Message, state: FSMContext, admin_service: AdminService, db
) -> None:
    if not await _check_gen_perm_msg(message, admin_service):
        await state.clear()
        return
    data = await state.get_data()
    key = data["gen_setting_key"]
    raw = (message.text or "").strip()
    max_v = 100 if key == "gen_vip_discount_pct" else 100_000
    val = parse_positive_int(raw, min_val=0, max_val=max_v)
    if val is None:
        await message.answer(f"❌ Enter an integer between 0 and {max_v}.", reply_markup=cancel_kb("admin:gen_home"))
        return
    await db.set_setting(key, str(val))
    await state.clear()
    await admin_service.log_audit(message.from_user.id, "gen_edit_setting", None, f"{key}={val}")
    settings = await db.get_all_settings()
    await message.answer(
        f"✅ Updated <code>{esc(key)}</code> to <code>{val}</code>.",
        reply_markup=admin_gen_kb(settings),
        parse_mode="HTML",
    )


@admin_gen_router.callback_query(F.data == "admin:gen_stats")
async def cb_gen_stats(callback: CallbackQuery, admin_service: AdminService, gen_service: GenService) -> None:
    if not await _check_gen_perm_cb(callback, admin_service):
        return
    stats = await gen_service.get_stats()
    text = (
        "📊 <b>Gen Statistics</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 <b>Active Gen Users:</b> <code>{stats['active_gen_users']}</code>\n"
        f"💳 <b>Gen Points in Circulation:</b> <code>{stats['circulation']}</code>\n"
        f"📈 <b>Total Points Earned:</b> <code>{stats['total_earned']}</code>\n"
        f"📉 <b>Total Points Spent:</b> <code>{stats['total_spent']}</code>\n"
        f"⚡ <b>Total Gen Operations:</b> <code>{stats['total_operations']}</code>\n"
        f"📦 <b>Total Records Generated:</b> <code>{stats['total_records_generated']}</code>\n"
        f"🤝 <b>Total Gen Referrals:</b> <code>{stats['total_refs']}</code>\n"
        f"🎁 <b>Total Referral Points:</b> <code>{stats['total_ref_points']}</code>"
    )
    await _safe_edit(
        callback, text,
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Gen Panel", callback_data="admin:gen_home")]
        ]),
    )
    await callback.answer()


@admin_gen_router.callback_query(F.data.startswith("admin:gen_tx_logs:"))
async def cb_gen_tx_logs(callback: CallbackQuery, admin_service: AdminService, db) -> None:
    if not await _check_gen_perm_cb(callback, admin_service):
        return
    try:
        page = max(0, int(callback.data.split(":")[2]))
    except (IndexError, ValueError):
        page = 0
    rows = await db.fetchall(
        "SELECT * FROM gen_transactions ORDER BY id DESC LIMIT 10 OFFSET ?",
        (page * 10,),
    )
    lines = []
    for tx in rows:
        sign = "+" if tx["amount"] >= 0 else ""
        lines.append(
            f"• <code>{tx['user_id']}</code> {sign}<code>{tx['amount']}</code> "
            f"[{esc(tx['tx_type'])}] {esc(tx['description'][:30])}"
        )
    body = "\n".join(lines) if lines else "<i>No Gen transactions yet.</i>"
    await _safe_edit(
        callback,
        f"📜 <b>Gen Transaction Logs</b> (Page {page + 1})\n━━━━━━━━━━━━━━━━━━\n{body}",
        pagination_kb("admin:gen_tx_logs", page, page + (2 if len(rows) == 10 else 1), "admin:gen_home"),
    )
    await callback.answer()


@admin_gen_router.callback_query(F.data == "admin:gen_api_cfg")
async def cb_gen_api_cfg(callback: CallbackQuery, state: FSMContext, admin_service: AdminService) -> None:
    # Only Owner can configure the sandbox API URL and key
    if not admin_service.is_owner(callback.from_user.id):
        await callback.answer("🚫 Only the Owner can configure the Sandbox API.", show_alert=True)
        return
    await state.set_state(GenAdminStates.gen_api_url_input)
    await _safe_edit(
        callback,
        "🔗 <b>Configure Authorized Sandbox API</b>\n\n"
        "Send the new sandbox API URL (must be https://) or send <code>CLEAR</code> to remove:\n\n"
        "<i>Only connect to authorized sandbox/test-data providers. "
        "Never point this at live payment gateways.</i>",
        cancel_kb("admin:gen_home"),
    )
    await callback.answer()


@admin_gen_router.message(GenAdminStates.gen_api_url_input)
async def msg_gen_api_url(
    message: Message, state: FSMContext, admin_service: AdminService, gen_api_service: GenApiService, db
) -> None:
    if not admin_service.is_owner(message.from_user.id):
        await state.clear()
        return
    raw = (message.text or "").strip()
    if raw.upper() == "CLEAR":
        await db.set_setting("gen_api_url", "")
        await state.clear()
        await message.answer("✅ Sandbox API URL cleared.", reply_markup=cancel_kb("admin:gen_home"))
        await admin_service.log_audit(message.from_user.id, "gen_api_cfg", None, "URL cleared")
        return
    if raw and not gen_api_service.validate_url(raw):
        await message.answer(
            "❌ Invalid URL. Must be a valid public HTTPS URL\nSend again or /cancel:",
            reply_markup=cancel_kb("admin:gen_home"),
        )
        return
    await db.set_setting("gen_api_url", raw[:300])
    await state.update_data(pending_api_url=raw)
    await state.set_state(GenAdminStates.gen_api_key_input)
    await message.answer(
        "🔑 Now send the API Key for this sandbox API (or send <code>SKIP</code> to keep existing):",
        reply_markup=cancel_kb("admin:gen_home"),
        parse_mode="HTML",
    )


@admin_gen_router.message(GenAdminStates.gen_api_key_input)
async def msg_gen_api_key(
    message: Message, state: FSMContext, admin_service: AdminService, db
) -> None:
    if not admin_service.is_owner(message.from_user.id):
        await state.clear()
        return
    raw_key = (message.text or "").strip()
    if raw_key.upper() != "SKIP":
        # Store key in bot_settings (never logged)
        await db.set_setting("gen_api_key", raw_key[:300])
    await state.clear()
    await admin_service.log_audit(message.from_user.id, "gen_api_cfg", None, "URL+Key updated (key redacted)")
    await message.answer(
        "✅ Sandbox API configured securely. Use Test Connection to verify.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🧪 Test Now", callback_data="admin:gen_api_test"),
             InlineKeyboardButton(text="⬅️ Gen Panel", callback_data="admin:gen_home")]
        ]),
    )


@admin_gen_router.callback_query(F.data == "admin:gen_api_test")
async def cb_gen_api_test(
    callback: CallbackQuery, admin_service: AdminService, gen_api_service: GenApiService, db
) -> None:
    if not await _check_gen_perm_cb(callback, admin_service):
        return
    url, key = await gen_api_service.get_config()
    if not url:
        await callback.answer("ℹ️ No external Sandbox API configured. Using local fallback.", show_alert=True)
        return
    await callback.answer("🧪 Testing connection...")
    ok, detail, ms = await gen_api_service.test_connection(url, key)
    icon = "✅" if ok else "❌"
    text = (
        f"🧪 <b>Sandbox API Connection Test</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{icon} <b>Result:</b> {esc(detail)}\n"
        f"⏱ <b>Response Time:</b> <code>{ms}ms</code>"
    )
    await _safe_edit(
        callback, text,
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Gen Panel", callback_data="admin:gen_home")]
        ]),
    )


# ==============================================================================
# Entrypoint & Dispatcher Builder
# ==============================================================================

async def _vip_expiration_loop(vip_service: VipService, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            await vip_service.expire_due_vips()
        except Exception as exc:
            logger.exception("VIP expiration check failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=600)
            break
        except asyncio.TimeoutError:
            continue


def build_dispatcher(
    db: Database,
    owner_id: int,
    backup_dir: Path,
    cfg: Config | None = None,
) -> tuple[Dispatcher, dict]:
    user_service = UserService(db)
    credit_service = CreditService(db)
    referral_service = ReferralService(db)
    vip_service = VipService(db)
    redeem_service = RedeemService(db)
    sandbox_service = SandboxService(db, credit_service, vip_service)
    admin_service = AdminService(db, owner_id)
    backup_service = BackupService(db, backup_dir)
    gen_api_service = GenApiService(db)
    gen_service = GenService(db, gen_api_service, vip_service)
    payment_service = PaymentService(
        db,
        credit_service,
        enabled=cfg.payment_enabled if cfg else False,
        provider=cfg.payment_provider if cfg else "stripe_test",
        api_base_url=cfg.payment_api_base_url if cfg else "https://api.stripe.com/v1",
        api_key=cfg.payment_api_key if cfg else "",
        webhook_secret=cfg.payment_webhook_secret if cfg else "",
        timeout_sec=cfg.payment_timeout_sec if cfg else 10.0,
        success_url=cfg.payment_success_url if cfg else "https://t.me",
        cancel_url=cfg.payment_cancel_url if cfg else "https://t.me",
    )

    dp = Dispatcher(storage=MemoryStorage())

    services = {
        "db": db,
        "user_service": user_service,
        "credit_service": credit_service,
        "referral_service": referral_service,
        "vip_service": vip_service,
        "redeem_service": redeem_service,
        "sandbox_service": sandbox_service,
        "admin_service": admin_service,
        "backup_service": backup_service,
        "gen_service": gen_service,
        "gen_api_service": gen_api_service,
        "payment_service": payment_service,
    }
    dp.workflow_data.update(services)

    dp.message.middleware(ThrottleMiddleware())
    dp.callback_query.middleware(ThrottleMiddleware())
    dp.message.middleware(AccessControlMiddleware())
    dp.callback_query.middleware(AccessControlMiddleware())

    dp.include_routers(
        start_router,
        profile_router,
        balance_router,
        bonus_router,
        referral_router,
        leaderboard_router,
        redeem_router,
        history_router,
        support_router,
        sandbox_router,
        gen_router,
        payment_router,
        admin_router,
        admin_gen_router,
    )

    @dp.error()
    async def on_error(event: ErrorEvent) -> None:
        logger.exception("Unhandled update error: %s", event.exception)

    return dp, services


async def main() -> None:
    cfg = load_config()
    setup_logging(
        cfg.log_dir,
        cfg.log_level,
        cfg.bot_token,
        extra_secrets=[cfg.payment_api_key, cfg.payment_webhook_secret, cfg.gen_api_key],
    )

    if not cfg.bot_token or cfg.bot_token == "your_telegram_bot_token_here":
        logger.error(
            "BOT_TOKEN is not configured! Please set BOT_TOKEN and OWNER_ID in .env"
        )
        sys.exit(1)

    if cfg.owner_id <= 0:
        logger.warning(
            "OWNER_ID is not set or invalid in .env. Set OWNER_ID=<your_numeric_telegram_id>."
        )

    db = Database(cfg.db_path)
    await db.connect()

    dp, services = build_dispatcher(db, cfg.owner_id, cfg.backup_dir, cfg=cfg)
    bot = Bot(
        token=cfg.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    stop_event = asyncio.Event()
    vip_task = asyncio.create_task(_vip_expiration_loop(services["vip_service"], stop_event))
    backup_task = asyncio.create_task(services["backup_service"].run_periodic_loop(stop_event))

    # Render Web Services require an HTTP listener on 0.0.0.0:$PORT.
    # This lightweight endpoint runs alongside Telegram long polling.
    async def health_check(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "cc-checker-x"})

    http_app = web.Application()
    http_app.router.add_get("/", health_check)
    http_app.router.add_get("/health", health_check)
    http_runner = web.AppRunner(http_app)
    port_raw = os.getenv("PORT", "10000").strip()
    try:
        port = int(port_raw)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        logger.error("Invalid PORT value: %r", port_raw)
        await bot.session.close()
        await db.close()
        raise SystemExit(1)

    logger.info("Starting CC Checker X HTTP health server on 0.0.0.0:%s", port)
    try:
        await http_runner.setup()
        site = web.TCPSite(http_runner, host="0.0.0.0", port=port)
        await site.start()
        logger.info("Starting CC Checker X via Telegram polling...")
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        stop_event.set()
        vip_task.cancel()
        backup_task.cancel()
        await asyncio.gather(vip_task, backup_task, return_exceptions=True)
        await http_runner.cleanup()
        await bot.session.close()
        await db.close()
        logger.info("CC Checker X stopped cleanly.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass