# Monster Tamers architecture

The architecture for the second delivery, with the reason for each choice. It updates slides 3, 9 and 11 of the first-delivery presentation after the professor's feedback ("be careful with the Data Storage Layer to avoid architectural smells", plus the questions on monster power and type modifiers) and the security requirements in §6 of the functional requirements.

## Overview

<!-- Keep docs/architecture.png (shown in README.md and in the report) showing the same content as this diagram. -->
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
        PR[("player-redis<br/>failed logins, internal network")]

        subgraph SV["Services"]
            PS["Player Service<br/>accounts · login<br/>signs the JWT"]
            MS["Monster Service<br/>catalogue · collections<br/>rewards"]
            ES["Encounter Service<br/>team · challenges<br/>encounters · history"]
            SS["Social Service<br/>profiles · friends<br/>friend challenges"]
        end

        subgraph DB["Databases (PostgreSQL · SQLite)"]
            PDB[("player-db")]
            MDB[("monster-db")]
            EDB[("encounter-db")]
            SDB[("social-data<br/>SQLite file")]
        end
    end

    B -- "HTTPS 127.0.0.1:8080<br/>loads the game" --> FE
    B -- "HTTPS 127.0.0.1:5005<br/>REST/JSON + JWT" --> GW
    GW --- RL
    GW -- HTTPS --> PS
    GW -- HTTPS --> MS
    GW -- HTTPS --> ES
    GW -- HTTPS --> SS
    ES -- "HTTPS /internal<br/>owned monsters · rewards" --> MS
    SS -- "HTTPS /internal<br/>teams" --> ES
    SS -- "HTTPS /internal<br/>collections" --> MS
    PS -- TLS --> PDB
    PS --- PR
    MS -- TLS --> MDB
    ES -- TLS --> EDB
    SS -- file --> SDB
    TI -.-> GW
