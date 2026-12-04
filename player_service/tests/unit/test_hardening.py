import json
import os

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

@pytest.mark.stack
def test_redis_authentication_and_connection():
    """player-redis, which counts failed logins, refuses a client without its password.
    Runs against compose.player.yaml (pytest -m stack), which publishes it for tests only."""
    host = os.environ.get("PLAYER_STACK_REDIS_HOST", "localhost")
    port = int(os.environ.get("PLAYER_STACK_REDIS_PORT", "56380"))

    # "localhost", not the IP: the certificate names player-redis and localhost
    tls = {"ssl": True, "ssl_ca_certs": os.environ["PLAYER_STACK_CA"], "ssl_cert_reqs": "required"}

    with pytest.raises(redis.exceptions.AuthenticationError):
        redis.Redis(host=host, port=port, password="wrong_password", socket_timeout=2, **tls).ping()

    right = redis.Redis(host=host, port=port, password=os.environ["PLAYER_REDIS_PASSWORD"], socket_timeout=2, **tls)
    assert right.ping()

@pytest.mark.stack
def test_redis_refuses_a_connection_without_tls():
    """There is no plain-text port: a client that does not speak TLS gets no answer."""
    host = os.environ.get("PLAYER_STACK_REDIS_HOST", "localhost")
    port = int(os.environ.get("PLAYER_STACK_REDIS_PORT", "56380"))
    with pytest.raises(redis.exceptions.RedisError):
        redis.Redis(host=host, port=port, password=os.environ["PLAYER_REDIS_PASSWORD"], socket_timeout=2).ping()

@pytest.mark.stack
def test_redis_certificate_is_checked_against_the_ca(tmp_path):
    """A CA that did not sign the Redis certificate makes the client stop."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    import datetime as dt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "other CA")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    other_ca = tmp_path / "other-ca.pem"
    other_ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    client = redis.Redis(
        host=os.environ.get("PLAYER_STACK_REDIS_HOST", "localhost"),
        port=int(os.environ.get("PLAYER_STACK_REDIS_PORT", "56380")),
        password=os.environ["PLAYER_REDIS_PASSWORD"],
        socket_timeout=2, ssl=True, ssl_ca_certs=str(other_ca), ssl_cert_reqs="required",
    )
    with pytest.raises(redis.exceptions.ConnectionError):
        client.ping()

def test_the_redis_client_uses_tls_when_a_ca_is_given():
    client = player_app.make_redis_client(
        {"REDIS_HOST": "player-redis", "REDIS_CA_CERT_PATH": "/certs/ca.pem"}
    )
    kwargs = client.connection_pool.connection_kwargs
    assert client.connection_pool.connection_class is redis.SSLConnection
    assert kwargs["ssl_ca_certs"] == "/certs/ca.pem"
    assert kwargs["ssl_cert_reqs"] == "required"
    assert kwargs["ssl_check_hostname"] is True

def test_the_redis_client_is_plain_without_a_ca():
    client = player_app.make_redis_client({})
    assert client.connection_pool.connection_class is redis.Connection
