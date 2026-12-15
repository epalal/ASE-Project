# Threat Model: Social Service (Monster Tamers)

## 1. Data-flow diagram

```mermaid
flowchart LR
    User[User / game client]
    PlayerSvc[Player Service<br/>JWT issuer]
    Encounter[Encounter Service]
    Monster[Monster Service]

    subgraph AppBoundary["Social Service trust boundary"]
        direction LR
        API([Flask API<br/>player, friends, challenge routes])
        Auth([require\_player<br/>JWT validation])
        DB[(Player database)]
        Rules([Challenge rules<br/>winner calculation])
    end

    User -->|"HTTPS requests<br/>Bearer JWT, JSON, path IDs"| API
    API -->|"Invoke route after request"| Auth
    Auth -->|"Load public key; validate signature,<br/>issuer, audience, expiry, subject"| Auth
    PlayerSvc -.->|"Signs JWT with private key<br/>(public key configured in service)"| Auth
    Auth -->|"Authenticated player ID and username"| API

    API <-->|"Read/write profiles, friends,<br/>challenges"| DB

    API -->|"HTTPS + internal secret<br/>request friend teams"| Encounter
    Encounter -->|"Team IDs / error response"| API

    API -->|"HTTPS + internal secret<br/>request player monster collections"| Monster
    Monster -->|"Monster collections / error response"| API

    API -->|"Selected team data"| Rules
    Rules -->|"Winner result"| API

    API -->|"HTTPS response<br/>profile, friends, challenge, errors"| User

    classDef external fill:#fff,stroke:#333,stroke-width:1px;
    classDef process fill:#fff,stroke:#333,stroke-width:1px,rx:16,ry:16;
    classDef store fill:#fff,stroke:#333,stroke-width:2px;
    class User,PlayerSvc,Encounter,Monster external;
    class API,Auth,Rules process;
    class DB store;

    style AppBoundary fill:#fff,stroke:#c00,stroke-width:2px,stroke-dasharray:6 4
```

## 2. Assets, Attack Surfaces and Trust Boundaries

**Assets**

| ID | Asset |
|---|---|
| A1 | Player data: Player IDs, usernames, profile names, avatars, and faction values. |
| A2 | Friendship data: Friend relationships and associated player IDs. |
| A3 | Challenge data: Participants, host, status, and winner. |
| A4 | Team and monster data: Team membership and monster collections received from other services. |
| A5 | Secrets: JWT signing private key, JWT verification public key, `SOCIAL_ENCOUNTER_SECRET`, `SOCIAL_MONSTER_SECRET`, TLS certificates and private keys, and database credentials. |
| A6 | Database credentials (`player_app`, `player_admin`) and the Redis password |
| A7 | Data integrity: Correct ownership, friendships, teams, challenge outcomes, and database state. |
| A8 | Availability: The API, database, and dependent services should remain responsive |
| A9 | Integrity of the code and the container image |

**Attack surfaces**

| ID | Surface |
|---|---|
| AS1 | Public API: /players/me, /players/me/friends, and /players/<player_2_id>/challenge |
| AS2 | Authentication: Bearer tokens and JWT claims used to establish player identity. |
| AS3 | Request data: JSON bodies, profile fields, friend IDs, and player IDs in URL paths. |
| AS4 | Database: Reads and writes for profiles, friendships, and challenges, including concurrent requests. |
| AS5 | Internal-service calls: Requests to the Encounter and Monster Services, their responses, and the distinct credentials for each destination. |
| AS6 | Configuration and secrets: Environment variables and mounted files for the database path, JWT public key, internal secret, CA certificate, and server certificate and key. |
| AS7 | Runtime and deployment: Application exposure, TLS configuration, network access, and access to service and database files |
| AS8 | Runtime and deployment: Application exposure, TLS configuration, network access, and access to service and database files.
Dependencies and supply chain: Python packages, modules such as player_db, auth, and rules, the source repository, and the build/deployment pipeline. |

**Trust boundaries**
| ID | Boundary | What changes |
|---|---|---|
| TB0 | Internet/client | Player & Challenge Service: Incoming requests, tokens, path IDs, and JSON are untrusted until validated and authenticated. |
| TB1 | JWT issuer | API authentication: The Player Service signs tokens; this service relies on its configured public key and validates token signatures and claims. |
| TB2 | Social Service | Encounter Service: Team requests and responses cross a service boundary. `SOCIAL_ENCOUNTER_SECRET` and TLS configuration help establish trust. |
| TB4 | Social Service | Monster Service: Collection requests and responses cross a service boundary. `SOCIAL_MONSTER_SECRET` allows collection reads only; returned data should be validated. |
| TB3 | Application code | Database: Route code accesses persistent storage. Authorization checks, queries, and transactions must protect data integrity. |
| TB5 | Application | Challenge rules: Team data is passed to winner-calculation code; malformed or incomplete data should not produce an invalid result. |


