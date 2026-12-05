# Threat model: Player Service (Monster Tamers)

**Scope.** Reviewed: `app.py`, `audit.py`, `db/`, `compose.yaml` (the root `docker-compose.yaml` only includes the compose files of the services), `Dockerfile`, the tests in `tests/`, the Bruno requests in `../tests/bruno/player`, `../compose.player.yaml` and the CI pipeline `.github/workflows/ci.yml`. Not reviewed: `tls-init`, `.env` and the code of the other services. Where a row says "none found", no test or CI job in the reviewed files covers it.

**Stack tests.** The tests marked `stack` need the real `player-db` (TLS, `pg_hba.conf`, the logins made by `db/01-app-user.sh`), the real `player-redis` and the running service. `../compose.player.yaml` builds them from this folder and publishes the database and Redis on `127.0.0.1` for these tests only; the CI job `component-player` runs them with `pytest -m stack`. A plain `pytest` skips them.

## 1. Data flow diagram

```mermaid
flowchart LR
    gw(["API gateway, calls for the clients<br/>only caller, on gateway-player-net"])

    subgraph TB2["TB2: Compose networks"]
        subgraph TB1["TB1: Player Service container"]
            svc["player-service :5001<br/>gunicorn + Flask, user appuser"]
        end
        db[("player-db<br/>PostgreSQL player_db<br/>only on player-db-net")]
        rd[("player-redis<br/>login counters, password required<br/>internal network player-redis-net")]
    end

    subgraph TB3["TB3: secrets and storage managed by the host"]
        sc[("player-service-certs<br/>JWT private key, TLS key, CA")]
        dc[("player-db-certs")]
        data[("player-db-data<br/>users, password hashes")]
        logs[("container logs")]
    end

    tls["tls-init<br/>not defined in these files"]
    img["TB4: build<br/>base images and packages"]

    gw -->|"1 POST /account: username, password (HTTPS, gateway-player-net)"| svc
    gw -->|"2 POST /auth: username, password (HTTPS, gateway-player-net)"| svc
    svc -.->|"3 JWT RS256 in the response (HTTPS)"| gw
    svc -->|"4 SQL as player_app: password, TLS verify-full (player-db-net)"| db
    db -->|"5 data"| data
    sc -->|"6 keys and CA"| svc
    dc -->|"7 DB certificates"| db
    svc -->|"8 audit log and gunicorn access log (stdout)"| logs
    svc -->|"9 GET /health, from its own container"| svc
    tls -.->|"10 expected to create certificates"| TB3
    img -.->|"11 build"| TB2
    svc -->|"12 Redis commands with password, TLS"| rd
    rd -.->|"13 replies"| svc
```

## 2. Assets, Attack Surfaces and Trust Boundaries

**Assets**

| ID | Asset |
|---|---|
| A1 | User accounts: usernames and ids (need to protect their integrity, confidentiality) |
| A2 | Passwords in transit and password hashes at rest |
| A3 | JWT private key |
| A4 | Issued JWTs |
| A5 | TLS private keys and CA trust |
| A6 | Database credentials (`player_app`, `player_admin`) and the Redis password |
| A7 | Availability of registration and login |
| A8 | Evidence: who did what, and when |
| A9 | Integrity of the code and the container image |
| A10 | Login attempt counters: they decide who may try to log in |

**Attack surfaces**

| ID | Surface |
|---|---|
| AS1 | `POST /account` (no authentication), through the gateway; no other container reaches it (row 18) |
| AS2 | `POST /auth` (no authentication), through the gateway; no other container reaches it (row 18) |
| AS3 | `GET /health` and unknown paths |
| AS4 | PostgreSQL, from `player-db-net` (only the service shares it) |
| AS5 | Certificate and data volumes, environment variables, `.env` |
| AS6 | Container logs |
| AS7 | Dependencies, base images, build context, repository and pipeline |
| AS8 | Redis port 6379, from containers on `player-redis-net` (in this Compose file only the service) |

