"""Rows 17, 18 and 19 of THREAT_MODEL.md, read from the files that build and run the service.

No Docker is needed: these tests read `compose.yaml`, the Dockerfiles, `.dockerignore` and
the requirements files, so they fail if somebody removes a setting the model relies on.
"""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]


# Row 17: where the secrets are and are not.

def test_the_certificates_are_mounted_read_only(compose):
    for name in ("player-service", "player-db", "player-redis"):
        mounts = [v for v in compose[name]["volumes"] if "-certs:" in v]
        assert mounts, name
        assert all(v.endswith(":ro") for v in mounts), name


def test_no_password_is_in_the_environment_or_the_command_of_any_container(compose):
    """`docker inspect` shows `environment` and `command`: the passwords must be in neither.
    They are Docker secrets, files in /run/secrets."""
    for name in ("player-service", "player-db", "player-redis"):
        environment = compose[name].get("environment") or {}
        for key, value in environment.items():
            assert "PASSWORD" not in key or key.endswith("_FILE"), (name, key)
            assert key not in ("DATABASE_URL", "REDISCLI_AUTH"), (name, key)
            assert "${" not in str(value), (name, key)
    command = compose["player-redis"]["command"]
    assert "${" not in " ".join(command)
    assert "$$(cat /run/secrets/player_redis_password)" in " ".join(command)


def test_each_password_is_a_secret_taken_from_the_env_file_and_given_only_where_it_is_used():
    config = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert config["secrets"] == {
        "player_db_admin_password": {"environment": "PLAYER_DB_ADMIN_PASSWORD"},
        "player_db_password": {"environment": "PLAYER_DB_PASSWORD"},
        "player_redis_password": {"environment": "PLAYER_REDIS_PASSWORD"},
    }
    services = config["services"]
    # player-service is read-only, so it gets its two secrets through a volume.
    assert sorted(services["player-secrets-init"]["secrets"]) == ["player_db_password", "player_redis_password"]
    assert "secrets" not in services["player-service"]
    assert "player-service-secrets:/run/secrets:ro" in services["player-service"]["volumes"]
    assert sorted(services["player-db"]["secrets"]) == ["player_db_admin_password", "player_db_password"]
    assert services["player-redis"]["secrets"] == ["player_redis_password"]


def test_the_service_and_the_database_read_their_passwords_from_the_secret_files(compose):
    env = compose["player-service"]["environment"]
    assert env["DB_PASSWORD_FILE"] == "/run/secrets/player_db_password"
    assert env["REDIS_PASSWORD_FILE"] == "/run/secrets/player_redis_password"
    assert "@" in env["DB_HOST_URL"] and ":" not in env["DB_HOST_URL"].split("//")[1].split("@")[0]
    db_env = compose["player-db"]["environment"]
    assert db_env["POSTGRES_PASSWORD_FILE"] == "/run/secrets/player_db_admin_password"
    assert db_env["PLAYER_DB_PASSWORD_FILE"] == "/run/secrets/player_db_password"
    assert "PLAYER_DB_PASSWORD_FILE" in (ROOT / "db" / "01-app-user.sh").read_text()


def test_dockerignore_keeps_keys_and_env_files_out_of_the_image():
    ignored = (ROOT / ".dockerignore").read_text().split()
    for pattern in (".env", "*.pem", "*.key"):
        assert pattern in ignored


def test_the_code_in_the_image_belongs_to_root_not_to_appuser():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert not re.search(r"chown|COPY\s+--chown", dockerfile)
    assert dockerfile.index("COPY . .") < dockerfile.index("USER appuser")


def test_the_jwt_key_is_read_from_the_certificate_volume_only(compose):
    env = compose["player-service"]["environment"]
    assert env["JWT_PRIVATE_KEY_PATH"].startswith("/certs/")
    assert "JWT_PRIVATE_KEY" not in env


# Row 18: dependencies and base images.

@pytest.mark.parametrize("name", ["requirements.txt", "requirements-dev.txt"])
def test_every_python_package_has_an_exact_version(name):
    for line in (ROOT / name).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "-r")):
            continue
        assert re.fullmatch(r"[A-Za-z0-9_.\-\[\]]+==[0-9][A-Za-z0-9.\-]*", line), line


def test_every_base_image_has_a_tag_that_is_not_latest():
    sources = [(ROOT / "Dockerfile").read_text(), (ROOT / "db" / "Dockerfile").read_text(),
               (ROOT / "compose.yaml").read_text()]
    images = [m for text in sources for m in re.findall(r"^\s*FROM\s+(\S+)", text, re.M)]
    assert len(images) == 3
    for image in images:
        assert ":" in image and not image.endswith(":latest"), image


def test_the_images_are_upgraded_when_they_are_built():
    assert "apt-get upgrade" in (ROOT / "Dockerfile").read_text()
    assert "apk upgrade" in (ROOT / "db" / "Dockerfile").read_text()
    assert "apk upgrade" in (ROOT / "compose.yaml").read_text()


def test_gunicorn_does_not_log_the_query_string():
    assert "%(U)s" in (ROOT / "Dockerfile").read_text()
    assert "%(q)s" not in (ROOT / "Dockerfile").read_text()


# Row 19: what an attacker with code in a container can do.

def test_player_service_is_locked_down(compose):
    service = compose["player-service"]
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["read_only"] is True
    # "/tmp" is the name of a tmpfs mount in compose.yaml, not a temporary file the code makes.
    assert "/tmp" in service["tmpfs"]  # nosec B108
    assert "ports" not in service  # nothing is published


def test_no_container_runs_as_root():
    assert "USER appuser" in (ROOT / "Dockerfile").read_text()
    assert "USER postgres" in (ROOT / "db" / "Dockerfile").read_text()
    assert "USER redis" in (ROOT / "compose.yaml").read_text()


def test_the_database_and_redis_are_only_on_internal_networks(compose):
    networks = yaml.safe_load((ROOT / "compose.yaml").read_text())["networks"]
    for name, network in (("player-db", "player-db-net"), ("player-redis", "player-redis-net")):
        assert compose[name]["networks"] == [network]
        assert networks[network]["internal"] is True
        assert "ports" not in compose[name]
