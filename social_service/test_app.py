# Set up the key before importing app, because auth.py reads it at import time.
import os
import tempfile
from pathlib import Path

import pytest
import jwt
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
    db.set_player("player-a", "Ari", "ari.png", "red")
    db.set_player("player-b", "Bo", "bo.png", "blue")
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
        json={"name": "Aria", "avatar": "new.png", "faction": "green"},
    )

    assert response.status_code == 200
    assert response.json["id"] == "player-a"
    assert response.json["name"] == "Aria"
    assert response.json["avatar"] == "new.png"


def test_put_player_requires_name(client):
    response = client.put(
        "/players/me",
        headers=auth_headers(),
        json={"avatar": "new.png"},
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

'''
def test_challenge_creation_and_duplicate(client):
    headers = auth_headers()

    response = client.post(
        "/players/player-b/challenge",
        headers=headers,
    )
    assert response.status_code == 201
    assert response.json["status"] == "pending"

    response = client.post(
        "/players/player-b/challenge",
        headers=headers,
    )
    assert response.status_code == 201


def test_challenge_pair_is_order_independent(client):
    headers = auth_headers()

    created = client.post(
        "/players/player-b/challenge",
        headers=headers,
    )
    assert created.status_code == 201

    fetched = client.get(
        "/players/player-b/challenge",
        headers=headers,
    )
    assert fetched.status_code == 200
    assert fetched.json["challenge_id"] == created.json["challenge_id"]
'''