# Threat model: Player Service (Monster Tamers)

## 1. Data flow diagram

```mermaid
flowchart LR
    cl(["Client: browser, Bruno, Locust<br/>outside this model: see the gateway threat model"])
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

    tls["tls-init<br/>"]
    img["TB4: build<br/>base images and packages"]

    cl -->|"0 HTTPS: username, password, JWT (TB0)"| gw
    gw -->|"1 POST /account: username, password (HTTPS, gateway-player-net)"| svc
    gw -->|"2 POST /auth: username, password (HTTPS, gateway-player-net)"| svc
    svc -.->|"3 JWT RS256 in the response (HTTPS)"| gw
    svc -->|"4 SQL as player_app: password, TLS verify-full (player-db-net)"| db
    db -->|"5 data"| data
    sc -->|"6 keys and CA"| svc
    dc -->|"7 DB certificates"| db
    svc -->|"8 audit log and gunicorn access log (stdout)"| logs
    svc -->|"9 GET /health, from its own container"| svc
    tls -.->|"10 expected to create certificates and the key pair"| TB3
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
| A11 | The public key the other services use to check tokens |

**Attack surfaces**

| ID | Surface |
|---|---|
| AS1 | `POST /account` (no authentication), through the gateway; no other container reaches it (row 16) |
| AS2 | `POST /auth` (no authentication), through the gateway; no other container reaches it (row 16) |
| AS3 | `GET /health` and unknown paths |
| AS4 | PostgreSQL, from `player-db-net` (only the service shares it) |
| AS5 | Certificate and data volumes, environment variables, `.env` |
| AS6 | Container logs |
| AS7 | Dependencies, base images, build context, repository and pipeline |
| AS8 | Redis port 6379, from containers on `player-redis-net` (in this Compose file only the service) |

**Trust boundaries**

| ID | Boundary | What changes |
|---|---|---|
| TB0 | Client (browser, Bruno, Locust) to the gateway | The attacker's side. The gateway checks the limits and passes the request on; its own threat model covers this hop. The Player Service never sees the client, only the gateway |
| TB1 | Caller, to the service process | Input is untrusted; the caller is not authenticated as a service |
| TB2 | Gateway to service, and service to database, on separate Compose networks (`gateway-player-net`, `player-db-net`) | A network position alone must not give access to data; the other services of the project are outside both networks |
| TB3 | Containers to host-managed secrets, data and logs | Whoever controls the host or Docker controls these |
| TB4 | Build, to what runs | Third-party code enters the image |
| TB5 | Service to Redis, on the Compose network | The service trusts the counters it reads; Redis asks for a password and the traffic is encrypted (TLS, the certificate is checked against the project CA) |

## 3. STRIDE Threat Model

The 18 rows are the threats with the highest impact on the players and on the service; related threats are in one row. **L** is how likely an attempt is (1 unlikely, 2 possible, 3 expected), **I** the impact if it works (1 low, 2 medium, 3 high), **Risk** is L x I (6 or more is high) before the controls. **Status:** Covered = a control and a test or CI step that fails without it; Accepted = the control has a limit, the row states it, and section 4 records why the risk that is left is accepted and when to look at it again; Partial = a mitigation has been chosen and is not done yet; GAP = no control.

**Stack tests.** The tests marked `stack` need the real `player-db` (TLS, `pg_hba.conf`, the logins made by `db/01-app-user.sh`), the real `player-redis` and the running service. `../compose.player.yaml` builds them from this folder and publishes the database and Redis on `127.0.0.1` for these tests only; the CI job `component-player` runs them with `pytest -m stack`. A plain `pytest` skips them.

| # | STRIDE | Where | Threat | Control (and limit) | Test | L | I | Risk | Status |
|---|---|---|---|---|---|---|---|---|---|
| 1 | S | Flow 2 | An attacker guesses the password of a player and logs in as that player, or tries one common password on many accounts (password spraying). | Each attempt is checked and counted in one atomic Redis script before the password check: at most 5 checks per username, then 429 for 60 s, even to the right password; fewer than 5 attempts expire after 120 s; a right password resets the count; passwords need 8 characters. The lockout is per username, so spraying is limited only by the gateway (20 `/auth` a minute per address) and the cost of bcrypt. | `tests/unit/test_login_limit.py`: `test_the_fifth_wrong_password_locks_the_account`, `test_the_right_password_is_refused_during_the_lockout`, `test_parallel_requests_get_at_most_five_password_checks`, `test_a_right_password_resets_the_count`, `test_the_minimum_password_length_is_8`; `tests/unit/test_accepted_risks.py`: `test_the_stored_hash_uses_bcrypt_with_a_cost_of_at_least_12`, `test_a_wrong_password_for_a_known_user_still_runs_bcrypt`; `../gateway/tests/test_rate_limits.py`: `test_login_is_limited_per_ip_whatever_the_username` | 2 | 3 | 6 | Covered |
| 2 | S | Flow 3 | An attacker forges a JWT to impersonate a player. | RS256 with a private key; `iss`, `aud`, `iat`, `sub` and `exp` are set. The services that receive the token refuse one without a signature, signed with another key or expired. The secrecy of the key is covered in row 17. | `tests/test_player.py`: `test_auth_issues_valid_rs256_jwt`; Bruno `../tests/bruno/encounter-security`: 12 (`alg: none`), 13 (another key), 15 (expired) | 2 | 3 | 6 | Covered |
| 3 | S, T | A3, A11, flow 10 | A replaced or stolen key pair lets someone make tokens that the services accept. With no key id (`kid`) and no rotation, a new key means recreating the stack and logging everybody in again. | The pair is made by `tls-init`. The private key is mounted read-only and only in the Player Service; the services check with the public key and must refuse a token signed with another key. | Bruno `../tests/bruno/encounter-security`: 12 (`alg: none`), 13 (another key)| 1 | 3 | 3 | Partial |
| 4 | T, I, S | Flows 1 to 4, 12 | Someone on the network reads or changes passwords, tokens and SQL, or poses as the service, the database or Redis. | The service serves TLS (`--certfile`, `--keyfile`) and the gateway checks the certificate with `CA_CERT_PATH`. Database: `sslmode=verify-full` with the project CA, and `pg_hba.conf` has only `hostssl` rules, so a plain connection matches none. Redis: TLS only (`--port 0`), certificate and name checked. The gateway reads every password in clear while it passes it on (HTTPS in, HTTPS out) and does not log it (gateway model). Stack tests, run on the Compose services. | `tests/test_player.py`: `test_player_service_certificate_from_another_ca_is_refused`, `test_db_certificate_from_another_ca_is_refused`, `test_database_tls_enforcement_rejects_insecure_connection`, `test_database_refuses_connections_without_tls`; `tests/unit/test_hardening.py`: `test_redis_refuses_a_connection_without_tls`, `test_redis_certificate_is_checked_against_the_ca`; `../gateway/tests/test_gateway.py`: `test_no_password_or_token_is_written` | 2 | 3 | 6 | Covered |
| 5 | T, I | AS1 to AS3, flow 4 | A client sends malformed or hostile input to corrupt accounts, inject SQL or make the service reveal internal details. | JSON object only; `NaN` rejected; very deep nesting and lone surrogates answered with 400; type, length and character checks. SQLAlchemy `filter_by` and model inserts bind parameters. Errors are fixed texts: a generic 500, a generic JSON 404, and `/health` returns only a status. The 500 for a missing signing key says `JWT signing keys not available`: it names the missing key, not a value, and is accepted. The SQL injection test tries one payload on `/auth` only. | `tests/test_player.py`: `test_hostile_and_invalid_inputs_are_refused`, `test_deeply_nested_json`, `test_sql_injection`, `test_errors_always_return_json`, `test_health_endpoint`; `tests/unit/test_hardening.py`: `test_very_deep_json_is_refused_with_400`, `test_a_lone_surrogate_does_not_reveal_codec_details`, `test_an_unexpected_error_does_not_reveal_its_text`; `tests/unit/test_audit.py`: `test_an_unknown_path_is_recorded_and_cut`, `test_the_health_check_is_not_recorded_but_misuse_is` | 3 | 2 | 6 | Covered |
| 6 | R, T | player-service | A user denies a registration or login, an attack leaves no evidence, or an attacker forges or floods a log line. After an incident, the real client address is unknown. | **Audit log:** one JSON line after every request (except `/health`), plus a `login` line for login outcomes, including locked-out attempts; a 429 is recorded as `denied`. `json.dumps` escapes new lines, every value is cut to 64 characters and extra fields cannot replace `ts`. The `ip` is the gateway's address: the gateway log has the client address and the claimed username, and the two logs are matched by time and name (no shared request id). The logs stay with the container runtime: whoever controls Docker can edit them. | `tests/unit/test_audit.py`: `test_a_new_account_is_recorded`, `test_a_wrong_login_is_denied_and_recorded`, `test_a_good_login_is_recorded_with_name_and_id`, `test_the_line_reaches_stdout_without_any_logging_setup`, `test_a_newline_cannot_forge_a_second_line`, `test_long_values_are_cut_and_the_timestamp_cannot_be_replaced`; `tests/unit/test_hardening.py`: `test_a_locked_out_attempt_is_recorded_as_denied` | 2 | 2 | 4 | Partial |
| 7 | I | Flow 8 | A reader of the logs obtains passwords, tokens or keys. | The audit log has only selected fields, never bodies or headers; invalid login input is recorded as `?`. A secret typed as a username or placed in a URL path would be logged (cut to 64 characters). The gunicorn access log has its own format (`--access-logformat` in the `Dockerfile`): client address, method, path and status, with no query string; a secret placed in the path itself would still be written, and the service asks for none. | `tests/test_player.py`: `test_audit_log_never_leaks_passwords_or_tokens`; `tests/unit/test_audit.py`: `test_no_password_token_or_key_is_ever_written`, `test_an_invalid_login_does_not_record_raw_input`; `tests/unit/test_hardening.py`: `test_the_access_log_of_gunicorn_never_writes_the_query_string` | 2 | 3 | 6 | Covered |
| 8 | I | AS1, AS2 | A script learns which usernames exist. | `/auth`: an unknown user and a wrong password give the same 401 and message, and the dummy hash keeps the time the same. `/account` answers 409 `user_exists`: the API contract needs it. The gateway limits `/account` to 20 a minute per address. | `tests/unit/test_login_limit.py`: `test_an_unknown_username_gets_the_same_answers`; `tests/unit/test_hardening.py`: `test_an_unknown_user_also_costs_a_password_check`; Bruno `../tests/bruno/player`: 03 (username already taken), 16 (unknown user gets the same answer) | 3 | 1 | 3 | Accepted |
| 9 | I | player-db-data | Someone who copies the volume or a backup reads usernames and cracks weak passwords. | Salted bcrypt hashes (`gensalt()` default cost); passwords of 8 characters to 72 bytes, the bcrypt limit, so nothing is cut silently. No volume encryption in the files; common passwords are accepted. | `tests/unit/test_login_limit.py`: `test_the_minimum_password_length_is_8`; `tests/test_player.py`: `test_password_is_stored_as_bcrypt` | 1 | 3 | 3 | Covered |
| 10 | D | AS1, AS2, player-db-data | A client floods the service: huge bodies; many `/account` or `/auth` calls (each bcrypt run uses CPU, and there are 2 workers with 4 threads); mass registration that fills the database; many invented usernames, each with a Redis counter. | `MAX_CONTENT_LENGTH` of 10 000 bytes. The gateway limits `/account` and `/auth` to 20 a minute per address, each, and other containers cannot skip it (row 15s); the counter of an invented username expires after 120 s. One address can still create about 28 800 accounts a day: no quota, no disk monitoring. | `tests/test_player.py`: `test_oversized_body_returns_413_json`; `tests/unit/test_audit.py`: `test_a_rejected_big_body_is_recorded`; `../gateway/tests/test_rate_limits.py`: `test_account_creation_is_limited_per_ip`; `../gateway/tests/test_gateway.py`: `test_a_rate_limited_request_is_recorded_as_denied`; `tests/unit/test_accepted_risks.py`: `test_an_invented_username_leaves_one_counter_that_expires`, `test_a_body_over_the_limit_is_refused_before_it_is_parsed`; `../gateway/tests/test_rate_limits.py`: `test_login_is_limited_per_ip_whatever_the_username` | 3 | 2 | 6 | Covered |
| 11 | D | AS2, A10 | Anyone who knows a username sends 5 wrong passwords about once a minute and keeps that player from logging in. | The lockout ends after 60 s and requests during it do not extend it. This limits the effect but does not prevent it: an attacker can start a new lockout at once. | `tests/unit/test_login_limit.py`: `test_the_counter_and_the_lockout_expire`, `test_another_account_is_not_locked`; `tests/unit/test_accepted_risks.py`: `test_requests_during_the_lockout_do_not_extend_it`, `test_the_lockout_ends_by_itself`, `test_the_lockout_is_at_most_a_minute_long` | 2 | 2 | 4 | Accepted |
| 12 | T, E, D | AS8, flow 12 | A compromised container reaches Redis and erases the counters to guess without limit, or writes them to lock any player out; or Redis stops and nobody can log in. | Redis requires a password, listens only on its TLS port and is only on the internal network `player-redis-net`; the service checks its certificate and name. Fails closed: no password check without the counter (500), with 1 second timeouts. The counters are in memory only (`--save ""`, `--appendonly no`), so a Redis restart also resets them. | `tests/unit/test_hardening.py`: `test_redis_authentication_and_connection`, `test_redis_refuses_a_connection_without_tls`, `test_redis_certificate_is_checked_against_the_ca`, `test_without_redis_no_password_is_checked` | 1 | 2 | 2 | Covered |
| 13 | E | Flow 4 | A compromised service uses `player_app` to do more in the database than the application needs. | `01-app-user.sh` creates the schema as `player_admin`, which owns it. `player_app` gets `CONNECT`, `USAGE` on schema `public`, and only `SELECT` and `INSERT` on `users`. The stack tests check this on the Compose database: `UPDATE`, `DELETE` and `CREATE TABLE` are refused. | `tests/unit/test_audit.py`: `test_the_service_does_not_create_tables_at_startup`; `tests/test_player.py`: `test_database_least_privilege_grants`, `test_player_app_can_only_select_and_insert` | 1 | 3 | 3 | Covered |
| 14 | S, E | Flow 3 | Someone who steals a token keeps acting as the player. | Lifetime of at most 15 minutes: the service refuses to start with a longer one. No revocation and no refresh token: a stolen token works until it expires. | `tests/unit/test_hardening.py`: `test_a_token_lifetime_outside_the_limit_stops_the_startup`; `tests/test_player.py`: `test_auth_issues_valid_rs256_jwt`; Bruno `../tests/bruno/player`: 14 (claims and lifetime); `tests/unit/test_accepted_risks.py`: `test_the_token_lives_at_most_15_minutes`, `test_a_shorter_lifetime_from_the_environment_is_used`, `test_an_expired_token_is_refused_by_the_check_the_services_use`, `test_the_login_answer_cannot_be_cached` | 2 | 2 | 4 | Partial |
| 15 | S, E | Flows 1 and 2 | A compromised container of another service (monster, encounter) calls the Player Service directly and skips the gateway limits. | The Player Service is on `gateway-player-net`, shared only with the gateway, and on two private networks for its database and Redis. It publishes no port and is not on `default`, so other services cannot resolve or reach it. No authentication of the calling service: a compromised gateway, the legitimate caller, is outside this row (see the gateway model). The per-account lockout still applies. | CI job `integration`, step "Verify that only the gateway can reach the Player Service" (the gateway reaches it; `monster-service` and `encounter-service` do not; no published port) | 1 | 2 | 2 | Covered |
| 16 | I, S | A3, A5, A6, AS5, flows 6, 7, 10 | Someone who reads the volumes, the environment or the image obtains the JWT key, the TLS keys or the database and Redis passwords, and forges tokens or reads data. | Certificates are mounted read-only (`:ro`); `.dockerignore` excludes `.env`, `*.pem` and `*.key`; the code is owned by root and the service runs as `appuser`. The database and Redis passwords are Docker secrets taken from `.env`: files in `/run/secrets`, in no `environment` and no `command`, so `docker inspect` shows a path and not the password; the service reads them from `DB_PASSWORD_FILE` and `REDIS_PASSWORD_FILE`. Whoever can run `docker exec` in the container or read `.env` on the host still reads them. `tls-init`, which creates the keys, is not in these files and was not reviewed. | CI job `secrets` (Trivy secret scan, with `trivy-secret.yaml`); CI job `images` (a private key in an image is HIGH and fails the job); `tests/unit/test_deployment_files.py`: `test_the_certificates_are_mounted_read_only`, `test_no_password_is_in_the_environment_or_the_command_of_any_container`, `test_each_password_is_a_secret_taken_from_the_env_file_and_given_only_where_it_is_used`, `test_the_service_and_the_database_read_their_passwords_from_the_secret_files`; `tests/unit/test_secrets_from_files.py`: `test_the_redis_password_is_read_from_the_file_without_the_newline`, `test_the_database_password_is_added_to_the_url_from_the_file`, `test_a_password_with_special_characters_is_escaped_in_the_url`; stack test `tests/test_stack_secrets.py`: `test_docker_inspect_does_not_show_any_password`, `test_dockerignore_keeps_keys_and_env_files_out_of_the_image`, `test_the_code_in_the_image_belongs_to_root_not_to_appuser`, `test_the_jwt_key_is_read_from_the_certificate_volume_only` | 1 | 3 | 3 | Covered |
| 17 | T | A9, AS7, TB4 | A malicious or vulnerable dependency or base image enters the build. | Exact versions in `requirements.txt`; `apt-get upgrade` and `apk upgrade` at build time. CI: `pip-audit` and Bandit (job `security`), Trivy on every image and on the Dockerfiles (job `images`, build with `--pull`, HIGH and CRITICAL fail the job). Base images are referenced by tag, not by digest; no pip hashes. | CI jobs `security` and `images`; `tests/unit/test_deployment_files.py`: `test_every_python_package_has_an_exact_version`, `test_every_base_image_has_a_tag_that_is_not_latest`, `test_the_images_are_upgraded_when_they_are_built`, `test_gunicorn_does_not_log_the_query_string` | 2 | 3 | 6 | Partial |
| 18 | E | TB1, TB3 | An attacker with code execution in a container gains more rights in it or on the host. | `player-service`: `cap_drop: ALL`, `no-new-privileges`, `read_only`, `/tmp` as tmpfs, non-root user. `player-db` and `player-redis` run as non-root users but have no `cap_drop` or `no-new-privileges`; none of the three has CPU or memory limits. | CI job `integration`, step "Verify all containers run as non-root"; `tests/unit/test_deployment_files.py`: `test_player_service_is_locked_down`, `test_no_container_runs_as_root`, `test_the_database_and_redis_are_only_on_internal_networks` | 1 | 3 | 3 | Partial |

## 4. Accepted and partial risks: decisions

Of the 18 rows, 11 are Covered, 2 are Accepted and 5 are Partial. Each Accepted row is a risk that is left on purpose; the last column says when to look at it again. Each Partial row is a mitigation that is chosen and not done yet; the last column says when it is done. 

| # | Status | L | I | Reason | Decision | Look at it again when / Done when |
|---|---|---|---|---|---|---|
| 3 | Partial | 1 | 3 | The pair is made once by `tls-init`; there is no `kid` and no rotation. A leak is serious, but needs access to Docker or the host. | **Mitigate:** add a `kid` to the token header and let the services accept two public keys during a rotation. Review and describe `tls-init` in the report. | Done when a test shows a token with an unknown `kid` is refused and one signed by the old key is accepted during the rotation. |
| 6 | Partial | 2 | 2 | The `ip` in the audit log is the gateway's, and the two logs are matched by time and name. | **Mitigate:** the gateway creates a request id, sends it in a header and both audit logs record it. | Done when both audit logs have the field and a test checks it. |
| 8 | Accepted | 3 | 1 | `/account` must tell that a name is taken: the API contract needs it. A list of usernames helps little without the passwords. | **Accept:** it is a normal property of registration, and the gateway slows scripts down. | Usernames become private (for example, the name is an email address). |
| 11 | Accepted | 2 | 2 | Anyone who knows a username can lock that player out, again and again; the lockout is short and does not extend. | **Accept** for this lab. | Lockouts are reported by real players: lock per username and source address, or use growing delays. |
| 14 | Partial | 2 | 2 | A stolen token works for up to 15 minutes; the lifetime is already short and tested. There is no revocation. | **Mitigate:** lower the default `TOKEN_TTL_SECONDS` to 5 minutes; add a revocation list only if a service needs instant logout. | Done when the default lifetime is 300 s and a test checks it. |
| 17 | Partial | 2 | 3 | Needs a compromised package, base image or action. Known vulnerabilities are already caught by CI. Images are pinned by tag, not by digest. | **Mitigate:** pin base images and actions by digest or commit, and add pip hashes. | Done when a CI step fails on an image or action that is not pinned, and `requirements.txt` has hashes. |
| 18 | Partial | 1 | 3 | Needs code execution in the container and a further weakness. `player-service` is locked down and tested. The official PostgreSQL and Redis images start as root and need some capabilities to switch to their own user, so a blanket `cap_drop: ALL` was not applied without testing it on the stack. | **Mitigate:** test `cap_drop`, `no-new-privileges` and CPU and memory limits on `player-db` and `player-redis`, and apply what the stack accepts. | Done when `test_deployment_files.py` checks these settings for the three containers and the stack tests still pass. |
