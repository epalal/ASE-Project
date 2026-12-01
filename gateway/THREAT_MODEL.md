# Threat model: API Gateway (Monster Tamers)

## 1. Data flow diagram

```mermaid
flowchart LR
    u(["Client or frontend"])

    subgraph TB2["TB2: Compose default network"]
        subgraph TB1["TB1: gateway container"]
            gw["gateway :5005<br/>published on 127.0.0.1"]
        end
        svc["player-service :5001"]
        enc["encounter-service :5003<br/>code not reviewed"]
        mon["monster-service :5002<br/>code not reviewed"]
    end

    subgraph TB5["TB5: gateway-rate-limit network, internal"]
        redis[("rate-limit-store<br/>Redis, no password")]
    end

    subgraph TB3["TB3: secrets and logs managed by the host"]
        gwc[("gateway-certs")]
        logs[("container logs")]
    end

    tls["tls-init<br/>not defined in these files"]
    img["TB4: build<br/>base images and packages"]

    u -->|"1 HTTPS: credentials or Bearer JWT"| gw
    gw -.->|"2 HTTPS response, JWT after login"| u
    gw -->|"3 HTTPS, CA verified: /account, /login"| svc
    gw -->|"4 HTTPS, JWT forwarded"| enc
    gw -->|"5 HTTPS: catalog, assets, collection"| mon
    gw -->|"6 rate-limit counters, no TLS"| redis
    gwc -->|"7 CA and TLS key"| gw
    gw -->|"8 audit and access log"| logs
    tls -.->|"9 expected to create certificates"| gwc
    img -.->|"10 build and pull"| gw
```

## 2. Assets, Attack Surfaces and Trust Boundaries

**Assets**

| ID | Asset |
|---|---|
| A1 | User accounts and player data that pass through the gateway |
| A2 | Passwords in transit |
| A3 | Issued JWTs |
| A4 | TLS private key and CA trust |
| A5 | Availability of the API |
| A6 | Evidence: who did what, and when |
| A7 | Integrity of the code and the container image |
| A8 | Rate-limit counters |

**Attack surfaces**

| ID | Surface |
|---|---|
| AS1 | `POST /account` and `POST /login` (no authentication) |
| AS2 | Other routes: team, challenges, encounters, monsters, assets, collection |
| AS3 | Health route and unknown paths |
| AS4 | Redis, from the rate-limit network |
| AS5 | Certificate volume and environment variables |
| AS6 | Container logs |
| AS7 | Dependencies, base images, build context, repository and pipeline |

**Trust boundaries**

| ID | Boundary | What changes |
|---|---|---|
| TB1 | Client, to the gateway | Input is untrusted; the caller is unknown |
| TB2 | Gateway to internal services | Their identity must be checked; their answers cross back to the client |
| TB3 | Container to host-managed secrets and logs | Whoever controls the host or Docker controls these |
| TB4 | Build, to what runs | Third-party code enters the image |
| TB5 | Gateway to Redis | Whoever reaches Redis can change the counters |

## 3. STRIDE Threat Model

**Covered:** a control and an automated test that fails without it. **Partial:** a control with a stated limit, or a control or part of it with no test found. **GAP:** no control.

Tests marked **(G)** are in `tests/test_gateway_audit.py`. No other gateway tests were reviewed. A test proves only what it asserts. "Flow" numbers refer to the diagram above.

