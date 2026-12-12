"""Row 17, on the running stack: `docker inspect` must not show the passwords.

Run with the Compose stack up and the same variables as the other stack tests
(PLAYER_STACK_CA, PLAYER_DB_ADMIN_PASSWORD, PLAYER_DB_PASSWORD, PLAYER_REDIS_PASSWORD):
    pytest -m stack tests/test_stack_secrets.py
"""
import os
import subprocess

import pytest

pytestmark = pytest.mark.stack

SERVICES = ("player-service", "player-db", "player-redis")
PASSWORDS = ("PLAYER_DB_ADMIN_PASSWORD", "PLAYER_DB_PASSWORD", "PLAYER_REDIS_PASSWORD")


def docker(*args):
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout


@pytest.mark.parametrize("service", SERVICES)
def test_docker_inspect_does_not_show_any_password(service):
    ids = docker("ps", "--filter", f"name={service}", "--format", "{{.ID}}").split()
    assert ids, f"no running container for {service}"
    inspected = docker("inspect", *ids)
    for variable in PASSWORDS:
        assert os.environ[variable] not in inspected, (service, variable)


@pytest.mark.parametrize("service", ("player-service", "player-db", "player-redis"))
def test_the_secret_files_are_in_the_container_instead(service):
    ids = docker("ps", "--filter", f"name={service}", "--format", "{{.ID}}").split()
    listing = docker("exec", ids[0], "ls", "/run/secrets")
    assert listing.split(), service
