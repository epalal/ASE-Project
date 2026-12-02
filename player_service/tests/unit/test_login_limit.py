"""Login limit, tested through POST /login on the real service and a real Redis."""
from concurrent.futures import ThreadPoolExecutor
import time

import pytest

import app as player_app
from app import create_app, _login_attempt_key
from db.db import db

GOOD = {"username": "ada", "password": "password-1"}
BAD = {"username": "ada", "password": "wrong-password"}


@pytest.fixture
def client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'limit.db'}",
            # No signing key: a correct password ends in 500, after the limit logic.
            "JWT_PRIVATE_KEY": None,
            "JWT_PRIVATE_KEY_PATH": None,
        }
    )
    with app.app_context():
        db.create_all()
    test_client = app.test_client()
    assert test_client.post("/account", json=GOOD).status_code == 201
    return test_client


def statuses(client, body, times):
    return [client.post("/login", json=body).status_code for _ in range(times)]


def test_the_fifth_wrong_password_locks_the_account(client):
    assert statuses(client, BAD, 5) == [401, 401, 401, 401, 429]


def test_the_right_password_is_refused_during_the_lockout(client):
    statuses(client, BAD, 5)
    res = client.post("/login", json=GOOD)
    assert res.status_code == 429
    assert res.get_json()["error"] == "too_many_attempts"


def test_an_unknown_username_gets_the_same_answers(client):
    known = [client.post("/login", json=BAD).get_json() for _ in range(6)]
    unknown = [
        client.post("/login", json={**BAD, "username": "nobody"}).get_json()
        for _ in range(6)
    ]
    assert known == unknown


def test_another_account_is_not_locked(client):
    statuses(client, BAD, 5)
    assert statuses(client, {**BAD, "username": "bob"}, 1) == [401]


def test_a_right_password_resets_the_count(client):
    statuses(client, BAD, 4)
    client.post("/login", json=GOOD)
    assert statuses(client, BAD, 4) == [401, 401, 401, 401]


def test_the_counter_and_the_lockout_expire(client, test_redis):
    key = _login_attempt_key("ada")
    statuses(client, BAD, 1)
    assert 60 < test_redis.ttl(key) <= 120
    statuses(client, BAD, 4)
    assert 0 < test_redis.ttl(key) <= 60


@pytest.mark.parametrize("password, status", [("1234567", 400), ("12345678", 201)])
def test_the_minimum_password_length_is_8(client, password, status):
    res = client.post("/account", json={"username": "new_user", "password": password})
    assert res.status_code == status


def test_parallel_requests_get_at_most_five_password_checks(client, monkeypatch):
    checked = []

    def slow_check(*_args):
        checked.append(1)
        time.sleep(0.2)  # keeps the requests overlapping
        return False

    monkeypatch.setattr(player_app, "checkpw", slow_check)
    app = client.application
    with ThreadPoolExecutor(max_workers=12) as pool:
        codes = list(
            pool.map(lambda _: app.test_client().post("/login", json=BAD).status_code, range(12))
        )
    assert len(checked) == 5
    assert sorted(codes) == [401] * 4 + [429] * 8