| # | STRIDE | Where | Threat | Control (and limit) | Test | Status |
|---|---|---|---|---|---|---|
| 1 | S | Flows 1 and 3 | An attacker guesses or reuses passwords and logs in as a player (A1, A3). | `/login` is limited to 20 per minute per source address. No per-account limit. Password checks belong to the Player Service. | (G) `test_a_rate_limited_request_is_recorded_as_denied` expects 429; not run with the real Flask-Limiter | Partial |
| 2 | T, I | Flows 1 to 5 | An attacker on the network reads or changes credentials and tokens (A2, A3). | The gateway serves TLS and verifies internal certificates with the CA. Client-side certificate checking is unverified. | none found | Partial |
| 3 | T | Flow 1 | A client sends malformed or hostile input to break the gateway or reach the services (A5). | JSON object required, `NaN` rejected. In local runs, 9999 `[` returns 500 and the number `1e999` returns 502. | none found | Partial |
| 4 | T | gateway | An attacker who gets code execution rewrites the application files (A7). | none: the `Dockerfile` gives `appuser` ownership of the code. | none | GAP |
| 5 | T | TB4 | A compromised or vulnerable package or base image enters the service (A7). | Direct dependencies pinned. Base images (`python:3.12-slim`, `redis:7-alpine`) are not pinned by digest, transitive dependencies are not locked, no scan or pipeline reviewed. The image installs database, JWT and test packages that `app.py` does not import. | none found | Partial |
| 6 | R | gateway | A client denies a request, or an attack on any route leaves no evidence of who did what (A6). | **Audit log:** `audit.py` writes one JSON line to stdout after every request except the health route. `/account` and `/login` record the **claimed** username; other routes record `-`, because the gateway does not verify the token. | (G) `test_a_login_is_recorded_with_user_and_outcome`, `test_the_line_reaches_stdout_without_any_logging_setup` | **Covered** (was GAP) |
| 7 | T, R | AS1, AS2, logs | An attacker puts a newline or a very long value in a field to forge or flood a log line (A6). | `json.dumps` with ASCII escaping; every value cut to 64 characters. The cut has no gateway test. | (G) `test_a_newline_cannot_forge_a_second_line` | Partial |
| 8 | T, R | Log store | Someone with control of the host or container runtime edits or deletes the audit lines (A6). | none: logs stay with the container runtime; no external collector or retention rule. | none | GAP |
| 9 | I | Flow 8 | A reader of the audit log obtains passwords or tokens (A2, A3). | Only selected fields are logged, never bodies or headers; a badly formed username is recorded as `?`. A secret typed as a username or placed in a URL path would be logged (cut to 64 characters). | (G) `test_no_password_or_token_is_written`, `test_a_name_that_does_not_look_like_a_name_is_hidden` | Partial |
| 10 | I | AS5 | Another process or container reads the gateway TLS key (A4). | A dedicated certificate volume, mounted read-only. The container joins group 10000; permissions inside the volume are unverified. | none found | Partial |
| 11 | D | Flow 1 | A client sends a huge body to use up memory (A5). | `MAX_CONTENT_LENGTH` of 10 000 bytes. | none found for the gateway | Partial |
| 12 | D | Flows 1 and 3 | A script floods registration or login through the gateway and exhausts its threads or the Player Service behind it (A5). | `/account` and `/login` are limited to 20 per minute per source address, each. No global limit; direct calls from the network skip it. | (G) `test_a_rate_limited_request_is_recorded_as_denied` (`/login` only; not run with the real Flask-Limiter) | Partial |
| 13 | D | Flows 1 and 3 | A script creates unlimited accounts through the gateway and fills the database (A5, A1). | `/account` is limited to 20 per minute per source address. This still allows many accounts per day; no quota. | none found | Partial |
| 14 | E | gateway | An attacker with code execution gains root in the container or on the host (A7). | The process runs as `appuser`. No `cap_drop`, `no-new-privileges`, read-only filesystem or resource limits. | none found | Partial |
| 15 | S, E | Flows 1 and 4 | Someone who steals a token keeps acting as the player (A3). | The gateway only forwards the token; it has no revocation or check of its own. Expiry depends on the downstream services. | none found | Partial |
| 16 | D | gateway | One client uses up the limit and blocks login or registration for others who appear with the same address, for example behind a proxy or Docker address translation (A5). | none: the key is `remote_addr`. The address actually seen in this deployment is unverified. | none found | GAP |
| 17 | D | Flow 6, Redis | If Redis stops or fills up, the limited routes, including login and registration, may fail (A5, A8). | A start-up health check. No fallback or failure policy is configured; the library behaviour was not tested. | none found | Partial |
| 18 | D | AS2, flows 4 and 5 | A client floods routes with no limit, or slow or large upstream answers occupy the 8 gateway threads (A5). | 10 000-byte request limit; 3-second upstream timeout (not a total deadline); 30 per minute on `/monsters` and `/collection` only. Response size is not limited. | none found | Partial |
| 19 | S, E | Flow 3 | A compromised container on the same network calls the Player Service directly and skips the gateway limits (A1, A5). | none: no network separation or authentication of the calling service. | none found | GAP |
| 20 | S, E | AS2, flows 4 and 5 | A client without a valid token, or with another player's ID, reaches protected data through the gateway (A1, A3). | The gateway forwards `Authorization` and leaves every check to the downstream services, which were not reviewed. | none found | Partial |
| 21 | I | Flows 3 to 5 | A client reads internal details that a downstream service puts in an error body (A7). | Bodies with `error` but no `message` are reshaped. In a local run, a body with `error`, `message` and an extra `debug` field was forwarded unchanged. | none found | Partial |
| 22 | T | AS2 | A client uses a crafted ID or file name to reach another downstream route (A1, A7). | `_safe_path_segment` rejects slashes, backslashes and `..`, then encodes. A single `.` passes: `/encounters/%2e` was sent to `/encounters/`. | none found | Partial |
| 23 | T, I | AS4, flow 6 | An attacker who reaches Redis reads client addresses or resets the counters (A8, A5). | Only the gateway and Redis join the internal network in the reviewed file; no published port; Redis runs as `redis`. No password or TLS. | none found | Partial |
| 24 | S, I | Flows 3 to 5 | A fake internal service receives credentials or tokens from the gateway (A2, A3). | HTTPS default URLs and certificate verification against the CA. The code does not reject an `http://` URL set by configuration. | none found | Partial |
| 25 | I | Flow 2 | A malicious website reads gateway responses from a browser (A1, A3). | Only configured and localhost origins are echoed; credentials mode is not enabled. The localhost origins are fixed in the code, so they remain in any deployment. | none found | Partial |

