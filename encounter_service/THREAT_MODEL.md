# Threat model: Encounter Service

This is the threat model of the Encounter Service as it runs on `main`, made with the STRIDE method from Lab 11. It says what an attacker could go after and where they could get in, and for each threat it gives the control that stops it and the test that shows the control works. `docs/architecture.md` describes the rest of the system.

Of the 20 threats in section 3, 15 are covered, 4 are partly covered and 1 is a gap we accept. Section 4 rates those five, and row 15, the top gap we closed during Lab 11.

## 1. Data flow diagram

```mermaid
flowchart LR
  player(["Player: browser or Bruno"])
  tls["tls-init: runs once at start-up"]

  subgraph TB1["TB1: the only published entry point"]
    gw["API Gateway :5005"]
  end

  subgraph TB2["TB2: Docker network, every service checks every token itself"]
    ps["Player Service: signs login tokens"]
    es["Encounter Service :5003"]
    ms["Monster Service :5002"]
    ss["Social Service :5006: friend challenges"]
  end

  subgraph TB4["TB4: data at rest"]
    edb[("encounter-db: PostgreSQL")]
  end

  player -->|"1 HTTPS: username and password"| gw
  gw -->|"2 HTTPS: the same credentials"| ps
  ps -.->|"3 RS256 login token, 15 minutes"| player
  player -->|"4 HTTPS: a request with the Bearer token"| gw
  gw -->|"5 HTTPS: the same request and the same token"| es
  es -->|"6 HTTPS and X-Internal-Secret: monsters, catalogue, rewards"| ms
  es -->|"7 TLS verify-full and its own login: teams and encounters"| edb
  tls -.->|"8 files in volumes: certificates, token public key, data key"| es
  ss -->|"9 HTTPS and X-Internal-Secret: a player's team"| es
```

The arrow numbers are the ones in the "Where" column of section 3. The boxes are trust boundaries TB1, TB2 and TB4; TB3 is arrow 6, TB6 is arrow 9, and TB5 (the build) is not drawn.

## 2. Assets, attack surfaces and trust boundaries

### Assets: what an attacker could go after

| ID | Asset | What it covers |
|---|---|---|
| A1 | Fair results | The outcome of each encounter (chances, roll, result) and the reward it gives. |
| A2 | The players' data | Each player's team and encounter history in encounter-db, including the snapshots of the monsters. |
| A3 | Secrets | The encounter-db passwords, distinct `SOCIAL_ENCOUNTER_SECRET` and `ENCOUNTER_MONSTER_SECRET`, the data key and the service's TLS key. The token public key and the CA certificate must not be replaced. |
| A4 | Availability | The service answers the players. |
| A5 | Evidence | The stored encounters, which say who played what, when, with which result and reward. |

### Attack surfaces: where an attacker could get in

| ID | Surface | Details |
|---|---|---|
| AS1 | The public endpoints, through the gateway | `GET` and `PUT /team`, `GET /challenges`, `POST /encounters`, `POST /encounters/{id}/action`, `GET /encounters`, `GET /encounters/{id}`. |
| AS2 | The Monster Service's answers | The service trusts them for the monsters a player owns and their stats. |
| AS3 | encounter-db | On the Docker network, port 5432, not published. |
| AS4 | The supply chain | The libraries, the base images, the repository and the CI pipeline. |
| AS5 | The component-test setup | `compose.encounter.yaml` publishes port 5003 and the two stubs, only on `127.0.0.1` and only for tests. |
| AS6 | The internal route `GET /internal/friend_team` | Only on the Docker network, never through the gateway. Only the Social Service has `SOCIAL_ENCOUNTER_SECRET` to read a player's team. |

### Trust boundaries: where the level of trust changes

| ID | Between | What protects it |
|---|---|---|
| TB1 | The internet and our system | Only the gateway is published, over HTTPS. |
| TB2 | The gateway and the Encounter Service | The service does not rely on the gateway. It checks every token itself: the signature, RS256 only, `exp`, `iss`, `aud` and `sub`. |
| TB3 | The Encounter Service and the Monster Service | HTTPS with certificates from our own authority, and `ENCOUNTER_MONSTER_SECRET` on the `/internal` calls. |
| TB4 | The Encounter Service and encounter-db | TLS with `verify-full`, the service's own login (`encounter_app`) instead of the administrator's, and encrypted snapshots. |
| TB5 | The build and the running system | Secrets are made at start-up by tls-init and `.env`, never committed or put in an image. CI scans the code, the libraries, the images and the repository. |
| TB6 | The Social Service and the Encounter Service | HTTPS with certificates from our own authority, and `SOCIAL_ENCOUNTER_SECRET` on `/internal/friend_team`, read once at start-up and compared in constant time. |

## 3. STRIDE threats

Each row is one threat, the arrow of the diagram where it happens, and the control that stops it. The status is Covered when a test proves the control, Partial when the control has a known limit or no test yet, and Gap when this service has no control.

