# Monster Tamers

# Group ETHE
- Elisa Angelinelli — `e.angelinelli@studenti.unipi.it`
- Tancredi Cappello — `t.cappello@studenti.unipi.it`
- Hatem Magdy Mohamed Ahmed Elashmawy — `h.elashmawy@studenti.unipi.it`
- Elena Palandri — `e.palandri1@studenti.unipi.it`

Monster Tamers is a microservices web game built for the Advanced Software Engineering (Lab) course. Players register and log in, collect monsters, assemble a team of three, and face challenges against wild monsters where they can attack, try to capture, or escape.

---

## Architecture Diagram

<!-- Keep this diagram the same as the one in docs/architecture.md, and docs/architecture.png (slide 10) showing the same content. -->
```mermaid
flowchart LR
    B(["Player's browser"])

    subgraph FEP["Frontend"]
        FE["Frontend · Python, Flask<br/>serves the game (Godot web export)<br/>outside the backend network<br/>self-signed certificate made at start"]
    end

    subgraph BE["Backend"]
        TI["tls-init · one-shot container<br/>certificates and keys<br/>for every backend container"]
        GW["API Gateway · Python, Flask<br/>only public entry point<br/>rate limits · audit log"]
        RL[("rate-limit-store<br/>Redis, internal network")]

        subgraph SV["Services"]
            PS["Player Service<br/>accounts · login<br/>signs the JWT"]
            MS["Monster Service<br/>catalogue · collections<br/>rewards"]
            ES["Encounter Service<br/>team · challenges<br/>encounters · history"]
        end

        subgraph DB["Databases (PostgreSQL)"]
            PDB[("player-db")]
            MDB[("monster-db")]
            EDB[("encounter-db")]
        end
    end

    B -- "HTTPS 127.0.0.1:8080<br/>loads the game" --> FE
    B -- "HTTPS 127.0.0.1:5005<br/>REST/JSON + JWT" --> GW
    GW --- RL
    GW -- HTTPS --> PS
    GW -- HTTPS --> MS
    GW -- HTTPS --> ES
    ES -- "HTTPS /internal<br/>owned monsters · rewards" --> MS
    PS -- TLS --> PDB
    MS -- TLS --> MDB
    ES -- TLS --> EDB
    TI -.-> GW
```

The diagram image is available at [docs/architecture.png](docs/architecture.png), the database ownership diagram at [docs/databases.png](docs/databases.png), and the full design rationale in [docs/architecture.md](docs/architecture.md).

---

## OpenAPI Specifications

Every HTTP service exposes an OpenAPI specification (originals in service folders, copies in `docs/openapi/`):

- [Gateway API](gateway/openapi.yaml) ([copy in docs/](docs/openapi/gateway.openapi.yaml))
- [Player Service API](player_service/openapi.yaml) ([copy in docs/](docs/openapi/player_service.openapi.yaml))
- [Monster Service API](monster_service/openapi.yaml) ([copy in docs/](docs/openapi/monster_service.openapi.yaml))
- [Encounter Service API](encounter_service/openapi.yaml) ([copy in docs/](docs/openapi/encounter_service.openapi.yaml))

---

## Implementation Status

- **Player Service:** registration, login with per-account Redis brute-force lockout (5 attempts / 60s), bcrypt password hashing, RS256 JWT issuance (15-minute TTL), least-privilege PostgreSQL role (`player-db`).
- **Monster Service:** 16-monster catalogue seeded on startup, lazy initialization of 3 starter monsters (`Sproutpaw`, `Drifin`, `Emberbun`), artwork serving, HMAC-indexed + Fernet-encrypted `player_id` at rest, idempotent `/internal/rewards` (`monster-db`).
- **Encounter Service:** team management (`GET`/`PUT /team`), 16 challenges, server-side encounter resolution (`attack`/`capture`/`escape`), 30s background retry for pending rewards, Fernet-encrypted snapshots at rest (`encounter-db`), per-player rate limit (`10/min` on `POST /encounters`).
- **API Gateway:** single public HTTPS entry point (`https://localhost:5005`), Redis-backed per-IP rate limiting (`20/min` on `/account` and `/login`, `30/min` on `/monsters` and `/collection`), JSON & path hardening, audit logging.
- **Standalone Frontend:** non-root Flask container serving the Godot web export over HTTPS outside the backend Compose network, communicating exclusively with the Gateway.
- **Security & Testing:** `tls-init` CA/certificates/keys, TLS-enforced PostgreSQL (`sslmode=verify-full`), non-root containers (`read_only` + `cap_drop: ALL` on gateway & player-service), `pytest` suites, Bruno component & integration suites, Locust load test, and GitHub Actions CI.

