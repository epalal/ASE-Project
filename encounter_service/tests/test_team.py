"""Team endpoints (US-14, US-15, US-16), tested through the HTTP API."""

import base64
import hashlib
import hmac
import json
import time

import pytest

from conftest import INTERNAL_SECRET, STUB_SECRET


def _forged_token(header, signature=b""):
    """A token with the right claims for player-1, built by hand like an attacker would."""
    def part(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    claims = {"sub": "player-1", "exp": int(time.time()) + 900, "aud": "monster-tamers", "iss": "player-service"}
    unsigned = f"{part(json.dumps(header).encode())}.{part(json.dumps(claims).encode())}"
    return f"{unsigned}.{part(signature)}", unsigned


def test_reading_the_team_needs_a_login_token(client):
    response = client.get("/team")

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


def test_a_request_without_a_token_is_told_to_send_a_bearer_token(client):
    # RFC 6750, section 3: a 401 says which kind of credential the API expects.
    response = client.get("/team")

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_a_refused_token_is_answered_as_an_invalid_bearer_token(client, token_for, attacker_key):
    # RFC 6750, section 3.1: a token was sent but it is not valid.
    response = client.get("/team", headers=token_for("player-1", signing_key=attacker_key))

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_an_unsigned_token_is_refused(client):
    # Lab 10, a classic attack: the token says "alg": "none", so it needs no signature.
    token, _ = _forged_token({"alg": "none", "typ": "JWT"})

    response = client.get("/team", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_a_token_signed_with_the_public_key_as_a_shared_secret_is_refused(client, player_service_keys):
    # Lab 10, a classic attack: HS256 "signed" with the public key, which everybody can read.
    _, public_pem = player_service_keys
    _, unsigned = _forged_token({"alg": "HS256", "typ": "JWT"})
    signature = hmac.new(public_pem.encode(), unsigned.encode(), hashlib.sha256).digest()
    token, _ = _forged_token({"alg": "HS256", "typ": "JWT"}, signature)

    response = client.get("/team", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_a_token_not_signed_by_the_player_service_is_refused(client, token_for, attacker_key):
    response = client.get("/team", headers=token_for("player-1", signing_key=attacker_key))

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


def test_an_expired_token_is_refused(client, token_for):
    response = client.get("/team", headers=token_for("player-1", expires_in=-60))

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


def test_a_token_without_an_expiry_is_refused(client, token_for):
    response = client.get("/team", headers=token_for("player-1", expires_in=None))

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


def test_a_token_without_a_player_id_is_refused(client, token_for):
    response = client.get("/team", headers=token_for(None))

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


@pytest.mark.parametrize(
    "claims",
    [
        {"audience": "some-other-app"},
        {"audience": None},
        {"issuer": "someone-else"},
        {"issuer": None},
    ],
    ids=["token for another app", "no audience", "issued by someone else", "no issuer"],
)
def test_a_token_not_made_by_the_player_service_for_this_game_is_refused(client, token_for, claims):
    response = client.get("/team", headers=token_for("player-1", **claims))

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


def test_a_garbage_token_is_refused(client):
    response = client.get("/team", headers={"Authorization": "Bearer not-a-real-token"})

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"


def test_a_new_player_has_no_team_yet(client, token_for):
    response = client.get("/team", headers=token_for("player-1"))

    assert response.status_code == 200
    assert response.get_json() == {"monster_ids": []}


def test_a_player_can_save_a_team_of_three_monsters_they_own(client, token_for, monster_service):
    monster_service.give("player-1", "m1", "m2", "m3", "m4")

    saved = client.put("/team", json={"monster_ids": ["m1", "m2", "m4"]}, headers=token_for("player-1"))
    team = client.get("/team", headers=token_for("player-1"))

    assert saved.status_code == 200
    assert team.get_json() == {"monster_ids": ["m1", "m2", "m4"]}


def test_saving_again_replaces_the_team(client, token_for, monster_service):
    monster_service.give("player-1", "m1", "m2", "m3", "m4")
    client.put("/team", json={"monster_ids": ["m1", "m2", "m3"]}, headers=token_for("player-1"))

    client.put("/team", json={"monster_ids": ["m4", "m2", "m3"]}, headers=token_for("player-1"))
    team = client.get("/team", headers=token_for("player-1"))

    assert team.get_json() == {"monster_ids": ["m4", "m2", "m3"]}


def test_a_team_without_exactly_three_monsters_is_refused_and_the_old_team_is_kept(
    client, token_for, monster_service
):
    monster_service.give("player-1", "m1", "m2", "m3")
    client.put("/team", json={"monster_ids": ["m1", "m2", "m3"]}, headers=token_for("player-1"))

    refused = client.put("/team", json={"monster_ids": ["m1", "m2"]}, headers=token_for("player-1"))
    team = client.get("/team", headers=token_for("player-1"))

    assert refused.status_code == 400
    assert refused.get_json()["error"] == "team_size"
    assert team.get_json() == {"monster_ids": ["m1", "m2", "m3"]}


def test_a_player_cannot_put_someone_elses_monster_in_their_team(client, token_for, monster_service):
    monster_service.give("player-1", "m1", "m2", "m3")
    monster_service.give("player-2", "x1", "x2", "x3")

    refused = client.put("/team", json={"monster_ids": ["m1", "m2", "x1"]}, headers=token_for("player-1"))

    assert refused.status_code == 400
    assert refused.get_json()["error"] == "not_owned"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"monster_ids": "m1,m2,m3"},
        {"monster_ids": [1, 2, 3]},
        {"monster_ids": ["m1", "m2", "x" * 65]},
        ["m1", "m2", "m3"],
    ],
    ids=["no monster_ids", "not a list", "not text", "id too long", "list instead of object"],
)
def test_a_malformed_team_request_is_refused(client, token_for, monster_service, body):
    monster_service.give("player-1", "m1", "m2", "m3")

    refused = client.put("/team", json=body, headers=token_for("player-1"))

    assert refused.status_code == 400
    assert refused.get_json()["error"] == "invalid_input"


