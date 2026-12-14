# Set up the key before importing app, because auth.py reads it at import time.
import os
import tempfile
from pathlib import Path

import pytest
import jwt, json
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization


_test_dir = tempfile.TemporaryDirectory()
_test_dir_path = Path(_test_dir.name)

_private_key = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)
_private_key_path = _test_dir_path / "jwt_private.pem"
_public_key_path = _test_dir_path / "jwt_public.pem"

_private_key_path.write_bytes(
    _private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
)
_public_key_path.write_bytes(
    _private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
)

os.environ["JWT_PUBLIC_KEY_PATH"] = str(_public_key_path)
# os.environ["CA_PATH"] = None

import app as flask_app  # noqa: E402
from player_db import PlayerDatabase  # noqa: E402


@pytest.fixture
def client(monkeypatch, tmp_path):
    db_path = tmp_path / "players.db"
    monkeypatch.setattr(flask_app, "DATABASE", str(db_path))
    flask_app.app.config.update(TESTING=True)

    # Seed players needed for these tests.
    db = PlayerDatabase(str(db_path))
    db.set_player("player-a", "Ari", "1", "red")
    db.set_player("player-b", "Bo", "2", "blue")
    db.close()

    return flask_app.app.test_client()


def token_for(player_id="player-a", username="Ari", **overrides):
    claims = {
        "sub": player_id,
        "username": username,
        "aud": "monster-tamers",
        "iss": "player-service",
        "exp": 4_000_000_000,
    }
    claims.update(overrides)
    return jwt.encode(claims, _private_key, algorithm="RS256")


def auth_headers(player_id="player-a", username="Ari", **overrides):
    return {"Authorization": f"Bearer {token_for(player_id, username, **overrides)}"}


def test_missing_token_is_unauthorized(client):
    response = client.get("/players/me")
    assert response.status_code == 401


def test_invalid_token_is_unauthorized(client):
    response = client.get(
        "/players/me",
        headers={"Authorization": "Bearer not-a-valid-token"},
    )
    assert response.status_code == 401


def test_player_get_returns_authenticated_player(client):
    response = client.get(
        "/players/me",
        headers=auth_headers(),
    )

    assert response.status_code == 200
    assert response.json["id"] == "player-a"
    assert response.json["name"] == "Ari"


def test_put_player_updates_authenticated_player(client):
    response = client.put(
        "/players/me",
        headers=auth_headers(),
        json={"name": "Aria", "avatar": "1", "faction": "green"},
    )

    assert response.status_code == 200
    assert response.json["id"] == "player-a"
    assert response.json["name"] == "Aria"
    assert response.json["avatar"] == "1"


def test_put_player_requires_name(client):
    response = client.put(
        "/players/me",
        headers=auth_headers(),
        json={"avatar": "1"},
    )

    assert response.status_code == 400


def test_friends_list_and_add(client):
    response = client.post(
        "/players/me/friends",
        headers=auth_headers(),
        json={"friend_id": "player-b"},
    )
    print(response.data)
    assert response.status_code == 201

    response = client.get(
        "/players/me/friends",
        headers=auth_headers(),
    )
    assert response.status_code == 200
    assert [p["id"] for p in response.json["friends"]] == ["player-b"]


class FakeResponse:
    def __init__(self, payload):
        self.content = json.dumps(payload).encode()


class FakeSession:
    def __init__(self, responses):
        self.responses = responses
        self.verify = None
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        return FakeResponse(self.responses[url])


def test_challenge_post_creates_challenge(client, monkeypatch):
    session = FakeSession({
        "https://encounter-service:5003/internal/friend_team": {
            "monster_ids": ["1", "2", "3"]
        }
    })
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)

    response = client.post(
        "/players/me/friends",
        headers=auth_headers(),
        json={"friend_id": "player-b"},
    )

    response = client.post(
        "/players/player-b/challenge",
        headers=auth_headers(),
    )

    assert response.status_code == 201
    assert response.json["player_1"] == "player-a"
    assert response.json["player_2"] == "player-b"


