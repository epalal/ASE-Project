"""Pending rewards are sent again in the background, so a reward never waits for the
player's next encounter (the professor's feedback on US-19)."""

import threading
import time

import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.encounters import retry_pending_rewards
from conftest import Game

SPROUTPAW, DRIFIN, EMBERBUN = 1, 5, 9  # catalogue IDs
EXAMPLE_TEAM, EXAMPLE_WILD = [SPROUTPAW, DRIFIN, EMBERBUN], EMBERBUN  # P(win) about 57%


def win_while_the_monster_service_is_down(game, dice, monster_service, player_id):
    """Play one encounter and win it while the Monster Service is down, so the
    reward stays pending. Returns the encounter and the team."""
    team = game.give_team(player_id, EXAMPLE_TEAM)
    encounter = game.open(player_id, EXAMPLE_WILD).get_json()
    monster_service.go_down()
    dice.next_roll = 0.10  # lower than P(win)
    game.act(player_id, encounter["id"], "attack")
    return encounter, team


def test_a_pending_reward_is_delivered_without_the_player_doing_anything(app, game, dice, monster_service):
    encounter, team = win_while_the_monster_service_is_down(game, dice, monster_service, "player-1")
    monster_service.come_back()

    retry_pending_rewards(app)

    assert monster_service.rewards == [
        {
            "kind": "stats",
            "encounter_id": encounter["id"],
            "player_id": "player-1",
            "owned_monster_ids": team,
            "atk_bonus": 1,
            "hp_bonus": 1,
        }
    ]
    assert game.show("player-1", encounter["id"]).get_json()["reward_status"] == "applied"


def test_a_reward_stays_pending_while_the_monster_service_is_still_down(app, game, dice, monster_service):
    encounter, _ = win_while_the_monster_service_is_down(game, dice, monster_service, "player-1")

    retry_pending_rewards(app)

    assert monster_service.rewards == []
    assert game.show("player-1", encounter["id"]).get_json()["reward_status"] == "pending"


def test_a_refused_reward_is_marked_failed_and_not_asked_again(app, game, dice, monster_service):
    encounter, _ = win_while_the_monster_service_is_down(game, dice, monster_service, "player-1")
    monster_service.come_back()
    monster_service.refuse_rewards()

    retry_pending_rewards(app)
    retry_pending_rewards(app)  # the next round

    assert len(monster_service.refused_rewards) == 1  # asked once, not again
    assert game.show("player-1", encounter["id"]).get_json()["reward_status"] == "failed"


def test_one_round_sends_the_oldest_rewards_first_and_at_most_50(app, game, dice, monster_service, clock):
    # One pending win for each of 51 players. The clock goes back a second each time,
    # so the oldest rewards are the last ones stored: the order must come from the
    # time the encounter opened, not from the order the database returns the rows.
    played = []  # (player, encounter ID), in the order they were played
    for n in range(51):
        monster_service.come_back()
        encounter, _ = win_while_the_monster_service_is_down(game, dice, monster_service, f"player-{n}")
        played.append((f"player-{n}", encounter["id"]))
        clock.advance(-1)
    monster_service.come_back()
    oldest_first = played[::-1]

    retry_pending_rewards(app)

    assert [reward["encounter_id"] for reward in monster_service.rewards] == [e for _, e in oldest_first[:50]]
    newest_player, newest_encounter = oldest_first[50]
    assert game.show(newest_player, newest_encounter).get_json()["reward_status"] == "pending"


# The background retry, in the service started like in Docker: settings from the
# environment, with the fake Monster Service, a fixed die and a short interval.


@pytest.fixture
def real_service(monkeypatch, tmp_path, player_service_keys, monster_service, dice):
    _, public_pem = player_service_keys
    data_key_file = tmp_path / "data.key"
    data_key_file.write_bytes(Fernet.generate_key())
    for name in ["JWT_PUBLIC_KEY_PATH", "JWT_ISSUER", "JWT_AUDIENCE", "CA_CERT_PATH"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'encounter.db'}")
    monkeypatch.setenv("JWT_PUBLIC_KEY", public_pem)
    monkeypatch.setenv("DATA_KEY_PATH", str(data_key_file))
    monkeypatch.setenv("MONSTER_SERVICE_URL", "https://monster-service:5002")  # the fake answers instead
    monkeypatch.setenv("SOCIAL_ENCOUNTER_SECRET", "not-used-by-the-fake-social")
    monkeypatch.setenv("ENCOUNTER_MONSTER_SECRET", "not-used-by-the-fake")
    monkeypatch.setenv("REWARD_RETRY_SECONDS", "0.1")
    service = create_app(monster_client=monster_service, draw=dice.roll)
    yield service
    service.extensions["reward_retry"].stop()


def reward_status_soon(game, player_id, encounter_id, expected, seconds=3):
    """The encounter's reward status, read again until it is `expected` or time runs out."""
    deadline = time.monotonic() + seconds
    while True:
        status = game.show(player_id, encounter_id).get_json()["reward_status"]
        if status == expected or time.monotonic() > deadline:
            return status
        time.sleep(0.05)


def test_the_running_service_delivers_a_pending_reward_by_itself(real_service, token_for, dice, monster_service):
    game = Game(real_service.test_client(), token_for, monster_service)
    encounter, _ = win_while_the_monster_service_is_down(game, dice, monster_service, "player-1")
    monster_service.come_back()

    assert reward_status_soon(game, "player-1", encounter["id"], "applied") == "applied"
    assert [reward["encounter_id"] for reward in monster_service.rewards] == [encounter["id"]]


def test_a_round_that_crashes_does_not_stop_the_next_rounds(real_service, token_for, dice, monster_service):
    game = Game(real_service.test_client(), token_for, monster_service)
    encounter, _ = win_while_the_monster_service_is_down(game, dice, monster_service, "player-1")

    def crash():
        raise RuntimeError("an error nobody expected")

    monster_service.while_rewarding = crash  # the next reward call crashes, the one after works
    monster_service.come_back()

    assert reward_status_soon(game, "player-1", encounter["id"], "applied") == "applied"


def test_the_tests_service_starts_no_background_retry(app):
    assert "reward_retry" not in app.extensions
    assert not [t for t in threading.enumerate() if t.name == "reward-retry" and t.is_alive()]
