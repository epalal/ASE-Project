"""Writes environments/local-component.bru for these Bruno tests, against the stack of
compose.monster.yaml. Run it from the repository root, after copying the CA:

    docker compose -f compose.monster.yaml cp monster-service:/certs/ca.pem tests/bruno/monster/bruno/ca.pem
    python3 tests/bruno/monster/bruno/make_environment.py

The login tokens come from the Player stub (POST /__tokens), which signs them with the
Player Service key that tls-init made, so no key leaves Docker and nothing secret is
committed. The internal secret comes from .env."""

import http.client
import json
import ssl
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The repository root, found by looking upward, so the script also works in the copy
# of this collection in docs/bruno/monster-service.
ROOT = next(folder for folder in HERE.parents if (folder / "compose.monster.yaml").is_file())
PLAYER = "test_player_01"


def env_value(name):
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(f"{name} is missing from .env")


def token(expired):
    """A login token for PLAYER from the Player stub; with expired=True it has already expired."""
    context = ssl.create_default_context(cafile=str(HERE / "ca.pem"))
    connection = http.client.HTTPSConnection("localhost", 5001, context=context, timeout=10)
    body = json.dumps({"player_ids": [PLAYER], "expired": expired})
    connection.request("POST", "/__tokens", body, {"Content-Type": "application/json"})
    answer = connection.getresponse()
    if answer.status != 200:
        raise SystemExit(f"the Player stub answered {answer.status}")
    return json.load(answer)["tokens"][PLAYER]


environment = f"""vars {{
  monsterUrl: https://localhost:5002
  internalSecret: {env_value("INTERNAL_SERVICE_SECRET")}
  testToken: {token(expired=False)}
  expiredToken: {token(expired=True)}
}}
"""
(HERE / "environments").mkdir(exist_ok=True)
(HERE / "environments" / "local-component.bru").write_text(environment, encoding="utf-8")
print("wrote", (HERE / "environments" / "local-component.bru").relative_to(ROOT))
