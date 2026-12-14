import datetime
import time
import os
import pytest
import jwt
import json
import logging
from cryptography.fernet import Fernet
from sqlalchemy import text
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from app import create_app
from app.models import db, get_fernet, migrate_legacy_player_ids
from app.audit import audit
from datetime import datetime, timezone, timedelta


# Generate a temporary RS256 key pair for testing JWTs
_TEST_PRIV_KEY = rsa.generate_private_key(65537, 2048)
_TEST_PUB_PEM = _TEST_PRIV_KEY.public_key().public_bytes(
    serialization.Encoding.PEM,
    serialization.PublicFormat.SubjectPublicKeyInfo,
).decode()

os.environ["JWT_PUBLIC_KEY"] = _TEST_PUB_PEM
os.environ.pop("JWT_PUBLIC_KEY_PATH", None)

ENCOUNTER_SECRET = "test-encounter-monster-secret"
SOCIAL_SECRET = "test-social-monster-secret"


def test_missing_internal_secrets_fail_app_startup(monkeypatch):
    monkeypatch.delenv("ENCOUNTER_MONSTER_SECRET", raising=False)
    monkeypatch.delenv("SOCIAL_MONSTER_SECRET", raising=False)

    with pytest.raises(RuntimeError, match="ENCOUNTER_MONSTER_SECRET, SOCIAL_MONSTER_SECRET"):
        create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})


def test_shared_monster_secrets_fail_app_startup(monkeypatch):
    monkeypatch.setenv("ENCOUNTER_MONSTER_SECRET", "same-secret")
    monkeypatch.setenv("SOCIAL_MONSTER_SECRET", "same-secret")

    with pytest.raises(RuntimeError, match="must be different"):
        create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})


# Set environment variables for the test
@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_PUBLIC_KEY", _TEST_PUB_PEM)
    monkeypatch.setenv("ENCOUNTER_MONSTER_SECRET", ENCOUNTER_SECRET)
    monkeypatch.setenv("SOCIAL_MONSTER_SECRET", SOCIAL_SECRET)
    data_key_path = tmp_path / "data.key"
    data_key_path.write_bytes(Fernet.generate_key())
    monkeypatch.setenv("DATA_KEY_PATH", str(data_key_path))

    app = create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"
    })

    with app.test_client() as client:
        yield client

    with app.app_context():
        db.drop_all()

# Generate a JWT token for a given player ID
def make_token(player_id: str, expired: bool = False) -> str:
    """Generate a valid JWT token for testing matching auth.py requirements."""
    now = int(time.time())
    payload = {
        "iss": "player-service",
        "sub": player_id,
        "aud": "monster-tamers",
        "username": player_id,
        "exp": now - 60 if expired else now + 3600,
    }
    return jwt.encode(payload, _TEST_PRIV_KEY, algorithm="RS256")

# TEST US-10: "browse all existing monsters available" GET /monsters 
def test_get_catalog_valid(client):
    """Test 2xx: The monster catalog returns exactly the 16 monsters with types Fire, Water, Dark, Grass."""
    res = client.get("/monsters")
    assert res.status_code == 200
    data = res.get_json()
    assert len(data) == 16
    elements = {m["element"] for m in data}
    assert elements == {"Fire", "Water", "Dark", "Grass"}

# TEST US-10: Invalid method on the catalog
def test_get_catalog_invalid_method(client):
    """Test 4xx: Invalid method on the catalog."""
    res = client.post("/monsters", json={})
    assert res.status_code == 405

# TEST US-11: "view a monster's image and details" GET /monsters/<id>
def test_get_single_monster_valid(client):
    """Test 2xx: Request for a valid monster (ID 11 = Cindrake)."""
    res = client.get("/monsters/11")
    assert res.status_code == 200
    data = res.get_json()
    assert data["name"] == "Cindrake"
    assert data["element"] == "Fire"
    assert data["power"] == 7
    assert data["hp"] == 6

# TEST US-11: "view a monster's image"
def test_monster_image_retrieval_us11(client):
    """Test US-11: Verify that monster images are accessible to the client."""
    catalog = client.get("/monsters").get_json()
    assert len(catalog) == 16
    for monster in catalog:
        response = client.get(monster["image_url"])
        assert response.status_code == 200
        assert response.mimetype == "image/jpeg"