**Trust boundaries**

| ID | Boundary | What changes |
|---|---|---|
| TB1 | Caller, to the service process | Input is untrusted; the caller is not authenticated as a service |
| TB2 | Gateway to service, and service to database, on separate Compose networks (`gateway-player-net`, `player-db-net`) | A network position alone must not give access to data; the other services of the project are outside both networks |
| TB3 | Containers to host-managed secrets, data and logs | Whoever controls the host or Docker controls these |
| TB4 | Build, to what runs | Third-party code enters the image |
| TB5 | Service to Redis, on the Compose network | The service trusts the counters it reads; Redis asks for a password and the traffic is encrypted (TLS, the certificate is checked against the project CA) |

## 3. STRIDE Threat Model

| # | STRIDE | Where | Threat | Control (and limit) | Test | Status |
|---|---|---|---|---|---|---|
| 1 | S | Flow 2 | An attacker guesses the password of a player and logs in as that player. | Each attempt is checked and counted in one atomic Redis script before the password check: at most 5 checks, then 429 for 60 s, even to the right password; fewer than 5 attempts expire after 120 s; a right password resets the count; passwords need 8 characters. | `tests/unit/test_login_limit.py`: `test_the_fifth_wrong_password_locks_the_account`, `test_the_right_password_is_refused_during_the_lockout`, `test_parallel_requests_get_at_most_five_password_checks`, `test_a_right_password_resets_the_count`, `test_the_minimum_password_length_is_8` | Covered |
| 2 | S | Flow 3 | An attacker forges a JWT to impersonate a player. | RS256 with a private key; `iss`, `aud`, `iat`, `sub` and `exp` are set. The secrecy of the key is covered in row 22. | `tests/test_player.py`: `test_auth_issues_valid_rs256_jwt` | Covered |
| 3 | S | Flow 4 | A fake database on the network receives the credentials and queries of the service. | `sslmode=verify-full` with a given CA. `test_db_certificate_from_another_ca_is_refused` is the proof: a server certificate from another CA is rejected (`certificate verify failed`). `test_database_tls_enforcement_rejects_insecure_connection` only shows that a missing CA file stops the connection. Both are stack tests, run on the Compose database. | `tests/test_player.py`: `test_db_certificate_from_another_ca_is_refused`, `test_database_tls_enforcement_rejects_insecure_connection` | Covered |
| 4 | T, I | Flows 1 to 3 | An attacker on the network reads or changes credentials and tokens. | The service serves TLS (`--certfile`, `--keyfile`). The gateway checks the certificate with `CA_CERT_PATH`. `test_player_service_certificate_from_another_ca_is_refused` checks that a client with a CA that did not sign the service certificate gets an `SSLError` (a stack test, against the running service on `:5001`). | `tests/test_player.py`: `test_player_service_certificate_from_another_ca_is_refused` | Covered |
| 5 | T | AS1, AS2 | A client sends malformed or hostile input to corrupt accounts or break the service. | JSON object only; `NaN` rejected; very deep nesting and lone surrogates answered with 400; type, length and character checks. (`parse_constant` is a second layer: type checks also reject those values.) | `tests/test_player.py`: `test_hostile_and_invalid_inputs_are_refused`, `test_deeply_nested_json`; `tests/unit/test_hardening.py`: `test_very_deep_json_is_refused_with_400`, `test_a_lone_surrogate_does_not_reveal_codec_details` | Covered |
| 6 | T | Flow 4 | A client injects SQL through the username to read or change accounts. | SQLAlchemy `filter_by` and model inserts, which bind parameters. The test tries one payload on `/auth` only. | `tests/test_player.py`: `test_sql_injection` | Covered |
| 7 | R | player-service | A user denies a registration or login, or an attack leaves no evidence of who, what, when and outcome. | **Audit log:** one JSON line after every request (except `/health`), plus a `login` line for login outcomes, including locked-out attempts. A 429 is recorded as `denied`. The `ip` is the address of the caller, which is the gateway (see row 25). | `tests/unit/test_audit.py`: `test_a_new_account_is_recorded`, `test_a_wrong_login_is_denied_and_recorded`, `test_a_good_login_is_recorded_with_name_and_id`, `test_the_line_reaches_stdout_without_any_logging_setup`; `tests/unit/test_hardening.py`: `test_a_locked_out_attempt_is_recorded_as_denied` | Covered |
| 8 | T, R | AS1, AS2, logs | An attacker puts a newline or a very long value in a field to forge or flood an audit log line. | `json.dumps` with ASCII escaping; every value cut to 64 characters; extra fields cannot replace `ts`. This covers the audit log only; the gunicorn access log is row 24. | `tests/unit/test_audit.py`: `test_a_newline_cannot_forge_a_second_line`, `test_long_values_are_cut_and_the_timestamp_cannot_be_replaced` | Covered |
| 9 | I | Flow 8 | A reader of the audit log obtains passwords, tokens or keys. | Only selected fields are logged, never bodies or headers; invalid login input is recorded as `?`. A secret typed as a username or placed in a URL path would be logged (cut to 64 characters). | `tests/test_player.py`: `test_audit_log_never_leaks_passwords_or_tokens`; `tests/unit/test_audit.py`: `test_no_password_token_or_key_is_ever_written`, `test_an_invalid_login_does_not_record_raw_input` | Covered |
| 10 | I | player-db-data | Someone who copies the volume or a backup reads usernames and cracks weak passwords. | Salted bcrypt hashes (`gensalt()` default cost); at least 8 characters. No volume encryption in the files; common passwords are accepted. | `tests/unit/test_login_limit.py`: `test_the_minimum_password_length_is_8`; `tests/test_player.py`:`test_password_is_stored_as_bcrypt` | Covered |
| 11 | I | Error responses | A client learns internal details from errors. | Generic 500 message; fixed messages for invalid input, including text that cannot be encoded. | `tests/unit/test_hardening.py`: `test_an_unexpected_error_does_not_reveal_its_text`, `test_a_lone_surrogate_does_not_reveal_codec_details` | Covered |
| 12 | D | AS1, AS2 | A client sends a huge body to use up memory. | `MAX_CONTENT_LENGTH` of 10 000 bytes. | `tests/test_player.py`: `test_oversized_body_returns_413_json`; `tests/unit/test_audit.py`: `test_a_rejected_big_body_is_recorded` | Covered |
| 13 | D | AS1, AS2 | A script floods registration or login; each bcrypt call uses CPU and there are 2 workers with 4 threads. | The gateway limits `/account` and `/auth` to 20 per minute per address, each. Direct calls from other containers are not possible (row 18). The per-account lockout does not limit many different usernames: each one costs one bcrypt run. | `../gateway/tests/test_gateway.py`: `test_a_rate_limited_request_is_recorded_as_denied` (`/auth` only) | Partial |
| 14 | D | AS1, player-db-data | A script creates unlimited accounts and fills the database. | The gateway allows 20 `/account` calls per minute per address, which is still about 28 800 accounts per day for one address. No quota, no disk monitoring. | none for `/account` | Partial |
| 15 | E | Flow 4 | A compromised service uses `player_app` to do more in the database than the application needs. | `01-app-user.sh` creates the schema as `player_admin`, which owns it. `player_app` gets `CONNECT`, `USAGE` on schema `public`, and only `SELECT` and `INSERT` on `users`. The stack tests check this on the Compose database built from `db/`, so `01-app-user.sh` has run: as `player_admin`, the only privileges of `player_app` on `users` are `SELECT` and `INSERT`; as `player_app`, `UPDATE`, `DELETE` and `CREATE TABLE` are refused. | `tests/unit/test_audit.py`: `test_the_service_does_not_create_tables_at_startup`; `tests/test_player.py`: `test_database_least_privilege_grants`, `test_player_app_can_only_select_and_insert` | Covered |
| 16 | S, E | Flow 3 | Someone who steals a token keeps acting as the player. | Lifetime of at most 15 minutes: the service refuses to start with a longer one. No revocation: a stolen token works until it expires. | `tests/unit/test_hardening.py`: `test_a_token_lifetime_outside_the_limit_stops_the_startup`; `tests/test_player.py`: `test_auth_issues_valid_rs256_jwt`; Bruno requests in `../tests/bruno/player` | Partial |
| 17 | T, I | Flow 4 | An attacker on the Compose network reads or changes SQL traffic, including password hashes. | `player-db` is only on `player-db-net`, shared with the service alone. The client uses `sslmode=verify-full`; `pg_hba.conf` has only `hostssl` for network connections, so non-TLS ones match no rule. Passwords use SCRAM. `test_database_refuses_connections_without_tls` proves the refusal on the Compose database (`no pg_hba.conf entry`); `test_database_tls_enforcement_rejects_insecure_connection` only shows the client side (row 3). | `tests/test_player.py`: `test_database_tls_enforcement_rejects_insecure_connection`, `test_database_refuses_connections_without_tls` | Covered |
| 18 | S, E | Flows 1 and 2 | A compromised container of another service (monster, encounter) calls the Player Service directly and skips the gateway limits. | The Player Service is on `gateway-player-net`, shared only with the gateway, and on two private networks for its database and Redis. It publishes no port and is not on `default`, so other services cannot resolve or reach it. No authentication of the calling service: a compromised gateway, the legitimate caller, is outside this row (see the gateway model). The per-account lockout still applies. | CI job `integration`, step "Verify that only the gateway can reach the Player Service" (the gateway reaches it; `monster-service` and `encounter-service` do not; no published port) | Covered |
| 19 | D | AS2, A10 | Anyone who knows a username sends 5 wrong passwords about once a minute and keeps that player from logging in. | The lockout ends after 60 s and requests during it do not extend it. This limits the effect but does not prevent it: an attacker can start a new lockout at once. | `tests/unit/test_login_limit.py`: `test_the_counter_and_the_lockout_expire`, `test_another_account_is_not_locked` | Partial |
| 20 | T, E | AS8 | A compromised container reaches Redis and erases counters to guess without limit, or writes them to lock any player out. | Redis requires a password, listens only on its TLS port (`--port 0`) and is only on the internal network `player-redis-net`, shared with the service; the service checks its certificate and name. The counters are in memory only (`--save ""`, `--appendonly no`), so a Redis restart also resets them. The stack test runs against the Compose Redis: a wrong password is refused and the right one is accepted. | `tests/unit/test_hardening.py`: `test_redis_authentication_and_connection`, `test_redis_refuses_a_connection_without_tls`, `test_redis_certificate_is_checked_against_the_ca` | Covered |
| 21 | D | Flow 12 | Redis stops or is made unreachable, and nobody can log in. | Fails closed: no password check without the counter (500). 1 second connect and read timeouts. | `tests/unit/test_hardening.py`: `test_without_redis_no_password_is_checked` | Covered |
| 22 | I, S | A3, A5, A6, AS5, flows 6, 7, 10 | Someone who reads the volumes, the environment or the image obtains the JWT key, the TLS keys or the database and Redis passwords, and forges tokens or reads data. | Certificates are mounted read-only (`:ro`); `.dockerignore` excludes `.env`, `*.pem` and `*.key`; the code is owned by root and the service runs as `appuser`. `DATABASE_URL` and `REDIS_PASSWORD` are plain environment variables, visible to anyone who can run `docker inspect`. `tls-init`, which creates the keys, is not in these files and was not reviewed. | CI job `secrets` (Trivy secret scan of the repository, with `trivy-secret.yaml`); CI job `images` (Trivy on every built image also looks for secrets: a private key in an image is HIGH and fails the job). | Partial |
| 23 | T | A9, AS7, TB4 | A malicious or vulnerable dependency or base image enters the build. | Exact versions in `requirements.txt`; `apt-get upgrade` and `apk upgrade` at build time. CI scans for vulnerabilities: `pip-audit` and Bandit (job `security`), Trivy on every image and on the Dockerfiles (job `images`, build with `--pull`, HIGH and CRITICAL fail the job). Base images are referenced by tag, not by digest; no pip hashes; the GitHub actions are pinned by tag (`@v7`), not by commit. | CI jobs `security` and `images` | Partial |
| 24 | I, T | AS6, flow 8 | A secret placed in a URL, or a very long or odd path, ends in the gunicorn access log. | `--access-logfile -` writes the request line to stdout in a second log, outside the 64-character cut and the JSON format of rows 8 and 9. gunicorn's own request-line size limit applies. | none found | Partial |
| 25 | R | Flow 8, A8 | After an incident, the real client address of a request is unknown. | The audit `ip` is `request.remote_addr`, which is the gateway. The gateway has its own audit log with the client address and the claimed username, so the two logs can be matched by time and name. No shared request id. | none found | Partial |
| 26 | E | TB1, TB3 | An attacker with code execution in a container gains more rights in it or on the host. | `player-service`: `cap_drop: ALL`, `no-new-privileges`, `read_only`, `/tmp` as tmpfs, non-root user. `player-db` and `player-redis` have no such settings; none of the three has CPU or memory limits. The CI step "Verify all containers run as non-root" checks the user of the running containers. | CI job `integration`, step "Verify all containers run as non-root" (the other settings have no test) | Partial |
| 27 | I | AS3 | Unknown paths or `/health` reveal internal information. | Unknown paths return a generic JSON 404 and are recorded and cut; `/health` returns only a fixed status and is not recorded. | `tests/test_player.py`: `test_errors_always_return_json`, `test_health_endpoint`; `tests/unit/test_audit.py`: `test_an_unknown_path_is_recorded_and_cut`, `test_the_health_check_is_not_recorded_but_misuse_is` | Covered |

