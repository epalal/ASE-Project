# Bruno tests

One collection for the whole project, laid out like the course's Lab 6 reference
solution: a folder per service, a folder per stub, and an environment for each way
of running them.

| Folder | What it tests | Environment |
|---|---|---|
| `encounter` | The Encounter Service's answers: team, challenges, encounters, every error, and the internal route `/internal/friend_team` with and without the service secret | `encounter-component` |
| `encounter-stub` | What the Encounter Service asks the Monster Service, and what happens when it fails or refuses | `encounter-component` (component tests only) |
| `encounter-security` | Hostile input (Lab 8): a body over 10 KB, control characters, `NaN`, huge numbers, text that is not JSON. Forged and expired login tokens (Lab 10): no signature (`alg: none`), signed with another key, expired. Each one must be refused | `encounter-component` |
| `monster` | The Monster Service's component API, authentication and security behavior | `monster-component` |
| `player` | The Player Service's health check and management of registration and login | `player-component` |
| `gateway/player` | The Player Service's public paths through the gateway | `integration` |
| `gateway/monster` | The Monster Service's public paths through the gateway | `integration` |
| `gateway/encounter` | Integration: the Encounter Service's paths through the gateway, on the whole stack with the real Player and Monster services | `integration` |

Each component folder starts by getting login tokens from the Player Service stub, so a folder
can run on its own and nothing secret is stored here. The two forged tokens in
`encounter-security` are fake on purpose: one has no signature, and the other was
signed with a key that was thrown away right after.

## Component tests of the Player Service

The folder `player` calls the real Player Service, with its database and its Redis, and needs no stub. The requests run in the order of their number and use variables set by earlier ones, so run the whole folder. Every run makes new random players, so it can run again on the same database. More detail in [`player/README.md`](./player/README.md).

```
cp .env.example .env                                   # once, then set the values
docker compose -f compose.player.yaml up --build -d --wait
docker compose -f compose.player.yaml cp player-service:/certs/ca.pem tests/bruno/ca.pem
```

Bruno has to trust the development CA, as for the Encounter Service (below): choose `tests/bruno/ca.pem` in Preferences > General > "Use custom CA Certificate", choose the environment `player-component` and run the folder `player` with the Runner. From the terminal:

```
cd tests/bruno
bru run player --env player-component --cacert ca.pem
```

```
docker compose -f compose.player.yaml down -v          # stop; -v also deletes the data and certificates

## Component tests of the Encounter Service

```
cp .env.example .env                                   # once, then set the three values
docker compose -f compose.encounter.yaml up --build -d --wait
docker compose -f compose.encounter.yaml cp encounter-service:/certs/ca.pem tests/bruno/ca.pem
```

The services use HTTPS with certificates from our own development authority, so
Bruno has to trust it: in Bruno, open Preferences > General, turn on "Use custom
CA Certificate" and choose `tests/bruno/ca.pem`. The file is not committed, and a
new one is made after every `down -v`, so copy it again then.

Then open this folder as a collection, choose the environment `encounter-component`
and run the folders `encounter`, `encounter-stub` and `encounter-security` with the Runner.
Request `encounter/32` calls the internal route `/internal/friend_team`, which needs the
service secret: in the environment, set `internalSecret` to the `INTERNAL_SERVICE_SECRET`
value from your `.env`, and do not save it into the file. Requests 33 and 34 check that a
missing or wrong secret is refused.

```
docker compose -f compose.encounter.yaml down -v       # stop; -v also deletes the data and certificates
```

### From the terminal (optional)

With Node installed (`npm install -g @usebruno/cli@4.3.0`):

```
cd tests/bruno
bru run encounter encounter-stub encounter-security --env encounter-component --cacert ca.pem \
  --env-var "internalSecret=$(grep '^INTERNAL_SERVICE_SECRET=' ../../.env | cut -d= -f2-)"
```

Without Node, the same run in a container on the stack's network (from the repository root):

```
docker run --rm --network encounter-component_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run encounter encounter-stub encounter-security --env encounter-component \
  --env-var encounterUrl=https://encounter-service:5003 \
  --env-var monsterStubUrl=https://monster-service:5002 \
  --env-var playerStubUrl=https://player-service:5001 \
  --env-var "internalSecret=$(grep '^INTERNAL_SERVICE_SECRET=' .env | cut -d= -f2-)" --cacert ca.pem