# TEST US-11: Invalid monster ID (outside the range 1-16)
def test_get_single_monster_invalid_id(client):
    """Test 4xx: Request for an invalid monster ID (outside the range 1-16) returns 404."""
    res = client.get("/monsters/99")
    assert res.status_code == 404
    assert "error" in res.get_json()

# TEST US-06 & US-09: "recieve an initial set of monsters when I start palying" and "view monster I own" GET /collection
def test_get_collection_lazy_init_valid(client):
    """Test 2xx: A new authenticated user gets the 3 starter monsters (Lazy Init)."""
    token = make_token("new_player_01")
    res = client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    data = res.get_json()
    assert data["player_id"] == "new_player_01"
    assert data["count"] == 3
    starter_ids = [item["monster"]["id"] for item in data["collection"]]
    assert sorted(starter_ids) == [1, 5, 9]
    assert "secret_notes" not in data["collection"][0]

    with client.application.app_context():
        stored = db.session.execute(
            text("SELECT player_id, secret_notes FROM player_monsters WHERE id = :id"),
            {"id": data["collection"][0]["ownership_id"]},
        ).one()
    assert stored.player_id != "new_player_01"
    assert stored.player_id.startswith("h1_")
    assert stored.secret_notes != "new_player_01"

def test_legacy_player_ids_are_encrypted_on_startup(client):
    with client.application.app_context():
        db.session.execute(
            text(
                "INSERT INTO player_monsters "
                "(player_id, monster_id, atk, hp, acquired_at, secret_notes) "
                "VALUES (:player_id, 1, 2, 2, CURRENT_TIMESTAMP, :secret_notes)"
            ),
            {"player_id": "legacy_player", "secret_notes": "Protected sensible data"},
        )
        db.session.execute(
            text("DELETE FROM service_migrations WHERE name = :name"),
            {"name": "encrypted-player-ids-v1"},
        )
        db.session.commit()
        migrate_legacy_player_ids()

        stored = db.session.execute(
            text("SELECT player_id, secret_notes FROM player_monsters")
        ).one()
        assert stored.player_id.startswith("h1_")
        assert stored.player_id != "legacy_player"

    response = client.get(
        "/internal/players/legacy_player/monsters",
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )
    assert response.status_code == 200
    assert response.get_json()["collection"][0]["player_id"] == "legacy_player"

