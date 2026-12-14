# API Gateway

The `gateway` microservice is the only public entry point of the Monster Tamers backend: the frontend calls it over HTTPS, and it forwards each request to the service that owns the route (Player, Monster, Encounter or Social Service). It also applies the per-address rate limits, the input checks, the CORS rules and the audit log, and it passes the player's JWT on without trusting it: the services verify it.

For the system-wide architecture and database overview, see [docs/architecture.md](../docs/architecture.md) and [THREAT_MODEL.md](./THREAT_MODEL.md).

## Architecture & Directory Structure

```mermaid
flowchart LR
    FE["Frontend / browser<br/>(https://localhost:8080)"]
    GW["API Gateway<br/>Flask + Gunicorn :5005 (HTTPS)<br/>published on 127.0.0.1"]
    RL[("rate-limit-store<br/>Redis 7 (TLS, password)<br/>gateway-rate-limit, internal")]
    PS["Player Service :5001<br/>gateway-player-net"]
    MS["Monster Service :5002"]
    ES["Encounter Service :5003"]
    SS["Social Service :5006"]
    TLS["tls-init<br/>certificates"]

    FE -- "HTTPS<br/>password or Bearer JWT" --> GW
    GW -- "rediss://<br/>request counters" --> RL
    GW -- "HTTPS, CA checked<br/>/account, /auth" --> PS
    GW -- "HTTPS, CA checked<br/>/monsters, /assets, /collection" --> MS
    GW -- "HTTPS, CA checked<br/>/team, /challenges, /encounters" --> ES
    GW -- "HTTPS, CA checked<br/>/players/..." --> SS
    TLS -. "TLS key and CA (/certs)" .-> GW
```

```text
gateway/
├── app.py                       # Flask app factory, proxy routes, rate limits, CORS, error handling, audit hook
├── audit.py                     # Structured single-line JSON audit logger
├── tests/
│   ├── test_gateway.py          # Token cache headers, audit log, TLS to services, error reshaping, CORS, Redis failure
│   ├── test_rate_limits.py      # Per-address limits, body and path-segment checks, assets, origins
│   ├── test_openapi.py          # OpenAPI validity, copied schemas, routes and 429 headers match the code
│   ├── test_redis_settings.py   # Rate-limit Redis password, CA and rediss:// rule
│   └── locustfile.py            # Locust load test of the whole game loop (not run by pytest)
├── compose.yaml                 # Service fragment (gateway + rate-limit-store) included by the root docker-compose.yaml
├── Dockerfile                   # Non-root Gunicorn HTTPS image
├── .dockerignore                # Keeps keys, certificates and .env out of the image
├── openapi.yaml                 # OpenAPI 3.1.0 specification of the public API
├── pytest.ini
├── requirements.txt             # Pinned runtime dependencies
├── requirements-dev.txt         # Pinned test dependencies
└── THREAT_MODEL.md              # Service STRIDE threat model
```

## Data Model & Security

The gateway has no database and keeps no state of its own: the only thing it stores, in Redis, is the rate-limit counters.

- **Rate limiting (Redis):** counted per address of the connection (`X-Forwarded-For` is not read, so a client cannot choose its address). `POST /account` and `POST /auth` allow 20 requests a minute each; `GET /monsters` and `GET /collection` allow 30 a minute each. Over the limit the answer is `429` with `Retry-After` and `X-RateLimit-*` headers. If Redis is down, the limited routes answer `500` instead of running without a limit (fail closed).
- **No identity of its own:** the gateway passes the `Authorization` header on and never reads or trusts the token; signature, expiry and ownership are checked by the services. For the same reason the audit log writes `-` as the user on protected routes.
- **Input & payload limits:** the body of `POST`/`PUT` routes must be a JSON object of at most `10,000` bytes (`413`); an empty body, a list, `NaN`/`Infinity` and very deep nesting get `400 invalid_request` before anything is forwarded. A path segment (encounter ID, player ID, asset file name) must be printable, 1 to 128 characters, with no `/`, `\`, `..` and not `.`, and is then URL-encoded; `/monsters/{id}` must be an integer. The gateway does not check the fields inside the body: the owning service does.
- **Error shape:** only `error` and `message` of a service's error leave the gateway; any other field stays inside. An error without `message` becomes `upstream_error`, an answer that is not JSON becomes a generic `502`. Unknown paths answer `404`, wrong methods `405` and unexpected failures `500`, always as `{"error": "...", "message": "..."}`.
- **Upstream calls:** every call passes `verify=CA_CERT_PATH` (our CA), with a 3-second timeout (`504 upstream_timeout` when a service is too slow, `502 upstream_error` when it fails). The gateway refuses to start when a service URL is not `https://` or when `RATELIMIT_STORAGE_URI` is a plain `redis://` URL.
- **Token answers:** the `POST /auth` answer carries `Cache-Control: no-store` and `Pragma: no-cache`, added by the gateway because it builds its own response.
- **CORS:** the answer echoes the request's `Origin` only when it is `FRONTEND_ORIGIN`, `https://localhost:8080` or `https://127.0.0.1:8080`; any other origin gets the frontend's. Credentials mode is off (the JWT is sent in the header, not as a cookie).
- **Audit log:** one JSON line on stdout per request (except `/health`) with time, claimed user, outcome (`success`, `denied` for 401/403/429, `failure`), address, method, path and status. Only chosen fields are logged, never bodies or headers, and every value is cut to 64 characters. The username of `/account` and `/auth` is the one the caller claims and is **not verified**; a value that does not look like a username is written as `?`. The Gunicorn access log has its own format (address, method, path, status) and never writes the query string.
- **Transport & container hardening:** HTTPS on `:5005`, published on `127.0.0.1` only; TLS and password to Redis. The container runs as `appuser`, with the code owned by root, `cap_drop: ALL`, `no-new-privileges`, a read-only filesystem and `/tmp` as tmpfs. The Redis store runs as `redis`, listens only on its TLS port and sits on an internal network shared with the gateway alone. The gateway is the only container on `gateway-player-net`, so it is the only route to the Player Service.