def test_saving_a_team_while_the_monster_service_is_down_fails_cleanly(
    client, token_for, monster_service
):
    monster_service.give("player-1", "m1", "m2", "m3")
    client.put("/team", json={"monster_ids": ["m1", "m2", "m3"]}, headers=token_for("player-1"))
    monster_service.go_down()

    refused = client.put("/team", json={"monster_ids": ["m3", "m2", "m1"]}, headers=token_for("player-1"))
    team = client.get("/team", headers=token_for("player-1"))

    assert refused.status_code == 502
    assert refused.get_json()["error"] == "monster_service_unavailable"
    assert team.get_json() == {"monster_ids": ["m1", "m2", "m3"]}


def test_a_player_only_sees_their_own_team(client, token_for, monster_service):
    monster_service.give("player-1", "m1", "m2", "m3")
    client.put("/team", json={"monster_ids": ["m1", "m2", "m3"]}, headers=token_for("player-1"))

    other = client.get("/team", headers=token_for("player-2"))

    assert other.get_json() == {"monster_ids": []}


def test_a_team_request_that_is_not_json_is_refused(client, token_for):
    refused = client.put("/team", data="m1,m2,m3", headers=token_for("player-1"))

    assert refused.status_code == 400
    assert refused.get_json()["error"] == "invalid_input"

def test_the_social_service_reads_a_players_team_with_the_service_secret(client, token_for, monster_service, monkeypatch):
    """The secret comes from the service's own settings, read once at start-up, not from
    the environment at each request."""
    monkeypatch.delenv("SOCIAL_ENCOUNTER_SECRET", raising=False)
    monster_service.give("player-1", "m1", "m2", "m3")
    client.put("/team", json={"monster_ids": ["m1", "m2", "m3"]}, headers=token_for("player-1"))

    team = client.get("/internal/friend_team?friend_id=player-1", headers={"X-Internal-Secret": INTERNAL_SECRET})

    assert team.status_code == 200
    assert team.get_json() == {"monster_ids": ["m1", "m2", "m3"]}


def test_encounter_to_monster_secret_cannot_call_social_only_route(client):
    refused = client.get(
        "/internal/friend_team?friend_id=player-1",
        headers={"X-Internal-Secret": STUB_SECRET},
    )

    assert refused.status_code == 403
    assert refused.get_json()["error"] == "forbidden"


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Internal-Secret": "not-the-secret"}],
    ids=["no secret", "wrong secret"],
)
def test_an_internal_route_without_the_service_secret_is_refused(client, headers):
    refused = client.get("/internal/friend_team?friend_id=player-1", headers=headers)

    assert refused.status_code == 403
    assert refused.get_json()["error"] == "forbidden"
    assert set(refused.get_json()) == {"error", "message"}


def test_a_service_secret_with_non_ascii_characters_is_refused_not_a_crash(client):
    """hmac.compare_digest refuses str with non-ASCII characters, so the check compares bytes."""
    refused = client.get("/internal/friend_team?friend_id=player-1", headers={"X-Internal-Secret": "é-secret"})

    assert refused.status_code == 403
    assert refused.get_json()["error"] == "forbidden"