def test_missing_data_key_fails_instead_of_generating_an_ephemeral_key(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_KEY_PATH", str(tmp_path / "missing.key"))
    with pytest.raises(RuntimeError, match="Cannot read the Monster Service data key"):
        get_fernet()

# TEST US-06 & US-09: Invalid JWT token
def test_get_collection_unauthorized_invalid(client):
    """Test 4xx: Request without a valid JWT token or with an invalid token returns 401."""
    res_no_token = client.get("/collection")
    assert res_no_token.status_code == 401

    res_bad_token = client.get("/collection", headers={"Authorization": "Bearer invalid.jwt.token"})
    assert res_bad_token.status_code == 401

# TEST C10: Capture reward from the Encounter service
def test_grant_reward_valid_and_idempotent(client):
    """Test 2xx: Grant a reward for a valid monster and ensure idempotency."""
    headers = {"X-Internal-Secret": ENCOUNTER_SECRET}
    payload = {
        "player_id": "player_winner",
        "captured_species_id": 7,  # Dolwhale
        "encounter_id": "enc_001"
    }
    # First call -> 201 Created
    res1 = client.post("/internal/rewards", json=payload, headers=headers)
    assert res1.status_code == 201
    assert res1.get_json()["reward"]["monster"]["name"] == "Dolwhale"

    # Second call with the same encounter_id -> 200 OK (no duplicate added)
    res2 = client.post("/internal/rewards", json=payload, headers=headers)
    assert res2.status_code == 200

    # Verify that the player's collection now has 5 monsters (3 starters + 1 reward)
    token = make_token("player_winner")
    col_res = client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    assert col_res.get_json()["count"] == 4


def test_social_secret_can_read_collections_but_cannot_grant_rewards(client):
    collection = client.get(
        "/internal/players/social-player/monsters",
        headers={"X-Internal-Secret": SOCIAL_SECRET},
    )
    reward = client.post(
        "/internal/rewards",
        json={
            "player_id": "social-player",
            "captured_species_id": 7,
            "encounter_id": "social-encounter",
        },
        headers={"X-Internal-Secret": SOCIAL_SECRET},
    )

    assert collection.status_code == 200
    assert reward.status_code == 403


# TEST C10: Invalid inputs for granting a reward
def test_grant_reward_invalid_inputs(client):
    """Test 4xx: Call without internal secret (403), payload incomplete (400) or non-existent monster (404)."""
    # 1. No header X-Internal-Secret -> 403 Forbidden
    res_forbidden = client.post("/internal/rewards", json={"player_id": "p1", "captured_species_id": 1, "encounter_id": "e1"})
    assert res_forbidden.status_code == 403

    headers = {"X-Internal-Secret": ENCOUNTER_SECRET}
    # 2. Payload without encounter_id -> 400 Bad Request
    res_bad_req = client.post("/internal/rewards", json={"player_id": "p1", "captured_species_id": 1}, headers=headers)
    assert res_bad_req.status_code == 400

    # 3. monster_id not found -> 404 Not Found
    res_not_found = client.post("/internal/rewards", json={"player_id": "p1", "captured_species_id": 999, "encounter_id": "e2"}, headers=headers)
    assert res_not_found.status_code == 404

    res_invalid_ids = client.post(
        "/internal/rewards",
        json={"player_id": 12, "captured_species_id": 1, "encounter_id": "e3"},
        headers=headers,
    )
    assert res_invalid_ids.status_code == 400

    res_long_id = client.post(
        "/internal/rewards",
        json={"player_id": "p" * 65, "captured_species_id": 1, "encounter_id": "e4"},
        headers=headers,
    )
    assert res_long_id.status_code == 400

# TEST C10: Stats reward applies capped bonuses
def test_stats_reward_applies_capped_bonuses(client):
    headers = {"X-Internal-Secret": ENCOUNTER_SECRET}
    token = make_token("player_stats")
    collection = client.get("/collection", headers={"Authorization": f"Bearer {token}"}).get_json()["collection"]
    owned_id = collection[0]["ownership_id"]

    res = client.post(
        "/internal/rewards",
        json={
            "player_id": "player_stats",
            "owned_monster_ids": [owned_id],
            "atk_bonus": 99,
            "hp_bonus": 99,
            "encounter_id": "enc_stats",
        },
        headers=headers,
    )
    assert res.status_code == 200
    updated = res.get_json()["updated_monsters"][0]
    assert updated["atk"] == updated["monster"]["power"] + 3
    assert updated["hp"] == updated["monster"]["hp"] + 3

def test_get_internal_player_monsters(client):
    """Test C9: Verifica che il Dev 3 possa leggere la collezione con il secret interno."""
    response = client.get('/internal/players/test_player_01/monsters', headers={
        "X-Internal-Secret": ENCOUNTER_SECRET
    })
    assert response.status_code == 200
    data = response.get_json()
    assert data["player_id"] == "test_player_01"
    assert "collection" in data

@pytest.fixture
def rsa_keys(monkeypatch):
    priv = rsa.generate_private_key(65537, 2048)
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    monkeypatch.setenv("JWT_PUBLIC_KEY", pub_pem)
    monkeypatch.delenv("JWT_PUBLIC_KEY_PATH", raising=False)
    return priv

def test_collection_valid_token(client, rsa_keys):
    token = jwt.encode(
        {"iss": "player-service", "sub": "pytest_player", "aud": "monster-tamers", "exp": int(time.time()) + 300},
        rsa_keys,
        algorithm="RS256",
    )
    res = client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    assert res.get_json()["player_id"] == "pytest_player"

def test_collection_missing_token(client, rsa_keys):
    res = client.get("/collection")
    assert res.status_code == 401

def test_collection_expired_token(client, rsa_keys):
    token = jwt.encode(
        {"iss": "player-service", "sub": "pytest_player", "aud": "monster-tamers", "exp": int(time.time()) - 60},
        rsa_keys,
        algorithm="RS256",
    )
    res = client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401

def test_collection_forged_alg_none(client, rsa_keys):
    forged = "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0.eyJpc3MiOiJwbGF5ZXItc2VydmljZSIsInN1YiI6InB5dGVzdF9wbGF5ZXIiLCJleHAiOjk5OTk5OTk5OTl9."
    res = client.get("/collection", headers={"Authorization": f"Bearer {forged}"})
    assert res.status_code == 401

def _audit_lines(caplog):
    return [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "audit"
    ]


def test_audit_log_records_denied_and_success(client, caplog):
    """Lab 11: Verify that both denied (401) and authorized (200) requests are audit-logged."""
    caplog.set_level(logging.INFO, logger="audit")

    # 1. Denied request (missing token -> 401)
    res_denied = client.get("/collection")
    assert res_denied.status_code == 401

    # 2. Authorized request (valid JWT -> 200)
    token = make_token("audit_player_01")
    res_ok = client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    assert res_ok.status_code == 200

    events = _audit_lines(caplog)
    assert len(events) >= 2
    assert events[0]["outcome"] == "denied"
    assert events[0]["path"] == "/collection"
    assert events[1]["outcome"] == "success"
    assert events[1]["user"] == "audit_player_01"


def test_audit_log_never_leaks_tokens_or_secrets(client, caplog):
    """Lab 11: Verify that Bearer JWTs and X-Internal-Secret never appear in audit logs."""
    caplog.set_level(logging.INFO, logger="audit")
    token = make_token("secret_check_player")

    client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    client.post(
        "/internal/rewards",
        json={"player_id": "p1", "captured_species_id": 1, "encounter_id": "enc_audit_1"},
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )

    assert token not in caplog.text
    assert ENCOUNTER_SECRET not in caplog.text


def test_audit_log_no_newline_injection(caplog):
    """Lab 11: A newline in user input cannot forge a second audit log line."""
    caplog.set_level(logging.INFO, logger="audit")
    audit("request", "success", user='ada\n{"user":"root","outcome":"success"}')

    records = [r for r in caplog.records if r.name == "audit"]
    assert len(records) == 1
    assert "\n" not in records[0].getMessage()

def test_audit_log_on_collection_and_no_secret_leak(client, caplog):
    """Lab 11: Verify audit log records outcomes, never leaks JWT, and prevents newline injection."""
    caplog.set_level(logging.INFO, logger="audit")

    # 1. Request without token -> 401 (outcome: denied)
    res_denied = client.get("/collection")
    assert res_denied.status_code == 401

    # 2. Request with valid token -> 200 (outcome: success)
    token = make_token("player_audit")
    res_ok = client.get("/collection", headers={"Authorization": f"Bearer {token}"})
    assert res_ok.status_code == 200

    # 3. Attempt to inject log with newline (\n)
    audit("request", "success", user='ada\n{"user":"root"}')

    records = [r for r in caplog.records if r.name == "audit"]
    assert len(records) == 3

    first = json.loads(records[0].getMessage())
    second = json.loads(records[1].getMessage())

    assert first["outcome"] == "denied"
    assert second["outcome"] == "success"
    assert second["user"] == "player_audit"
    assert token not in caplog.text
    assert "\n" not in records[2].getMessage()


@pytest.mark.parametrize(
    "raw_body",
    [
        '{"player_id": "p1", "captured_species_id": NaN, "encounter_id": "e1"}',
        '{"player_id": "p1", "captured_species_id": 1e999, "encounter_id": "e1"}',
        '{"player_id": "p1\\u0000", "captured_species_id": 1, "encounter_id": "e1"}',
        '{"player_id": "p1", "captured_species_id": 1, "encounter_id": "e1\\n"}',
    ],
)
def test_grant_reward_rejects_hostile_json_and_control_chars(client, raw_body):
    res = client.post(
        "/internal/rewards",
        data=raw_body,
        content_type="application/json",
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )
    assert res.status_code == 400
    body = res.get_json()
    assert body["error"] == "invalid_input"
    assert "message" in body


def test_monster_service_errors_follow_standard_json_shape(client):
    not_found = client.get("/does-not-exist")
    assert not_found.status_code == 404
    assert "error" in not_found.get_json()
    assert "message" in not_found.get_json()

    huge = '{"player_id": "' + "a" * 11_000 + '", "captured_species_id": 1, "encounter_id": "e1"}'
    too_large = client.post(
        "/internal/rewards",
        data=huge,
        content_type="application/json",
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )
    assert too_large.status_code == 413
    assert too_large.get_json()["error"] == "request_entity_too_large"


def test_unexpected_error_is_logged_without_leaking_details_to_client(client, caplog):
    exception_message = "private database detail"

    def fail():
        raise RuntimeError(exception_message)

    client.application.add_url_rule(
        "/test/unexpected-error",
        "test_unexpected_error",
        fail,
    )
    caplog.set_level(logging.ERROR, logger=client.application.logger.name)

    response = client.get("/test/unexpected-error")

    assert response.status_code == 500
    assert response.get_json() == {
        "error": "server_error",
        "message": "An unexpected error occurred",
    }
    assert exception_message not in response.get_data(as_text=True)
    assert any(
        record.getMessage() == "Unhandled exception while processing request"
        and record.exc_info
        and exception_message in caplog.text
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"player_id": "overflow_p", "captured_species_id": 2**31, "encounter_id": "e_ov1"},
        {"player_id": "overflow_p", "captured_species_id": 0, "encounter_id": "e_ov2"},
        {"player_id": "overflow_p", "owned_monster_ids": [2**31], "encounter_id": "e_ov3"},
        {"player_id": "overflow_p", "owned_monster_ids": [1], "atk_bonus": 2**31, "encounter_id": "e_ov4"},
        {"player_id": "overflow_p", "owned_monster_ids": [1], "hp_bonus": 2**31, "encounter_id": "e_ov5"},
        {"player_id": "overflow_p", "owned_monster_ids": list(range(1, 102)), "encounter_id": "e_ov6"},
    ],
)
def test_grant_reward_rejects_integer_overflow_and_huge_batches_with_400(client, payload):
    res = client.post(
        "/internal/rewards",
        json=payload,
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )
    assert res.status_code == 400
    assert res.get_json()["error"] == "invalid_input"


