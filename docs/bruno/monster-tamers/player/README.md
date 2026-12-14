# Player Service - Bruno component tests

27 requests that call the Player Service directly (`POST /account`, `POST /auth`, `GET /health`) and check every answer. Environment: `player-component` (`playerUrl` = `https://localhost:5001`).

The run order is the file number. Later requests use variables set by earlier ones (`usernameP`, `passwordP`, `playerId`, `lockUser`, `lockPassword`, ...), so run the whole folder, not a single request. Every run creates NEW random players, so the collection can run again without resetting the database. Nothing secret is stored in the files.

## Run

The services use HTTPS with certificates from our own development authority, so Bruno has to trust it. From the repository root:

```bash
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.player.yaml up --build -d --wait
docker compose -f compose.player.yaml cp player-service:/certs/ca.pem tests/bruno/ca.pem
```

`ca.pem` is not committed, and a new one is made after every `down -v`: copy it again then.

**Bruno app:** open `tests/bruno` as a collection, turn on Preferences > General > "Use custom CA Certificate" and choose `tests/bruno/ca.pem`, select the environment `player-component` and run the folder `player` with the Runner.

**Terminal** (needs Node: `npm install -g @usebruno/cli@4.3.0`):

```bash
cd tests/bruno
bru run player --env player-component --cacert ca.pem
```

**Terminal without Node**, in a container on the stack's network (check the network name with `docker network ls`):

```bash
docker run --rm --network player-component_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run player --env player-component \
  --env-var playerUrl=https://player-service:5001 --cacert ca.pem
```

Exit code 0 means every test passed.

To stop the stack (`-v` also deletes the data and the certificates):

```bash
docker compose -f compose.player.yaml down -v
```

## What the requests check

| Requests | What they check |
|---|---|
| 01 | `GET /health` answers `200` |
| 02 to 03 | `POST /account`: a new player is created (`201`, with its `id`); a taken username gives `409` |
| 04 to 13 | `POST /account` with bad input, each refused with a JSON error: no body, a list instead of an object, only the username, only the password, a username of 65 characters, with a space or with a NUL character, a password of 7 characters or of 73 bytes (`400`); a body over 10 KB (`413`) |
| 14 | `POST /auth` with the right credentials: `200`, `Bearer`, `expires_in` 900 and a signed RS256 JWT whose claims (`iss`, `aud`, `sub`, `username`, `exp`) are right and which holds no password |
| 15 to 18 | `POST /auth` refused: a wrong password gives `401`; an unknown user gets exactly the same answer; a username of 65 characters or a missing password gives `400` |
| 19 to 25 | Login lockout, on a new player: four wrong passwords give `401`, the fifth gives `429`, and then even the right password is refused (`429`) |
| 26 | An unknown path answers `404` with the same JSON format as the other errors |
| 27 | An invalid `GET /health` answers `405` with the same JSON format as the other errors |

## Notes

- The lockout lasts 60 seconds. It belongs to a player made for the purpose (`lockUser`), so it does not affect the other requests.
- Here the service is called directly, so there is no rate limit. The same requests also exist in `../gateway/player`, run through the gateway with the environment `integration`: there the gateway allows 20 requests a minute per address on `/account` and `/auth`, so that collection must run at most once a minute.
- Requests 04 and 05 (no body, a list) accept both `invalid_input` (the service's error) and `invalid_request` (the gateway's), because the same files are used in both collections.
- The requests do not need the Redis or the database to be empty, but the lockout does need the real `player-redis` of the stack to be running.
