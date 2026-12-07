"""The stub must answer like the real service.

Put this file in player_service/tests/ and run, from player_service/:
    PYTHONPATH=.:../player_stub pytest tests/test_stub_contract.py
It needs the disposable Redis described in tests/conftest.py.
"""
import json
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest

from app import create_app
from db.db import db
from player_stub import create_app as create_stub_app, create_stub

GOOD = {"username": "ada", "password": "pw-123456"}


@pytest.fixture(scope="module")
def key_pem():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def clients(tmp_path, key_pem):
    real = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'contract.db'}",
            "JWT_PRIVATE_KEY": key_pem,
        }
    )
    with real.app_context():
        db.create_all()  # temporary test database
    stub = create_stub_app({"TESTING": True, "JWT_PRIVATE_KEY": key_pem})
    return real.test_client(), stub.test_client()


def same(clients, method, path, **kwargs):
    real, stub = (getattr(c, method)(path, **kwargs) for c in clients)
    assert stub.status_code == real.status_code
    real_body, stub_body = real.get_json(), stub.get_json()
    assert stub_body.keys() == real_body.keys()
    # The access token and the ID of a new account are different at every run (each
    # service makes its own); everything else must be identical.
    for field in real_body.keys() - {"access_token", "id"}:
        assert stub_body[field] == real_body[field]
    if "id" in real_body:  # the ID of a new account: both are UUIDs
        assert str(uuid.UUID(real_body["id"])) == real_body["id"]
        assert str(uuid.UUID(stub_body["id"])) == stub_body["id"]
    # RFC 6749 5.1: the token answer must never be cached
    for header in ("Cache-Control", "Pragma"):
        assert stub.headers.get(header) == real.headers.get(header)
    return real_body, stub_body


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "[]",
        '{"username": "u1", "password": NaN}',
        json.dumps({"username": 1, "password": "pw-123456"}),
        json.dumps({"username": "bad user", "password": "pw-123456"}),
        json.dumps({"username": "u" * 65, "password": "pw-123456"}),
        json.dumps({"username": "u1", "password": "1234567"}),
        json.dumps({"username": "u1", "password": "p" * 73}),
        json.dumps({"username": "u1", "password": "abcd\n"}),
        "x" * 11_000,
        "[" * 9_999,
    ],
)
@pytest.mark.parametrize("path", ["/account", "/auth"])
def test_invalid_input_gets_the_same_answer(clients, path, raw):
    same(clients, "post", path, data=raw)


def test_account_and_login_flow_matches(clients, key_pem):
    real_account, stub_account = same(clients, "post", "/account", json=GOOD)[0:2]
    same(clients, "post", "/account", json=GOOD)  # duplicate
    same(clients, "post", "/auth", json={**GOOD, "password": "wrong-pw"})
    real, stub = same(clients, "post", "/auth", json=GOOD)

    assert stub["token_type"] == real["token_type"] == "Bearer"
    assert stub["expires_in"] == real["expires_in"]
    public_key = jwt.algorithms.RSAAlgorithm(jwt.algorithms.RSAAlgorithm.SHA256).prepare_key(
        key_pem
    ).public_key()
    claims = [
        jwt.decode(
            body["access_token"], public_key, algorithms=["RS256"],
            audience="monster-tamers", issuer="player-service",
        )
        for body in (real, stub)
    ]
    assert claims[0].keys() == claims[1].keys()
    assert claims[0]["sub"] == real_account["id"]
    assert claims[1]["sub"] == stub_account["id"]
    assert claims[1]["exp"] - claims[1]["iat"] == claims[0]["exp"] - claims[0]["iat"]


@pytest.mark.parametrize("username", ["ada", "nobody"])
def test_the_login_lockout_matches(clients, username):
    same(clients, "post", "/account", json=GOOD)
    wrong = {"username": username, "password": "wrong-password"}
    answers = [same(clients, "post", "/auth", json=wrong)[0] for _ in range(6)]
    assert answers[-1]["error"] == "too_many_attempts"
    same(clients, "post", "/auth", json=GOOD)  # ada: locked; nobody: ada still logs in

def test_a_good_login_resets_both_counters(clients):
    same(clients, "post", "/account", json=GOOD)
    wrong = {**GOOD, "password": "wrong-password"}
    for body in [wrong] * 4 + [GOOD] + [wrong] * 4:
        same(clients, "post", "/auth", json=body)