## 4. Ratings of Partial Risk and Decisions

| # | Likelihood | Impact | Reason | Decision |
|---|---|---|---|---|
| 13, 14 | medium | high | The gateway limit is per address, and each username costs one bcrypt run; one address can create about 28 800 accounts per day; a full volume stops the service. Other containers cannot skip the gateway (row 18). | **Mitigate:** test the `/account` limit at the gateway; add an account quota and monitor disk space. |
| 16 | medium | medium | A stolen token works for up to 15 minutes; the lifetime is already short. | **Accept** for this lab: no revocation. Revisit if the lifetime grows or if a service needs instant logout. |
| 19 | medium | medium | Anyone who knows a username can lock that player out, again and again. | **Accept** for this lab: the lockout is short and does not extend. A later option is a lockout per username and source address, or growing delays. |
| 22 | low | high | Needs access to Docker, the host or a volume; the keys are the most valuable assets. | **Mitigate:** document and review `tls-init`; move the database and Redis passwords from environment variables to Docker secrets or files. Keys in the repository or in an image are already caught by CI (jobs `secrets` and `images`). |
| 23 | low | high | Needs a compromised package, base image or action; the effect is code in the service. Known vulnerabilities are already caught by CI. | **Mitigate:** pin base images and GitHub actions by digest or commit, and add pip hashes. The dependency and image scans already run in CI. |
| 24 | low | medium | Needs a secret in a URL, which the service does not ask for. | **Mitigate:** add a test or setting so the access log does not record the full URL, or set a custom access log format with the path only. |
| 25 | medium | low | Attribution is possible through the gateway log but depends on matching by time. | **Mitigate:** pass a request id from the gateway and record it in both audit logs. |
| 26 | low | high | Needs code execution and a further weakness. | **Mitigate:** add `cap_drop`, `no-new-privileges` and resource limits to `player-db` and `player-redis`, and memory and CPU limits to all three. |