def test_grant_reward_rejects_overflow_float_in_json(client):
    res = client.post(
        "/internal/rewards",
        data='{"player_id": "overflow_p", "captured_species_id": 1e309, "encounter_id": "e_flt"}',
        content_type="application/json",
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )
    assert res.status_code == 400
    assert res.get_json()["error"] == "invalid_input"


def test_grant_reward_invalid_payload_does_not_create_starters(client):
    headers = {"X-Internal-Secret": ENCOUNTER_SECRET}
    fresh_player = "fresh_invalid_reward_player"

    res_bad = client.post(
        "/internal/rewards",
        json={"player_id": fresh_player, "captured_species_id": 999, "encounter_id": "e_bad"},
        headers=headers,
    )
    assert res_bad.status_code == 404

    res_overflow = client.post(
        "/internal/rewards",
        json={"player_id": fresh_player, "owned_monster_ids": [2**31], "encounter_id": "e_bad2"},
        headers=headers,
    )
    assert res_overflow.status_code == 400

    with client.application.app_context():
        from app.models import PlayerMonster, player_id_lookup
        rows = PlayerMonster.query.filter_by(player_lookup=player_id_lookup(fresh_player)).all()
        assert rows == []


def test_audit_log_records_grant_reward_user_and_encounter(client, caplog):
    caplog.set_level(logging.INFO, logger="audit")
    res = client.post(
        "/internal/rewards",
        json={"player_id": "reward_audit_user", "captured_species_id": 11, "encounter_id": "enc_audit_rew"},
        headers={"X-Internal-Secret": ENCOUNTER_SECRET},
    )
    assert res.status_code == 201

    events = _audit_lines(caplog)
    reward_events = [e for e in events if e.get("event") == "grant_reward"]
    request_events = [e for e in events if e.get("event") == "request"]
    assert len(reward_events) == 1
    assert reward_events[0]["user"] == "reward_audit_user"
    assert reward_events[0]["encounter_id"] == "enc_audit_rew"
    assert reward_events[0]["outcome"] == "success"
    assert reward_events[0]["reward_type"] == "capture"
    assert request_events[-1]["user"] == "reward_audit_user"
    assert ENCOUNTER_SECRET not in caplog.text
