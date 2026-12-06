"""The gateway's OpenAPI is the public contract of the whole game (the professor's
feedback): a valid file, with the services' schemas copied exactly, that describes
every route of the gateway and nothing else."""

import os
import re
from pathlib import Path

import pytest
import yaml
from openapi_spec_validator import validate

os.environ.setdefault("RATELIMIT_STORAGE_URI", "memory://")

from gateway.app import create_app  # noqa: E402  (after the line above, like test_rate_limits.py)

GATEWAY = Path(__file__).resolve().parents[1]
REPOSITORY = GATEWAY.parent

# The schemas the gateway's OpenAPI copies, and the service OpenAPI each one comes
# from. The services own their answers; the gateway only passes them on.
COPIED_SCHEMAS = {
    "encounter_service/openapi.yaml": [
        "Error", "OwnedMonsterId", "Team", "TeamRequest", "Challenge", "ChallengeList",
        "EncounterList", "OpenEncounterRequest", "ActionRequest", "MonsterType",
        "TeamMonster", "WildMonster", "Encounter",
    ],
    "monster_service/openapi.yaml": ["Monster", "OwnedMonster"],
}  # fmt: skip


def load(path):
    with open(path, encoding="utf-8") as file:
        return yaml.safe_load(file)


def test_the_openapi_file_is_valid():
    validate(load(GATEWAY / "openapi.yaml"))  # raises on an error, for example a $ref to nothing


@pytest.mark.parametrize(
    "source, name", [(source, name) for source, names in COPIED_SCHEMAS.items() for name in names]
)
def test_a_copied_schema_is_the_same_as_in_its_service(source, name):
    gateway_schemas = load(GATEWAY / "openapi.yaml")["components"]["schemas"]
    original = load(REPOSITORY / source)["components"]["schemas"][name]

    assert gateway_schemas.get(name) == original, f"copy {name} again from {source}"


# What the gateway passes on from the Player Service unchanged: the request, and the
# answer that carries the data (with its headers, such as Cache-Control: no-store).
PLAYER_ANSWERS = [("/account", "201"), ("/auth", "200")]


@pytest.mark.parametrize("path, status", PLAYER_ANSWERS)
def test_the_player_routes_are_described_like_in_the_player_service(path, status):
    gateway = load(GATEWAY / "openapi.yaml")["paths"][path]["post"]
    player = load(REPOSITORY / "player_service/openapi.yaml")["paths"][path]["post"]

    assert gateway["requestBody"] == player["requestBody"], f"copy the request of {path} again"
    assert gateway["responses"][status].get("headers") == player["responses"][status].get("headers"), (
        f"the headers of the {status} answer of {path} differ"
    )
    assert gateway["responses"][status]["content"] == player["responses"][status]["content"], (
        f"copy the {status} answer of {path} again"
    )


def gateway_routes():
    """Every (method, path) the gateway answers, written the OpenAPI way:
    /encounters/<encounter_id> becomes /encounters/{encounter_id}."""
    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    routes = set()
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        path = re.sub(r"<(?:[^:<>]+:)?([^<>]+)>", r"{\1}", rule.rule)
        routes |= {(method.lower(), path) for method in rule.methods - {"HEAD", "OPTIONS"}}
    return routes


def documented_routes():
    paths = load(GATEWAY / "openapi.yaml")["paths"]
    methods = ("get", "post", "put", "delete", "patch")
    return {(method, path) for path, item in paths.items() for method in item if method in methods}


def test_every_gateway_route_is_described_and_nothing_else():
    routes, documented = gateway_routes(), documented_routes()

    assert routes - documented == set(), "routes missing from openapi.yaml"
    assert documented - routes == set(), "paths in openapi.yaml that the gateway does not have"