```

`docker compose up` starts the backend. Only the gateway is published to the host, on `127.0.0.1:5005`. The four services and their data stores can only be reached inside the Docker network, and the rate-limit store only from the gateway, on a network of their own. In the same way, only the Player Service reaches player-redis, the Redis that counts failed logins for the lockout (5 wrong passwords lock a username for 60 seconds). tls-init runs once at each start: it makes whatever is missing (our development certificate authority, a certificate for each service and database, the login-token key pair and the data keys) and stops.

The frontend is a separate container, started on its own (README, step 3) and outside the backend network, on `127.0.0.1:8080`. It only serves the game files over HTTPS, with a self-signed certificate it makes when it first starts. The game then runs in the browser and calls only the gateway.

## Services

| Service | Owns | Calls |
|---|---|---|
| Frontend | The game files (Godot web export), served over HTTPS | Nobody: the game in the browser calls the gateway |
| API Gateway | Routing of public URLs to services | Player, Monster, Encounter, Social |
| Player Service | Accounts and credentials; signs JWTs; failed-login counts (player-redis) | Nobody |
| Monster Service | Monster catalogue, owned monsters with their own ATK/HP, applied rewards | Nobody |
| Encounter Service | Current team, challenges, encounter resolution, encounter history | Monster (its `/internal` calls, plus the public catalogue: `GET /monsters` once, to make the challenges, and `GET /monsters/{id}` for a wild monster's base stats) |
| Social Service | Player profiles (name, avatar), friends and friend challenges, in a SQLite file on its own volume | Encounter (`/internal/friend_team`, a player's team) and Monster (`/internal/players/{id}/monsters`, a player's collection), to decide a friend challenge |

Calls go one way. The Encounter Service calls the Monster Service, and the Social Service calls the Encounter and Monster Services. No service calls back a service that calls it.

## Design rules

### 1. Each service has its own database

Each service gets its own PostgreSQL container, database login and volume. A service can only open its own database. Other services get that data through the owner's REST API. The Social Service, added last, keeps its data in a SQLite file on its own volume instead.

The first delivery drew one PostgreSQL container shared by all three services, which is the shared-persistence smell the professor warned about. With one admin login, any service could read the passwords table, one leaked password would expose all the data, and one crash would stop every service. With separate containers, the setup itself enforces who owns which data.

### 2. The player's identity comes only from the token

Every service reads the player ID from the verified JWT. No public endpoint accepts a player ID in the URL, the query or the body.

If an endpoint accepted `player_id` from the client, a player could change it and read or modify another player's collection, team or history. This is the most common API vulnerability (broken object-level authorization), and the professor said they will try attacks during the evaluation.

### 3. Service-to-service endpoints are hidden

Calls between services use paths under `/internal/`. The gateway never routes `/internal/` paths, and a service answers them only when the caller sends the service credential (`X-Internal-Secret`). The Encounter and Social Services call the Monster Service's internal routes, and the Social Service also calls the Encounter Service's `/internal/friend_team`.

"Grant reward" is the endpoint a cheater would look for first. The requirements say rewards must be updated by the backend services that manage encounter results, never by a client request.

### 4. Encounters are resolved on the server, and each reward is applied once

The client only chooses a challenge and then an action. The Encounter Service reads the player's team from its own database and the monsters' current stats from the Monster Service, computes the chances, rolls on the server and stores the result. After a win or a capture it asks the Monster Service to apply the reward and sends the encounter ID. The Monster Service records each encounter ID and refuses a second reward for the same one.

So the client can never submit an outcome, and a double click or a retry cannot reward twice. Before asking for the reward, the Encounter Service closes the encounter with one update that only succeeds while it is still open, and saves it. A second request for the same encounter, even one that arrives at the same instant, finds it closed and gets 409.

If the Monster Service cannot be reached, the result still counts and the encounter keeps `reward_status = pending`. A background thread in the Encounter Service sends pending rewards again every 30 seconds (`REWARD_RETRY_SECONDS`), oldest first and at most 50 a round, so a reward never waits for the player to come back. Opening an encounter also sends that player's pending rewards first, so that fight already uses the new stats. Sending a reward twice is safe, because the Monster Service rewards each encounter only once. After each round the service logs how many rewards it delivered and how many are still pending, with no player IDs, so a stopped Monster Service shows up in `docker compose logs`. If the Monster Service refuses the reward, it is marked `failed` and not retried, because asking again would get the same answer. The requirements ask us to document how contingencies like these are handled.

### 5. No circular calls

The Player Service calls nobody. The Monster Service creates the starter monsters the first time it sees a new player ID in a valid token.

If Player called Monster at registration and Monster ever called Player, the two services would depend on each other (cyclic-dependency smell), and we could no longer run or test one without the other.

### 6. Only the Player Service can create tokens

The Player Service signs JWTs with a private key that only it holds (for example RS256). The other services verify tokens with the matching public key, which cannot create tokens. Tokens last about 15 minutes and carry the player ID in `sub`, plus `exp`, `iat`, `iss` and `aud`. The issuer is `player-service` and the audience is `monster-tamers`; every service refuses a token without them or with any other value.

With a shared secret, any compromised service could forge a token for any player. Signing with a private key also follows the OAuth2/JWT requirement in §6.

### 7. Every connection is encrypted and nothing else is exposed

The frontend talks to the gateway over HTTPS, and so does the gateway to each service. The certificates come from our own development certificate authority. At every `docker compose up`, the one-shot container tls-init creates whatever is missing: the authority, a certificate and key for each service and database, and the login-token key pair. Anything that already exists is kept. Each service mounts only its own folder and trusts only our authority, so a server with any other certificate is refused. Services connect to their databases over TLS. No database port is published, and containers run as a non-root user. Passwords come from a `.env` file that is never committed; the repository keeps only a `.env.example`.

All of these are explicit requirements in §6. Encrypting traffic inside Docker limits what an attacker learns after taking over one container, and a non-root container has a much harder time attacking the host. With one authority, each service trusts a single certificate file instead of a copy of every other service's certificate.

### 8. The gateway is a Flask application

The gateway follows the pattern from Labs 5 and 6: a Flask app that forwards requests and returns 502 or 504 when a service fails or times out. Issue #11 said Nginx and slide 9 showed the Nginx logo. The gateway on `main` is already a Flask app, so only the slide changes, and the diagram above replaces it.

### 9. Every input is checked, and the pipeline looks for known weaknesses

Each service accepts only what it expects, refuses the rest with 400 and does not try to clean it. A body over 10 KB gets 413, numbers must be whole numbers in range (`NaN`, `1e999` and `1.5` are refused), and IDs must be short printable text. The Encounter Service does this today, and its Bruno folder `encounter-security` sends hostile requests that must be refused.

On every push, CI checks each service folder listed in `ci.yml`: Bandit on the code, pip-audit on every `requirements*.txt`, and trivy on the image and its Dockerfile. A trivy secret scan also covers the whole repository. The run turns red on a medium or high Bandit finding, a library with a known vulnerability, a critical or high image vulnerability that already has a fix, or a committed secret. The Dockerfiles install the operating system's security fixes when the image is built.

Lab 8 asks for input validation in every service, and Lab 9 asks the pipeline to catch vulnerable code, libraries and images before they are used.

## Database design

A species is one of the 16 monsters in the catalogue and is the same for every player. An owned monster is one player's copy of a species, with its own ATK and HP. Rewards change the owned monster and leave the species alone.

The player IDs stored in the Monster, Encounter and Social data are copied from the token, and the owned monster and species IDs stored in the Encounter database come from the Monster Service. None of them are foreign keys, because separate databases cannot reference each other.

Whoever builds a service also builds its database: Elisa builds player-db, Elena builds monster-db, Hatem builds encounter-db and Tancredi builds the Social Service's SQLite file. The person who writes the code is the one who knows which tables and rules it needs, and nobody has to wait for someone else's tables before starting.

The tables of the four data stores and how they are linked. A solid line is a foreign key inside one database; a dotted line is the same ID used by another service, through its API only. `docs/databases.png` shows the same tables and links.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 330
---
flowchart LR
    subgraph P["Player Service"]
        pdb[("player-db")]
        users["<b>users</b><br/>id · the player ID (UUID)<br/>username (unique)<br/>password_hashed (bcrypt)<br/>created_at"]
    end

    subgraph M["Monster Service"]
        mdb[("monster-db")]
        catalog["<b>monster_catalog</b><br/>id · species ID, fixed 1 to 16<br/>name · element<br/>power (base ATK) · hp<br/>image_url"]
        owned["<b>player_monsters</b> (collections)<br/>id · ownership ID<br/>player_id · keyed hash of the player ID<br/>secret_notes · the player ID, encrypted<br/>monster_id · species ID<br/>atk · hp (base + rewards, at most +3)<br/>acquired_at"]
        applied["<b>applied_rewards</b><br/>encounter_id · each reward only once<br/>applied_at"]
    end

    subgraph E["Encounter Service"]
        edb[("encounter-db")]
        challenge["<b>challenge</b><br/>id = wild_species_id (species ID)<br/>name · description"]
        team["<b>team_member</b><br/>player_id + slot (1 to 3)<br/>owned_monster_id · an ownership ID"]
        enc["<b>encounter</b> (history)<br/>id (UUID) · player_id · challenge_id<br/>team and wild snapshots (encrypted)<br/>team_power · challenge_power<br/>p_win · p_capture · action · roll<br/>result · reward_status<br/>created_at · closed_at"]
    end

    subgraph S["Social Service"]
        sdb[("social-data · SQLite file")]
        splayer["<b>Player</b><br/>id · the player ID<br/>name<br/>avatar<br/>faction"]
        friendship["<b>Friendship</b><br/>player_1 + player_2 (in ID order)"]
        fchallenge["<b>Challenge</b> (friend challenges)<br/>challenge_id<br/>player_1 · player_2<br/>host · who challenged<br/>winner · empty while pending"]
    end

    owned -- "foreign key" --> catalog
    enc -- "foreign key" --> challenge
    friendship -- "foreign key" --> splayer
    fchallenge -- "foreign key" --> splayer
    users -. "player ID" .-> owned
    users -. "player ID" .-> team
    users -. "player ID" .-> enc
    users -. "player ID" .-> splayer
    catalog -. "species ID" .-> challenge
    owned -. "ownership ID" .-> team
    enc -. "encounter ID" .-> applied

    key["One data store and volume per service;<br/>each PostgreSQL database has its own login.<br/>Solid line: a foreign key inside one database.<br/>Dotted line: the same ID used by another service,<br/>through its API only, with no foreign key."]
```

