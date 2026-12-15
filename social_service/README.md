# Social Service

The `social_service` microservice manages player profiles (US-04), mutual friendships (US-26), and friend challenges (US-27).
For the system-wide architecture and database overview, see [docs/architecture.md](../docs/architecture.md) and [THREAT_MODEL.md](./THREAT_MODEL.md).

## Architecture & Directory Structure

```mermaid
flowchart LR
    GW["API Gateway<br/>(forwards /players/* over HTTPS)"]
    PS["Player Service<br/>(RS256 JWT issuer)"]
    SS["Social Service<br/>Flask + Gunicorn :5006 (HTTPS)<br/>verifies RS256 JWTs"]
    ES["Encounter Service (:5003)"]
    MS["Monster Service (:5002)"]
    SDB[("/data/players.db<br/>SQLite on player_data volume")]

    GW -- "HTTPS + Bearer JWT<br/>/players/me, /friends, /challenge" --> SS
    PS -. "RS256 public key (/certs/jwt_public.pem)" .-> SS
    SS -- "HTTPS + X-Internal-Secret (3s timeout)<br/>GET /internal/friend_team" --> ES
    SS -- "HTTPS + X-Internal-Secret (3s timeout)<br/>GET /internal/players/{id}/monsters" --> MS
    SS -- "SQLite (parameterized)" --> SDB
```

```text
social_service/
├── app.py                  # Flask app, routes, input validation, 3s upstream timeout & error handlers
├── auth.py                 # RS256 JWT validation (require_player)
├── player_db.py            # SQLite schema & parameterized queries (Player, Friendship, Challenge)
├── rules.py                # CSPRNG (secrets) weighted winner resolution for friend challenges
├── test_app.py             # Pytest unit suite (SQLite in tmp_path + mocked internal sessions)
├── compose.yaml            # Service fragment included by root docker-compose.yaml & compose.social.yaml
├── Dockerfile              # Non-root Gunicorn HTTPS image (UID 10001, GID 10000, /data pre-owned)
├── openapi.yaml            # OpenAPI 3.1.0 specification (copied to docs/openapi/)
├── requirements.txt        # Pinned runtime dependencies
├── requirements-dev.txt    # Pinned test dependencies
└── THREAT_MODEL.md         # Service STRIDE threat model
```

## Data Model, Validation & Security

- **`Player`:** `id` (UUID string from JWT `sub`), `name` (`1` to `24` printable non-space characters; defaults to JWT `username` or `player_id` on first `GET /players/me`), `avatar` (numeric string up to `2` digits, default `"1"`), `faction` (currently `"red"`).
- **`Friendship`:** `player_1` and `player_2` (foreign keys to `Player` with `ON DELETE CASCADE`), stored in alphabetical ID order (`CHECK (player_1 < player_2)`) to avoid duplicate pairs.
- **`Challenge`:** `challenge_id`, `player_1` and `player_2` (foreign keys to `Player`), `host` (player who opened the challenge), and `winner` (`NULL` while pending). Uniqueness per player pair is enforced by `one_challenge_per_pair`.
- **JWT validation (`auth.py`):** verifies RS256 signature using `JWT_PUBLIC_KEY_PATH` (`/certs/jwt_public.pem`), requiring `exp`, `sub` (`1..64` printable chars), `aud` (`monster-tamers`), and `iss` (`player-service`).
- **Input & payload hardening (`app.py`):**
  - `MAX_CONTENT_LENGTH = 10_000` bytes (returns `413` JSON on oversized bodies).
  - JSON error handlers for `HTTPException` (`404`, `405`, `413`), `UpstreamServiceTimeout` (`504`), `UpstreamServiceUnavailable` (`502`), and unexpected exceptions (`500`).
  - `PUT /players/me` rejects empty names (`""`), non-printable characters, whitespace, names `> 24` chars, and non-numeric or `> 2`-digit avatars (`400`).
  - `POST /players/me/friends` validates `friend_id` as a trimmed printable string of `1..64` characters (`400`).
- **Concurrency & randomness (`app.py`, `rules.py`):**
  - Challenge resolution uses an atomic `UPDATE Challenge SET winner=? WHERE challenge_id=? AND winner IS NULL`, returning `409` if another concurrent request resolved the challenge first.
  - Challenge winner selection uses `secrets` / `secrets.SystemRandom` instead of `random`.
- **Container least privilege (`Dockerfile`, `compose.yaml`):**
  - Runs strictly as non-root `appuser` (`10001:10000`, `certs` group `10000` to read `/certs`). `/data` is pre-created and `chown`ed in the `Dockerfile`, so the `player_data` volume is writable without any root init container.

