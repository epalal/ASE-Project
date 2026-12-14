# Gateway - Bruno integration tests

82 requests that call the whole system through the API gateway, with the real Player, Monster, Encounter and Social Services behind it and no stubs. Environment: `integration` (`gatewayUrl` = `https://localhost:5005`).

The requests are in four subfolders, one per service. Inside each, the run order is the file number, and later requests use variables set by earlier ones (players, tokens, IDs), so run a whole subfolder, not a single request. Every run creates new random players, so the collection can run again on the same databases. Nothing secret is stored in the files.

## Run

From the repository root:

```bash
cp .env.example .env   # once, then replace change-me values
docker compose up --build -d --wait
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
```

`ca.pem` is not committed, and a new one is made after every `down -v`: copy it again then.

**Bruno app:** open `tests/bruno` as a collection, turn on Preferences > General > "Use custom CA Certificate" and choose `tests/bruno/ca.pem`, select the environment `integration` and run the folder `gateway` with the Runner.

**Terminal** (needs Node: `npm install -g @usebruno/cli@4.3.0`). The requests are in subfolders, so the CLI needs `-r`:

```bash
cd tests/bruno
bru run gateway -r --env integration --cacert ca.pem
```

**Terminal without Node**, in a container on the stack's network (named after the repository folder, here `ase-project`):

```bash
docker run --rm --network ase-project_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run gateway -r --env integration \
  --env-var gatewayUrl=https://gateway:5005 --cacert ca.pem
```

Exit code 0 means every test passed. To stop the stack (`-v` also deletes the data and the certificates): `docker compose down -v`.

## What the requests check

| Folder | Requests | What they check |
|---|---|---|
| `player` | 27 | The same requests as the component folder `player`, through the gateway: health, registration (a new player, a taken name, bad bodies, name and password limits, a body over 10 KB), login (right credentials, the same `401` for a wrong password and an unknown user), the lockout after 5 wrong passwords, an unknown path answered in JSON |
| `monster` | 8 | Catalog, details, an unknown monster, monster images (valid, missing, invalid path), and `/collection` without a token and with an invalid one |
| `encounter` | 25 | Two new players, no token, team rules, challenges, encounters and actions (escape, act twice, capture, attack), another player's data, an ID with two dots, history, and the reward arriving in `/collection` |
| `social` | 22 | Two new players, own profile (read, update, `PUT` without a name), friends (list, add, read a friend's profile), a request without a token, and a challenge between the two: against yourself, against an unknown player, without a team, then create, read, join and read the result |

## Notes

- The gateway allows 20 requests a minute per address on `/account` and `/auth`, and 30 on `/monsters` and `/collection`. `gateway/player` is the heaviest on `/account` and `/auth`, so run the whole `gateway` folder at most once a minute.
- Requests `player/04` and `player/05` (no body, a list) accept both `invalid_input` (the service's error) and `invalid_request` (the gateway's), because the same files are used in the component collection.
- An attack in `encounter` uses a real random roll, so that request accepts a win or a loss. Requests 24 and 25 then check the reward: after a win each team monster in `/collection` has 1 more ATK and HP and the history says `applied`; after a loss nothing changed and the history says `none`.
- The tests check what the gateway does and passes on: limits, input checks, error shape and the services' answers. The behavior of each service on its own is tested by its component folder.