### player-db (Player Service)

`users`

| Column | Rule | Why |
|---|---|---|
| `id` | UUID, primary key | Opaque IDs (Lab 3) cannot be guessed the way 1, 2, 3 can |
| `username` | unique, not null | The database rejects duplicates even if two sign-ups arrive at once |
| `password_hashed` | not null | bcrypt hash only; a leaked database does not reveal passwords |
| `created_at` | timestamp | Record keeping |

There is no session or token table, because a JWT carries its own expiry. We store no other personal data (email, real name), so there is less to protect.

### monster-db (Monster Service)

`monster_catalog`: the catalogue, 16 rows loaded once

| Column | Rule | Why |
|---|---|---|
| `id` | primary key | Identifies the monster species |
| `name` | unique, not null | |
| `element` | `Fire`, `Water`, `Dark`, or `Grass` | Matches the four elemental types shown on the monster cards |
| `power`, `hp` | integer, not null | Starting ATK (`power`) and HP from the roster slide; both enter the monster's combat power |
| `image_url` | not null | Every monster must have an image (requirements §4) |

`player_monsters`: a player's owned monsters

| Column | Rule | Why |
|---|---|---|
| `id` | auto-incrementing integer, primary key (exposed as `ownership_id`) | The team points to this ID |
| `player_id` | text (up to 64 characters), indexed, not null | Keyed HMAC lookup index (`h1_...`) of the player ID from the JWT, enabling queries without storing plaintext IDs |
| `secret_notes` | Fernet-encrypted text, not null | Encrypted `player_id` at rest using the Monster Service `data.key` |
| `monster_id` | integer, references `monster_catalog.id`, not null | Which species this owned monster belongs to |
| `atk`, `hp` | integer, not null | Current stats: they start at `power`/`hp` and grow via attack wins up to base + 3 |
| `acquired_at` | UTC timestamp | Record keeping |
| | unique (`player_id`, `monster_id`) | No duplicates: a player owns at most one of each species |