def test_challenge_post_requires_team(client, monkeypatch):
    session = FakeSession({
        "https://encounter-service:5003/internal/friend_team": {}
    })
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)

    response = client.post(
        "/players/me/friends",
        headers=auth_headers(),
        json={"friend_id": "player-b"},
    )

    response = client.post(
        "/players/player-b/challenge",
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json["error"] == "Setup a team first."


def test_challenge_post_rejects_self_challenge(client, monkeypatch):
    session = FakeSession({})
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)

    response = client.post(
        "/players/player-a/challenge",
        headers=auth_headers(),
    )

    assert response.status_code == 400
    assert response.json["error"] == "A player cannot challenge themselves."


def test_challenge_post_rejects_unknown_player(client, monkeypatch):
    session = FakeSession({})
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)

    response = client.post(
        "/players/unknown-player/challenge",
        headers=auth_headers(),
    )

    assert response.status_code == 404
    assert response.json["error"] == "Both players must exist."


def test_challenge_get_returns_not_found(client, monkeypatch):
    session = FakeSession({})
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)

    response = client.get(
        "/players/player-b/challenge",
        headers=auth_headers(),
    )

    assert response.status_code == 404
    assert response.json["error"] == "Challenge not found."


def test_challenge_get_resolves_pending_challenge(client, monkeypatch):
    monkeypatch.setenv("SOCIAL_ENCOUNTER_SECRET", "social-encounter-test-secret")
    monkeypatch.setenv("SOCIAL_MONSTER_SECRET", "social-monster-test-secret")
    session = FakeSession({
        "https://encounter-service:5003/internal/friend_team": {
            "monster_ids": ["1", "2", "3"]
        },
        "https://monster-service:5002/internal/players/player-a/monsters": {"collection": [
            {"id": "1", "atk": 3, "hp": 2, "ownership_id": "1", "monster": {"element": "water"}},
            {"id": "2", "atk": 3, "hp": 2, "ownership_id": "2", "monster": {"element": "water"}},
            {"id": "3", "atk": 3, "hp": 2, "ownership_id": "3", "monster": {"element": "water"}},
        ]},
        "https://monster-service:5002/internal/players/player-b/monsters": {"collection": [
            {"id": "1", "atk": 3, "hp": 2, "ownership_id": "1", "monster": {"element": "water"}},
            {"id": "2", "atk": 3, "hp": 2, "ownership_id": "2", "monster": {"element": "water"}},
            {"id": "3", "atk": 3, "hp": 2, "ownership_id": "3", "monster": {"element": "water"}},
        ]}
    })
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)
    monkeypatch.setattr(flask_app.rules, "extract_winner", lambda *_args: 1)

    response = client.post(
        "/players/me/friends",
        headers=auth_headers(),
        json={"friend_id": "player-b"},
    )

    # Create the pending challenge first.
    created = client.post(
        "/players/player-b/challenge",
        headers=auth_headers(),
    )
    assert created.status_code == 201

    accepted = client.post(
        "/players/player-a/challenge",
        headers=auth_headers(player_id="player-b", username="Player B"),
    )

    # The GET handler requests both players' teams, then the monster list.
    session.responses["https://encounter-service:5003/internal/friend_team"] = {
        "monster_ids": ["1", "2", "3"]
    }
    monkeypatch.setattr(flask_app.requests, "Session", lambda: session)

    response = client.get(
        "/players/player-b/challenge",
        headers=auth_headers(),
    )

    assert response.status_code == 200
    encounter_calls = [call for call in session.calls if "encounter-service" in call["url"]]
    monster_calls = [call for call in session.calls if "monster-service" in call["url"]]
    assert encounter_calls
    assert monster_calls
    assert all(
        call["headers"]["X-Internal-Secret"] == "social-encounter-test-secret"
        for call in encounter_calls
    )
    assert all(
        call["headers"]["X-Internal-Secret"] == "social-monster-test-secret"
        for call in monster_calls
    )

    # The handler updates the database even though its response is built from
    # the row fetched before that update.
    db = PlayerDatabase(str(flask_app.DATABASE))
    try:
        row = db.conn.execute(
            "SELECT winner FROM Challenge WHERE challenge_id = ?",
            (created.json["challenge_id"],),
        ).fetchone()
        assert row["winner"] in ["player-a", "player-b"]
    finally:
        db.close()
