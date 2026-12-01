import json

import pytest

import redis
from unittest.mock import patch

import app as player_app
from app import create_app
from db.db import db

GOOD = {"username": "ada", "password": "password-1"}

def make_app(tmp_path, **config):
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'hardening.db'}",
            "JWT_PRIVATE_KEY": None,
            "JWT_PRIVATE_KEY_PATH": None,
            **config,
        }
    )
    with app.app_context():
        db.create_all()
    return app

@pytest.fixture
def client(tmp_path):
    return make_app(tmp_path).test_client()

def audit_lines(capsys):
    return [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith("{")]

def test_a_locked_out_attempt_is_recorded_as_denied(client, capsys):
    for _ in range(5):
        client.post("/auth", json=GOOD)
    capsys.readouterr()
    assert client.post("/auth", json=GOOD).status_code == 429
    assert [(r["event"], r["user"], r["outcome"]) for r in audit_lines(capsys)] == [
        ("login", "ada", "denied"),
        ("request", "ada", "denied"),
    ]

@pytest.mark.parametrize("path", ["/account", "/auth"])
def test_very_deep_json_is_refused_with_400(client, path):
    res = client.post(path, data="[" * 9_999)
    assert res.status_code == 400
    assert res.get_json()["error"] == "invalid_input"

def test_a_lone_surrogate_does_not_reveal_codec_details(client):
    res = client.post("/account", data='{"username": "u1", "password": "abcdefgh\\ud800"}')
    assert res.status_code == 400
    assert res.get_json()["message"] == "Password must be valid text"

def test_an_unexpected_error_does_not_reveal_its_text(client, monkeypatch):
    def broken(*_args):
        raise RuntimeError("internal-secret-detail")

    monkeypatch.setattr(player_app, "_reserve_login_attempt", broken)
    res = client.post("/auth", json=GOOD)
    assert res.status_code == 500
    assert "internal-secret-detail" not in res.get_data(as_text=True)

def test_an_unknown_user_also_costs_a_password_check(client, monkeypatch):
    checked = []

    def spy(password, stored_hash):
        checked.append(stored_hash)
        return False

    monkeypatch.setattr(player_app, "checkpw", spy)
    assert client.post("/auth", json=GOOD).status_code == 401
    assert checked == [player_app.DUMMY_PASSWORD_HASH]

@pytest.mark.parametrize("ttl", [0, 901])
def test_a_token_lifetime_outside_the_limit_stops_the_startup(tmp_path, ttl):
    with pytest.raises(RuntimeError, match="TOKEN_TTL_SECONDS"):
        make_app(tmp_path, TOKEN_TTL_SECONDS=ttl)

def test_without_redis_no_password_is_checked(client, monkeypatch):
    checked = []
    monkeypatch.setattr(player_app, "checkpw", lambda *a: checked.append(a))
    monkeypatch.setattr(
        player_app,
        "redis_client",
        player_app.redis.StrictRedis(host="127.0.0.1", port=1, socket_connect_timeout=1),
    )
    res = client.post("/auth", json=GOOD)
    assert res.status_code == 500
    assert checked == []

def test_redis_authentication_and_connection():
    redis_host = os.environ.get("REDIS_HOST", "127.0.0.1")
    redis_port = int(os.environ.get("REDIS_PORT", 6379))
    redis_password = os.environ.get("PLAYER_REDIS_PASSWORD", "S3cret-pw-do-not-log")

    assert redis_password, "Redis password is not defined."

    with pytest.raises(redis.exceptions.AuthenticationError):
        bad_client = redis.Redis(
            host=redis_host, 
            port=redis_port, 
            password="wrong_password", 
            socket_timeout=2
        )
        bad_client.ping()

    try:
        good_client = redis.Redis(
            host=redis_host, 
            port=redis_port, 
            password=redis_password, 
            socket_timeout=2
        )
        if good_client.ping():
            assert True
    except (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError):
        pytest.skip("Redis server is not reachable in this test setting.")