## API Contract

The machine-readable specification is in [`openapi.yaml`](./openapi.yaml): it is the public contract of the whole game, with the schemas copied from the services' own OpenAPI files.

| Method & Path | Auth | Forwarded to | Notes |
|---|---|---|---|
| `GET /health` | None | (gateway itself) | `{"status": "ok"}`; not written in the audit log |
| `POST /account` | None | Player Service | `201`; 20 a minute per address |
| `POST /auth` | None | Player Service | Returns the JWT with `Cache-Control: no-store`; 20 a minute per address |
| `GET /monsters` | None | Monster Service | Catalog of the 16 monsters; 30 a minute per address |
| `GET /monsters/{monster_id}` | None | Monster Service | Integer ID |
| `GET /assets/monsters/{filename}` | None | Monster Service | Monster artwork; the content type is kept |
| `GET /collection` | Bearer JWT | Monster Service | 30 a minute per address; the first access creates the starter collection |
| `GET`, `PUT /team` | Bearer JWT | Encounter Service | The three monsters taken into an encounter |
| `GET /challenges` | Bearer JWT | Encounter Service | The 16 wild monsters |
| `GET`, `POST /encounters` | Bearer JWT | Encounter Service | History and new encounter (`201`) |
| `GET /encounters/{encounter_id}` | Bearer JWT | Encounter Service | |
| `POST /encounters/{encounter_id}/action` | Bearer JWT | Encounter Service | |
| `GET`, `PUT /players/me` | Bearer JWT | Social Service | Own profile |
| `GET`, `POST /players/me/friends` | Bearer JWT | Social Service | The service chooses between `200` and `201` on `POST` |
| `GET`, `POST /players/{player_2_id}/challenge` | Bearer JWT | Social Service | The `POST` has no body; `200` or `201` as chosen by the service |

- **Callers:** the frontend only. The "Auth" column says what the downstream service expects; the gateway itself rejects nothing for a missing token.
- **Gateway-only errors:** `400 invalid_request` (bad body or path segment), `413` (body over 10 KB), `429 rate_limit_exceeded`, `502 upstream_error`, `504 upstream_timeout`, plus `404`, `405` and `500` in the common JSON shape.

## Environment Variables

| Variable | Purpose |
|---|---|
| `AUTH_URL` | Player Service (default `https://player-service:5001`); must be `https://` |
| `MONSTER_URL` | Monster Service (default `https://monster-service:5002`); must be `https://` |
| `ENCOUNTER_URL` | Encounter Service (default `https://encounter-service:5003`); must be `https://` |
| `SOCIAL_URL` | Social Service (default `https://social-service:5006`); must be `https://` |
| `CA_CERT_PATH` | CA that signs the services' certificates (default `/certs/ca.pem`) |
| `REQUEST_TIMEOUT` | Seconds to wait for a service (default `3`) |
| `FRONTEND_ORIGIN` | Origin allowed by CORS (default `https://localhost:8080`) |
| `RATELIMIT_STORAGE_URI` | Redis for the counters (default `rediss://rate-limit-store:6379/0`); `redis://` is refused, `memory://` is for tests only |
| `RATELIMIT_STORAGE_PASSWORD` | Redis password (in Compose, from `GATEWAY_REDIS_PASSWORD`) |
| `RATELIMIT_STORAGE_CA_CERT_PATH` | CA for the Redis connection; when set, the certificate and its name are checked (`/certs/ca.pem` in Compose) |
| `HOST` | Bind address when the app is started directly with `python app.py` (default `127.0.0.1`, port `5005`) |

In `.env` (see `.env.example` at the repository root) the gateway needs `GATEWAY_REDIS_PASSWORD`; Compose refuses to start without it. The TLS key and certificate (`/certs/server.pem`, `/certs/server.key`) come from the `gateway-certs` volume written by `tls-init`.

## Running & Testing

### Full stack (recommended)

