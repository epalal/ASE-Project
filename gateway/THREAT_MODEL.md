# Threat model: API Gateway (Monster Tamers)

The gateway is the only public entry point of the backend (Lab 11): every request from the game goes through it. This model lists the threats against it, the control that stops each one, and the test or CI step that proves it.

**Scope.** Reviewed: `app.py`, `audit.py`, `compose.yaml`, `Dockerfile`, `.dockerignore`, `requirements*.txt`, `openapi.yaml`, the tests in `tests/`, the Bruno requests in `../tests/bruno/gateway` and the CI pipeline `../.github/workflows/ci.yml`. Not reviewed here: the code of the services behind the gateway (each has its own threat model), `tls-init` and the frontend. Where a row says "none", no test or CI step covers it.

**Status.** Covered: a control, and a test or CI step that fails without it. Partial: a control with a stated limit, or a control without a test. GAP: no control.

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
    gw -->|"6 rate-limit counters, no password, no TLS"| rl
    certs -->|"7 TLS key and CA"| gw
    gw -->|"8 audit log and access log on stdout"| logs
    tls -.->|"9 makes the certificates"| certs
    img -.->|"10 build"| TB1
```

## 2. Assets, attack surfaces and trust boundaries

**Assets**

| ID | Asset |
|---|---|
| A1 | Player data that passes through the gateway: accounts, collections, teams, encounters |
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
| AS2 | The protected routes: `/team`, `/challenges`, `/encounters`, `/encounters/{id}`, `/encounters/{id}/action`, `/collection` (the gateway passes the JWT on; the services check it) |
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
| TB2 | Gateway to the services and to Redis | The gateway checks each service's certificate against our CA; the services trust nothing the gateway says about the player, only the JWT. The Player Service shares a network only with the gateway; the Monster and Encounter Services share the `default` network with each other and with their databases |
| TB3 | Containers to the host | Whoever controls Docker or the host controls the keys and the logs |
| TB4 | Build to runtime | Third-party code enters the image |

## 3. STRIDE threats

| # | STRIDE | Where | Threat | Control (and limit) | Test | Status |
|---|---|---|---|---|---|---|
| 1 | S | AS1, flow 3 | Someone guesses a player's password through the gateway. | `/auth` is limited to 20 a minute per address; behind it the Player Service locks an account after 5 wrong passwords (its row 1). | `tests/test_gateway.py`: `test_a_rate_limited_request_is_recorded_as_denied` (21 logins, the last one 429, with the real limiter in memory) | Covered |
| 2 | S, I | AS2, flows 4, 5 | A client with no token, a forged one, or another player's, reaches protected data. | The gateway passes the `Authorization` header on and never trusts it itself; the services check the signature, expiry and owner. The gateway records `-` as the user on these routes, so its log never claims an identity it did not check. | Bruno `../tests/bruno/gateway/encounter`: `05` (no token, 401), `07` (another player's monsters, 400), `13` and `22` (another player's encounter, 404); `tests/test_gateway.py`: `test_a_protected_route_does_not_claim_an_identity` | Covered |
| 3 | S, E | Flows 1, 4, 5 | Someone who steals a token acts as the player until it expires. | Tokens last at most 15 minutes (Player Service); the gateway has no revocation list. | none at the gateway | Partial |
| 4 | T, I | Flows 1, 2 | Someone on the network reads or changes passwords and tokens between the browser and the gateway. | The gateway only speaks HTTPS, with a certificate from our development CA (tls-init); it is published on 127.0.0.1 only. | CI job `integration`: the gameplay script trusts only our CA, and checks that without it the gateway is refused (`SSLError`) | Covered |
| 5 | S, T, I | Flows 3 to 5 | A fake internal service receives passwords or tokens from the gateway. | Every call checks the service's certificate against `CA_CERT_PATH`; the gateway refuses to start when a service URL is not `https://`. No test makes the gateway call a server whose certificate comes from another CA. | `tests/test_gateway.py`: `test_the_gateway_does_not_start_with_a_plain_http_service_url` | Partial |
| 6 | T | AS1 to AS3 | A client sends a hostile body to break the gateway or the services behind it. | The body must be a JSON object: empty bodies, `NaN`, `Infinity`, lists and very deep nesting get 400 before anything is forwarded; bodies over 10 KB get 413. A number like `1e999` is forwarded and refused by the service. | `tests/test_rate_limits.py`: `test_gateway_rejects_nan_oversized_and_path_traversal`; `tests/test_gateway.py`: `test_very_deep_json_is_refused_without_reaching_a_service` | Covered |
| 7 | T | AS2, AS3 | A crafted ID or file name in the URL reaches another route of a service. | An ID or file name must be printable, at most 128 characters, with no `/`, `\` or `..`, and not `.`; it is then URL-encoded. `{id}` of `/monsters` must be a number. | `tests/test_rate_limits.py`: `test_gateway_rejects_nan_oversized_and_path_traversal`, `test_a_single_dot_is_not_a_valid_id_or_file_name` | Covered |
| 8 | R | Gateway | A client denies a request, or an attack leaves no trace of who, what, when and the result. | `audit.py` writes one JSON line per request (not `/health`) with the time, method, path, status, outcome and address; `/account` and `/auth` record the claimed username. 401, 403 and 429 are recorded as `denied`. | `tests/test_gateway.py`: `test_a_login_is_recorded_with_user_and_outcome`, `test_a_registration_records_the_claimed_name`, `test_a_rate_limited_request_is_recorded_as_denied`, `test_the_health_check_is_not_recorded`, `test_the_line_reaches_stdout_without_any_logging_setup` | Covered |
| 9 | T, R | AS1, logs | An attacker puts a newline or a very long value in a field to forge or flood a log line. | `json.dumps` with ASCII escaping; every value cut to 64 characters. | `tests/test_gateway.py`: `test_a_newline_cannot_forge_a_second_line`, `test_a_long_value_is_cut_in_the_audit_line` | Covered |
| 10 | T, R | AS7 | Someone who controls Docker or the host edits or deletes audit lines. | none: the logs stay with the container runtime. | none | GAP |
| 11 | I | Flow 8 | A reader of the audit log learns passwords or tokens. | Only chosen fields are written, never bodies or headers; a username that does not look like one is written as `?`. A secret typed as a username, or put in a URL, would be written (cut to 64 characters). | `tests/test_gateway.py`: `test_no_password_or_token_is_written`, `test_a_name_that_does_not_look_like_a_name_is_hidden` | Covered |
| 12 | I | Flow 8 | A secret placed in a URL ends up in the gunicorn access log. | `--access-logfile -` writes the request line, outside the cut and format of row 9. The game never puts secrets in URLs. | none | Partial |
| 13 | I | Flows 3 to 5 | A client reads internal details that a service put in an error answer. | An error without `message` is reshaped as `upstream_error`; an answer that is not JSON becomes a generic 502. Other fields of a service's error are passed on unchanged. | none | Partial |
| 14 | I | AS6, flow 7 | Another process or container reads the gateway's TLS key. | The key is in the gateway's own volume, mounted read-only, readable through group 10000. No key can enter the image: `.dockerignore` excludes `*.pem`, `*.key` and `.env`, and Trivy scans every built image for secrets. File permissions inside the volume come from tls-init, not reviewed here. | CI jobs `images` (Trivy on the image, a private key fails it) and `secrets` (the repository) | Partial |
| 15 | I | Flow 2 | A malicious website reads the gateway's answers from a player's browser. | The CORS header echoes only the frontend's origins (`FRONTEND_ORIGIN`, `https://localhost:8080`, `https://127.0.0.1:8080`); any other origin gets the frontend's. Credentials mode is off, and the JWT is sent by the game, not as a cookie. The two localhost origins are written in the code, so they stay in any deployment. | `tests/test_rate_limits.py`: `test_gateway_allows_localhost_and_loopback_frontend_origins` | Partial |
| 16 | D | AS1 to AS3 | A client sends huge bodies to use up memory. | `MAX_CONTENT_LENGTH` of 10 000 bytes: 413 before the body is read. | `tests/test_rate_limits.py`: `test_gateway_rejects_nan_oversized_and_path_traversal` | Covered |
| 17 | D | AS1 | A script floods registration or login and blocks them for everybody. | 20 a minute per address on each route. The gateway is published on 127.0.0.1, so every client of this deployment comes from the same address: one script can block registration and login for everybody for up to a minute. No global limit. | `tests/test_rate_limits.py`: `test_account_creation_is_limited_per_ip`; `tests/test_gateway.py`: `test_a_rate_limited_request_is_recorded_as_denied` | Partial |
| 18 | D | AS2, AS3 | A client floods routes without a gateway limit, or slow services hold the gateway's 8 threads. | 30 a minute on `/monsters` and `/collection`; the Encounter Service limits new encounters to 10 a minute per player itself. A 3-second timeout on each call to a service. No limit on the other routes, no CPU or memory limits on the container. | `tests/test_rate_limits.py`: `test_monster_catalog_is_limited_per_ip`, `test_collection_limit_is_separate_from_catalog_limit` | Partial |
| 19 | D | AS5, flow 6 | If the rate-limit Redis stops, the limited routes stop too. | With the library's default settings a storage error is not ignored, so `/account`, `/auth`, `/monsters` and `/collection` fail with 500 rather than run without a limit (fail closed). Not tested. | none | Partial |
| 20 | T, I | AS5 | Someone who reaches the rate-limit Redis resets the counters or reads client addresses. | Only the gateway and Redis are on the internal network `gateway-rate-limit`; no published port; Redis runs as `redis`. Redis requires a password, listens only on its TLS port (`--port 0`), and the gateway checks its certificate and name. | `tests/test_redis_settings.py` (configuration only; the running stack is not tested) | Partial |
| 21 | S, E | TB2 | Another container calls the Player Service directly and skips the gateway's limits. | The Player Service is only on `gateway-player-net` (shared with the gateway) and its own private networks, and publishes no port. | CI job `integration`, step "Verify that only the gateway can reach the Player Service" (the gateway reaches it; the Monster and Encounter Services cannot resolve it; no published port) | Covered |
| 22 | E, T | TB1 | An attacker who runs code in the gateway changes it to capture passwords, or gains more rights. | The process runs as `appuser`; the code is owned by root; the filesystem is read-only (only `/tmp` is writable, in memory); all Linux capabilities are dropped; `no-new-privileges` is set. | CI job `integration`, steps "Verify all containers run as non-root" and "Verify the gateway and Player Service containers are locked down" | Covered |
| 23 | T | AS8, TB4 | A vulnerable or malicious package or base image enters the gateway. | Exact versions of the 4 packages the gateway uses (`Flask`, `requests`, `gunicorn`, `Flask-Limiter`); test tools only in `requirements-dev.txt`; `apt-get upgrade` at build. CI runs pip-audit and Bandit (job `security`) and Trivy on the image and the Dockerfile (job `images`). The base image is pinned by tag, not by digest; no pip hashes. | CI jobs `security` and `images` | Partial |

