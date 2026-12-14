"""Writes the shared monster-component Bruno environment for compose.monster.yaml.
Run it from the repository root, after copying the CA:

    docker compose -f compose.monster.yaml cp monster-service:/certs/ca.pem tests/bruno/ca.pem
    python3 tests/bruno/monster/make_environment.py

The login tokens come from the Player stub (POST /__tokens), which signs them with the
Player Service key that tls-init made, so no key leaves Docker and nothing secret is
committed. The internal secret comes from .env."""

import http.client
import json
import ssl
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The repository root and this collection, found from where the script is, so it also
# works in the copy of the collection in docs/bruno/monster-tamers.
ROOT = next(folder for folder in HERE.parents if (folder / "compose.monster.yaml").is_file())
BRUNO = HERE.parent
PLAYER = "test_player_01"


def env_value(name):
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(f"{name} is missing from .env")


def token(expired):
    """A login token for PLAYER from the Player stub; with expired=True it has already expired."""
    context = ssl.create_default_context(cafile=str(BRUNO / "ca.pem"))
    connection = http.client.HTTPSConnection("localhost", 5001, context=context, timeout=10)
    body = json.dumps({"player_ids": [PLAYER], "expired": expired})
    connection.request("POST", "/__tokens", body, {"Content-Type": "application/json"})
    answer = connection.getresponse()
    if answer.status != 200:
        raise SystemExit(f"the Player stub answered {answer.status}")
    return json.load(answer)["tokens"][PLAYER]


variables = [
    ("monsterUrl", "https://localhost:5002"),
    ("internalSecret", env_value("ENCOUNTER_MONSTER_SECRET")),
    ("testToken", token(expired=False)),
    ("expiredToken", token(expired=True)),
]
environment = ["name: monster-component", "variables:"]
for name, value in variables:
    environment.extend((f"  - name: {name}", f"    value: {json.dumps(value)}"))

environment_path = BRUNO / "environments" / "monster-component.yml"
environment_path.parent.mkdir(exist_ok=True)
environment_path.write_text("\n".join(environment) + "\n", encoding="utf-8")
print("wrote", environment_path.relative_to(ROOT))
