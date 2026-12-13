import os

os.environ.setdefault("RATELIMIT_STORAGE_URI", "memory://")

from gateway.app import create_app


def test_monster_catalog_is_limited_per_ip(monkeypatch):
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    monkeypatch.setattr("gateway.app.forward", lambda *args, **kwargs: ([], None))
    client = app.test_client()

    for _ in range(30):
        assert client.get("/monsters").status_code == 200

    response = client.get("/monsters")
    assert response.status_code == 429
    assert response.get_json()["error"] == "rate_limit_exceeded"
    assert client.get(
        "/monsters",
        environ_base={"REMOTE_ADDR": "192.0.2.10"},
    ).status_code == 200


def test_collection_limit_is_separate_from_catalog_limit(monkeypatch):
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    monkeypatch.setattr("gateway.app.forward", lambda *args, **kwargs: ({}, None))
    client = app.test_client()

    for _ in range(30):
        assert client.get("/monsters").status_code == 200
    for _ in range(30):
        assert client.get("/collection").status_code == 200

    response = client.get("/collection")
    assert response.status_code == 429


def test_gateway_rejects_nan_oversized_and_path_traversal(monkeypatch):
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    client = app.test_client()

    res_nan = client.post(
        "/encounters",
        data='{"challenge_id": NaN}',
        content_type="application/json",
    )
    assert res_nan.status_code == 400
    assert res_nan.get_json()["error"] == "invalid_request"

    res_traversal = client.get("/encounters/..%2Fteam")
    assert res_traversal.status_code in (400, 404)
    assert "error" in res_traversal.get_json()

    res_dotdot = client.get("/encounters/..")
    assert res_dotdot.status_code == 400
    assert res_dotdot.get_json()["error"] == "invalid_request"

    res_asset_traversal = client.get("/assets/monsters/..%2Fsecret.txt")
    assert res_asset_traversal.status_code in (400, 404)

    res_asset_dotdot = client.get("/assets/monsters/..")
    assert res_asset_dotdot.status_code == 400

    huge = '{"username": "' + "a" * 11_000 + '", "password": "securepassword"}'
    res_large = client.post("/account", data=huge, content_type="application/json")
    assert res_large.status_code == 413
    assert res_large.get_json()["error"] == "request_entity_too_large"

    not_found = client.get("/internal/rewards")
    assert not_found.status_code == 404
    assert "error" in not_found.get_json()
    assert "message" in not_found.get_json()


def test_account_creation_is_limited_per_ip(monkeypatch):
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    monkeypatch.setattr("gateway.app.forward", lambda *args, **kwargs: ({}, None))
    client = app.test_client()
    body = {"username": "someone", "password": "password-1"}

    for _ in range(20):
        assert client.post("/account", json=body).status_code == 201

    response = client.post("/account", json=body)
    assert response.status_code == 429
    assert response.get_json()["error"] == "rate_limit_exceeded"
    assert client.post("/account", json=body, environ_base={"REMOTE_ADDR": "192.0.2.10"}).status_code == 201


def test_a_single_dot_is_not_a_valid_id_or_file_name(monkeypatch):
    """"." in a URL means "this folder": /encounters/. would reach the list route."""
    forwarded = []
    monkeypatch.setattr("gateway.app.forward", lambda *args, **kwargs: (forwarded.append(args), ({}, None))[1])
    monkeypatch.setattr("gateway.app.requests.get", lambda *args, **kwargs: forwarded.append(args))
    client = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"}).test_client()

    answers = [
        client.get("/encounters/."),
        client.get("/encounters/%2e"),
        client.post("/encounters/./action", json={"action": "escape"}),
        client.get("/assets/monsters/."),
    ]

    assert [answer.status_code for answer in answers] == [400, 400, 400, 400]
    assert all(answer.get_json()["error"] == "invalid_request" for answer in answers)
    assert forwarded == []


def test_gateway_proxies_monster_assets(monkeypatch):
    class FakeAssetResponse:
        status_code = 200
        content = b"fake-jpeg-bytes"
        headers = {"Content-Type": "image/jpeg"}

    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    monkeypatch.setattr("gateway.app.requests.get", lambda *args, **kwargs: FakeAssetResponse())
    client = app.test_client()

    res = client.get("/assets/monsters/Monster%20collection_1.jpeg")
    assert res.status_code == 200
    assert res.data == b"fake-jpeg-bytes"
    assert res.mimetype == "image/jpeg"


def test_gateway_allows_localhost_and_loopback_frontend_origins():
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    client = app.test_client()

    # The frontend is served over HTTPS (frontend_service), so only its HTTPS origins are allowed.
    for origin in ("https://localhost:8080", "https://127.0.0.1:8080"):
        res = client.get("/health", headers={"Origin": origin})
        assert res.status_code == 200
        assert res.headers["Access-Control-Allow-Origin"] == origin

    for other_origin in ("https://evil.example", "http://localhost:8080"):
        other = client.get("/health", headers={"Origin": other_origin})
        assert other.headers["Access-Control-Allow-Origin"] == "https://localhost:8080"

def test_a_crafted_player_id_is_not_forwarded(monkeypatch):
    forwarded = []
    monkeypatch.setattr("gateway.app.forward", lambda *args, **kwargs: (forwarded.append(args), ({}, None))[1])
    client = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"}).test_client()

    assert client.get("/players/../challenge").status_code == 400
    assert client.post("/players/%2e%2e/challenge").status_code == 400
    assert forwarded == []
