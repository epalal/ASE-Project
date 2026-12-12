# Threat model: API Gateway (Monster Tamers)

The gateway is the only public entry point of the backend (Lab 11): every request from the game goes through it. This model lists the threats against it, the control that stops each one, and the test or CI step that proves it.

**Scope.** Reviewed: `app.py`, `audit.py`, `compose.yaml`, `Dockerfile`, `.dockerignore`, `requirements*.txt`, `openapi.yaml`, the tests in `tests/`, `../tls_init` (only for the certificates and the key of the gateway), the Bruno requests in `../tests/bruno/gateway` and the CI pipeline `../.github/workflows/ci.yml`. Not reviewed here: the code of the services behind the gateway, the Social Service included (each service's threats belong in its own threat model), and the frontend. Where a row says "none", no test or CI step covers it.

**Status.** Covered: a control, and a test or CI step that fails without it. Accepted: the control has a limit, the row states it, and section 4 records why the risk that is left is accepted and when to look at it again. Partial: a mitigation has been chosen and is not done yet. GAP: no control.

## 1. Data flow diagram

```mermaid
flowchart LR
    br(["Player's browser<br/>runs the game from the frontend container"])

    subgraph TB1["TB1: gateway container"]
        gw["gateway :5005, published on 127.0.0.1<br/>gunicorn + Flask, user appuser<br/>read-only, no capabilities"]
    end

    subgraph TB2["TB2: Compose networks"]
        ps["player-service :5001<br/>only on gateway-player-net"]
        ms["monster-service :5002<br/>default network"]
        es["encounter-service :5003<br/>default network"]
        ss["social-service :5006<br/>default network"]
        rl[("rate-limit-store<br/>Redis, internal network<br/>gateway-rate-limit")]
    end

    subgraph TB3["TB3: managed by the host"]
        certs[("gateway-certs<br/>TLS key and CA, read-only")]
        logs[("container logs")]
    end

    tls["tls-init"]
    img["TB4: build<br/>base image and 4 packages"]

    br -->|"1 HTTPS: username and password, or a Bearer JWT"| gw
    gw -.->|"2 HTTPS answer, a JWT after login"| br
    gw -->|"3 HTTPS, CA checked: /account, /auth"| ps
    gw -->|"4 HTTPS, CA checked, JWT passed on: monsters, assets, collection"| ms
    gw -->|"5 HTTPS, CA checked, JWT passed on: team, challenges, encounters"| es
    gw -->|"11 HTTPS, CA checked, JWT passed on: profile, friends, challenges"| ss
    gw -->|"6 rate-limit counters, Redis password, TLS (rediss)"| rl
    certs -->|"7 TLS key and CA"| gw
    gw -->|"8 audit log and access log on stdout"| logs
    tls -.->|"9 makes the certificates"| certs
    img -.->|"10 build"| TB1
```

## 2. Assets, attack surfaces and trust boundaries

**Assets**

| ID | Asset |
|---|---|
| A1 | Player data that passes through the gateway: accounts, profiles, friendships, collections, teams, encounters |
| A2 | Passwords in transit (registration and login) |
| A3 | Login tokens (JWTs) in transit |
| A4 | The gateway's TLS private key and the CA it trusts |
| A5 | Availability of the game: every request goes through the gateway |
| A6 | Evidence of who did what, and when (the audit log) |
| A7 | Integrity of the gateway's code and image |
| A8 | The rate-limit counters |

**Attack surfaces**

| ID | Surface |
|---|---|
| AS1 | `POST /account` and `POST /auth`: no login needed, limited to 20 a minute per address each |
| AS2 | The protected routes: `/team`, `/challenges`, `/encounters`, `/encounters/{id}`, `/encounters/{id}/action`, `/collection`, `/players/me`, `/players/me/friends`, `/players/{id}/challenge` (the gateway passes the JWT on; the services check it) |
| AS3 | The public read routes: `/monsters` (30 a minute), `/monsters/{id}`, `/assets/monsters/{file}` |
| AS4 | `/health` and unknown paths |
| AS5 | The rate-limit Redis, on the internal network `gateway-rate-limit` |
| AS6 | The certificate volume and the environment variables |
| AS7 | The container logs |
| AS8 | The base image, the packages, the repository and the CI pipeline |

**Trust boundaries**

| ID | Boundary | What changes |
|---|---|---|
| TB1 | Browser to gateway | Everything that arrives is untrusted, and the caller is unknown until a service checks its token |
| TB2 | Gateway to the services and to Redis | The gateway checks each service's certificate against our CA; the services trust nothing the gateway says about the player, only the JWT. The Player Service shares a network only with the gateway; the Social, Monster and Encounter Services share the `default` network with each other and with their databases |
| TB3 | Containers to the host | Whoever controls Docker or the host controls the keys and the logs |
| TB4 | Build to runtime | Third-party code enters the image |

## 3. STRIDE threats

The 18 rows are the threats with the highest impact on the players and on the game; related threats are in one row. **L** is how likely an attempt is (1 unlikely, 2 possible, 3 expected), **I** the impact if it works (1 low, 2 medium, 3 high), **Risk** is L x I (6 or more is high) before the controls.

| # | STRIDE | Where | Threat | Control (and limit) | Test | L | I | Risk | Status |
|---|---|---|---|---|---|---|---|---|---|
| 1 | S | AS1, flow 3 | Someone guesses a player's password through the gateway, or tries one common password on many accounts. | `/auth` is limited to 20 a minute per address; behind it the Player Service locks an account after 5 wrong passwords (its row 1). A spray over many usernames is limited only by the 20 a minute and by the bcrypt cost (its row 1, accepted). | `tests/test_gateway.py`: `test_a_rate_limited_request_is_recorded_as_denied` (21 logins, the last one 429, with the real limiter in memory) | 2 | 3 | 6 | Covered |
| 2 | S, I | AS2, flows 4, 5, 11 | A client with no token, a forged one, or another player's, reaches protected data. | The gateway passes the `Authorization` header on and never trusts it itself: the services check the signature, expiry and owner, and decide what each player may see. On the social routes the player is the `sub` of the token; the only ID the client chooses is that of the other player in a challenge. No Bruno request covers the social routes yet. The gateway reads no role. Its log records `-` as the user on these routes, so it never claims an identity it did not check. | Bruno `../tests/bruno/gateway/encounter`: `05` (no token, 401), `07` (another player's monsters, 400), `13` and `22` (another player's encounter, 404); `tests/test_gateway.py`: `test_a_protected_route_does_not_claim_an_identity`; `../social_service/test_app.py`: `test_missing_token_is_unauthorized`, `test_invalid_token_is_unauthorized` | 3 | 3 | 9 | Covered |
| 3 | S, E | Flows 1, 4, 5 | Someone who steals a token acts as the player until it expires. | Tokens last at most 15 minutes (Player Service); the gateway has no revocation list. TLS protects the token in transit (row 4). | none at the gateway; the lifetime is tested in the Player Service | 2 | 2 | 4 | Accepted |
| 4 | T, I | Flows 1, 2 | Someone on the network reads or changes passwords and tokens between the browser and the gateway. | The gateway only speaks HTTPS, with a certificate from our development CA (tls-init); it is published on 127.0.0.1 only. It reads every password in clear while it passes it on (HTTPS in, HTTPS out) and never writes it in a log (row 10). | CI job `integration`: the gameplay script trusts only our CA, and checks that without it the gateway is refused (`SSLError`); `tests/test_gateway.py`: `test_no_password_or_token_is_written` | 1 | 3 | 3 | Covered |
| 5 | S, T, I | Flows 3 to 5, 11 | A fake internal service receives passwords or tokens from the gateway. | Every call passes `verify=CA_CERT_PATH`, so a certificate from another CA is refused and the client sees a 502 without the reason. The gateway refuses to start when a service URL is not `https://`. The Player Service has its own stack test with a certificate from another CA. | `tests/test_gateway.py`: `test_the_gateway_does_not_start_with_a_plain_http_service_url`, `test_every_call_to_a_service_checks_its_certificate_against_the_project_ca`, `test_a_service_with_a_certificate_from_another_ca_is_refused_with_502` | 1 | 3 | 3 | Covered |
| 6 | T, D | AS1 to AS3 | A client sends a hostile or huge body to break the gateway or the services behind it, or to use up its memory. | The body must be a JSON object: empty bodies, `NaN`, `Infinity`, lists and very deep nesting get 400 before anything is forwarded. `MAX_CONTENT_LENGTH` of 10 000 bytes: 413 before the body is read. A number like `1e999` is forwarded and refused by the service. The gateway does not check the fields: on `PUT /players/me` the types and lengths of `name`, `avatar` and `faction` are left to the Social Service. | `tests/test_rate_limits.py`: `test_gateway_rejects_nan_oversized_and_path_traversal`; `tests/test_gateway.py`: `test_very_deep_json_is_refused_without_reaching_a_service` | 3 | 2 | 6 | Covered |
| 7 | T, I | AS2, AS3 | A crafted ID or file name in the URL reaches another route of a service, or another server (path traversal, request forgery on the server side). | An ID or file name must be printable, at most 128 characters, with no `/`, `\` or `..`, and not `.`; it is then URL-encoded. `{id}` of `/monsters` must be a number. The base address of every service comes from the configuration: the client chooses only one path segment. | `tests/test_rate_limits.py`: `test_gateway_rejects_nan_oversized_and_path_traversal`, `test_a_single_dot_is_not_a_valid_id_or_file_name`; `test_a_crafted_player_id_is_not_forwarded` | 3 | 2 | 6 | Covered |
| 8 | R, T | Gateway, AS1 | A client denies a request, an attack leaves no trace of who, what, when and the result, or an attacker puts a newline or a very long value in a field to forge or flood a log line. | `audit.py` writes one JSON line per request (not `/health`) with the time, method, path, status, outcome and address; `/account` and `/auth` record the claimed username. 401, 403 and 429 are recorded as `denied`. `json.dumps` escapes new lines and every value is cut to 64 characters. The address is the one of the connection: `X-Forwarded-For` is not read, so a client cannot choose it. | `tests/test_gateway.py`: `test_a_login_is_recorded_with_user_and_outcome`, `test_a_registration_records_the_claimed_name`, `test_a_rate_limited_request_is_recorded_as_denied`, `test_the_health_check_is_not_recorded`, `test_the_line_reaches_stdout_without_any_logging_setup`, `test_a_newline_cannot_forge_a_second_line`, `test_a_long_value_is_cut_in_the_audit_line`, `test_the_client_cannot_choose_the_address_in_the_audit_log` | 2 | 2 | 4 | Covered |
| 9 | I | Flow 8 | A reader of the logs learns passwords or tokens, or a secret placed in a URL ends up in the gunicorn access log. | The audit log has only chosen fields, never bodies or headers; a username that does not look like one is written as `?`. The gunicorn access log has its own format (`--access-logformat` in the `Dockerfile`): address, method, path and status, with no query string. A secret typed as a username or placed in the path itself would still be written (cut to 64 characters in the audit log); the game never does that. | `tests/test_gateway.py`: `test_no_password_or_token_is_written`, `test_a_name_that_does_not_look_like_a_name_is_hidden`, `test_the_access_log_of_gunicorn_never_writes_the_query_string` | 2 | 3 | 6 | Covered |
| 10 | I | Flows 3 to 5 | A client reads internal details that a service put in an error answer. | Only `error` and `message` of a service's error leave the gateway (the `Error` schema of the OpenAPI); any other field stays inside. An error without `message` is reshaped as `upstream_error`, an error in an unknown shape becomes a generic one with the same status, and an answer that is not JSON becomes a generic 502. The texts of `error` and `message` are the service's own: each service's threat model owns them. The Social Service sends no `message`, so all its errors, 401 included, leave as `upstream_error`. | `tests/test_gateway.py`: `test_only_error_and_message_of_a_service_error_reach_the_client`, `test_an_error_in_an_unknown_shape_becomes_a_generic_one`; `tests/test_openapi.py`: `test_the_gateway_describes_every_error_of_the_player_service` | 2 | 1 | 2 | Covered |
| 11 | I | AS6, flow 7 | Another process or container reads the gateway's TLS key and pretends to be the gateway. | `tls-init` writes `server.key` with mode `0640` (its own user and the certificate group 10000) in a volume for the gateway alone, which the gateway mounts read-only. The group is shared by all services: what keeps them apart is that each mounts only its own volume. The key of the certificate authority (`0600`) stays in a volume that only `tls-init` mounts. No key can enter the image: `.dockerignore` excludes `*.pem`, `*.key` and `.env`. The key is not encrypted on disk and is kept across restarts; the certificate lasts 365 days and is not renewed automatically. | CI jobs `images` (Trivy on the image, a private key fails it) and `secrets` (the repository). No test checks the file modes or the volume mounts. | 1 | 3 | 3 | Accepted |
| 12 | I | Flow 2 | A malicious website reads the gateway's answers from a player's browser. | The CORS header echoes only the frontend's origins (`FRONTEND_ORIGIN`, `https://localhost:8080`, `https://127.0.0.1:8080`); any other origin gets the frontend's. Credentials mode is off, and the JWT is sent by the game, not as a cookie. The two localhost origins are written in the code, so they stay in any deployment. | `tests/test_rate_limits.py`: `test_gateway_allows_localhost_and_loopback_frontend_origins`; `tests/test_gateway.py`: `test_a_foreign_origin_is_not_echoed_and_no_credentials_are_allowed` | 1 | 2 | 2 | Covered |
| 13 | D | AS1 | A script floods registration or login and blocks them for everybody. | 20 a minute per address on each route, counted on the address of the connection (`X-Forwarded-For` is not read, so it cannot be used to dodge the limit). The gateway is published on 127.0.0.1, so every client of this deployment comes from the same address: one script can block registration and login for everybody for up to a minute. No global limit. | `tests/test_rate_limits.py`: `test_account_creation_is_limited_per_ip`; `tests/test_gateway.py`: `test_a_rate_limited_request_is_recorded_as_denied` | 3 | 2 | 6 | Accepted |
| 14 | D | AS2, AS3 | A client floods routes that have no gateway limit, or slow services hold the gateway's 8 threads. | 30 a minute on `/monsters` and `/collection`; the Encounter Service limits new encounters to 10 a minute per player itself. A 3-second timeout on each call to a service. No limit on the other routes, the social ones included, and no CPU or memory limits on the container. One `POST /players/{id}/challenge` can make the Social Service call other services up to three times, with no timeout of its own, and its image runs one synchronous worker: a slow dependency can block all social routes, even after the gateway has answered 504. | `tests/test_rate_limits.py`: `test_monster_catalog_is_limited_per_ip`, `test_collection_limit_is_separate_from_catalog_limit` | 3 | 2 | 6 | Partial |
| 15 | D, T | AS5, flow 6 | The rate-limit Redis stops and the limited routes stop with it; or someone who reaches it resets the counters or reads client addresses. | With the library's default settings a storage error is not ignored, so `/account`, `/auth`, `/monsters` and `/collection` fail with 500 rather than run without a limit (fail closed); a test points the gateway at a store that refuses connections. Only the gateway and Redis are on the internal network `gateway-rate-limit`; no published port. Redis requires a password, listens only on its TLS port (`--port 0`) and the gateway checks its certificate and name. | `tests/test_gateway.py`: `test_the_limited_routes_fail_closed_when_the_rate_limit_store_is_down`; `tests/test_redis_settings.py` (password and CA options only; the running stack is not tested) | 1 | 3 | 3 | Covered |
| 16 | S, E | TB2 | Another container calls the Player Service directly and skips the gateway's limits. | The Player Service is only on `gateway-player-net` (shared with the gateway) and its own private networks, and publishes no port. | CI job `integration`, step "Verify that only the gateway can reach the Player Service" (the gateway reaches it; the Monster and Encounter Services cannot resolve it; no published port) | 1 | 2 | 2 | Covered |
| 17 | E, T | TB1 | An attacker who runs code in the gateway changes it to capture passwords, or gains more rights. | The process runs as `appuser`; the code is owned by root; the filesystem is read-only (only `/tmp` is writable, in memory); all Linux capabilities are dropped; `no-new-privileges` is set. | CI job `integration`, steps "Verify all containers run as non-root" and "Verify the gateway and Player Service containers are locked down" | 1 | 3 | 3 | Covered |
| 18 | T | AS8, TB4 | A vulnerable or malicious package or base image enters the gateway. | Exact versions of the 4 packages the gateway uses (`Flask`, `requests`, `gunicorn`, `Flask-Limiter`); test tools only in `requirements-dev.txt`; `apt-get upgrade` at build. CI runs pip-audit and Bandit (job `security`) and Trivy on the image and the Dockerfile (job `images`). The base image is pinned by tag, not by digest; no pip hashes. | CI jobs `security` and `images` | 2 | 3 | 6 | Accepted |

## 4. Accepted and partial risks: decisions

Of the 18 rows, 13 are Covered, 4 are Accepted and 1 is Partial. Each Accepted row is a risk that is left on purpose; the last column says when to look at it again. The Partial row (15) is a mitigation that is chosen and not done yet.

| # | Status | L | I | Reason | Decision | Look at it again when |
|---|---|---|---|---|---|---|
| 3 | Accepted | 2 | 2 | A token has to be stolen first (TLS protects it in transit), and it works for 15 minutes at most. | **Accept:** short tokens limit the damage; a revocation list is not needed for this project. | A service needs instant logout. |
| 11 | Accepted | 1 | 3 | Needs control of Docker or the host, or of the gateway process itself, which must read its own key. The volumes and file modes of `tls-init` keep the other services out, but no test checks them. | **Accept** for this project. | `tls-init` or a `/certs` mount is changed, the stack is shared, or the certificates are close to one year old (they must then be made again). |
| 13 | Accepted | 3 | 2 | Anyone with a script; the block ends one minute after the script stops, and every client of a local deployment is the same address. | **Accept** for a local deployment. | Any shared deployment: put the gateway behind a known proxy, use the forwarded client address and add a global limit. |
| 14 | Partial | 3 | 2 | Anyone can send many requests; the stop ends when the flood ends. | **Mitigate:** a default limit per address for every route, sized with the Locust run (`locustfile.py`), and CPU and memory limits for the container. The timeouts and workers of the Social Service are to be raised with its owner. | Done when the default limit is set and `test_rate_limits.py` has a test for a route without its own limit. |
| 18 | Accepted | 2 | 3 | Needs a compromised package or image; known vulnerabilities are already caught in CI. | **Accept** for this project. | Before a shared deployment: pin the base image by digest and add pip hashes. |
