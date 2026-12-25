from fastapi.testclient import TestClient
from app.main import create_app

def make_client(tmp_path):
    return TestClient(create_app(str(tmp_path / "test.db"), "test-secret-key-for-tests"))
def register(client, email):
    response = client.post("/auth/register", json={"email": email, "display_name": email.split("@")[0], "password": "a-strong-password-123"})
    assert response.status_code == 201
    return response.json()
def auth(token): return {"Authorization": f"Bearer {token}"}

def test_health_and_registration(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/health").json()["status"] == "ok"
    user = register(client, "alice@example.com")
    assert user["token_type"] == "bearer"
    assert client.get("/users/me", headers=auth(user["access_token"])).status_code == 200

def test_duplicate_registration_and_bad_login(tmp_path):
    client = make_client(tmp_path)
    register(client, "alice@example.com")
    duplicate = client.post("/auth/register", json={"email": "alice@example.com", "display_name": "Alice", "password": "a-strong-password-123"})
    assert duplicate.status_code == 409
    bad = client.post("/auth/login", json={"email": "alice@example.com", "password": "wrong-password"})
    assert bad.status_code == 401

def test_conversation_messaging_and_private_access(tmp_path):
    client = make_client(tmp_path)
    alice = register(client, "alice@example.com")
    bob = register(client, "bob@example.com")
    eve = register(client, "eve@example.com")
    created = client.post("/conversations", headers=auth(alice["access_token"]), json={"participant_ids": [bob["id"]]})
    assert created.status_code == 201
    cid = created.json()["id"]
    sent = client.post(f"/conversations/{cid}/messages", headers=auth(bob["access_token"]), json={"body": "Hello!"})
    assert sent.status_code == 201
    messages = client.get(f"/conversations/{cid}/messages", headers=auth(alice["access_token"]))
    assert messages.status_code == 200 and messages.json()[0]["body"] == "Hello!"
    denied = client.get(f"/conversations/{cid}/messages", headers=auth(eve["access_token"]))
    assert denied.status_code == 404

def test_auth_required(tmp_path):
    assert make_client(tmp_path).get("/users/me").status_code == 401