`applied_rewards`: the encounters already rewarded

| Column | Rule | Why |
|---|---|---|
| `encounter_id` | text (up to 64 characters), primary key | A second reward for the same encounter is rejected (rule 4), for stats rewards and captures alike |
| `applied_at` | UTC timestamp | Record keeping |

The details of each reward (the stats added, the monster captured) are already in the Encounter Service's `encounter` table, so this table only keeps the encounter ID. It still has to exist, because the Monster Service cannot read encounter-db and is the only one that knows whether it already applied a reward. If the Monster Service raises the stats but its answer is lost on the way back, the Encounter Service sees a timeout and sends the reward again; this table is what stops the stats from going up twice. Tancredi suggested dropping the reward details here.

### encounter-db (Encounter Service)

`team_member`: the three team slots

| Column | Rule | Why |
|---|---|---|
| `player_id`, `slot` | primary key; `slot` is 1, 2 or 3 | At most three slots, one monster per slot |
| `owned_monster_id` | text (up to 64 characters), not null | One of the player's monsters in the Monster Service. Stored as text because the ID belongs to another service |
| | unique (`player_id`, `owned_monster_id`) | The same monster cannot fill two slots |

When the player saves a team, the Encounter Service asks the Monster Service for the player's monsters and accepts the team only if it has exactly three different monsters that the player owns. It then replaces the three slots in one transaction.

The team lives here because it only exists to prepare encounters (US-14: "so that I can prepare for an encounter"). The same person builds the team stories (US-14, 15, 16) and the encounter stories, so nobody waits on a handoff. Elena suggested the move.