---

## Get Started

### Prerequisites

- **Docker Desktop / Docker Engine** with **Docker Compose v2** (no local Python or Node.js installation is required to run the containerized stack).
- **Python 3.12** (to run `pytest` unit/stack tests, `locust`, `bandit`, or `pip-audit` locally; dependencies are pinned in each service's `requirements.txt` and `requirements-dev.txt`).
- **Bruno `4.3`** desktop app or **`@usebruno/cli@4.3.0`** (requires **Node.js 22**) to run Bruno API collections locally.
- Optional security scanners: **`trivy`** (`v0.76.1` in CI) and **`docker scout`**.

### Initial Data & Certificates

- **Secrets:** No secrets or private keys are committed. You create `.env` from `.env.example` before starting the backend.
- **Backend TLS & Keys:** At every `docker compose up`, the one-shot `tls-init` container generates any missing development CA (`ca.pem`), per-service/per-DB TLS certificates, the RS256 JWT key pair (`jwt_private.pem` only in `player-service`), and the Fernet `data.key` files (`monster-service`, `encounter-service`). Existing certificates and keys are preserved across restarts until `docker compose down -v`.
- **Frontend TLS:** The standalone frontend container generates its own self-signed certificate inside the container on first startup.
- **Initial Game Data:** `monster_service` automatically seeds the 16-monster catalogue on first startup; `encounter_service` automatically populates the 16 challenges from `GET /monsters`.

### Quick Start Shortcut (Development Only)

> **Disclaimer:** This shortcut does not respect production security principles. For local development convenience, it automatically generates `.env` secrets, starts the backend stack, and builds and runs the standalone frontend container.

From the repository root:

```powershell
# Windows (PowerShell)
.\start-dev.ps1
```

```bash
# Linux / macOS
chmod +x start-dev.sh
./start-dev.sh
```

To stop (add `-ResetVolumes` / `--reset` to also delete persisted DB volumes and certificates):

```powershell
.\start-dev.ps1 -Stop
```

```bash
./start-dev.sh --stop
```

### 1. Configure Environment Secrets (Manual Setup)

From the repository root, create `.env` from `.env.example`:

```powershell
Copy-Item .env.example .env
```

```bash
cp .env.example .env
```

Open `.env` and replace every `change-me` placeholder (`PLAYER_DB_ADMIN_PASSWORD`, `PLAYER_DB_PASSWORD`, `PLAYER_REDIS_PASSWORD`, `MONSTER_DB_ADMIN_PASSWORD`, `MONSTER_DB_PASSWORD`, `ENCOUNTER_DB_ADMIN_PASSWORD`, `ENCOUNTER_DB_PASSWORD`, `INTERNAL_SERVICE_SECRET`). Use only letters, digits, `-`, and `_` (database passwords are embedded in connection URLs).

### 2. Build and Run the Backend Stack

From the repository root:

```bash
docker compose up --build -d --wait
docker compose ps
```

All services should report `running` or `healthy`:

| Component | URL | Visibility |
|---|---|---|
| API Gateway | `https://localhost:5005` (or `https://127.0.0.1:5005`) | Public entry point |
| Player Service | `https://player-service:5001` | Internal Docker network (`gateway-player-net`) |
| Monster Service | `https://monster-service:5002` | Internal Docker network (`default`) |
| Encounter Service | `https://encounter-service:5003` | Internal Docker network (`default`) |

Verify the gateway health check using the generated CA certificate:

```bash
docker compose cp gateway:/certs/ca.pem /tmp/mt_ca.pem
curl --cacert /tmp/mt_ca.pem https://localhost:5005/health
```

To stop the backend while keeping database volumes and certificates:

```bash
docker compose down
```

To stop and delete all persisted volumes and certificates:

```bash
docker compose down -v
```

### 3. Build and Run the Standalone Frontend Container

The frontend runs as a separate, non-root container outside the backend Compose network and communicates exclusively with the API Gateway (`https://127.0.0.1:5005` / `https://localhost:5005`):

```bash
docker build -t monster-tamer-frontend ./frontend_service
docker run -d --name monster-tamer-frontend -p 127.0.0.1:8080:8080 monster-tamer-frontend
```

Verify the frontend is serving over HTTPS:

```bash
curl -sk https://localhost:8080/health
```

In your browser:
1. Open `https://127.0.0.1:5005/health` first and accept the local development CA certificate warning.
2. Open `https://localhost:8080` and accept the frontend's self-signed certificate warning.

To stop and remove the frontend container:

```bash
docker rm -f monster-tamer-frontend
```

---

## Testing Instructions

### 1. Python Unit & Stack Tests (`pytest`)

Each service has its own `requirements-dev.txt` with pinned versions. From the repository root:

```bash
# Encounter Service
cd encounter_service && pip install -r requirements-dev.txt && python -m pytest -q && cd ..

# Monster Service
cd monster_service && pip install -r requirements-dev.txt && python -m pytest -q && cd ..

# API Gateway (also validates all OpenAPI schemas)
cd gateway && pip install -r requirements-dev.txt && python -m pytest -q && cd ..

# Player Service (requires disposable PostgreSQL + Redis containers, see player_service/tests/conftest.py)
docker run --rm -d --name mt-test-pg -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_password -e POSTGRES_DB=player_test -p 127.0.0.1:5432:5432 postgres:17-alpine
docker run --rm -d --name mt-test-redis -p 127.0.0.1:56379:6379 redis:7-alpine
cd player_service && pip install -r requirements-dev.txt
TEST_DATABASE_URL="postgresql+psycopg2://test_user:test_password@127.0.0.1:5432/player_test" python -m pytest -q
cd ..
docker rm -f mt-test-pg mt-test-redis
```

To also run the Player Service `stack` tests (real TLS PostgreSQL + Redis + service certificate):

```bash
docker compose -f compose.player.yaml up --build -d --wait
docker compose -f compose.player.yaml cp player-service:/certs/ca.pem tests/bruno/ca.pem
cd player_service
set -a; . ../.env; set +a
PLAYER_STACK_CA="$PWD/../tests/bruno/ca.pem" python -m pytest -m stack -q
cd ..
docker compose -f compose.player.yaml down -v
```

### 2. Bruno Component Tests (Isolated Microservices)

Every service uses HTTPS signed by `tls-init`'s local CA (`ca.pem` is never committed; copy it after starting each stack).

In the **Bruno Desktop App**: open the collection folder, enable **Preferences > General > Use custom CA Certificate**, select the copied `ca.pem`, choose the appropriate environment, and run the folders in the Runner. From the terminal (`npm install -g @usebruno/cli@4.3.0`):

#### A. Encounter Service (`compose.encounter.yaml`)

Starts `encounter-service`, `encounter-db`, `monster_stub`, and `player_stub`:

```bash
docker compose -f compose.encounter.yaml up --build -d --wait
docker compose -f compose.encounter.yaml cp encounter-service:/certs/ca.pem tests/bruno/ca.pem
cd tests/bruno
bru run encounter encounter-stub encounter-security --env encounter-component --cacert ca.pem
cd ../..
docker compose -f compose.encounter.yaml down -v
```

See [tests/bruno/README.md](tests/bruno/README.md) for running inside a `node:22-alpine` container without a local Node installation.

#### B. Player Service (`compose.player.yaml`)

Starts `player-service`, `player-db`, and `player-redis`:

```bash
docker compose -f compose.player.yaml up --build -d --wait
docker compose -f compose.player.yaml cp player-service:/certs/ca.pem tests/bruno/ca.pem
cd tests/bruno
bru run player -r --cacert ca.pem
cd ../..
docker compose -f compose.player.yaml down -v
```

*(Note: `-r` is required because each request in `player/` is inside its own subfolder.)*

#### C. Monster Service (`compose.monster.yaml`)

Starts `monster-service`, `monster-db`, and `player_stub` (to mint valid/expired test JWTs):

```bash
docker compose -f compose.monster.yaml up --build -d --wait
docker compose -f compose.monster.yaml cp monster-service:/certs/ca.pem monster_service/tests/bruno/ca.pem
python monster_service/tests/bruno/make_environment.py
cd monster_service/tests/bruno
bru run --env local-component --cacert ca.pem
cd ../../..
docker compose -f compose.monster.yaml down -v
```

### 3. Bruno Integration Tests (Full Backend via Gateway)

With the full backend stack running (`docker compose up --build -d --wait`):

```bash
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
cd tests/bruno
bru run gateway -r --env integration --cacert ca.pem
cd ../..
```

This runs account/login checks and the complete end-to-end gameplay journey (`gateway/encounter`) through `https://localhost:5005`.

### 4. Performance Tests (Locust)

With the full backend stack running (`docker compose up --build -d --wait`):

```bash
pip install locust
locust -f gateway/tests/locustfile.py --host https://localhost:5005
```

Open `http://localhost:8089` in your browser, set the number of users and spawn rate, and click **Start** (or run headless, e.g. `locust -f gateway/tests/locustfile.py --host https://localhost:5005 --headless -u 10 -r 2 -t 30s`).

> **Note on Rate Limits & Kept Test Behavior:** `locustfile.py` is intentionally kept unmodified against the Gateway's per-IP rate limits (`20/min` on `/account` and `/login`; `30/min` on `/monsters` and `/collection`). When running Locust from a single host (`127.0.0.1`) at higher user counts or spawn rates, hitting those thresholds produces `429 Too Many Requests` responses—and cascading `401 Unauthorized` errors on `/collection`, `/team`, and `/challenges` if `on_start()` fails to retrieve a JWT. This behavior is expected and validates that anti-brute-force and anti-abuse protections work as designed; use a low concurrency/spawn rate when measuring baseline latency under the thresholds.

---

## Security Analyses & CI Pipeline

### Local Security Analysis Commands

1. **Static Application Security Testing (Bandit):**

   ```bash
   pip install bandit==1.8.3 pip-audit==2.9.0
   for dir in encounter_service player_service monster_service gateway tls_init monster_stub player_stub frontend_service; do
     bandit -r "$dir" -x "$dir/tests,$dir/.venv" --severity-level medium
   done
   ```

   Expected outcome: `0` medium or high findings across all folders.

2. **Dependency Vulnerability Scan (`pip-audit`):**

   ```bash
   for req in */requirements*.txt; do
     pip-audit -r "$req"
   done
   ```

   Expected outcome: no known vulnerabilities in any pinned dependency.

3. **Container Image & Dockerfile / Secret Scans (Trivy / Docker Scout):**

   ```bash
   # Build an image and scan for fixable CRITICAL/HIGH CVEs and Dockerfile misconfigurations
   docker build --pull -t monster-tamers-gateway ./gateway
   trivy image --severity CRITICAL,HIGH --ignore-unfixed --exit-code 1 monster-tamers-gateway
   trivy config --severity CRITICAL,HIGH --exit-code 1 ./gateway

   # Secret scan on the repository (ignores synthetic forged/expired test JWTs under tests/)
   trivy fs --scanners secret --secret-config trivy-secret.yaml --exit-code 1 .

   # Optional Docker Scout overview
   docker scout quickview monster-tamers-gateway
   ```

   Expected outcome: `0` fixable `CRITICAL`/`HIGH` image vulnerabilities, `0` `CRITICAL`/`HIGH` Dockerfile misconfigurations, and `0` leaked secrets.

### GitHub Actions CI Workflows

The pipeline in [.github/workflows/ci.yml](.github/workflows/ci.yml) (copied to [docs/ci/ci.yml](docs/ci/ci.yml)) runs on every `push` and `pull_request`:

| Job | What it runs | Expected outcome |
|---|---|---|
| `unit` | `pytest -q` for `encounter_service`, `monster_service`, `player_service`, `gateway` (with PostgreSQL 17 & Redis 7 service containers) | All unit suites pass |
| `component-encounter` | Starts `compose.encounter.yaml`, runs Bruno `encounter`, `encounter-stub`, `encounter-security` | All requests/assertions pass |
| `component-player` | Starts `compose.player.yaml`, runs Bruno `player` and `pytest -m stack` | All Bruno assertions & TLS/least-privilege stack checks pass |
| `component-monster` | Starts `compose.monster.yaml`, generates env via `make_environment.py`, runs Bruno `Monsters` & `Security` | All requests/assertions pass |
| `integration` | Validates all 4 OpenAPI files (`openapi-spec-validator`), starts root `docker-compose.yaml` + standalone HTTPS frontend, checks all containers are non-root (`uid != 0`), checks network isolation of `player-service` & container lockdown (`ReadonlyRootfs`, `CapDrop: ALL`, `no-new-privileges`), runs Python E2E flow & Bruno `gateway -r --env integration` | All security, E2E, and Bruno assertions pass |
| `security` | `bandit` (fail on medium/high) + `pip-audit` on every service folder | Zero medium/high SAST findings and zero vulnerable packages |
| `images` | `docker build --pull` + Trivy image (`CRITICAL,HIGH`, `--ignore-unfixed`) + Trivy Dockerfile config scan across all 11 images | Zero fixable critical/high CVEs and zero Dockerfile misconfigurations |
| `secrets` | Trivy repository secret scan with `trivy-secret.yaml` | Zero committed secrets |

---

## Recover, Reset & Troubleshooting

- **Reset all test databases and certificates:**
  - Full stack: `docker compose down -v` (and `docker rm -f monster-tamer-frontend` for the frontend).
  - Component stacks: `docker compose -f compose.encounter.yaml down -v`, `compose.player.yaml down -v`, `compose.monster.yaml down -v`.
  - After any `down -v`, `tls-init` creates a new CA and new `data.key` values, so you must re-copy `ca.pem` for Bruno/curl and re-accept the certificate in the browser.
- **Database authentication error or missing Compose variable (e.g. `PLAYER_REDIS_PASSWORD`) after pulling updates:**
  - `.env` is intentionally ignored by Git (`.gitignore`) so real secrets are never pushed to GitHub. If new keys are added to `.env.example`, add them to your local `.env` as well.
  - PostgreSQL initializes `*_app` passwords only when the database volume is first created. If you edit `.env`, run `docker compose down -v` so volumes are recreated with the updated passwords.
- **Browser shows TLS/CORS error when loading the frontend:**
  - Visit `https://127.0.0.1:5005/health` first and accept the Gateway certificate warning, then reload `https://localhost:8080` and click **Retry** on the certificate banner.
- **Bruno fails with `SELF_SIGNED_CERT_IN_CHAIN` / `unable to verify the first certificate`:**
  - Re-copy `ca.pem` from the currently running stack (`docker compose cp ...`) and pass `--cacert ca.pem` in CLI or select it in Bruno Desktop **Preferences > General > Use custom CA Certificate**.
- **Bruno `gateway/account` or `player/account` returns `409` on a second run:**
  - Those two static tests create `test_Bruno_0` expecting `201` on a clean DB; run `docker compose down -v` (or `compose.player.yaml down -v`) before re-running them.
- **Port already in use (`5001`, `5002`, `5003`, `5005`, `8080`):**
  - Stop any conflicting component or full stack before starting another one sharing the same host port.

---

## Deliverables & Documents

- **Architecture & Database Design:** [docs/architecture.md](docs/architecture.md), [docs/architecture.png](docs/architecture.png), [docs/databases.png](docs/databases.png)
- **User Stories & Backlog:** [docs/User Stories & Dependencies.pdf](docs/User%20Stories%20%26%20Dependencies.pdf)
- **OpenAPI Specifications:** [docs/openapi/](docs/openapi/)
- **Bruno JSON Exports:** [docs/bruno/](docs/bruno/)
- **Locust Performance Script:** [docs/locust/locustfile.py](docs/locust/locustfile.py)
- **CI Workflow YAML:** [docs/ci/ci.yml](docs/ci/ci.yml)
- **Service Threat Models:** [gateway/THREAT_MODEL.md](gateway/THREAT_MODEL.md), [player_service/THREAT_MODEL.md](player_service/THREAT_MODEL.md), [monster_service/THREAT_MODEL.md](monster_service/THREAT_MODEL.md), [encounter_service/THREAT_MODEL.md](encounter_service/THREAT_MODEL.md)

---

## Services

| Folder | What it is | Owner |
|---|---|---|
| `gateway/` | API Gateway, the only public entry point | Elisa |
| `player_service/` | Player Service: accounts, login, RS256 JWT issuance | Elisa |
| `monster_service/` | Monster Service: catalogue, players' monsters, rewards | Elena |
| `encounter_service/` | Encounter Service: team, challenges, encounters, history | Hatem |
| `frontend_service/` | Standalone HTTPS web frontend (Godot web export) | Tancredi |

Shared parts:

| Folder | What it is |
|---|---|
| `tls_init/` | Generates the development CA, TLS certificates, JWT keys, and Fernet data keys at `docker compose up` |
| `monster_stub/`, `player_stub/` | Stand-ins for the Monster and Player services in component tests |
| `tests/bruno/` | Bruno collections for `encounter`, `encounter-stub`, `encounter-security`, `player`, and `gateway` (`gateway/encounter`) |
| `monster_service/tests/bruno/` | Bruno component collection for `monster_service` |
