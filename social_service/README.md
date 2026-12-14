# Social Service

The `social_service` microservice manages the customization of the player, friend management and the ability to challenge friends.
For the system-wide architecture and database overview, see [docs/architecture.md](../docs/architecture.md) and [THREAT_MODEL.md](./THREAT_MODEL.md).

## Architecture & Directory Structure

```mermaid
flowchart LR
    GW["API Gateway<br/>(only caller, gateway-social-net)"]
    SS["Social Service<br/>Flask + Gunicorn :5001 (HTTPS)<br/>RS256 JWT issuer"]
    TLS["tls-init<br/>certificates + JWT key pair"]
    MS["Monster / Encounter Services"]

    GW -- "HTTPS<br/>GET /players/me, ..." --> SS
    SS -- "TLS<br/>GET /collection, GET /friend_team" --> MS
    TLS -. "TLS key, CA, JWT private key" .-> SS
    TLS -. "RS256 public key (/certs/jwt_public.pem)" .-> MS
```

```text
social_service/
├── app.py                       # Flask app
├── auth.py                      # JWT validation logic
├── rules.py                     # Challenge resolution logic
├── player_db.py                 # Database management
├── test_app.py                  # Pytest unit tests
├── compose.yaml                 # Service fragment included by the root docker-compose.yaml and compose.social.yaml
├── Dockerfile                   # Non-root Gunicorn HTTPS image
├── openapi.yaml                 # OpenAPI 3.1.0 specification
├── requirements.txt             # Pinned runtime dependencies
├── requirements-dev.txt         # Pinned test dependencies
└── THREAT_MODEL.md              # Service STRIDE threat model
```

## Data Model & Security

- **`players`:** `id` (UUID string, also the `sub` of the token), `name` (1 to 24 printable characters, no spaces, case-sensitive, unique), `avatar` (a string identifier of the avatar).
- **`friendships`:** `player_1` and `player_2` (foreign keys to the players), ordered alphabetically to avoid double inserts.
- **`challanges`:** `player_1` and `player_2` (foreign keys to the players), again ordered alphabetically to avoid double inserts, a `challenge_id`, and an identifier of the player that first opened the challenge in `host`. A `winner` to identify who won that challenge.

## API Contract

The machine-readable specification is in [`openapi.yaml`](./openapi.yaml).

| Method & Path | Auth | Purpose |
|---|---|---|
| `GET, PUT /players/me` | JWT | Get or update player info |
| `GET, POST /players/me/friends` | JWT | Get your current friendlist or add a new friend. |
| `GET, POST /players/{id}/challenge` | JWT | Get the status of a challenge or send a new challenge to a friend. |

- **Callers:** only the API gateway reaches the service.
- **Callees:** the Monster and Encounter services are called to get the players' teams for challenges resolution.

## Environment Variables

| Variable | Purpose |
|---|---|
| `JWT_PUBLIC_KEY_PATH` | Path to the RS256 public key PEM (default `/certs/jwt_public.pem`) |
| `CA_PATH` | Path to the certificate authority (default `/certs/ca.pem`) |
| `SOCIAL_ENCOUNTER_SECRET` | Social Service's credential for the Encounter Service's internal team route. |
| `SOCIAL_MONSTER_SECRET` | Social Service's read-only credential for the Monster Service's internal collection route. |

## Running & Testing

### Full stack (recommended)

Run the complete system from the repository root (`docker compose up --build -d --wait`); see the root [README.md](../README.md).

### Component stack (`compose.social.yaml`)

Starts `tls-init`, `db-init` and `social-service` on `https://127.0.0.1:5006`:

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.social.yaml up --build -d --wait
docker compose -f compose.social.yaml cp social-service:/certs/ca.pem social_service/ca.pem
```

### Unit tests (`pytest`)

The tests in `tests/unit` use SQLite in a temporary folder. They can be ran using pytest as follows:

```bash
cd social_service
pip install -r requirements-dev.txt
python -m pytest
```

### Bruno component tests

The Bruno collection for this service is the folder `social` of the project collection in `tests/bruno` (26 requests, environment `social-component`). The run order is the file number: later requests use variables set by earlier ones (`PlayerIDA`, ...), so run the whole folder.

Start the component stack and copy the development CA that Bruno has to trust (the file is not committed, and `down -v` makes a new one, so copy it again then):

```bash
# From the repository root:
cp .env.example .env   # once, then replace change-me values
docker compose -f compose.social.yaml up --build -d --wait
docker compose -f compose.social.yaml cp social-service:/certs/ca.pem tests/bruno/ca.pem
```

**In the Bruno app:** open `tests/bruno` as a collection, turn on Preferences > General > "Use custom CA Certificate" and choose `tests/bruno/ca.pem`, select the environment `social-component` and run the folder `social` with the Runner.

**From the terminal** (optional, needs Node: `npm install -g @usebruno/cli@4.3.0`):

```bash
cd tests/bruno
bru run social --env social-component --cacert ca.pem
```

Without Node, the same run in a container on the stack's network (check the network name with `docker network ls`; it ends with `_default`):

```bash
docker run --rm --network social-component_default -v "$PWD/tests/bruno:/bruno" -w /bruno \
  node:22-alpine npx -y @usebruno/cli@4.3.0 run social --env social-component \
  --env-var socialUrl=https://social-service:5006 --cacert ca.pem
```

To stop the component stack and clean its volumes/certificates:

```bash
docker compose -f compose.social.yaml down -v
```