`challenge`: encounters a player can choose, 16 rows, one per monster. They are made from the Monster Service's catalogue (`GET /monsters`) the first time they are needed, so nothing is copied by hand.

| Column | Rule | Why |
|---|---|---|
| `id` | primary key, the species' catalogue ID | |
| `name`, `description` | not null | Shown in the challenge list (US-17); the name is "Wild" plus the catalogue name |
| `wild_species_id` | not null, unique | The monster faced; its stats are read from the Monster Service when the encounter opens, so the catalogue has a single owner. Challenges differ by this monster's type and stats; there is no separate difficulty level |

`encounter`: one row per encounter

| Column | Rule | Why |
|---|---|---|
| `id` | UUID, primary key | Sent with the reward request so the reward is applied once |
| `player_id` | text (up to 64 characters), not null | Whose encounter, copied from the token |
| `challenge_id` | references `challenge` | Which challenge |
| `status` | `open` or `closed` | An open encounter is waiting for the player's action |
| | unique (`player_id`) where `status` is `open` | The database allows only one open encounter per player |
| `team_snapshot` | JSON, encrypted, not null | The three monsters with their stats when the encounter opened; history stays correct after rewards change the stats |
| `wild_snapshot` | JSON, encrypted, not null | The wild monster's stats used in the encounter |
| `team_power`, `challenge_power`, `p_win` | not null | The full calculation, so any result can be checked; also feeds the result and history pages (US-20, US-24) |
| `p_capture` | nullable | Empty when the player already owns the wild monster, because capture is not offered |
| `action` | `attack`, `capture` or `escape`; empty while open | What the player chose (US-21, US-22) |
| `roll` | nullable | The random number; empty while open and for an escape |
| `result` | `win`, `loss`, `captured`, `failed` or `escaped`; empty while open | |
| `reward_status` | `none`, `pending`, `applied` or `failed` | `pending`: not delivered yet, sent again every 30 seconds and before the player's next encounter. `failed`: the Monster Service refused it |
| `created_at`, `closed_at` | timestamp | |

The two snapshots are encrypted at rest (Lab 8). The Encounter Service encrypts them with Fernet before saving and decrypts them when reading, so the API answers are unchanged. A copy of the database files or of a backup shows only Fernet tokens. tls-init makes the key once and stores it in `encounter-service/data.key`, in the volume that only the Encounter Service mounts. encounter-db never sees the key, and it is never in git. The other columns stay readable because the database works with them: it searches by `player_id`, sorts by `created_at`, allows one open encounter per player, and checks the allowed values of `action`, `result` and `reward_status`. Fernet gives a different token each time, so the database could not compare encrypted values. Without the key the snapshots cannot be read, so tls-init never replaces an existing key; `docker compose down -v` deletes the key and the data together.

### social data (Social Service)

A SQLite file (`/data/players.db`) on the Social Service's own volume. It is a file, not a database server, so it has no login and no port.

`Player`: a player's profile, made the first time the player opens `GET /players/me`

| Column | Rule | Why |
|---|---|---|
| `id` | text, primary key | The player ID from the token |
| `name` | not null; at most 24 characters when changed | Starts as the username from the token |
| `avatar` | at most 2 characters | The avatar the player chose |
| `faction` | always `red` for now | US-08 (choosing a faction) is not built |

`Friendship`: one row per pair of friends, with both IDs pointing to `Player`. The pair is stored in ID order (`player_1` < `player_2`), so a friendship is saved once and works in both directions.

`Challenge`: a friend challenge between `player_1` and `player_2` (in ID order), with `host`, the player who challenged, and `winner`, empty while the challenge is pending. All four point to `Player`. There is at most one challenge per pair, the two players must be different, and the winner must be one of them.

### Rules for all databases

Each PostgreSQL database has its own login for its service, and no service uses the admin user. Queries use parameters or an ORM and never build SQL by string concatenation, which prevents SQL injection. Each service's data has its own volume, and no database port is published.

