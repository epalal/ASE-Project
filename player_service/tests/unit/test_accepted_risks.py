"""Tests for the rows of THREAT_MODEL.md that were Accepted: 1, 11, 12 and 15.

They check the controls that exist today. They do not remove the limit that each row
states (spraying across usernames, a lockout anyone can start, a token that cannot be
revoked), so a row becomes Covered only for the part that is tested here.
"""
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app import TOKEN_TTL_SECONDS, _login_attempt_key, create_app
from db.db import User, db

GOOD = {"username": "ada", "password": "password-1"}
BAD = {"username": "ada", "password": "wrong-password"}


@pytest.fixture(scope="module")
def rsa_pair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    return private, public


def make_client(tmp_path, private_key=None, **config):
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'accepted.db'}",
            "JWT_PRIVATE_KEY": private_key,
            "JWT_PRIVATE_KEY_PATH": None,
            **config,
        }
    )
    with app.app_context():
        db.create_all()
    client = app.test_client()
    assert client.post("/account", json=GOOD).status_code == 201
    return client


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


# Row 1: password spraying. The service itself only limits per username; what slows a
# spray is the cost of each bcrypt check, and the gateway limit (see the gateway tests).

def test_the_stored_hash_uses_bcrypt_with_a_cost_of_at_least_12(client):
    with client.application.app_context():
        stored = User.query.filter_by(username="ada").one().password_hashed
    assert stored.startswith("$2b$12$") or int(stored.split("$")[2]) >= 12


def test_a_wrong_password_for_a_known_user_still_runs_bcrypt(client, monkeypatch):
    """Every attempt, for a user that exists or not, pays for one bcrypt check."""
    import app as player_app

    calls = []
    real = player_app.checkpw
    monkeypatch.setattr(player_app, "checkpw", lambda *a: calls.append(1) or real(*a))
    client.post("/auth", json=BAD)
    client.post("/auth", json={**BAD, "username": "nobody"})
    assert len(calls) == 2


# Row 11: flood. One invented username leaves one short-lived counter and nothing else.

def test_an_invented_username_leaves_one_counter_that_expires(client, test_redis):
    client.post("/auth", json={"username": "invented-1", "password": "wrong-password"})
    keys = test_redis.keys("player-service:login-attempts:*")
    assert keys == [_login_attempt_key("invented-1")]
    assert 0 < test_redis.ttl(keys[0]) <= 120
    assert "invented-1" not in keys[0]  # only a hash of the name is a key


def test_a_body_over_the_limit_is_refused_before_it_is_parsed(client):
    res = client.post("/account", data=b"{" + b" " * 10_000 + b"}", content_type="application/json")
    assert res.status_code == 413


# Row 12: lockout. It ends by itself and a locked-out caller cannot make it longer.

def test_requests_during_the_lockout_do_not_extend_it(client, test_redis):
    key = _login_attempt_key("ada")
    for _ in range(5):
        client.post("/auth", json=BAD)
    before = test_redis.pttl(key)
    for _ in range(10):
        assert client.post("/auth", json=BAD).status_code == 429
    assert 0 < test_redis.pttl(key) <= before


def test_the_lockout_ends_by_itself(client, test_redis):
    for _ in range(5):
        client.post("/auth", json=BAD)
    assert client.post("/auth", json=GOOD).status_code == 429
    test_redis.pexpire(_login_attempt_key("ada"), 50)
    time.sleep(0.2)
    assert client.post("/auth", json=BAD).status_code == 401


def test_the_lockout_is_at_most_a_minute_long(client, test_redis):
    for _ in range(5):
        client.post("/auth", json=BAD)
    assert 0 < test_redis.ttl(_login_attempt_key("ada")) <= 60


# Row 15: a stolen token. There is no revocation; what limits it is the lifetime.

def test_the_token_lives_at_most_15_minutes(tmp_path, rsa_pair):
    private, public = rsa_pair
    client = make_client(tmp_path, private)
    res = client.post("/auth", json=GOOD)
    assert res.status_code == 200
    claims = jwt.decode(
        res.get_json()["access_token"],
        public,
        algorithms=["RS256"],
        audience="monster-tamers",
        issuer="player-service",
    )
    assert claims["exp"] - claims["iat"] == res.get_json()["expires_in"] == TOKEN_TTL_SECONDS
    assert TOKEN_TTL_SECONDS <= 15 * 60


def test_a_shorter_lifetime_from_the_environment_is_used(tmp_path, rsa_pair):
    private, public = rsa_pair
    client = make_client(tmp_path, private, TOKEN_TTL_SECONDS=300)
    body = client.post("/auth", json=GOOD).get_json()
    claims = jwt.decode(body["access_token"], public, algorithms=["RS256"], audience="monster-tamers")
    assert body["expires_in"] == 300
    assert claims["exp"] - claims["iat"] == 300


def test_an_expired_token_is_refused_by_the_check_the_services_use(tmp_path, rsa_pair):
    private, public = rsa_pair
    client = make_client(tmp_path, private, TOKEN_TTL_SECONDS=1)
    token = client.post("/auth", json=GOOD).get_json()["access_token"]
    time.sleep(2.1)
    with pytest.raises(jwt.ExpiredSignatureError):
        jwt.decode(token, public, algorithms=["RS256"], audience="monster-tamers")


def test_the_login_answer_cannot_be_cached(tmp_path, rsa_pair):
    private, _ = rsa_pair
    res = make_client(tmp_path, private).post("/auth", json=GOOD)
    assert res.headers["Cache-Control"] == "no-store"
    assert res.headers["Pragma"] == "no-cache"