def test_the_stub_lockout_ends_after_60_seconds(key_pem):
    # Stub only: the real expiry is done by Redis (see tests/unit/test_login_limit.py).
    now = [1000.0]
    stub = create_stub_app(
        {"TESTING": True, "JWT_PRIVATE_KEY": key_pem, "CLOCK": lambda: now[0]}
    ).test_client()
    stub.post("/account", json=GOOD)
    for _ in range(5):
        stub.post("/auth", json={**GOOD, "password": "wrong-password"})
    now[0] += 59
    assert stub.post("/auth", json=GOOD).status_code == 429
    now[0] += 1
    assert stub.post("/auth", json=GOOD).status_code == 200

def test_revoke_token_is_ignored_by_both(clients):
    same(clients, "post", "/account", json=GOOD)
    real, _ = same(clients, "post", "/auth", json={**GOOD, "revoke_token": "abc"})
    assert "access_token" in real

def test_a_lone_surrogate_gets_the_same_answer(clients):
    same(clients, "post", "/account", data='{"username": "u1", "password": "abcdefgh\\ud800"}')

def test_health_and_unknown_paths_match(clients):
    same(clients, "get", "/health")
    same(clients, "get", "/missing")
    same(clients, "delete", "/auth")


def test_users_get_different_ids(clients):
    _, stub = clients
    ids = {
        stub.post("/account", json={**GOOD, "username": name}).get_json()["id"]
        for name in ("ada", "bob")
    }
    assert len(ids) == 2


def test_a_missing_signing_key_gets_the_same_answer(clients):
    for client in clients:
        client.application.config.update(JWT_PRIVATE_KEY=None, JWT_PRIVATE_KEY_PATH=None)
    same(clients, "post", "/account", json=GOOD)
    same(clients, "post", "/auth", json=GOOD)


def test_the_stub_has_the_same_routes_as_the_service(clients):
    real, stub = (
        {(r.rule, tuple(sorted(r.methods))) for r in c.application.url_map.iter_rules()}
        for c in clients
    )
    assert stub == real


# --- /__tokens: the Encounter tests' helper, outside the real service's contract ---

def _helper(key_pem, **kwargs):
    return create_stub(private_key=key_pem, **kwargs).test_client()


def test_tokens_helper_is_off_by_default(key_pem, monkeypatch):
    monkeypatch.delenv("STUB_TEST_HELPERS", raising=False)
    res = _helper(key_pem).post("/__tokens", json={"player_ids": ["tamer-a"]})
    assert res.status_code == 404


def test_tokens_helper_follows_the_environment_variable(key_pem, monkeypatch):
    monkeypatch.setenv("STUB_TEST_HELPERS", "1")
    assert _helper(key_pem).post("/__tokens", json={"player_ids": ["tamer-a"]}).status_code == 200
    monkeypatch.setenv("STUB_TEST_HELPERS", "0")
    assert _helper(key_pem).post("/__tokens", json={"player_ids": ["tamer-a"]}).status_code == 404


def test_helper_tokens_have_the_claims_of_a_real_token(clients, key_pem):
    real, _ = clients
    real.post("/account", json=GOOD)
    real_token = real.post("/auth", json=GOOD).get_json()["access_token"]
    helper_token = _helper(key_pem, test_helpers=True).post(
        "/__tokens", json={"player_ids": ["tamer-a"]}
    ).get_json()["tokens"]["tamer-a"]

    public_key = jwt.algorithms.RSAAlgorithm(jwt.algorithms.RSAAlgorithm.SHA256).prepare_key(
        key_pem
    ).public_key()
    claims = [
        jwt.decode(t, public_key, algorithms=["RS256"], audience="monster-tamers", issuer="player-service")
        for t in (real_token, helper_token)
    ]
    assert claims[0].keys() == claims[1].keys()
    assert claims[1]["sub"] == claims[1]["username"] == "tamer-a"
    assert claims[1]["exp"] - claims[1]["iat"] == claims[0]["exp"] - claims[0]["iat"]


def test_helper_can_make_expired_tokens(key_pem):
    token = _helper(key_pem, test_helpers=True).post(
        "/__tokens", json={"player_ids": ["tamer-a"], "expired": True}
    ).get_json()["tokens"]["tamer-a"]
    public_key = jwt.algorithms.RSAAlgorithm(jwt.algorithms.RSAAlgorithm.SHA256).prepare_key(
        key_pem
    ).public_key()
    with pytest.raises(jwt.ExpiredSignatureError):
        jwt.decode(token, public_key, algorithms=["RS256"], audience="monster-tamers", issuer="player-service")


@pytest.mark.parametrize("body", [{}, {"player_ids": []}, {"player_ids": [1]}, {"player_ids": ["x" * 65]}])
def test_helper_refuses_bad_requests(key_pem, body):
    assert _helper(key_pem, test_helpers=True).post("/__tokens", json=body).status_code == 400