## Encounter rules

We keep the formula agreed in issue #10 and shown on slide 3. Only the monster power changed: it used to be the monster's level (1, 2 or 3), and the 16 monsters now have ATK and HP instead of levels. The actions come from US-21 and US-22.

### Power and chances

1. Monster power = (ATK + HP) / 2. Team monsters use their current stats, and the wild monster uses its base stats.
2. Each team monster's power is adjusted against the wild monster: +1 if its type beats the wild monster's type, -1 if the wild monster's type beats it, 0 otherwise. The adjusted power never goes below 0.
3. Team power = the sum of the three adjusted powers.
4. Challenge power = 3 × the wild monster's power, which puts one monster on the same scale as a team of three.
5. `P() = 1 / (1 + exp(-0.6 × (team_power - challenge_power)))`. Equal power gives 50%, a 5-point advantage about 95% and a 5-point disadvantage about 5%.
6. `P(capture) = 0.75 × P(win)`.

Type cycle: Fire beats Dark, Dark beats Grass, Grass beats Water, Water beats Fire. All other matchups are neutral.

Example: a team of Sproutpaw (Grass, 2/2), Drifin (Water, 2/3) and Emberbun (Fire, 3/2) against a wild Emberbun (Fire, 3/2).

| Monster | Power | Type | Adjusted |
|---|---|---|---|
| Sproutpaw | (2 + 2) / 2 = 2 | neutral | 2 |
| Drifin | (2 + 3) / 2 = 2.5 | Water beats Fire, +1 | 3.5 |
| Emberbun | (3 + 2) / 2 = 2.5 | neutral | 2.5 |

Team power = 8, challenge power = 3 × 2.5 = 7.5, so P(win) ≈ 57% and P(capture) ≈ 43%. Capture is not offered in this example, because the player already owns an Emberbun.

### How an encounter runs

There are 16 challenges, one for each monster. The species' catalogue ID is the only link between a challenge and the Monster Service: species IDs 1 to 16 are fixed and are never renumbered or reused for another monster. The first time the challenges are needed (the challenge list or opening an encounter), the Encounter Service reads the catalogue and makes them. If the Monster Service is down at that moment, the answer is 502 and the next request tries again. Once made, the challenges do not change; if the catalogue ever changes, deleting the encounter-db volume (`docker compose down -v`) makes them again.

1. The player opens an encounter by choosing a challenge. The Encounter Service reads the player's team, gets the current stats of those three monsters from the Monster Service, and saves them with the wild monster as they are at that moment. It then computes P(win) and P(capture). Capture is offered only if the player does not own that monster yet. If the player has not saved a valid team, the encounter does not open (409). A player can have one open encounter; opening a new one closes the old one as `escaped`.
2. The player picks one action. For attack and capture, the Encounter Service draws a random number between 0 and 1 with a secure generator, and the action succeeds if the number is lower than its chance.

   | Action | Success | Failure |
   |---|---|---|
   | Attack | `win`: each team monster gets +1 ATK and +1 HP, up to its base value + 3 | `loss`: nothing happens |
   | Capture | `captured`: the wild monster joins the collection | `failed`: nothing happens |
   | Escape | `escaped`: always works, with no roll | |

3. The encounter closes and stays in the history with the action, the result, both chances and the roll.

### Why these rules

We use (ATK + HP) / 2 because the requirements ask for at least two characteristics that influence encounters, and this way both stats count equally. The values also stay small like the old levels, so the agreed 0.6 factor still works. With ATK + HP the values double and most fights become certain wins or certain losses. With ATK alone, HP would have no effect.

Attack and capture give different rewards, so the player's choice changes what they get (US-22: "so that my decisions can influence its outcome"). Attack makes the team stronger and capture grows the collection. Capture is a bit harder than attack, so even a strong team takes a risk when it tries to catch a monster.

A lost attack costs nothing, so an escape that could fail would only change the label in the history. Escape therefore always works while the encounter is open, which is what "when the game rules allow it" means in US-21.