| # | Type | Where | Threat | Control | Status |
|---|---|---|---|---|---|
| 1 | Spoofing | Arrows 4, 5 | Someone calls the API as another player with no token or a forged one: no signature (`alg: none`), another key, or HS256 with the public key as the secret. | The service checks every token: RS256 only, the signature, and `exp`, `iss`, `aud` and `sub` are required. A 401 carries `WWW-Authenticate: Bearer` (Lab 10). | Covered |
| 2 | Spoofing | Arrow 6 | A fake Monster Service inside the network answers the Encounter Service, for example to say that a player owns very strong monsters. | HTTPS with certificates from our authority; any other certificate is refused (Lab 8). | Covered |
| 3 | Tampering | Arrows 4, 5 | A player sends the result, the roll or the reward instead of letting the server decide. | The client sends only the challenge and the action. The server computes the chances from the Monster Service's stats and rolls with the secure generator (design rule 4). | Covered |
| 4 | Tampering | Arrows 4, 5 | Hostile input: a huge body, `NaN`, `1e999`, control characters, very long IDs. | A 10 KB limit, whole numbers in range, and printable IDs of at most 64 characters. Bad input is refused, never cleaned (Lab 8). | Covered |
| 5 | Tampering | Arrows 5, 6 | A double click or a retry plays one encounter twice and doubles the reward. | One conditional update closes the encounter, and the Monster Service records each encounter ID (design rule 4). | Covered |
| 6 | Tampering | Arrow 6 | A player ID with special characters changes which Monster Service address is called. | The player ID is encoded before it goes into the URL. | Covered |
| 7 | Tampering | Arrow 7 | Someone with access to the database changes a stored snapshot. | Fernet is authenticated encryption, so a changed value cannot be decrypted (Lab 8). | Partial: no test yet |
| 8 | Repudiation | Encounter Service | A player says they never played an encounter, or that a reward was never given. | Every encounter is stored with its player, `created_at`, `closed_at`, the action, the roll, the result and `reward_status`. | Covered |
| 9 | Repudiation | Arrows 4, 5 | Refused requests (401, 404, 409) leave no record in this service. | None in this service. The gateway's audit log records every request with its path, status and address, but not the player. | Gap |
| 10 | Information disclosure | Arrows 4, 5 | A player reads another player's team or encounters. | The player ID comes only from the token. Another player's encounter answers 404, like one that does not exist (design rule 2). | Covered |
| 11 | Information disclosure | Arrow 7 | A copy of the database or of a backup shows the players' monsters. | The team and wild snapshots are encrypted with Fernet. The key is in the service's own volume, never in the database (Lab 8). | Covered |
| 12 | Information disclosure | Arrows 5, 6, 7 | Someone on the Docker network reads the traffic. | HTTPS between services, and TLS with `verify-full` to the database, which accepts only TLS connections (Lab 8). | Partial |
| 13 | Information disclosure | Build and run | A key or a password is committed, or a library or an image has a known vulnerability. | Secrets are made at start-up and never committed. CI runs Bandit, pip-audit and Trivy on the images, the Dockerfiles and the repository, and fails on a fixable critical or high finding (Lab 9). Image findings with no published fix stay until Debian or Alpine releases one; section 7.3.3 of the report lists them. | Covered |
| 14 | Information disclosure | Arrows 4, 5 | An error answer shows internal details such as a stack trace or SQL. | Every error, including a crash, becomes `{"error", "message"}`. | Covered |
| 15 | Denial of service | Arrows 4, 5 | A script opens encounters or calls the API thousands of times a second. | A player can open at most 10 encounters a minute; the 11th gets 429 `too_many_requests` before any call to the Monster Service. The count comes from encounter-db, so it holds for every worker. | Covered (it was the top gap) |
| 16 | Denial of service | Arrow 6 | A slow or stopped Monster Service blocks the Encounter Service. | A 3-second timeout, then 502 or 504. A won reward waits as `pending` and is sent again every 30 seconds in the background, and before the next encounter. A round that crashes does not stop the next ones. | Covered |
| 17 | Elevation of privilege | Arrows 4, 5, 6 | A player plays someone else's encounter, or puts someone else's monsters in their team. | Authorization by ownership: the team and the encounters belong to the player in the token, and the Monster Service confirms which monsters the player owns. There are no roles, because the requirements only have players. | Covered |
| 18 | Elevation of privilege | Arrows 4, 5 | A stolen token is used until it expires. | Tokens last 15 minutes and `exp` is always checked (Lab 10). They cannot be revoked. | Partial |
| 19 | Elevation of privilege | Encounter Service | Someone who takes over the service process, through a bug in the code or a library, writes files or gains more privileges. | The container runs as a normal user (`encounter`), never as root, and the code belongs to root, so the process cannot change it. Unlike the gateway and the Player Service, the container can still write to its filesystem (for example `/tmp`) and has no dropped capabilities or `no-new-privileges`. | Partial |
| 20 | Information disclosure | Arrow 9 | A container on the Docker network, or anyone who reaches port 5003, reads any player's team through `/internal/friend_team`. | The gateway never routes `/internal` paths, and the route accepts only `SOCIAL_ENCOUNTER_SECRET`; the Monster credential is refused (design rule 3). | Covered |

### The tests behind each row

