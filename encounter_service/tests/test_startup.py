"""Starting the service for real: its settings come from environment variables
(set by Docker Compose), and a missing setting stops the start with a clear message."""

import pytest
from cryptography.fernet import Fernet

from app import StartupError, create_app
from conftest import STUB_SECRET

ALL_SETTINGS = [
    "DATABASE_URL",
    "JWT_PUBLIC_KEY",
    "JWT_PUBLIC_KEY_PATH",
    "JWT_ISSUER",
    "JWT_AUDIENCE",
    "MONSTER_SERVICE_URL",
    "SOCIAL_ENCOUNTER_SECRET",
    "ENCOUNTER_MONSTER_SECRET",
    "CA_CERT_PATH",
    "DATA_KEY_PATH",
]


@pytest.fixture
def empty_environment(monkeypatch):
    for name in ALL_SETTINGS:
        monkeypatch.delenv(name, raising=False)


def test_the_service_refuses_to_start_without_its_settings(empty_environment):
    with pytest.raises(StartupError) as refused:
        create_app()

    for missing in [
        "DATABASE_URL",
        "JWT_PUBLIC_KEY",
        "MONSTER_SERVICE_URL",
        "SOCIAL_ENCOUNTER_SECRET",
        "ENCOUNTER_MONSTER_SECRET",
        "DATA_KEY_PATH",  # Lab 8: the key that encrypts the stored encounters
    ]:
        assert missing in str(refused.value)


def test_the_service_refuses_reused_internal_secrets(
    empty_environment, monkeypatch, tmp_path, player_service_keys
):
    _, public_pem = player_service_keys
    data_key_file = tmp_path / "data.key"
    data_key_file.write_bytes(Fernet.generate_key())
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'encounter.db'}")
    monkeypatch.setenv("JWT_PUBLIC_KEY", public_pem)
    monkeypatch.setenv("DATA_KEY_PATH", str(data_key_file))
    monkeypatch.setenv("MONSTER_SERVICE_URL", "https://monster-service:5002")
    monkeypatch.setenv("SOCIAL_ENCOUNTER_SECRET", "same-secret")
    monkeypatch.setenv("ENCOUNTER_MONSTER_SECRET", "same-secret")

    with pytest.raises(StartupError, match="must be different"):
        create_app()


def test_with_its_settings_it_talks_to_the_monster_service_over_http(
    empty_environment, monkeypatch, tmp_path, stub_url, player_service_keys, token_for
):
    _, public_pem = player_service_keys
    key_file = tmp_path / "jwt_public.pem"
    key_file.write_text(public_pem)
    data_key_file = tmp_path / "data.key"
    data_key_file.write_bytes(Fernet.generate_key() + b"\n")  # a file made by a tool ends with a newline
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'encounter.db'}")
    monkeypatch.setenv("JWT_PUBLIC_KEY_PATH", str(key_file))
    monkeypatch.setenv("DATA_KEY_PATH", str(data_key_file))
    monkeypatch.setenv("MONSTER_SERVICE_URL", stub_url)
    monkeypatch.setenv("SOCIAL_ENCOUNTER_SECRET", "social-encounter-test-secret")
    monkeypatch.setenv("ENCOUNTER_MONSTER_SECRET", STUB_SECRET)
    client = create_app().test_client()

    # 101, 105 and 109 are starters the Monster Service stub gives every player.
    saved = client.put("/team", json={"monster_ids": ["101", "105", "109"]}, headers=token_for("player-1"))
    team = client.get("/team", headers=token_for("player-1"))

    assert saved.status_code == 200
    assert team.get_json() == {"monster_ids": ["101", "105", "109"]}
