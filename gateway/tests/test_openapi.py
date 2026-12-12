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
    "social_service/openapi.yaml": ["Player", "FriendChallenge"],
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


# --- the errors of the Player Service, and the rate limit, as the gateway describes them ---


def resolve(spec, node):
    """Follow `$ref` (for example '#/components/responses/TooLarge') until the real object."""
    while "$ref" in node:
        target = spec
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        node = target
    return node


def error_names(spec, response):
    """The `error` values a response describes: in its example(s), or fixed by the schema
    (`const` / `enum`, also inside `allOf`)."""
    media = resolve(spec, response)["content"]["application/json"]
    names = set()
    if "example" in media:
        names.add(media["example"]["error"])
    names |= {item["value"]["error"] for item in media.get("examples", {}).values()}

    def from_schema(schema):
        schema = resolve(spec, schema)
        error = schema.get("properties", {}).get("error", {})
        if "const" in error:
            names.add(error["const"])
        names.update(error.get("enum", []))
        for part in schema.get("allOf", []):
            from_schema(part)

    from_schema(media.get("schema", {}))
    return names


PLAYER_ERRORS = [
    (path, status)
    for path in ("/account", "/auth")
    for status in ("400", "401", "409", "413", "429", "500")
    if status in load(REPOSITORY / "player_service/openapi.yaml")["paths"][path]["post"]["responses"]
]


@pytest.mark.parametrize("path, status", PLAYER_ERRORS)
def test_the_gateway_describes_every_error_of_the_player_service(path, status):
    """The gateway passes the Player Service's errors on unchanged, so each status the service
    documents, with each error name, must be in the gateway's file too (the gateway may add its own)."""
    gateway_spec = load(GATEWAY / "openapi.yaml")
    player_spec = load(REPOSITORY / "player_service/openapi.yaml")
    responses = gateway_spec["paths"][path]["post"]["responses"]

    assert status in responses, f"{path} {status} is documented by the Player Service but not by the gateway"
    player_names = error_names(player_spec, player_spec["paths"][path]["post"]["responses"][status])
    gateway_names = error_names(gateway_spec, responses[status])
    assert player_names <= gateway_names, (
        f"{path} {status}: the gateway does not describe {sorted(player_names - gateway_names)}"
    )


def rate_limited_routes():
    """(method, path) of the routes that app.py decorates with @limiter.limit."""
    source = (GATEWAY / "app.py").read_text(encoding="utf-8")
    found = re.findall(r'@gateway_bp\.(get|post|put|delete)\("([^"]+)"\)\s*\n@limiter\.limit', source)
    return {(method, re.sub(r"<(?:[^:<>]+:)?([^<>]+)>", r"{\1}", path)) for method, path in found}


def test_every_rate_limited_route_documents_its_429():
    limited = rate_limited_routes()
    assert limited, "no @limiter.limit found in app.py: this test needs updating"
    paths = load(GATEWAY / "openapi.yaml")["paths"]

    for method, path in sorted(limited):
        assert "429" in paths[path][method]["responses"], f"{method.upper()} {path} is limited but has no 429"


def test_the_rate_limit_headers_in_the_openapi_are_the_ones_the_gateway_sends(monkeypatch):
    spec = load(GATEWAY / "openapi.yaml")
    documented = {name.lower() for name in resolve(spec, spec["components"]["responses"]["RateLimited"])["headers"]}

    app = create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
    monkeypatch.setattr("gateway.app.forward", lambda *args, **kwargs: ([], None))
    client = app.test_client()
    for _ in range(30):
        assert client.get("/monsters").status_code == 200
    response = client.get("/monsters")

    assert response.status_code == 429
    sent = {name.lower() for name in response.headers.keys() if name.lower().startswith("x-ratelimit") or name.lower() == "retry-after"}
    assert sent == documented, f"sent but not documented: {sorted(sent - documented)}; documented but not sent: {sorted(documented - sent)}"