The gateway waits for the Player, Monster, Encounter and Social Services to be healthy, so it runs with the whole system. From the repository root (`docker compose up --build -d --wait`); see the root [README.md](../README.md).

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose up --build -d --wait
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
curl --cacert tests/bruno/ca.pem https://localhost:5005/health
```

### Unit tests (`pytest`)

The tests use an in-memory rate limiter and mocked services: no Docker stack and no Redis are needed. They import the gateway as a package and `test_openapi.py` reads the OpenAPI files of the other services, so run them from a checkout of the whole repository:

```bash
cd gateway
pip install -r requirements-dev.txt
python -m pytest -q
```

They check the token cache headers, the audit log (fields, newline forging, no secrets), TLS verification of every service call, the error reshaping, CORS, the input and path limits, the rate limits and the fail-closed behavior when Redis is down. `test_openapi.py` checks that `openapi.yaml` is valid, that the copied schemas are identical to the services' originals, that every route of `app.py` is described (and nothing else), and that the documented `429` headers are the ones the gateway sends.

### Bruno integration tests

The gateway requests are the folder `gateway` of the project collection in `tests/bruno` (59 requests, environment `integration`), and they run through the gateway on the whole stack, with the real Player, Monster and Encounter Services behind it and no stubs. Every request is in a subfolder, so the Bruno CLI needs `-r`; the `player` and `encounter` folders create new random players on every run, so they can run again on the same databases.

| Folder | Requests | What it covers |
|---|---|---|
| `player` | 27 | Health (both valid and invalid), registration (duplicate name, missing fields, bad body, name and password limits, body over 10 KB), login (same `401` for a wrong password and an unknown user), the lockout after 5 wrong passwords, unknown path answered in JSON |
| `monster` | 8 | Catalog, details, unknown monster, monster images (valid, missing, invalid path), `/collection` without a token and with an invalid one |
| `encounter` | 25 | Two players, no token, team rules, challenges, encounters and actions (escape, act twice, capture, attack), another player's data, an ID with two dots, history, and the reward arriving in `/collection` |
| `social` | 14 | Login, get and update the player, a request without token, friends (list, add a friend, see a friend's profile), and challenges between players |

`gateway/player` allows 20 requests a minute per address on `/account` and `/auth`, so run it at most once a minute. Two of its requests (no body, a list) accept both the gateway's and the service's error code. An attack in `gateway/encounter` uses a real random roll, so that test accepts a win or a loss. The Social Service routes have no Bruno request yet.

Start the full stack and copy the development CA that Bruno has to trust (the file is not committed, and `down -v` makes a new one, so copy it again then):

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose up --build -d --wait
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
```

**In the Bruno app:** open `tests/bruno` as a collection, turn on Preferences > General > "Use custom CA Certificate" and choose `tests/bruno/ca.pem`, select the environment `integration` and run the folder `gateway` with the Runner.

**From the terminal** (optional, needs Node: `npm install -g @usebruno/cli@4.3.0`):

```bash
cd tests/bruno
bru run gateway -r --env integration --cacert ca.pem
```

Without Node, the same run in a container on the stack's network (the network is named after the repository folder, here `ase-project`):

```bash
docker run --rm --network ase-project_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run gateway -r --env integration \
  --env-var gatewayUrl=https://gateway:5005 --cacert ca.pem
```

### Load test (Locust)

`tests/locustfile.py` simulates players that go through the whole game loop (collection, team, encounter, result, history, friends) through the gateway, and checks every answer against the game rules. By default it paces the rate-limited routes under their quota (`RESPECT_LIMITS=1`) so the load goes to the unlimited routes; a `429` is shown as its own row and is not counted as a failure.

```bash
pip install locust
cd gateway/tests
mkdir -p results
# The number of users (-u) and the spawn rate (-r) are examples. When you change them,
# change the --csv prefix too.
GATEWAY_CA_CERT="$(cd ../.. && pwd)/tests/bruno/ca.pem" \
locust -f locustfile.py --headless -u 10 -r 2 -t 2m --csv results/gateway_10
```

The results are saved in `gateway/tests/results/`. The value of `--csv` is a file name prefix, not a folder: the command above creates

- `gateway_10_stats.csv`: requests, failures and response times per route
- `gateway_10_stats_history.csv`: the same metrics over time
- `gateway_10_failures.csv`: failed requests and their errors
- `gateway_10_exceptions.csv`: Python exceptions raised in the test code

Use a different prefix for each run (for example the number of users), otherwise the previous files are overwritten.

To use the web page instead, run this from `gateway/tests`, open http://localhost:8089, set the number of users and the spawn rate, and click Start:

```bash
GATEWAY_CA_CERT="$(cd ../.. && pwd)/tests/bruno/ca.pem" locust -f locustfile.py
```

Without `GATEWAY_CA_CERT` the test still runs, but it does not verify the gateway's certificate.

To check only that the gateway enforces its limit on `/monsters`, run the `RateLimitProbe` user on its own (a normal run never starts it). It sends 35 requests in a row, expects a `429` after 30, waits until the limit resets and checks that the route answers again:

```bash
# From gateway/tests:
GATEWAY_CA_CERT="$(cd ../.. && pwd)/tests/bruno/ca.pem" \
locust -f locustfile.py RateLimitProbe --headless -u 1 -r 1 -t 3m
```