Test paths are relative to `encounter_service/`, and the Bruno requests are in `tests/bruno/` at the root of the repository.

| # | Tests |
|---|---|
| 1 | `tests/test_team.py`: `test_an_unsigned_token_is_refused`, `test_a_token_signed_with_the_public_key_as_a_shared_secret_is_refused`, `test_a_token_not_signed_by_the_player_service_is_refused`. Bruno `encounter/03`, `04`, `encounter-security/12`, `13` |
| 2 | `tests/test_tls.py::test_a_server_with_a_certificate_from_another_authority_is_refused` |
| 3 | `tests/test_action.py`: `test_an_attack_that_wins_raises_the_team_stats`, `test_an_attack_that_loses_gives_nothing`. `tests/test_rules.py` |
| 4 | `tests/test_hostile_input.py`. Bruno `encounter-security/02` to `11` |
| 5 | `tests/test_race.py::test_a_second_click_while_the_first_is_being_rewarded_gets_nothing`, `tests/test_action.py::test_a_finished_encounter_cannot_be_played_again`. Bruno `encounter/20` |
| 6 | `tests/test_http_monster_client.py::test_a_player_id_cannot_change_which_address_is_called` |
| 7 | None yet |
| 8 | `tests/test_history.py::test_every_encounter_answer_says_when_it_opened_and_when_it_ended`, `tests/test_action.py::test_a_reward_the_monster_service_refuses_is_marked_failed_and_never_retried` |
| 9 | None |
| 10 | `tests/test_team.py::test_a_player_only_sees_their_own_team`, `tests/test_history.py::test_another_players_encounter_and_an_unknown_one_look_the_same`. Bruno `encounter/26` |
| 11 | `tests/test_encryption_at_rest.py`, `tests/test_tls.py::test_record_encrypting_services_keep_their_data_keys_across_restarts` |
| 12 | `tests/test_tls.py`; CI runs the Bruno tests over HTTPS with our CA |
| 13 | `.github/workflows/ci.yml`, jobs `security`, `images` and `secrets` |
| 14 | `tests/test_errors.py` |
| 15 | `tests/test_rate_limit.py`: `test_the_eleventh_encounter_within_a_minute_is_refused`, `test_after_a_minute_the_player_can_open_encounters_again` |
| 16 | `tests/test_open_encounter.py::test_opening_an_encounter_while_the_monster_service_is_too_slow_times_out`, `tests/test_action.py::test_a_win_is_kept_and_its_reward_waits_when_the_monster_service_is_down`, `tests/test_reward_retry.py` (delivered without the player, oldest first and at most 50 a round, a crashing round). Bruno `encounter-stub/12`, `13` |
| 17 | `tests/test_action.py::test_a_player_cannot_play_someone_elses_encounter`, `tests/test_team.py::test_a_player_cannot_put_someone_elses_monster_in_their_team`. Bruno `encounter/08`, `17` |
| 18 | `tests/test_team.py::test_an_expired_token_is_refused`. Bruno `encounter-security/15` |
| 19 | `.github/workflows/ci.yml`, job `integration`, step "Verify all containers run as non-root" |
| 20 | `tests/test_team.py`: `test_the_social_service_reads_a_players_team_with_the_service_secret`, `test_encounter_to_monster_secret_cannot_call_social_only_route`, `test_an_internal_route_without_the_service_secret_is_refused`, `test_a_service_secret_with_non_ascii_characters_is_refused_not_a_crash`. Bruno `encounter/32` to `34`, and `gateway/social/19`, `21` (the real call, through the full stack) |

## 4. Ratings and decisions

This section rates the rows that are not fully covered, and row 15, the top gap we closed during Lab 11.

| # | Likelihood | Impact | Why | Decision |
|---|---|---|---|---|
| 7 | Low | Medium | It needs access to the database first, and the snapshot only describes the monsters. | Add a test: a changed snapshot is refused, never served. |
| 9 | High | Medium | Attacks start with refused requests. The gateway logs them, but not which player sent them, and this service logs nothing. | Lab 11 puts the audit log at the entry points, the gateway and the login, not in the services behind them. This service's own evidence is row 8. |
| 12 | Low | Medium | It needs a foothold inside the Docker network. The database already refuses connections without TLS (`hostssl` in `pg_hba.conf`). | Accept: the database enforces TLS itself, so there is no separate test. |
| 15 | Medium | Medium | Anyone with an account and a script can do it. It slows the service and fills the encounter table, but no data is lost. | Closed with the limit of 10 encounters a minute. What remains: the limit is per player, so a script with many accounts gets further, and the read-only endpoints have no limit. A limit for every request belongs at the gateway, the entry point. |
| 18 | Low | Medium | A token has to be stolen first (TLS protects it in transit), and it works for 15 minutes at most. | Accept: short tokens limit the damage, and this project does not need a revocation list. |
| 19 | Low | Medium | It needs a bug that runs an attacker's code first, and Bandit and pip-audit find none. The process already runs as a normal user and cannot change its own code. | Lock the container down like the gateway: `read_only`, `cap_drop: ["ALL"]` and `no-new-privileges` in `encounter_service/compose.yaml`, with CI checking it. |