```

Exit code 0 means every test passed.

## Component tests of the Monster Service

The folder `monster` calls the real Monster Service with its database and the Player
stub. Start the component stack, copy its CA into the shared collection, and generate
the environment (including test tokens):

```
cp .env.example .env                                   # once, then set the values
docker compose -f compose.monster.yaml up --build -d --wait
docker compose -f compose.monster.yaml cp monster-service:/certs/ca.pem tests/bruno/ca.pem
python tests/bruno/monster/make_environment.py
```

In Bruno, open `tests/bruno` as the collection, select `monster-component`, and run
the `monster` folder recursively. From the terminal:

```
cd tests/bruno
bru run monster -r --env monster-component --cacert ca.pem
cd ../..
docker compose -f compose.monster.yaml down -v
```

## Integration tests through the gateway

`gateway/player` repeats the `player` requests through the gateway, with the real Player Service behind it. The gateway allows 20 requests a minute per address on `/account` and `/auth`, so run it at most once a minute, and two of its requests (no body, a list) accept both the gateway's and the service's error code.

`gateway/encounter` uses no stubs. It makes two new players with random names and
passwords, logs them in, reads their starters from `/collection`, and then saves a
team and plays through the gateway. Every run makes new players, so it can run
again on the same databases. An attack uses a real random roll here, so that test
accepts a win or a loss.
Requests 24 and 25 then check that the reward arrived, the whole journey the
professor asked for: after a win, each team monster in `/collection` has 1 more
ATK and HP and the history says `applied`; after a loss nothing changed and the
history says `none`.

```
cp .env.example .env                                   # once, then set the values
docker compose up --build -d --wait
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
cd tests/bruno
bru run gateway -r --env integration --cacert ca.pem
```

Every request in `gateway` is in a subfolder, and the Bruno CLI only goes into
subfolders with `-r`. In the Bruno app, choose the environment `integration` and run
the folder `gateway`.

Without Node, the same folder in a container on the stack's network (the network
is named after the repository folder, here `ase-project`):

```
docker run --rm --network ase-project_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run gateway/encounter --env integration \
  --env-var gatewayUrl=https://gateway:5005 --cacert ca.pem
```

## The stubs' special players

The Monster stub chooses its answer from the player ID in the token:

| Player | What the Monster stub does |
|---|---|
| `stub-strong` | owns very strong monsters, so an attack always wins |
| `stub-refuse` | owns very strong monsters and refuses every reward |
| `stub-500` | answers 500 |
| `stub-slow` | answers after 5 seconds, after the Encounter Service has given up (3 seconds) |

Any other player owns the three starters, with the IDs `101`, `105` and `109`.

## The Player stub's `POST /__tokens`

`POST /__tokens` does **not** exist in the real Player Service and is not part of its
contract (`player_service/openapi.yaml`). It is a helper for the Encounter tests only, and
the double underscore in its name says so. It is **off by default**: the stub creates the
route only when the environment variable `STUB_TEST_HELPERS=1` is set (in
`compose.encounter.yaml`, the only stack that uses it); everywhere else it answers 404. The
gateway, the frontend and the integration tests never call it.

Why it exists: the Encounter Service never calls the Player Service, it only checks the
login tokens. The real `/auth` gives a token for a user ID chosen by the service (a UUID), but
these tests need tokens for IDs they choose, such as `tamer-a` or `stub-strong`, which the
Monster stub reads to decide its answer.

| | |
|---|---|
| Request | `{"player_ids": ["tamer-a", "tamer-b"]}`: 1 to 20 texts of 1 to 64 characters |
| Answer | `{"tokens": {"tamer-a": "<token>", ...}}` |
| `"expired": true` | the tokens have already expired, for the expired-token test |
| Token | RS256, signed with the key of `tls-init`, 15 minutes, with the same claims as a real one: `iss`, `aud`, `sub`, `username` (the same text as `sub`), `iat` and `exp` |

What the stub copies from the real service is `create_app()` in `player_stub.py` (`POST /account`
and `POST /auth`), and `player_service/tests/test_stub_contract.py` checks it against `app.py`.
`/__tokens` has nothing to compare with, so the same file checks it differently: the route is
404 without the variable, and its tokens have the same claims and lifetime as a token from
the real `/auth`.