## 4. Ratings and decisions

The rating is the risk left after the control. Likelihood: high = anyone with a script; medium = a logged-in user or some skill; low = needs a foothold inside first. Impact: high = data leaked or the game stopped for everybody; medium = one player affected or a short stop; low = little information, nothing lost for good.

| # | Likelihood | Impact | Why | Decision |
|---|---|---|---|---|
| 3 | Medium | Medium | A token has to be stolen first (TLS protects it in transit), and it works for 15 minutes at most. | Accept: short tokens limit the damage; a revocation list is not needed for this project. |
| 5 | Low | High | Needs control of the network or the CA inside Docker. | Mitigate: add a test where a service presents a certificate from another CA and the gateway answers 502. |
| 10 | Low | Medium | Needs control of the host; the evidence could be lost for good. | Accept for this project. Before production, send the logs to an append-only collector. |
| 12 | Low | Medium | Needs a secret in a URL, which the game never sends. | Mitigate: a gunicorn access log format with the path only, without the query string. |
| 13 | Medium | Low | Needs a service error that contains internal details; ours send only `error` and `message`. | Mitigate: pass on only `error` and `message` from a service's error. |
| 14 | Low | High | Needs a foothold in Docker or the host; the key would let someone pretend to be the gateway. | Mitigate: review the file permissions tls-init gives to each volume. |
| 15 | Low | Medium | An attacker page would need one of the allowed origins. | Mitigate: take the allowed origins only from configuration. |
| 17 | High | Medium | Anyone with a script; the block ends one minute after the script stops. | Accept for a local deployment, where every client is on the same computer. Before any shared deployment, put the gateway behind a known proxy, use the forwarded client address, and add a global limit. |
| 18 | High | Medium | Anyone can send many requests; the stop ends when the flood ends. | Mitigate: a default limit for every route and CPU and memory limits for the container. |
| 19 | Low | High | Needs Redis to stop; login and registration would stop for everybody. | Mitigate: test with Redis stopped, to confirm the fail-closed behaviour on purpose. |
| 20 | Low | Medium | Needs a foothold on the gateway's network first. | Accept for this project; the password and TLS are in place. Move the password from an environment variable to a Docker secret before any shared deployment. |
| 23 | Low | High | Needs a compromised package or image; known vulnerabilities are already caught in CI. | Mitigate: pin the base image by digest and add pip hashes. |
