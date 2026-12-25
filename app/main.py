"""A small, secure REST API for a social chat application."""
from __future__ import annotations
import base64, hashlib, hmac, json, os, secrets, sqlite3, time
from contextlib import closing
from pathlib import Path
from typing import Annotated
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from pydantic import BaseModel, EmailStr, Field

DEFAULT_DB = os.getenv("CHAT_DB_PATH", "chat.db")
DEFAULT_SECRET = os.getenv("CHAT_SECRET_KEY", "development-only-change-me")

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"{_b64(salt)}.{_b64(digest)}"
def _verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split(".", 1)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), _unb64(salt), 310_000)
        return hmac.compare_digest(actual, _unb64(digest))
    except (ValueError, TypeError):
        return False
def _make_token(user_id: int, secret: str, ttl_seconds: int = 86400) -> str:
    payload = _b64(json.dumps({"sub": user_id, "exp": int(time.time()) + ttl_seconds}, separators=(",", ":")).encode())
    signature = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{signature}"
def _read_token(token: str, secret: str) -> int:
    try:
        payload, signature = token.split(".", 1)
        expected = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected): raise ValueError("Invalid signature")
        data = json.loads(_unb64(payload))
        if int(data["exp"]) < int(time.time()): raise ValueError("Expired token")
        return int(data["sub"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired access token") from exc

def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
def _init_db(path: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(_connect(path)) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS conversation_members (conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, PRIMARY KEY (conversation_id, user_id));
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, sender_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 4000), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS idx_members_user ON conversation_members(user_id);
        CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
        """)
        db.commit()

class RegisterInput(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=10, max_length=128)
class LoginInput(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
class ConversationInput(BaseModel):
    participant_ids: list[int] = Field(min_length=1, max_length=20)
class MessageInput(BaseModel):
    body: str = Field(min_length=1, max_length=4000)

def create_app(database_path: str = DEFAULT_DB, secret_key: str = DEFAULT_SECRET) -> FastAPI:
    _init_db(database_path)
    api = FastAPI(title="Social Chat Backend API", version="1.0.0", description="REST API for accounts, private conversations, and messages.")
    def db_connection():
        with closing(_connect(database_path)) as db:
            yield db
    DB = Annotated[sqlite3.Connection, Depends(db_connection)]
    def current_user(authorization: Annotated[str | None, Header()] = None, db: sqlite3.Connection = Depends(db_connection)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Bearer token required")
        user_id = _read_token(authorization[7:].strip(), secret_key)
        user = db.execute("SELECT id, email, display_name, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None: raise HTTPException(status_code=401, detail="Account no longer exists")
        return user
    User = Annotated[sqlite3.Row, Depends(current_user)]
    @api.get("/health", tags=["system"])
    def health(): return {"status": "ok", "service": "social-chat-backend"}
    @api.post("/auth/register", status_code=status.HTTP_201_CREATED, tags=["auth"])
    def register(payload: RegisterInput, db: DB):
        email = str(payload.email).strip().lower()
        try:
            cursor = db.execute("INSERT INTO users(email, display_name, password_hash) VALUES (?, ?, ?)", (email, payload.display_name.strip(), _hash_password(payload.password)))
            db.commit()
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="An account with this email already exists") from exc
        user_id = cursor.lastrowid
        return {"id": user_id, "email": email, "display_name": payload.display_name.strip(), "access_token": _make_token(user_id, secret_key), "token_type": "bearer"}
    @api.post("/auth/login", tags=["auth"])
    def login(payload: LoginInput, db: DB):
        user = db.execute("SELECT * FROM users WHERE email = ?", (str(payload.email).strip().lower(),)).fetchone()
        if user is None or not _verify_password(payload.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Incorrect email or password")
        return {"access_token": _make_token(user["id"], secret_key), "token_type": "bearer"}
    @api.get("/users/me", tags=["users"])
    def get_me(user: User): return dict(user)
    @api.get("/users/{user_id}", tags=["users"])
    def get_user(user_id: int, user: User, db: DB):
        result = db.execute("SELECT id, display_name, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
        if result is None: raise HTTPException(status_code=404, detail="User not found")
        return dict(result)
    @api.post("/conversations", status_code=201, tags=["conversations"])
    def create_conversation(payload: ConversationInput, user: User, db: DB):
        members = sorted(set(payload.participant_ids + [user["id"]]))
        if len(members) < 2: raise HTTPException(status_code=400, detail="A conversation needs at least two participants")
        marks = ",".join("?" for _ in members)
        existing = db.execute(f"SELECT id FROM users WHERE id IN ({marks})", members).fetchall()
        if len(existing) != len(members): raise HTTPException(status_code=404, detail="One or more participants do not exist")
        cursor = db.execute("INSERT INTO conversations DEFAULT VALUES")
        conversation_id = cursor.lastrowid
        db.executemany("INSERT INTO conversation_members(conversation_id, user_id) VALUES (?, ?)", [(conversation_id, member) for member in members])
        db.commit()
        return {"id": conversation_id, "participant_ids": members}
    @api.get("/conversations", tags=["conversations"])
    def list_conversations(user: User, db: DB):
        rows = db.execute("SELECT c.id, c.created_at FROM conversations c JOIN conversation_members m ON m.conversation_id = c.id WHERE m.user_id = ? ORDER BY c.id DESC", (user["id"],)).fetchall()
        return [dict(row) for row in rows]
    def require_member(conversation_id: int, user_id: int, db: sqlite3.Connection):
        member = db.execute("SELECT 1 FROM conversation_members WHERE conversation_id = ? AND user_id = ?", (conversation_id, user_id)).fetchone()
        if member is None: raise HTTPException(status_code=404, detail="Conversation not found")
    @api.post("/conversations/{conversation_id}/messages", status_code=201, tags=["messages"])
    def send_message(conversation_id: int, payload: MessageInput, user: User, db: DB):
        require_member(conversation_id, user["id"], db)
        body = payload.body.strip()
        if not body: raise HTTPException(status_code=422, detail="Message cannot be blank")
        cursor = db.execute("INSERT INTO messages(conversation_id, sender_id, body) VALUES (?, ?, ?)", (conversation_id, user["id"], body))
        db.commit()
        row = db.execute("SELECT id, conversation_id, sender_id, body, created_at FROM messages WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)
    @api.get("/conversations/{conversation_id}/messages", tags=["messages"])
    def list_messages(conversation_id: int, user: User, db: DB, limit: int = Query(default=50, ge=1, le=100), before_id: int | None = Query(default=None, ge=1)):
        require_member(conversation_id, user["id"], db)
        if before_id is None:
            rows = db.execute("SELECT id, conversation_id, sender_id, body, created_at FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?", (conversation_id, limit)).fetchall()
        else:
            rows = db.execute("SELECT id, conversation_id, sender_id, body, created_at FROM messages WHERE conversation_id = ? AND id < ? ORDER BY id DESC LIMIT ?", (conversation_id, before_id, limit)).fetchall()
        return [dict(row) for row in reversed(rows)]
    return api

app = create_app()
