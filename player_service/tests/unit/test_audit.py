import json
import logging
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest

from app import create_app
from audit import audit
from db.db import User, db

SECRET_PASSWORD = "S3cret-pw-do-not-log"
WRONG_PASSWORD = "wrong-pw-do-not-log"
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def private_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def app(tmp_path, private_key):
    application = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
            "JWT_PRIVATE_KEY": private_key,
        }
    )
    with application.app_context():
        db.create_all()  # temporary test database
    return application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def registered(client, caplog):
    """A client with the user "ada"; the log starts empty."""
    response = client.post(
        "/account", json={"username": "ada", "password": SECRET_PASSWORD}
    )
    assert response.status_code == 201
    caplog.set_level(logging.INFO, logger="audit")
    caplog.clear()
    return client


def lines(caplog, event=None):
    found = [json.loads(r.getMessage()) for r in caplog.records if r.name == "audit"]
    return [x for x in found if event is None or x["event"] == event]


def login(client, password, username="ada"):
    return client.post("/auth", json={"username": username, "password": password})


def test_a_new_account_is_recorded(client, caplog):
    caplog.set_level(logging.INFO, logger="audit")

    client.post("/account", json={"username": "ada", "password": SECRET_PASSWORD})

    (event,) = lines(caplog)
    assert (event["event"], event["user"], event["outcome"]) == ("request", "ada", "success")
    assert (event["method"], event["path"], event["status"]) == ("POST", "/account", "201")
    assert event["ts"].endswith("+00:00")


def test_a_duplicate_account_is_a_failure(registered, caplog):
    registered.post("/account", json={"username": "ada", "password": SECRET_PASSWORD})

    (event,) = lines(caplog)
    assert (event["user"], event["outcome"], event["status"]) == ("ada", "failure", "409")


@pytest.mark.parametrize("username", ["ada", "nobody"])
def test_a_wrong_login_is_denied_and_recorded(registered, caplog, username):
    assert login(registered, WRONG_PASSWORD, username).status_code == 401

    for name in ("login", "request"):
        (event,) = lines(caplog, name)
        assert (event["user"], event["outcome"]) == (username, "denied")


def test_a_good_login_is_recorded_with_name_and_id(app, registered, caplog):
    response = login(registered, SECRET_PASSWORD)
    assert response.status_code == 200
    with app.app_context():  # the login answer has no ID: it is in the database
        user_id = User.query.filter_by(username="ada").one().id

    (event,) = lines(caplog, "login")
    assert (event["user"], event["outcome"]) == ("ada", "success")
    assert event["user_id"] == str(user_id)
    (request_event,) = lines(caplog, "request")
    assert (request_event["user"], request_event["outcome"]) == ("ada", "success")


def test_an_invalid_login_does_not_record_raw_input(registered, caplog):
    assert login(registered, SECRET_PASSWORD, "bad name\nroot").status_code == 400

    (event,) = lines(caplog, "login")
    assert (event["user"], event["outcome"]) == ("?", "failure")
    assert "bad name" not in caplog.text


def test_a_login_without_signing_key_is_a_failure(app, registered, caplog):
    app.config.update(JWT_PRIVATE_KEY=None, JWT_PRIVATE_KEY_PATH=None)

    assert login(registered, SECRET_PASSWORD).status_code == 500

    (event,) = lines(caplog, "login")
    assert (event["user"], event["outcome"]) == ("ada", "failure")


def test_no_password_token_or_key_is_ever_written(registered, caplog, private_key):
    token = login(registered, SECRET_PASSWORD).get_json()["access_token"]
    login(registered, WRONG_PASSWORD)
    registered.post("/account", json={"username": "ada", "password": SECRET_PASSWORD})
    registered.post("/auth", data='{"password":"' + SECRET_PASSWORD)  # broken JSON

    assert lines(caplog)  # without this, an empty log would pass the test
    for secret in (SECRET_PASSWORD, WRONG_PASSWORD, token, private_key.splitlines()[1]):
        assert secret not in caplog.text


def test_a_rejected_big_body_is_recorded(registered, caplog):
    assert registered.post("/auth", data="x" * 20_000).status_code == 413

    (event,) = lines(caplog, "request")
    assert (event["outcome"], event["status"]) == ("failure", "413")


def test_an_unknown_path_is_recorded_and_cut(registered, caplog):
    registered.get("/" + "a" * 500)

    (event,) = lines(caplog)
    assert len(event["path"]) == 64


def test_the_health_check_is_not_recorded_but_misuse_is(registered, caplog):
    registered.get("/health")
    assert lines(caplog) == []

    registered.post("/health")
    (event,) = lines(caplog)
    assert event["status"] == "405"


def test_a_newline_cannot_forge_a_second_line(caplog):
    caplog.set_level(logging.INFO, logger="audit")

    audit("request", "success", user='ada\n{"user":"root"}', path="/a\r\nb")

    (record,) = [r for r in caplog.records if r.name == "audit"]
    assert "\n" not in record.getMessage() and "\r" not in record.getMessage()


def test_long_values_are_cut_and_the_timestamp_cannot_be_replaced(caplog):
    caplog.set_level(logging.INFO, logger="audit")

    audit("request", "success", user="u" * 500, ts="1999-01-01", note="n" * 500)

    (event,) = lines(caplog)
    assert len(event["user"]) == 64 and len(event["note"]) == 64
    assert event["ts"] != "1999-01-01"


def test_the_line_reaches_stdout_without_any_logging_setup():
    """caplog adds its own handler, so only a clean process shows what Docker sees."""
    result = subprocess.run(
        [sys.executable, "-c", "from audit import audit; audit('request', 'denied', user='ada')"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )

    (line,) = result.stdout.splitlines()
    assert json.loads(line)["user"] == "ada"


def test_the_service_does_not_create_tables_at_startup(monkeypatch, tmp_path):
    created = []
    monkeypatch.setattr(db, "create_all", lambda *a, **k: created.append(True))

    create_app({"SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'empty.db'}"})

    assert created == []
