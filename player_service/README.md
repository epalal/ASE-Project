# Player Service

The `player_service` microservice manages the creation of player accounts and the authentication procedure: it registers a username and password, checks a login and issues the RS256 JWT that the other services verify.

For the system-wide architecture and database overview, see [docs/architecture.md](../docs/architecture.md) and [THREAT_MODEL.md](./THREAT_MODEL.md).

## Architecture & Directory Structure

```mermaid
flowchart LR
    GW["API Gateway<br/>(only caller, gateway-player-net)"]
    PS["Player Service<br/>Flask + Gunicorn :5001 (HTTPS)<br/>RS256 JWT issuer"]
    DB[("player-db<br/>PostgreSQL 17 (TLS)<br/>player-db-net")]
    RD[("player-redis<br/>login counters (TLS, password)<br/>player-redis-net")]
    TLS["tls-init<br/>certificates + JWT key pair"]
    MS["Monster / Encounter Services"]

    GW -- "HTTPS<br/>POST /account, POST /auth" --> PS
    PS -- "TLS verify-full<br/>SQL as player_app (SELECT, INSERT)" --> DB
    PS -- "TLS<br/>atomic login-attempt counter" --> RD
    TLS -. "TLS key, CA, JWT private key" .-> PS
    TLS -. "RS256 public key (/certs/jwt_public.pem)" .-> MS
    PS -. "JWT in the /auth response" .-> GW
```

```text
player_service/
├── app.py                       # Flask app factory, /account, /auth, /health, login lockout, JWT, audit hook
├── audit.py                     # Structured single-line JSON audit logger
├── db/
│   ├── db.py                    # SQLAlchemy `User` model
│   ├── 01-app-user.sh           # Creates the `player_app` role and the `users` table (first start only)
│   ├── start.sh                 # Starts PostgreSQL with TLS and the hba file
│   ├── pg_hba.conf              # hostssl rules only
│   └── Dockerfile               # PostgreSQL 17.11-alpine image, non-root
├── tests/
│   ├── conftest.py              # Disposable Redis (database 15) for every test; skips `stack` tests
│   ├── test_player.py           # API tests (PostgreSQL) and stack tests (TLS, grants)
│   ├── test_stub_contract.py    # The player stub answers like the real service
│   ├── test_stack_secrets.py    # Stack test: `docker inspect` shows no password
│   └── unit/                    # Unit tests (SQLite + Redis, no Docker)
│       ├── test_login_limit.py          # Login lockout
│       ├── test_audit.py                # Audit log
│       ├── test_hardening.py            # Input limits, Redis TLS, token lifetime
│       ├── test_accepted_risks.py       # Controls behind the Accepted/Partial threat-model rows
│       ├── test_deployment_files.py     # Reads compose.yaml, Dockerfiles, requirements
│       └── test_secrets_from_files.py   # Passwords read from Docker secret files
├── compose.yaml                 # Service fragment included by the root docker-compose.yaml and compose.player.yaml
├── Dockerfile                   # Non-root Gunicorn HTTPS image
├── .dockerignore                # Keeps tests, keys and .env out of the image
├── openapi.yaml                 # OpenAPI 3.1.0 specification
├── pytest.ini
├── requirements.txt             # Pinned runtime dependencies
├── requirements-dev.txt         # Pinned test dependencies
└── THREAT_MODEL.md              # Service STRIDE threat model
```

## Data Model & Security

- **`users`:** `id` (UUID string, also the `sub` of the token), `username` (1 to 64 printable characters, no spaces, case-sensitive, unique), `password_hashed` (salted bcrypt) and `created_at` (UTC). The table is created by `db/01-app-user.sh`, not by the service.
  - **Least privilege:** the service connects as `player_app`, which has only `SELECT` and `INSERT` on `users`. The schema belongs to `player_admin`, which the service never uses.
  - **Passwords:** 8 characters to 72 bytes in UTF-8 (the bcrypt limit), no control characters. An unknown user costs the same bcrypt check as a wrong password.
- **Login lockout (Redis):** every `/auth` attempt is counted in one atomic Lua script before the password is checked. After 5 wrong attempts for a username the answer is `429` for 60 seconds, even with the right password. Fewer than 5 attempts expire after 120 seconds and a right password resets the count. The key is a SHA-256 of the username.
- **JWT:** RS256, signed with the private key at `JWT_PRIVATE_KEY_PATH`. Claims: `iss` (`player-service`), `aud` (`monster-tamers`), `sub` (player id), `username`, `iat` and `exp`. The lifetime is 15 minutes at most; the service refuses to start with a longer `TOKEN_TTL_SECONDS`. `/auth` answers with `Cache-Control: no-store`.
- **Input & payload limits:** the body must be a JSON object of at most `10,000` bytes (`413`); `NaN`/`Infinity`, very deep nesting and lone surrogates are refused (`400`). Every error is `{"error": "...", "message": "..."}` JSON; unknown paths answer `404` and wrong methods `405` in the same format.
- **Audit log:** one JSON line on stdout per request (except `/health`), plus a `login` line for each login outcome. Only chosen fields are logged, never bodies or headers, and every value is cut to 64 characters.
- **Transport & container hardening:** HTTPS on `:5001`; TLS `verify-full` to PostgreSQL; TLS and password to Redis. The container runs as `appuser`, with `cap_drop: ALL`, `no-new-privileges`, a read-only filesystem and `/tmp` as tmpfs, and publishes no port: only the gateway can reach it.
- **Secrets:** the database and Redis passwords come from `.env` but reach the containers as Docker secrets (files in `/run/secrets`), so `docker inspect` does not show them.

## API Contract

The machine-readable specification is in [`openapi.yaml`](./openapi.yaml).

| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /health` | None | Liveness check (`{"status": "healthy"}`) |
| `POST /account` | None | Creates a player from `{"username", "password"}` (`201` with `id`, `409` if the name is taken) |
| `POST /auth` | None | Checks the credentials and returns `{"access_token", "token_type": "Bearer", "expires_in"}` (`401` for a wrong password or an unknown user, `429` after 5 wrong attempts) |

- **Callers:** only the API gateway reaches the service, and it limits `/account` and `/auth` to 20 requests a minute per address.
- **Same answer for both failures:** a wrong password and an unknown user give the same `401` and message. `/account` does tell that a name is taken (`409`): the contract needs it.

## Environment Variables

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL URI with the password inside (`sslmode=verify-full&sslrootcert=/certs/ca.pem`). Used when `DB_PASSWORD_FILE` is not set; one of the two settings is mandatory at startup |
| `DB_HOST_URL` | PostgreSQL URI **without** the password (used with `DB_PASSWORD_FILE`; set in Compose) |
| `DB_PASSWORD_FILE` | File with the `player_app` password (`/run/secrets/player_db_password` in Compose) |
| `JWT_PRIVATE_KEY_PATH` | Path to the RS256 private key PEM (default `/certs/jwt_private.pem`) |
| `JWT_PRIVATE_KEY` | Inline RS256 private key PEM (fallback; escaped `\n` expanded) |
| `TOKEN_TTL_SECONDS` | Token lifetime, 1 to 900 (default `900`); the service refuses to start outside this range |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB` | Redis that holds the login counters (defaults `localhost`, `6379`, `0`) |
| `REDIS_PASSWORD_FILE` | File with the Redis password (`/run/secrets/player_redis_password` in Compose) |
| `REDIS_PASSWORD` | Redis password in the environment (fallback when no file is set) |
| `REDIS_CA_CERT_PATH` | CA certificate; when set, the Redis connection uses TLS and the certificate and name are checked (`/certs/ca.pem` in Compose) |
| `HOST` | Bind address when the app is started directly with `python app.py` (default `127.0.0.1`) |

In `.env` (see `.env.example` at the repository root) the Player Service needs `PLAYER_DB_ADMIN_PASSWORD`, `PLAYER_DB_PASSWORD` and `PLAYER_REDIS_PASSWORD`. Compose turns them into secrets; the `player-db` container reads them through `POSTGRES_PASSWORD_FILE` and `PLAYER_DB_PASSWORD_FILE`.

## Running & Testing

### Full stack (recommended)

Run the complete system from the repository root (`docker compose up --build -d --wait`); see the root [README.md](../README.md).

### Component stack (`compose.player.yaml`)

Starts `tls-init`, `player-db` (PostgreSQL 17 with TLS), `player-redis` and `player-service` on `https://127.0.0.1:5001`. The database and Redis are also published on `127.0.0.1` for the stack tests only:

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.player.yaml up --build -d --wait
docker compose -f compose.player.yaml cp player-service:/certs/ca.pem player_service/ca.pem
curl --cacert player_service/ca.pem https://localhost:5001/health
```

### Unit tests (`pytest`)

The tests in `tests/unit` use SQLite in a temporary folder and a real Redis; no Docker stack is needed. Start a disposable Redis first (the tests **erase database 15** of that server):

```bash
docker run --rm -d -p 127.0.0.1:56380:6379 redis:7-alpine
cd player_service
pip install -r requirements-dev.txt
python -m pytest -q tests/unit
```

`tests/test_player.py` needs a PostgreSQL with TLS (set `TEST_DATABASE_URL` and `DB_SSLROOTCERT`; the default is `127.0.0.1:55432`). A plain `python -m pytest` runs everything except the `stack` tests, which are skipped.

The stub contract test compares the player stub with the real service:

```bash
PYTHONPATH=.:../player_stub python -m pytest tests/test_stub_contract.py
```

### Stack tests

With `compose.player.yaml` running, export `PLAYER_STACK_CA` (the copied `ca.pem`) and the three passwords of `.env`, then run:

```bash
cd player_service
PLAYER_STACK_CA=ca.pem python -m pytest -m stack
```

They check the TLS connections to the database and Redis (a certificate from another CA is refused), the least-privilege grants of `player_app` and that `docker inspect` shows no password. `PLAYER_STACK_URL` and `PLAYER_STACK_DB_PORT` change the address of the service and of the database (defaults `https://localhost:5001` and `55432`).

### Bruno component tests

The Bruno collection for this service is the folder `player` of the project collection in `tests/bruno` (26 requests, environment `player-component`). The run order is the file number: later requests use variables set by earlier ones (`usernameP`, `playerId`, `lockUser`, ...), so run the whole folder. Every run creates new random players, so it can run again on the same database.

Start the component stack and copy the development CA that Bruno has to trust (the file is not committed, and `down -v` makes a new one, so copy it again then):

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.player.yaml up --build -d --wait
docker compose -f compose.player.yaml cp player-service:/certs/ca.pem tests/bruno/ca.pem
```

**In the Bruno app:** open `tests/bruno` as a collection, turn on Preferences > General > "Use custom CA Certificate" and choose `tests/bruno/ca.pem`, select the environment `player-component` and run the folder `player` with the Runner.

**From the terminal** (optional, needs Node: `npm install -g @usebruno/cli@4.3.0`):

```bash
cd tests/bruno
bru run player --env player-component --cacert ca.pem
```

Without Node, the same run in a container on the stack's network (check the network name with `docker network ls`; it ends with `_default`):

```bash
docker run --rm --network player-component_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run player --env player-component \
  --env-var playerUrl=https://player-service:5001 --cacert ca.pem
```

To stop the component stack and clean its volumes/certificates:

```bash
docker compose -f compose.player.yaml down -v
```