Without a limit, the starter monsters would keep growing until they beat every monster, and capturing would stop mattering. With the +3 limit, a fully grown starter team still has only about 11% against Dolwhale and 18% against Cindrake. The limit is one line in the Monster Service: `atk = min(atk + 1, base_atk + 3)`.

Allowing one open encounter per player needs no timers or cleanup jobs. Because the team is saved when the encounter opens, the chances the player sees are the ones that get rolled.

### API changes to contracts C5, C7, C8, C9 and C10 (issue #21)

| Contract | Call | Change |
|---|---|---|
| C5 | `GET /team`, `PUT /team` | Move from the Monster Service to the Encounter Service, built by Hatem. `PUT /team` takes three owned monster IDs and returns 400 if the team breaks a rule |
| C7 | `POST /encounters` with `{"challenge_id": ...}` | Opens the encounter and returns its ID, the wild monster, the team, `p_win` and `p_capture` (`null` when capture is not offered). It no longer returns the result. Returns 409 if the player has no valid team, 502 if the Monster Service is down or answers with an error, and 504 if it does not answer within 3 seconds |
| C7 | `POST /encounters/{id}/action` with `{"action": "attack"}`, `"capture"` or `"escape"` | Resolves the encounter and returns the result. Returns 409 if the encounter is already closed or capture is not offered, and 404 if the encounter belongs to another player |
| C8 | `GET /encounters`, `GET /encounters/{id}` | Built in the Encounter Service by Hatem instead of Tancredi, because the encounters are stored there. `GET /encounters` returns the player's finished encounters, newest first, at most 50. `GET /encounters/{id}` returns one encounter, open or closed, and 404 if it belongs to another player or does not exist. Both include `created_at` and `closed_at` in UTC |
| C9 | `GET /internal/players/{id}/monsters` | Replaces `GET /internal/players/{id}/team`. Returns the player's owned monsters with their species, type and current ATK and HP. The Encounter Service uses it to check a team when it is saved, to read the stats when an encounter opens, and to decide whether to offer capture |
| C10 | `POST /internal/rewards` | Two kinds of reward: stats (`owned_monster_ids` from the snapshot, `atk_bonus`, `hp_bonus`) or capture (`captured_species_id`). The Monster Service applies the +3 limit, because it owns the stats |

## Decisions taken

| Decision | Choice |
|---|---|
| Monster power | (ATK + HP) / 2, replacing the level |
| Type names | Fire, Water, Grass, Dark, as on the monster cards |
| Difficulty levels | None; each challenge is one wild monster |
| Challenges | 16, one per monster |
| Encounter flow | Two steps: open the encounter, then choose one action |
| Actions | Attack (a win raises stats), capture (a success adds the monster), escape (always works) |
| Capture chance | 0.75 × P(win) |
| Capturing a monster the player already owns | Not offered; the server returns 409 |
| Reward for an attack win | +1 ATK and +1 HP for each team monster, up to the base value + 3 |
| Reward for a loss or a failed capture | Nothing |
| Open encounters | At most one per player; opening a new one closes the old one as escaped |
| When the Monster Service fails | 502 if it is down or answers with an error, 504 if it does not answer within 3 seconds, as in Lab 6 |
| Error format | Every error, including 404, 405 and crashes, is `{"error": "code", "message": "text"}` (issue #21) |
| Token issuer and audience | `iss` is `player-service`, `aud` is `monster-tamers` |
| Opening an encounter without a valid team | Refused with 409 |
| Database separation | One PostgreSQL container, login and volume per service |
| Who builds each database | The owner of the service: player-db Elisa, monster-db Elena, encounter-db Hatem |
| A separate "progress" table (level, experience) | Not used; progress is the collection, the monsters' stats and the encounter history |
| Gateway owner | Elisa |
| Team (table, `GET /team`, `PUT /team`) | Encounter Service, built by Hatem; moved from the Monster Service on Elena's suggestion |
| Data at rest in encounter-db | The team and wild snapshots are encrypted with Fernet in the Encounter Service; the key comes from tls-init, apart from the data (Lab 8) |