## Upstream Timeouts & Error Handling

When resolving or creating a friend challenge (`POST /players/{player_2_id}/challenge`), `social-service` queries `encounter-service` (`GET /internal/friend_team`) and `monster-service` (`GET /internal/players/{id}/monsters`) over HTTPS using `CA_PATH` verification and route-specific `X-Internal-Secret` headers, with path player IDs URL-encoded via `urllib.parse.quote(..., safe="")`.

Consistent with `gateway` (`REQUEST_TIMEOUT = 3`) and `encounter_service` (`REQUEST_TIMEOUT = 3`), all internal HTTP calls in `social_service/app.py` use `REQUEST_TIMEOUT = 3` seconds via `_get_json`:

| Upstream condition | Social Service behavior |
|---|---|
| `requests.Timeout` (> 3s) | Raises `UpstreamServiceTimeout` → returns **`504`** `{"error": "upstream_timeout", "message": "An internal service did not respond in time."}` |
| Connection/TLS error, invalid JSON, non-object JSON, or HTTP `>= 400` (except `400` on `/internal/friend_team`) | Raises `UpstreamServiceUnavailable` → returns **`502`** `{"error": "upstream_error", "message": "An internal service request failed."}` |
| HTTP `400` from `GET /internal/friend_team` (no team saved) | Treated as missing team (`"monster_ids" not in team`) → returns **`400`** `{"error": "Setup a team first."}` |

## API Contract

The machine-readable specification is in [`openapi.yaml`](./openapi.yaml) (copied to [`docs/openapi/social_service.openapi.yaml`](../docs/openapi/social_service.openapi.yaml)).

| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /health` | None | Liveness check (`{"status": "ok", "service": "social_service"}`) |
| `GET, PUT /players/me` | `Authorization: Bearer <JWT>` | Get (creating defaults on first read) or update player name and avatar |
| `GET, POST /players/me/friends` | `Authorization: Bearer <JWT>` | List mutual friends or add a friend (`201` created, `200` already exists) |
| `GET, POST /players/{player_2_id}/challenge` | `Authorization: Bearer <JWT>` | Read challenge status or create (`201`) / resolve (`200`) a challenge (`502`/`504` on upstream failure/timeout) |

## Environment Variables

| Variable | Purpose |
|---|---|
| `DATABASE_PATH` | Path to the SQLite database file (default `/data/players.db`) |
| `JWT_PUBLIC_KEY_PATH` | Path to the RS256 public key PEM (default `/certs/jwt_public.pem`) |
| `CA_PATH` | Path to the development Certificate Authority (default `/certs/ca.pem`) |
| `SOCIAL_ENCOUNTER_SECRET` | Credential sent in `X-Internal-Secret` to `encounter-service` (`GET /internal/friend_team`) |
| `SOCIAL_MONSTER_SECRET` | Read-only credential sent in `X-Internal-Secret` to `monster-service` (`GET /internal/players/{id}/monsters`) |

## Running & Testing

### Full stack (recommended)

Run the complete system from the repository root (`docker compose up --build -d --wait`); see the root [README.md](../README.md).

### Unit tests (`pytest`)

The unit suite in `test_app.py` uses temporary SQLite databases and mocked HTTP sessions (`FakeSession`):

```bash
cd social_service
pip install -r requirements-dev.txt
python -m pytest -q
```

### Component stack (`compose.social.yaml`) & Bruno tests

Starts `tls-init`, `social-service` (port `5006`), `encounter_stub` (`5003`), `monster_stub` (`5004`), and `player_stub` (`5001`). The Bruno component tests are in `tests/bruno/social/` (14 requests, environment `social-component`; run the whole folder in order on a clean database, since request 14 expects `challenge_id` 1—use `down -v` before re-running):

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.social.yaml up --build -d --wait
docker compose -f compose.social.yaml cp social-service:/certs/ca.pem tests/bruno/ca.pem

# Run with Bruno CLI (requires Node.js 22 & @usebruno/cli@4.3.0):
cd tests/bruno
bru run social --env social-component --cacert ca.pem
cd ../..

# Stop and remove volumes/certificates:
docker compose -f compose.social.yaml down -v
```

Without local Node.js, run Bruno inside a `node:22-alpine` container on the component stack's Docker network (`social-component_default`):

```bash
docker run --rm --network social-component_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run social --env social-component \
  --env-var socialUrl=https://social-service:5006 --env-var playerStubUrl=https://player-service:5001 --cacert ca.pem
```
