import json
import logging
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest
import requests

from app import create_app
from audit import audit

PASSWORD = "S3cret-pw-do-not-log"
TOKEN = "header.payload-do-not-log.signature"
GATEWAY_DIR = Path(__file__).resolve().parents[1]

@pytest.fixture
def client(caplog):
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    caplog.set_level(logging.INFO, logger="audit")
    return app.test_client()

def upstream(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return patch("requests.request", return_value=response)

def lines(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "audit"]

def login(client, username="ada"):
    return client.post("/auth", json={"username": username, "password": PASSWORD})

def test_the_token_answer_is_never_cached(client):
    """RFC 6749 5.1: the answer with the access token carries no-store and no-cache."""
    body = {"access_token": TOKEN, "token_type": "Bearer", "expires_in": 900}
    with upstream(200, body):
        res = login(client)

    assert res.status_code == 200
    assert res.get_json() == body
    assert res.headers["Cache-Control"] == "no-store"
    assert res.headers["Pragma"] == "no-cache"

def test_a_refused_login_is_not_changed(client):
    with upstream(401, {"error": "unauthorized", "message": "Invalid username or password"}):
        res = login(client)

    assert res.status_code == 401
    assert res.get_json()["error"] == "unauthorized"
    assert "access_token" not in res.get_data(as_text=True)

@pytest.mark.parametrize(
    "status, outcome",
    [(200, "success"), (401, "denied"), (403, "denied"), (500, "failure")],
)
def test_a_login_is_recorded_with_user_and_outcome(client, caplog, status, outcome):
    with upstream(status, {"error": "e", "message": "m"}):
        login(client)

    (event,) = lines(caplog)
    assert (event["event"], event["user"], event["outcome"]) == ("gateway_request", "ada", outcome)
    assert (event["method"], event["path"], event["status"]) == ("POST", "/auth", str(status))
    assert event["ts"].endswith("+00:00") and event["ip"]

def test_a_registration_records_the_claimed_name(client, caplog):
    with upstream(201, {}):
        client.post("/account", json={"username": "ada", "password": PASSWORD})

    (event,) = lines(caplog)
    assert (event["user"], event["outcome"]) == ("ada", "success")

@pytest.mark.parametrize("username", ["bad name", "ada\nroot", "u" * 65, 7, None])
def test_a_name_that_does_not_look_like_a_name_is_hidden(client, caplog, username):
    with upstream(400, {"error": "invalid_input", "message": "m"}):
        login(client, username)

    (event,) = lines(caplog)
    assert event["user"] == "?"

def test_a_protected_route_does_not_claim_an_identity(client, caplog):
    with upstream(200, {}):
        client.get("/team", headers={"Authorization": f"Bearer {TOKEN}"})

    (event,) = lines(caplog)
    assert event["user"] == "-"
    assert TOKEN not in caplog.text

def test_no_password_or_token_is_written(client, caplog):
    with upstream(200, {"access_token": TOKEN, "token_type": "Bearer", "expires_in": 900}):
        login(client)
    client.post("/auth", data='{"password":"' + PASSWORD)

    assert len(lines(caplog)) == 2  
    assert PASSWORD not in caplog.text
    assert TOKEN not in caplog.text

def test_a_rate_limited_request_is_recorded_as_denied(client, caplog):
    with upstream(401, {"error": "unauthorized", "message": "m"}):
        statuses = [login(client).status_code for _ in range(21)]

    assert statuses[-1] == 429
    last = lines(caplog)[-1]
    assert (last["outcome"], last["status"]) == ("denied", "429")

def test_the_health_check_is_not_recorded(client, caplog):
    client.get("/health")

    assert lines(caplog) == []

def test_a_newline_cannot_forge_a_second_line(client, caplog):
    audit("gateway_request", "success", user='ada\n{"user":"root"}', path="/a\r\nb")

    (record,) = [r for r in caplog.records if r.name == "audit"]
    assert "\n" not in record.getMessage() and "\r" not in record.getMessage()

def test_a_long_value_is_cut_in_the_audit_line(client, caplog):
    audit("gateway_request", "success", user="a" * 500, path="/" + "b" * 500)

    (line,) = lines(caplog)
    assert all(len(value) <= 64 for value in line.values())


def test_very_deep_json_is_refused_without_reaching_a_service(client, caplog):
    with patch("requests.request", side_effect=AssertionError("forwarded")):
        response = client.post("/auth", data="[" * 9999, content_type="application/json")

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_request"


def test_the_line_reaches_stdout_without_any_logging_setup():
    result = subprocess.run(
        [sys.executable, "-c", "from audit import audit; audit('gateway_request', 'denied')"],
        cwd=GATEWAY_DIR,
        capture_output=True,
        text=True,
        check=True,
    )

    (line,) = result.stdout.splitlines()
    assert json.loads(line)["outcome"] == "denied"


@pytest.mark.parametrize("setting", ["AUTH_URL", "MONSTER_URL", "ENCOUNTER_URL", "SOCIAL_URL"])
def test_the_gateway_does_not_start_with_a_plain_http_service_url(setting):
    """Passwords and tokens go to these services: a URL without TLS stops the start-up."""
    with pytest.raises(RuntimeError, match=setting):
        create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://", setting: "http://service:5001"})


def test_the_access_log_of_gunicorn_never_writes_the_query_string():
    """%(r)s and %(q)s would copy the whole request line, query string included, into the log."""
    (cmd_line,) = [line for line in (GATEWAY_DIR / "Dockerfile").read_text().splitlines() if line.startswith("CMD ")]
    command = json.loads(cmd_line[len("CMD "):])
    log_format = command[command.index("--access-logformat") + 1]
    assert "%(U)s" in log_format
    for forbidden in ("%(r)s", "%(q)s", "%(f)s", "%(a)s"):
        assert forbidden not in log_format


def test_every_call_to_a_service_checks_its_certificate_against_the_project_ca(client):
    """The proxied routes and the asset route both pass verify=CA_CERT_PATH to requests."""
    ca = client.application.config["CA_CERT_PATH"]
    with upstream(200, []) as call:
        client.get("/monsters")
    assert call.call_args.kwargs["verify"] == ca

    asset = requests.Response()
    asset.status_code = 200
    asset._content = b"png"
    with patch("requests.get", return_value=asset) as get:
        client.get("/assets/monsters/a.png")
    assert get.call_args.kwargs["verify"] == ca


def test_a_service_with_a_certificate_from_another_ca_is_refused_with_502(client):
    """requests raises SSLError when the certificate is not signed by our CA; the client sees only a 502."""
    with patch("requests.request", side_effect=requests.exceptions.SSLError("unknown ca")):
        response = client.get("/monsters")
    assert response.status_code == 502
    assert response.get_json()["error"] == "upstream_error"
    assert "unknown ca" not in response.get_data(as_text=True)


def test_only_error_and_message_of_a_service_error_reach_the_client(client):
    """A stack trace, a SQL text or any other extra field stays inside."""
    body = {"error": "invalid_request", "message": "Bad monster", "trace": "File app.py line 9", "sql": "SELECT 1"}
    with upstream(400, body):
        response = client.get("/monsters")
    assert response.status_code == 400
    assert response.get_json() == {"error": "invalid_request", "message": "Bad monster"}


@pytest.mark.parametrize("body", [{"detail": "secret path /app/db.py"}, ["a list"], "text"])
def test_an_error_in_an_unknown_shape_becomes_a_generic_one(client, body):
    with upstream(500, body):
        response = client.get("/monsters")
    assert response.status_code == 500
    assert response.get_json() == {"error": "upstream_error", "message": "An internal service request failed"}


def test_a_foreign_origin_is_not_echoed_and_no_credentials_are_allowed(client):
    response = client.get("/health", headers={"Origin": "https://evil.example"})
    assert response.headers["Access-Control-Allow-Origin"] == client.application.config["FRONTEND_ORIGIN"]
    assert "Access-Control-Allow-Credentials" not in response.headers


def test_the_client_cannot_choose_the_address_in_the_audit_log(client, caplog):
    client.post(
        "/auth",
        json={"username": "ada", "password": PASSWORD},
        headers={"X-Forwarded-For": "203.0.113.99"},
        environ_base={"REMOTE_ADDR": "192.0.2.7"},
    )
    assert [line["ip"] for line in lines(caplog)] == ["192.0.2.7"]


def test_the_limited_routes_fail_closed_when_the_rate_limit_store_is_down():
    """Nothing listens on port 1: a limited route answers 500 and never reaches a service,
    instead of running with no limit. The routes without a limit keep working."""
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "rediss://127.0.0.1:1/0"})
    client = app.test_client()
    with upstream(200, []) as call:
        response = client.get("/monsters")
    assert response.status_code == 500
    assert response.get_json()["error"] == "server_error"
    assert not call.called
    assert client.get("/health").status_code == 200
