# Monster Service

The `monster_service` microservice manages the global catalogue of 16 monsters (US-10, US-11), lazily initializes each player's 3 starter monsters (US-06), serves the player's collection (US-09) and monster artwork, and applies idempotent post-encounter rewards from the Encounter Service (US-12, US-13).

For the system-wide architecture and database overview, see [docs/architecture.md](../docs/architecture.md) and [THREAT_MODEL.md](./THREAT_MODEL.md).

## Architecture & Directory Structure

```mermaid
flowchart LR
    GW["API Gateway / Client"]
    PS["Player Service<br/>(RS256 JWT issuer)"]
    ES["Encounter Service"]
    MS["Monster Service<br/>Flask + Gunicorn :5002 (HTTPS)"]
    MDB[("monster-db<br/>PostgreSQL 17 (TLS)")]

    GW -- "HTTPS + Bearer JWT<br/>/monsters, /assets, /collection" --> MS
    PS -. "RS256 public key (/certs/jwt_public.pem)" .-> MS
    ES -- "HTTPS + X-Internal-Secret<br/>/internal/players/{id}/monsters, /internal/rewards" --> MS
    MS -- "TLS verify-full" --> MDB
```

```text
monster_service/
├── app/
│   ├── __init__.py              # Flask app factory, DB init, catalog seeding, audit hook
│   ├── audit.py                 # Structured single-line JSON audit logger
│   ├── auth.py                  # RS256 JWT (require_jwt) & X-Internal-Secret guards
│   ├── initial_monsters.py      # 16-monster catalog seed & 3 starter IDs (1, 5, 9)
│   ├── models.py                # SQLAlchemy models, HMAC lookup, Fernet encryption
│   ├── routes/
│   │   └── monsters.py          # Public, player, and /internal endpoints
│   └── static/assets/monsters/  # Monster artwork (.jpeg)
├── db/                          # PostgreSQL 17.11-alpine TLS image & least-privilege role
├── tests/
│   └── test_monsters.py         # Unit/API pytest suite (SQLite in-memory)
├── compose.yaml                 # Service fragment included by root docker-compose.yaml & compose.monster.yaml
├── docker-compose.yaml          # Legacy standalone Compose file (prefer root compose.monster.yaml)
├── Dockerfile                   # Non-root Gunicorn HTTPS image
├── entrypoint.sh                # Gunicorn startup with TLS cert/key selection
├── openapi.yaml                 # OpenAPI 3.0.3 specification
├── pytest.ini
├── requirements.txt             # Pinned runtime dependencies
├── requirements-dev.txt         # Pinned test dependencies
└── THREAT_MODEL.md              # Service STRIDE threat model
```

The Monster Service component tests are in the shared Bruno collection at `tests/bruno/monster/`.

## Data Model & Security

- **`monster_catalog`:** 16 species seeded idempotently on startup (`id` 1–16, `name`, `element` in `{Fire, Water, Dark, Grass}`, base `power` = ATK, base `hp`, `image_url`).
- **`player_monsters`:** owned monsters (`id` exposed as `ownership_id`, `monster_id`, current `atk`/`hp`, `acquired_at`, unique `(player_id, monster_id)`).
  - **At-rest protection:** `player_id` stores a keyed HMAC-SHA256 lookup index (`h1_...`) for querying, while `secret_notes` stores the Fernet-encrypted `player_id` using the key at `DATA_KEY_PATH` (`/certs/data.key` in Compose).
- **`applied_rewards`:** primary key `encounter_id` ensures every reward request is idempotent across retries.
- **Starter monsters (US-06):** lazily created on the first `GET /collection` or `GET /internal/players/{player_id}/monsters` call:

| Catalogue ID | Name | Element | Base Power (ATK) | Base HP |
|---:|---|---|---:|---:|
| 1 | Sproutpaw | Grass | 2 | 2 |
| 5 | Drifin | Water | 2 | 3 |
| 9 | Emberbun | Fire | 3 | 2 |

## API Contract

The machine-readable specification is in [`openapi.yaml`](./openapi.yaml) (also copied to [`docs/openapi/monster_service.openapi.yaml`](../docs/openapi/monster_service.openapi.yaml)).

| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /health` | None | Liveness check (`{"status": "ok", "service": "monster_service"}`) |
| `GET /monsters` | None | Full catalogue of 16 monsters ordered by ID |
| `GET /monsters/{monster_id}` | None | Details of species `1..16` (`404` otherwise) |
| `GET /assets/monsters/{filename}` | None | Monster artwork (`image/jpeg`) |
| `GET /collection` | `Authorization: Bearer <JWT>` | Player's owned monsters (triggers lazy init of the 3 starters) |
| `GET /internal/players/{player_id}/monsters` | `X-Internal-Secret` | Internal collection endpoint called by Encounter Service (C9) |
| `POST /internal/rewards` | `X-Internal-Secret` | Applies capture (`201`) or capped stats (`+3` max over base, `200`) reward idempotently (C10) |

- **JWT requirements:** RS256 signature verified with `JWT_PUBLIC_KEY_PATH` (`/certs/jwt_public.pem`), requiring `exp`, `iss` (`player-service`), `sub` (non-empty `<= 64` chars), and `aud` (`monster-tamers`).
- **Input & payload limits:** max request body `10,000` bytes (`413`), rejects `NaN`/`Infinity` JSON constants and control characters (`400`), standardized `{"error": "...", "message": "..."}` JSON errors.

## Environment Variables

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL URI (`sslmode=verify-full&sslrootcert=/certs/ca.pem`) |
| `DATABASE_SSL_ROOT_CERT` | Fallback CA cert path if omitted from `DATABASE_URL` (default `/certs/ca.pem`) |
| `DATA_KEY_PATH` | Path to persistent Fernet key (default `/run/secrets/data_key`, set to `/certs/data.key` in Compose) |
| `JWT_PUBLIC_KEY_PATH` | Path to RS256 public key PEM (default `/certs/jwt_public.pem`) |
| `JWT_PUBLIC_KEY` | Inline RS256 public key PEM (fallback; escaped `\n` expanded) |
| `ENCOUNTER_MONSTER_SECRET` | Encounter Service credential for collection reads and reward grants (mandatory at startup) |
| `SOCIAL_MONSTER_SECRET` | Social Service credential for collection reads only (mandatory at startup) |

## Running & Testing

### Full stack (recommended)

Run the complete system from the repository root (`docker compose up --build -d --wait`); see the root [README.md](../README.md).

### Component stack (`compose.monster.yaml`)

Starts `tls-init`, `monster-db` (PostgreSQL 17 with TLS), `monster-service` on `https://127.0.0.1:5002`, and `player-service` stub on `https://127.0.0.1:5001` (used only by tests to sign RS256 tokens via `POST /__tokens`):

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.monster.yaml up --build -d --wait
docker compose -f compose.monster.yaml cp monster-service:/certs/ca.pem tests/bruno/ca.pem
curl --cacert tests/bruno/ca.pem https://localhost:5002/health
```

### Unit tests (`pytest`)

Unit tests use in-memory SQLite and ephemeral RS256 keys (no Docker or PostgreSQL needed):

```bash
cd monster_service
pip install -r requirements-dev.txt
python -m pytest -q
```

### Bruno component tests

With `compose.monster.yaml` running and `ca.pem` copied:

```bash
# From the repository root:
python tests/bruno/monster/make_environment.py
cd tests/bruno
bru run monster -r --env monster-component --cacert ca.pem
```

To stop the component stack and clean its volumes/certificates:

```bash
docker compose -f compose.monster.yaml down -v
```
