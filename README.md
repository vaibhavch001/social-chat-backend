# Social Chat Backend

A lightweight REST API starter for social chat applications, built with **FastAPI** and **SQLite**. It provides account registration, login, private conversations, and message history.

## Features

- Email-based registration and login
- PBKDF2-HMAC-SHA256 password hashing with per-user random salts
- Signed bearer access tokens with expiry
- Private conversations with membership checks
- Message history with bounded pagination
- SQLite foreign keys and indexes
- Request validation, HTTP errors, automated tests, and generated OpenAPI docs

## Quick start

Requires Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
export CHAT_SECRET_KEY="replace-with-a-long-random-secret"
export CHAT_DB_PATH="./data/chat.db"
uvicorn app.main:app --reload
```

Open the interactive docs at http://127.0.0.1:8000/docs.

## API overview

| Method | Endpoint | Purpose |
|---|---|---|
| GET | /health | Health check |
| POST | /auth/register | Create an account |
| POST | /auth/login | Sign in and receive a bearer token |
| GET | /users/me | Get your profile |
| GET | /users/{user_id} | Get a public profile |
| POST | /conversations | Create a private conversation |
| GET | /conversations | List your conversations |
| POST | /conversations/{id}/messages | Send a message |
| GET | /conversations/{id}/messages | Read message history |

## Run tests

```bash
pytest
```

## Docker

```bash
docker build -t social-chat-backend .
docker run --rm -p 8000:8000 -e CHAT_SECRET_KEY="replace-this-secret" -e CHAT_DB_PATH="/data/chat.db" -v chat-data:/data social-chat-backend
```

## Security and production notes

- Set CHAT_SECRET_KEY to a long, random value and keep it out of source control.
- Terminate TLS at a trusted reverse proxy.
- Add rate limiting, email verification, password reset, account lockout, and abuse reporting before production use.
- Use a managed database and migration tooling for larger deployments.
- Access tokens currently last 24 hours. Add refresh-token rotation and revocation if required.
- Do not commit credentials, user data, or production database files.

## Contributing

Issues and pull requests are welcome. Please include tests for behavior changes and document security-sensitive changes.

## License

MIT. See LICENSE.