## 4. Ratings of GAP and Partial rows

The rating is the risk left after the existing control.

- **Likelihood:** high = anyone with a script, today; medium = a logged-in user, or some skill and luck; low = needs a foothold inside.
- **Impact:** high = personal data leaked or service stopped for everybody; medium = one user's data or a short stop; low = little information, nothing lost for good.

The decisions are proposals until the project owner confirms them. "Review" says when to look again.

| # | Likelihood | Impact | Why (one line) | Decision |
|---|---|---|---|---|
| 12 | medium | high | Needs many source addresses or a position on the network; a stop affects everybody. | **Mitigate:** test both limits and add a global limit. |
| 1 | medium | medium | The gateway slows guessing, but 20 tries per minute per address remain. | **Mitigate:** add a per-account limit and test it with the real limiter. |
| 13 | medium | high | One address can still create thousands of accounts a day; a full volume stops the service. | **Mitigate:** add a quota or a daily limit and monitor disk space. |
| 10 | low | high | Needs a foothold; the TLS key would allow impersonating the gateway. | **Mitigate:** check file permissions and `tls-init`. |
| 2 | low | medium | An attack needs a client or proxy that trusts a wrong certificate. | **Mitigate:** test with an untrusted CA. |
| 3 | high | low | Anyone can trigger the 500 or 502; one request does not stop the gateway. Floods are rows 12 and 18. | **Mitigate:** return 400 and add hostile-input tests. |
| 4 | low | high | Needs code execution first; changed code could capture every password. | **Mitigate:** keep code owned by root and read-only for `appuser`. |
| 5 | medium | high | Weaknesses in dependencies appear over time and run where credentials pass. | **Mitigate:** scans in CI, remove unused packages, lock versions, pin image digests. |
| 8 | low | medium | Needs host access; the evidence can be lost for good. | **Accept** for the lab. Before production, send logs to an append-only collector. |
| 9 | low | medium | Needs log access and a user mistake; one credential may be exposed. | **Accept.** Restrict log access; review when a field or route is added. |
| 14 | low | high | Needs code execution and a further weakness. | **Mitigate:** drop capabilities, set `no-new-privileges` and resource limits. |
| 15 | medium | medium | A token must be stolen; it affects one user while it is accepted. | **Accept** for the lab; verify that downstream services reject expired tokens. |
| 16 | high | high | If clients share an address, one script can lock everybody out of login. | **Mitigate:** check the address seen in the deployment; configure trusted proxy headers only behind a known proxy. |
| 17 | low | high | Needs a Redis failure or access to it; login could stop for everybody. | **Mitigate:** test with Redis down and choose the behaviour on purpose. |
| 18 | high | medium | Anyone can send many requests; the stop ends when the flood ends. | **Mitigate:** add limits and cap response size. |
| 19 | low | high | Needs a foothold in the network; it removes the rate limit. | **Mitigate:** separate networks so that only the gateway reaches the services, and only the Player Service reaches its database. |
| 20 | medium | high | Depends on code not reviewed; one missing check could expose many players. | **Mitigate:** test each protected route with no token, a bad token and another player's ID. |
| 21 | medium | low | Needs a downstream error that contains details. | **Mitigate:** forward only `error` and `message`, with fixed text for 5xx. |
| 22 | high | low | Easy to send; the observed case only reaches the list route with the same token. | **Mitigate:** reject `.` and validate the ID format. |
| 23 | low | medium | Needs access to the gateway or Redis network. | **Accept** for the lab. Review before production or if another container joins the network. |
| 24 | low | high | Needs control of configuration, the CA or the network. | **Mitigate:** require `https` and test with an untrusted certificate. |
| 25 | low | medium | The attacker page would need an allowed origin and a token. | **Mitigate:** take all origins from configuration. |
| 7 | low | low | Newlines are tested; only the length cut is not. | **Mitigate:** add a test for long values. |
| 11 | low | medium | The limit exists; only its test is missing. | **Mitigate:** add a test that expects 413. |