## 3. STRIDE Model
| # | STRIDE | Where | Threat | Control (and limitation) | Test evidence | L | I | Risk | Status |
|---|---|---|---|---|---|---:|---:|---:|---|
| 1 | S — Spoofing | JWT authentication | A forged or invalid token is used to impersonate a player. | RS256 signature, issuer, audience, expiry, and required claims are validated. Security depends on protecting the signing key and configuring the correct public key. | `test_missing_token_is_unauthorized`; `test_invalid_token_is_unauthorized`; `test_player_get_returns_authenticated_player` | 2 | 3 | 6 | Covered for basic authentication cases |
| 2 | T — Tampering | Profile, friends, challenges, database | A player submits invalid profile data or changes records outside their authority. | Profile updates use the authenticated player ID and validate required fields, types, and non-empty printable names (1–24 chars). Friend IDs are validated as printable strings up to 64 chars. The route sets faction to `"red"` rather than accepting the submitted value. | `test_put_player_updates_authenticated_player`; `test_put_player_requires_name`; `test_put_player_rejects_empty_name`; `test_friends_list_and_add`; `test_friends_rejects_invalid_friend_id` | 2 | 2 | 4 | Covered |
| 3 | R — Repudiation | Profile, friendship, and challenge changes | A player disputes having performed an action. | Application state is persisted, but no audit logging or immutable action history is shown. | Not covered by tests | 2 | 2 | 4 | Accepted |
| 4 | I — Information disclosure | Challenge reads; API errors | A nonparticipant reads challenge details, or an internal failure exposes sensitive information. | The challenge `GET` route checks that the requester is a participant. Dependency HTTP errors, non-JSON responses, and timeouts return generic 502/504 JSON errors without internal details. | `test_challenge_get_returns_not_found`, `test_challenge_post_returns_502_on_upstream_error_or_bad_json`; participant authorization is not covered by tests | 1 | 2 | 2 | Partially covered |
| 5 | D — Denial of service | API; database; internal-service calls | Repeated requests or unavailable dependencies impair service availability. | Internal HTTP calls use a 3-second timeout and return 504 on timeout or 502 on failure. Requests over 10,000 bytes are rejected with 413. No rate limiting is enforced at the service level. | `test_challenge_post_returns_504_on_upstream_timeout`; `test_challenge_resolve_returns_504_when_monster_service_times_out`; `test_oversized_body_returns_413_json` | 2 | 2 | 4 | Partially mitigated |
| 6 | E — Elevation of privilege | Internal-service calls; configuration | A compromised Social Service uses its credentials to perform a Monster Service reward grant. | Social uses a distinct read-only credential at the Monster Service; the Monster Service denies that credential on `/internal/rewards`. Its separate credential to the Encounter Service cannot authenticate to Monster Service. | `monster_service/tests/test_monsters.py::test_social_secret_can_read_collections_but_cannot_grant_rewards`; `encounter_service/tests/test_team.py::test_encounter_to_monster_secret_cannot_call_social_only_route` | 2 | 3 | 6 | Mitigated |
| 7 | T — Tampering | Challenge creation and resolution | Concurrent requests create inconsistent challenges or resolve a challenge more than once. | Challenge resolution performs an atomic `UPDATE ... WHERE winner IS NULL` and returns 409 if the challenge was already resolved; `one_challenge_per_pair` enforces uniqueness per player pair. | `test_challenge_post_creates_challenge`; `test_challenge_get_resolves_pending_challenge`; `test_concurrent_resolve_returns_409` | 2 | 2 | 4 | Covered |
| 8 | I — Information disclosure | Authentication responses and logs | Tokens, internal secrets, or sensitive player data are exposed. | Authentication failures return a generic message. Logging and secret redaction behavior are not established by the code or tests. | Authentication response cases are covered by `test_missing_token_is_unauthorized` and `test_invalid_token_is_unauthorized`; log handling is not covered | 1 | 3 | 3 | Partially covered |

Scoring: L = likelihood and I = impact, each from 1 (low) to 3 (high). Risk = L × I. “Not covered” means the test suite does not demonstrate that control; it does not necessarily mean the control is absent elsewhere.
