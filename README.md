# Monster Tamers

# Group ETHE
- Elisa Angelinelli — `e.angelinelli@studenti.unipi.it`
- Tancredi Cappello — `t.cappello@studenti.unipi.it`
- Hatem Magdy Mohamed Ahmed Elashmawy — `h.elashmawy@studenti.unipi.it`
- Elena Palandri — `e.palandri1@studenti.unipi.it`

Monster Tamers is a microservices web game built for the Advanced Software Engineering (Lab) course. Players register and log in, collect monsters, assemble a team of three, and face challenges against wild monsters where they can attack, try to capture, or escape.

---

## Architecture Diagram

![Monster Tamers architecture: the browser, the frontend container, the gateway with its rate-limit store, the four services with their stores, and tls-init](docs/architecture.png)

### Databases

Each service owns its database. Services share IDs only through their APIs, never through foreign keys across databases.

![Database contents and ownership: the tables of player-db, monster-db, encounter-db and the Social Service's SQLite file, and the IDs the services share](docs/databases.png)

Both diagrams are also in [docs/architecture.md](docs/architecture.md) as Mermaid text, with the reason for each choice.

---

## OpenAPI Specifications

Every HTTP service exposes an OpenAPI specification (originals in service folders, copies in `docs/openapi/`):

- [Gateway API](gateway/openapi.yaml) ([copy in docs/](docs/openapi/gateway.openapi.yaml))
- [Player Service API](player_service/openapi.yaml) ([copy in docs/](docs/openapi/player_service.openapi.yaml))
- [Monster Service API](monster_service/openapi.yaml) ([copy in docs/](docs/openapi/monster_service.openapi.yaml))
- [Encounter Service API](encounter_service/openapi.yaml) ([copy in docs/](docs/openapi/encounter_service.openapi.yaml))
- [Social Service API](social_service/openapi.yaml) ([copy in docs/](docs/openapi/social_service.openapi.yaml))

---

## Implementation Status

- **Player Service:** registration, login with per-account Redis brute-force lockout (5 attempts / 60s), bcrypt password hashing, RS256 JWT issuance (15-minute TTL), least-privilege PostgreSQL role (`player-db`).
- **Monster Service:** seeds the 16-monster catalogue when the database is empty (and updates image URLs on startup); lazily initializes 3 starter monsters (`Sproutpaw`, `Drifin`, `Emberbun`); serves catalogue, details, and artwork; protects player collections with JWTs and applies per-service authorization to internal collection/reward endpoints; applies rewards idempotently per `encounter_id`; stores `player_id` encrypted with Fernet and uses a keyed HMAC lookup index (`monster-db`).
- **Encounter Service:** team management (`GET`/`PUT /team`), 16 challenges, server-side encounter resolution (`attack`/`capture`/`escape`), 30s background retry for pending rewards, Fernet-encrypted snapshots at rest (`encounter-db`), per-player rate limit (`10/min` on `POST /encounters`).
- **Social Service:** profile management (`GET`/`PUT /players/me` with non-empty printable names), friendlist (`GET`/`POST /players/me/friends`), friend challenges (`GET`/`POST /players/{id}/challenge` with atomic resolution and `secrets`-based winner selection), `GET /health`, 10 KB body limit, JSON error handlers, 3-second upstream timeouts with `502`/`504` handling, and non-root SQLite storage without a root init container.
- **API Gateway:** single public HTTPS entry point (`https://localhost:5005`), Redis-backed per-IP rate limiting (`20/min` on `/account` and `/auth`, `30/min` on `/monsters` and `/collection`), JSON & path hardening, audit logging.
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

note: If any compatibility issues with WSL Ubuntu rises during execution, you can follow the guide `compatibility problem with WSL.txt`.

From the repository root, create `.env` from `.env.example`:

```powershell
Copy-Item .env.example .env
```

```bash
cp .env.example .env
```

Open `.env` and replace every `change-me` placeholder (`PLAYER_DB_ADMIN_PASSWORD`, `PLAYER_DB_PASSWORD`, `PLAYER_REDIS_PASSWORD`, `GATEWAY_REDIS_PASSWORD`, `MONSTER_DB_ADMIN_PASSWORD`, `MONSTER_DB_PASSWORD`, `ENCOUNTER_DB_ADMIN_PASSWORD`, `ENCOUNTER_DB_PASSWORD`, `SOCIAL_ENCOUNTER_SECRET`, `ENCOUNTER_MONSTER_SECRET`, `SOCIAL_MONSTER_SECRET`). Give each internal secret a different random value. Use only letters, digits, `-`, and `_` (database passwords are embedded in connection URLs).

### 2. Build and Run the Backend Stack

From the repository root:

```bash
docker compose up --build -d --wait
docker compose ps
```

All application services should report `running` or `healthy`; the one-shot `tls-init` container should exit successfully:

| Component | URL | Visibility |
|---|---|---|
| API Gateway | `https://localhost:5005` (or `https://127.0.0.1:5005`) | Public entry point |
| Player Service | `https://player-service:5001` | Internal Docker network (`gateway-player-net`) |
| Monster Service | `https://monster-service:5002` | Internal Docker network (`default`) |
| Encounter Service | `https://encounter-service:5003` | Internal Docker network (`default`) |
| Social Service | `https://social-service:5006` | Internal Docker network (`default`) |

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

# Player Service
cd player_service && pip install -r requirements-dev.txt && python -m pytest -q && cd ..

# Social Service
cd social_service && pip install -r requirements-dev.txt && python -m pytest -q && cd ..

# API Gateway (also validates all OpenAPI schemas)
cd gateway && pip install -r requirements-dev.txt && python -m pytest -q && cd ..

# Player Service (requires disposable PostgreSQL + Redis containers, see player_service/tests/conftest.py)
docker run --rm -d --name mt-test-pg -e POSTGRES_USER=test_user -e POSTGRES_PASSWORD=test_password -e POSTGRES_DB=player_test -p 127.0.0.1:5432:5432 postgres:17-alpine
docker run --rm -d --name mt-test-redis -p 127.0.0.1:56380:6379 redis:7-alpine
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
bru run encounter encounter-stub encounter-security --env encounter-component --cacert ca.pem \
  --env-var "internalSecret=$(grep '^SOCIAL_ENCOUNTER_SECRET=' ../../.env | cut -d= -f2-)"
cd ../..
docker compose -f compose.encounter.yaml down -v
```

The `--env-var` gives request `encounter/32`, which calls the internal route `/internal/friend_team`, using `SOCIAL_ENCOUNTER_SECRET` from `.env`. The secret is never written in the collection. See [tests/bruno/README.md](tests/bruno/README.md) for the Bruno app and for running inside a `node:22-alpine` container without a local Node installation.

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
docker compose -f compose.monster.yaml cp monster-service:/certs/ca.pem tests/bruno/ca.pem
python tests/bruno/monster/make_environment.py
cd tests/bruno
bru run monster -r --env monster-component --cacert ca.pem
cd ../..
docker compose -f compose.monster.yaml down -v
```

#### D. Social Service (`compose.social.yaml`)

Starts `social-service`, `encounter_stub`, `monster_stub`, and `player_stub`:

```bash
docker compose -f compose.social.yaml up --build -d --wait
docker compose -f compose.social.yaml cp social-service:/certs/ca.pem tests/bruno/ca.pem
cd tests/bruno
bru run social --env social-component --cacert ca.pem
cd ../..
docker compose -f compose.social.yaml down -v
```

### 3. Bruno Integration Tests (Full Backend via Gateway)

With the full backend stack running (`docker compose up --build -d --wait`):

```bash
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
cd tests/bruno
bru run gateway -r --env integration --cacert ca.pem
cd ../..
```

This runs account/login checks, Monster Service catalog, detail, image, and collection proxy checks, and the complete end-to-end gameplay journey (`gateway/encounter`) through `https://localhost:5005`.

### 4. Performance Tests (Locust)

`gateway/tests/locustfile.py` loads only the gateway, as the frontend does. Each simulated player mostly plays the core loop (saves a team, opens an encounter, chooses an action, reads the result and the history), and now and then reads the catalogue, the collection and the challenges, uses the friends routes, logs in again, creates an account or sends an invalid request. Every answer is checked against the game rules as well as its status code.

With the full backend stack running (`docker compose up --build -d --wait`), copy the gateway's CA so Locust can verify its certificate, then run the test from `gateway/tests`:

```bash
# From the repository root:
docker compose cp gateway:/certs/ca.pem tests/bruno/ca.pem
pip install locust==2.48.0

cd gateway/tests
mkdir -p results
# The number of users (-u) and the spawn rate (-r) are examples. When you change them,
# change the --csv prefix too.
GATEWAY_CA_CERT="$(cd ../.. && pwd)/tests/bruno/ca.pem" \
locust -f locustfile.py --headless -u 10 -r 2 -t 2m --csv results/gateway_10
```

The results are saved in `gateway/tests/results/`, in the files `gateway_10_stats.csv`, `gateway_10_stats_history.csv`, `gateway_10_failures.csv` and `gateway_10_exceptions.csv`.

To use the web page instead, run this from `gateway/tests`, open `http://localhost:8089`, set the number of users and the spawn rate, and click **Start**:

```bash
GATEWAY_CA_CERT="$(cd ../.. && pwd)/tests/bruno/ca.pem" locust -f locustfile.py
```

Without `GATEWAY_CA_CERT` the test still runs, but it does not verify the gateway's certificate.

The gateway allows 20 requests a minute per IP address on `/account` and `/auth`, and 30 on `/monsters` and `/collection`, and all simulated players share one address. By default the test spaces those routes under 85% of their limits, so the load goes to the routes without a limit. A `429` that still happens shows as its own row (`... [429 throttled]`) and does not count as a failure. A player can also open at most 10 encounters a minute, so with more users than accounts some encounters get a `429` too.

Settings, all optional:

| Environment variable | Default | Meaning |
|---|---|---|
| `GATEWAY_HOST` | `https://localhost:5005` | The gateway's address |
| `GATEWAY_CA_CERT` | none | The CA file (`ca.pem`); without it the certificate is not verified |
| `ACCOUNT_POOL_SIZE` | `10` | Accounts created at the start and shared by the simulated players |
| `RESPECT_LIMITS` | `1` | `0` sends requests at full speed and shows the `429` answers |
| `FAIL_RATIO` | `0.01` | With `--headless`, the exit code is 1 when more than this share of requests fail |
| `P95_MS` | `0` (off) | With `--headless`, the exit code is 1 when the 95th percentile of all requests is above this many milliseconds |

To check only that the gateway enforces its limit on `/monsters`, name the `RateLimitProbe` user. It sends 35 requests in a row, expects a `429` after 30, waits until the minute has passed and checks that the route answers again. A normal run never starts it.

```bash
# From gateway/tests:
GATEWAY_CA_CERT="$(cd ../.. && pwd)/tests/bruno/ca.pem" \
locust -f locustfile.py RateLimitProbe --headless -u 1 -r 1 -t 3m
```

---

## Security Analyses & CI Pipeline

### Local Security Analysis Commands

1. **Static Application Security Testing (Bandit):**

   ```bash
   pip install bandit==1.8.3 pip-audit==2.9.0
   for dir in encounter_service player_service monster_service social_service gateway tls_init encounter_stub monster_stub player_stub frontend_service; do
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
| `unit` | `pytest -q` for `encounter_service`, `monster_service`, `player_service`, `social_service`, `gateway` (with PostgreSQL 17 & Redis 7 service containers) | All unit suites pass |
| `component-encounter` | Starts `compose.encounter.yaml`, runs Bruno `encounter`, `encounter-stub`, and `encounter-security` | All requests/assertions pass |
| `component-player` | Starts `compose.player.yaml`, runs Bruno `player` and `pytest -m stack` | All Bruno assertions & TLS/least-privilege stack checks pass |
| `component-monster` | Starts `compose.monster.yaml`, generates the `monster-component` environment, runs Bruno `monster -r` | All requests/assertions pass |
| `component-social` | Starts `compose.social.yaml`, uses the committed `social-component` environment, runs Bruno `social` (14 requests) | All requests/assertions pass |
| `integration` | Validates all 5 OpenAPI files (`openapi-spec-validator`), starts root `docker-compose.yaml` + standalone HTTPS frontend, checks all containers are non-root (`uid != 0`), checks network isolation of `player-service` & container lockdown (`ReadonlyRootfs`, `CapDrop: ALL`, `no-new-privileges`), runs Python E2E flow & Bruno `gateway -r --env integration` | All security, E2E, and Bruno assertions pass |
| `security` | `bandit` (fail on medium/high) + `pip-audit` on every service folder | Zero medium/high SAST findings and zero vulnerable packages |
| `images` | `docker build --pull` + Trivy image (`CRITICAL,HIGH`, `--ignore-unfixed`) + Trivy Dockerfile config scan across all 13 Dockerfile-based images; the two inline Redis images are scanned by `images-redis` | Zero fixable critical/high CVEs and zero Dockerfile misconfigurations |
| `secrets` | Trivy repository secret scan with `trivy-secret.yaml` | Zero committed secrets |

---

## Recover, Reset & Troubleshooting

- **Reset all test databases and certificates:**
  - Full stack: `docker compose down -v` (and `docker rm -f monster-tamer-frontend` for the frontend).
  - Component stacks: `docker compose -f compose.encounter.yaml down -v`, `compose.player.yaml down -v`, `compose.monster.yaml down -v`, `compose.social.yaml down -v`.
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
- **Port already in use (`5001`, `5002`, `5003`, `5005`, `5006`, `8080`):**
  - Stop any conflicting component or full stack before starting another one sharing the same host port.

---

## Deliverables & Documents

- **Final Report (PDF):** [docs/Final Report - Monster Tamer - ETHE.pdf](docs/Final%20Report%20-%20Monster%20Tamer%20-%20ETHE.pdf)
- **Architecture & Database Design:** [docs/architecture.md](docs/architecture.md), [docs/architecture.png](docs/architecture.png), [docs/databases.png](docs/databases.png)
- **User Stories & Backlog:** [docs/User Stories & Dependencies.pdf](docs/User%20Stories%20%26%20Dependencies.pdf)
- **OpenAPI Specifications:** [docs/openapi/](docs/openapi/)
- **Bruno Collection:** [docs/bruno/monster-tamers/](docs/bruno/monster-tamers/) (Player, Encounter, Monster, Social, and full-stack gateway tests). Open the folder in Bruno with Open Collection; [tests/bruno/README.md](tests/bruno/README.md) explains the environments and the certificate. It is a copy of the collection in `tests/bruno`, which CI runs.
- **Locust Performance Script:** [docs/locust/locustfile.py](docs/locust/locustfile.py)
- **CI Workflow YAML:** [docs/ci/ci.yml](docs/ci/ci.yml)
- **Service Threat Models:** [gateway/THREAT_MODEL.md](gateway/THREAT_MODEL.md), [player_service/THREAT_MODEL.md](player_service/THREAT_MODEL.md), [monster_service/THREAT_MODEL.md](monster_service/THREAT_MODEL.md), [encounter_service/THREAT_MODEL.md](encounter_service/THREAT_MODEL.md), [social_service/THREAT_MODEL.md](social_service/THREAT_MODEL.md)

The documents we edit together:

- Final report working document (Google Doc): https://docs.google.com/document/d/10YjBH_y9rScUEVnfK8wCnw4OUDXKQEFp2CdtwUJVclc/edit
- User stories and backlog (Google Sheet): https://docs.google.com/spreadsheets/d/1n1LCP2W7xMwLvVTNbPtSIBRUSwD_GZDaspnIldx8m-4/edit?usp=sharing
- Presentation (Google Slides): https://docs.google.com/presentation/d/1hwFVqbLTSIAy_W3j63UvVDcWr2Wxn_53_uNvN8ClWSE/edit

---

## Services

| Folder | What it is | Owner |
|---|---|---|
| `gateway/` | API Gateway, the only public entry point | Elisa |
| `player_service/` | Player Service: accounts, login, RS256 JWT issuance | Elisa |
| `monster_service/` | Monster Service: catalogue, players' monsters, rewards | Elena |
| `encounter_service/` | Encounter Service: team, challenges, encounters, history | Hatem |
| `social_service/` | Social Service: profile, friends, friend challenges | Tancredi |
| `frontend_service/` | Standalone HTTPS web frontend (Godot web export) | Tancredi |

Shared parts:

| Folder | What it is |
|---|---|
| `tls_init/` | Generates the development CA, TLS certificates, JWT keys, and Fernet data keys at `docker compose up` |
| `encounter_stub/`, `monster_stub/`, `player_stub/` | Stand-ins for the Encounter, Monster, and Player services in component tests |
| `tests/bruno/` | Shared Bruno collection for `encounter`, `encounter-stub`, `encounter-security`, `player`, `monster`, `social`, and gateway tests |
| `tests/bruno/monster/` | Bruno component tests for `monster_service` in the shared collection |
