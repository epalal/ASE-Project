"""Locust performance test of the Monster Tamers API gateway.

It talks ONLY to the gateway (HTTPS), like the frontend does, and covers the whole
core loop of the game: prepare (collection, team) -> encounter -> result/reward -> history.

What a simulated player does (task weight in brackets):

  play_encounter (6)    POST /encounters -> POST /encounters/{id}/action -> GET /encounters/{id}
  team_roundtrip (2)    PUT /team with the three starters in a new order -> GET /team
                        (the saved order must come back: persistence check)
  encounter_history (3) GET /encounters (finished encounters, newest first)
  challenges (2)        GET /challenges
  collection (2)        GET /collection            (rate limited by the gateway)
  monsters_catalog (2)  GET /monsters              (rate limited by the gateway)
  monster_details (3)   GET /monsters/{id}
  monster_asset (1)     GET /assets/monsters/{file}
  login_again (1)       POST /auth                 (rate limited by the gateway)
  create_account (1)    POST /account              (rate limited by the gateway)
  invalid_requests (1)  wrong team size, team with a monster not owned, bad challenge id,
                        no token: each one MUST be refused (400 / 404 / 401)
  friends (2)           GET /players/me, POST and GET /players/me/friends
  friend_challenge (1)  POST /players/me/friends, then POST and GET /players/{id}/challenge
  health (1)            GET /health

Besides the status code, every response is checked against the game rules (a closed
encounter has a result that fits the action, a win or a capture has a reward that is
`applied` or `pending`, a loss has none, the saved team comes back in the same order, ...).
A check that fails is a failure in the Locust statistics.

The gateway limits /account, /auth, /monsters and /collection per IP address, and all
simulated players share one address. By default the test paces those routes under their
quota (RESPECT_LIMITS=1) so the load goes to the routes that have no limit. A 429 is shown
as its own row ("... [429 throttled]") and is not counted as a failure.

Accounts: ACCOUNT_POOL_SIZE accounts are registered once and shared by the simulated
players. A player has at most one open encounter, so the encounter and team steps of one
account run one at a time (more simulated users than accounts just wait for a free account).

Environment variables (all optional):

  GATEWAY_HOST        default https://localhost:5005
  GATEWAY_CA_CERT     path of the CA file (ca.pem). Without it the certificate is NOT verified
  ACCOUNT_POOL_SIZE   default 10
  RESPECT_LIMITS      default 1; 0 sends requests at full speed and shows the 429 answers
  FAIL_RATIO          default 0.01; with --headless the exit code is 1 above this ratio of failures
  P95_MS              default 0 (off); exit code 1 when the 95th percentile of all requests is above it

Usage (stack started with `docker compose up --build -d --wait`):

  cd gateway/tests
  GATEWAY_CA_CERT=../../tests/bruno/ca.pem \
  locust -f locustfile.py --headless -u 10 -r 2 -t 2m --csv results/gateway

  # the web interface, on http://localhost:8089
  GATEWAY_CA_CERT=../../tests/bruno/ca.pem locust -f locustfile.py

  # only the check that the rate limit of /monsters is enforced (run it alone)
  GATEWAY_CA_CERT=../../tests/bruno/ca.pem \
  locust -f locustfile.py RateLimitProbe --headless -u 1 -r 1 -t 3m
"""

import itertools
import logging
import os
import random
import sys
import time
import uuid

import gevent
import urllib3
from gevent.lock import RLock
from locust import HttpUser, between, constant, events, task

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HOST = os.environ.get("GATEWAY_HOST", "https://localhost:5005")
CA_CERT = os.environ.get("GATEWAY_CA_CERT") or False
POOL_SIZE = max(1, int(os.environ.get("ACCOUNT_POOL_SIZE", "10")))
RESPECT_LIMITS = os.environ.get("RESPECT_LIMITS", "1") != "0"
FAIL_RATIO = float(os.environ.get("FAIL_RATIO", "0.01"))
P95_MS = float(os.environ.get("P95_MS", "0"))

PASSWORD = "securepassword123"
RUN_ID = uuid.uuid4().hex[:8]

# Limits configured in gateway/app.py (per minute, per IP). Keep in sync if you change them.
AUTH_LIMIT = 20
CATALOG_LIMIT = 30
SAFETY = 0.85  # use at most 85% of each quota

# The catalogue has 16 species; a challenge has the id of its species. Replaced by the real
# list the first time GET /challenges answers.
CHALLENGE_IDS = list(range(1, 17))
MONSTER_IMAGES = []  # image_url of the catalogue, filled by GET /monsters

log = logging.getLogger("gateway-load")


# --------------------------------------------------------------------------- pacing


class Pacer:
    """Spaces calls evenly so we never exceed `per_minute` (shared by all users)."""

    def __init__(self, per_minute: float):
        self.interval = 60.0 / per_minute
        self._next = 0.0
        self._lock = RLock()

    def wait(self) -> None:
        """Block (cooperatively) until it is our turn."""
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            gevent.sleep(start - now)

    def try_acquire(self) -> bool:
        """Take a slot only if one is free right now."""
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                return False
            self._next = now + self.interval
            return True


ACCOUNT_PACER = Pacer(AUTH_LIMIT * SAFETY)
LOGIN_PACER = Pacer(AUTH_LIMIT * SAFETY)
MONSTERS_PACER = Pacer(CATALOG_LIMIT * SAFETY)
COLLECTION_PACER = Pacer(CATALOG_LIMIT * SAFETY)


# --------------------------------------------------------------------------- accounts


class Account:
    def __init__(self, index: int):
        self.username = f"load_{RUN_ID}_{index}"
        self.registered = False
        self.token = None
        self.player_id = None  # set by the first GET /players/me
        self.team_ids = []  # ownership IDs of the saved team, in slot order
        self.setup = RLock()  # register / log in / first team
        self.journey = RLock()  # one open encounter and one team change at a time


ACCOUNTS = [Account(i) for i in range(POOL_SIZE)]
_account_counter = itertools.count()


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        return None


def _retry_after(resp, default: float = 5.0) -> float:
    try:
        return min(max(float(resp.headers.get("Retry-After", default)), 1.0), 65.0)
    except (TypeError, ValueError):
        return default


def _mark_throttled(resp, name: str) -> None:
    """A 429 is the gateway doing its job: show it as its own row, not as a failure."""
    meta = getattr(resp, "request_meta", None)
    if isinstance(meta, dict):
        meta["name"] = f"{name} [429 throttled]"
    resp.success()


def _post_auth(user, pacer: Pacer, path: str, name: str, payload: dict, accept=()):
    """POST to /account or /auth, paced, retrying after a 429 (up to 5 times)."""
    for _ in range(5):
        pacer.wait()
        with user.client.post(path, json=payload, name=name, catch_response=True) as resp:
            if resp.status_code == 429:
                delay = _retry_after(resp)
                _mark_throttled(resp, name)
            else:
                if resp.status_code in accept:
                    resp.success()
                return resp
        gevent.sleep(delay)
    return None


def _login(user, acc: Account) -> None:
    resp = _post_auth(
        user, LOGIN_PACER, "/auth", "/auth (setup)",
        {"username": acc.username, "password": PASSWORD},
    )
    if resp is not None and resp.status_code == 200:
        body = _json(resp)
        acc.token = body.get("access_token") if isinstance(body, dict) else None


def ensure_ready(user, acc: Account) -> bool:
    """Register (once), log in, read the starters and save the first team. True when ready."""
    with acc.setup:
        if not acc.registered:
            resp = _post_auth(
                user, ACCOUNT_PACER, "/account", "/account (setup)",
                {"username": acc.username, "password": PASSWORD},
                accept=(409,),  # already exists: fine
            )
            acc.registered = resp is not None and resp.status_code in (201, 409)
        if acc.registered and acc.token is None:
            _login(user, acc)
        if acc.token is not None and not acc.team_ids:
            _prepare_team(user, acc)
        return acc.token is not None and bool(acc.team_ids)


def _prepare_team(user, acc: Account) -> None:
    """Prepare step of the game: the three starters of /collection become the team."""
    COLLECTION_PACER.wait()
    status, body = call(
        user, "GET", "/collection", "/collection (setup)", acc,
        check=lambda b: None if isinstance(b.get("collection"), list) and len(b["collection"]) >= 3
        else "the collection has fewer than 3 monsters",
    )
    if status != 200 or not body:
        return
    ids = [str(m["ownership_id"]) for m in body["collection"][:3]]
    status, saved = call(
        user, "PUT", "/team", "/team (setup)", acc, {"monster_ids": ids},
        check=lambda b: None if b.get("monster_ids") == ids else "the saved team is not the one sent",
    )
    if status == 200:
        acc.team_ids = ids


def refresh_token(user, acc: Account, rejected_token) -> None:
    with acc.setup:
        if acc.token == rejected_token:  # nobody refreshed it already
            acc.token = None
            _login(user, acc)


# --------------------------------------------------------------------------- one request


def call(user, method, path, name, acc=None, payload=None, ok=(200,), check=None):
    """One request to the gateway, with the player's token when `acc` is given.

    ok     the status codes that are the right answer (a refused request is `ok=(400,)`)
    check  function(body) -> None when the answer is right, or a text that says what is wrong
    Returns (status, body); status is None when no token could be obtained, body is None
    when the answer is not a JSON object or array. A 429 returns (429, body) and is not a failure.
    A 401 logs the player in again and repeats the request once.
    """
    for attempt in (0, 1):
        headers = {}
        token = None
        if acc is not None:
            if acc.token is None and not ensure_ready(user, acc):
                return None, None
            token = acc.token
            headers["Authorization"] = f"Bearer {token}"

        relogin = False
        with user.client.request(
            method, path, json=payload, headers=headers, name=name, catch_response=True
        ) as resp:
            status = resp.status_code
            body = _json(resp)
            if status == 429:
                _mark_throttled(resp, name)
            elif status == 401 and acc is not None and attempt == 0 and 401 not in ok:
                resp.failure("token rejected, logging in again")
                relogin = True
            elif status not in ok:
                detail = f" ({resp.error!r})" if status == 0 else ""
                resp.failure(f"HTTP {status}, expected {'/'.join(map(str, ok))}{detail}")
            elif check is not None:
                if body is None:
                    resp.failure("response is not JSON")
                else:
                    try:
                        problem = check(body)
                    except (KeyError, TypeError, IndexError, AttributeError) as exc:
                        problem = f"unexpected body ({type(exc).__name__}: {exc})"
                    if problem:
                        resp.failure(problem)
                    else:
                        resp.success()
            else:
                resp.success()
        if not relogin:
            return status, body
        refresh_token(user, acc, token)
    return None, None


# --------------------------------------------------------------------------- checks of the game rules

ACTION_RESULTS = {
    "attack": {"win", "loss"},
    "capture": {"captured", "failed"},
    "escape": {"escaped"},
}
REWARDED = {"win", "captured"}


def check_open_encounter(body):
    if body.get("status") != "open":
        return "a new encounter is not open"
    if not body.get("id"):
        return "no encounter id"
    if len(body.get("team", [])) != 3:
        return "the team of the encounter does not have 3 monsters"
    if not 0 <= body["p_win"] <= 1:
        return f"p_win out of range: {body['p_win']}"
    p_capture = body.get("p_capture")
    if p_capture is not None and not 0 <= p_capture <= 1:
        return f"p_capture out of range: {p_capture}"
    if body.get("result") is not None or body.get("action") is not None:
        return "an open encounter already has an action or a result"
    return None


def check_closed_encounter(action, encounter_id):
    def check(body):
        if body.get("id") != encounter_id:
            return "the answer is about another encounter"
        if body.get("status") != "closed":
            return f"status is {body.get('status')}, expected closed"
        if body.get("action") != action:
            return f"action is {body.get('action')}, expected {action}"
        result = body.get("result")
        if result not in ACTION_RESULTS[action]:
            return f"result {result} does not fit the action {action}"
        roll = body.get("roll")
        if action == "escape":
            if roll is not None:
                return "an escape has no roll"
        elif roll is None or not 0 <= roll < 1:
            return f"roll out of range: {roll}"
        # The game rules: a win and a capture give a reward, nothing else does.
        reward = body.get("reward_status")
        if result in REWARDED and reward not in ("applied", "pending"):
            return f"{result} but reward_status is {reward}"
        if result not in REWARDED and reward != "none":
            return f"{result} but reward_status is {reward}"
        # The roll decides the result.
        if action == "attack" and (roll < body["p_win"]) != (result == "win"):
            return f"roll {roll} and p_win {body['p_win']} do not give {result}"
        if action == "capture" and body.get("p_capture") is not None:
            if (roll < body["p_capture"]) != (result == "captured"):
                return f"roll {roll} and p_capture {body['p_capture']} do not give {result}"
        return None

    return check


def check_history(body):
    items = body["encounters"]
    if len(items) > 50:
        return "the history has more than 50 encounters"
    if any(item.get("status") != "closed" for item in items):
        return "the history lists an encounter that is not closed"
    created = [item["created_at"] for item in items if item.get("created_at")]
    if created != sorted(created, reverse=True):
        return "the history is not newest first"
    return None


# --------------------------------------------------------------------------- the player


class GatewayUser(HttpUser):
    host = HOST
    wait_time = between(1, 3)

    def on_start(self):
        self.client.verify = CA_CERT
        self.account = ACCOUNTS[next(_account_counter) % POOL_SIZE]
        ensure_ready(self, self.account)

    # -- core loop: prepare -> encounter -> result -> progress ---------------------
    @task(6)
    def play_encounter(self):
        acc = self.account
        with acc.journey:
            challenge_id = random.choice(CHALLENGE_IDS)
            status, enc = call(
                self, "POST", "/encounters", "/encounters [open]", acc,
                {"challenge_id": challenge_id}, ok=(201,), check=check_open_encounter,
            )
            if status != 201 or not enc:
                return
            if enc.get("p_capture") is None:  # the species is already owned: no capture
                action = random.choices(["attack", "escape"], weights=[85, 15])[0]
            else:
                action = random.choices(["attack", "capture", "escape"], weights=[60, 25, 15])[0]

            status, result = call(
                self, "POST", f"/encounters/{enc['id']}/action", "/encounters/[id]/action", acc,
                {"action": action}, ok=(200,), check=check_closed_encounter(action, enc["id"]),
            )
            if status != 200 or not result:
                return

            # The result must be saved: the same encounter is readable and unchanged.
            call(
                self, "GET", f"/encounters/{enc['id']}", "/encounters/[id]", acc,
                check=lambda b: None
                if b.get("id") == enc["id"] and b.get("result") == result["result"]
                else "the saved encounter differs from the answer of the action",
            )

    @task(2)
    def team_roundtrip(self):
        acc = self.account
        with acc.journey:
            if not acc.team_ids:
                return
            new_order = random.sample(acc.team_ids, k=len(acc.team_ids))
            status, _ = call(
                self, "PUT", "/team", "/team [save]", acc, {"monster_ids": new_order},
                check=lambda b: None if b.get("monster_ids") == new_order else "the saved team is not the one sent",
            )
            if status != 200:
                return
            acc.team_ids = new_order
            call(
                self, "GET", "/team", "/team [read]", acc,
                check=lambda b: None if b.get("monster_ids") == new_order else "the saved team did not persist",
            )

    @task(3)
    def encounter_history(self):
        call(self, "GET", "/encounters", "/encounters [history]", self.account, check=check_history)

    @task(2)
    def challenges(self):
        status, body = call(
            self, "GET", "/challenges", "/challenges", self.account,
            check=lambda b: None if len(b["challenges"]) == 16 else f"{len(b['challenges'])} challenges, expected 16",
        )
        if status == 200 and body:
            CHALLENGE_IDS[:] = [c["id"] for c in body["challenges"]]

    # -- social: profile, friends, challenges between players ----------------------
    def _social_pair(self):
        """(me, another player with a profile), or None while nobody else has one."""
        me = self.account
        if not me.player_id:
            status, body = call(
                self, "GET", "/players/me", "/players/me", me,
                check=lambda b: None if b.get("id") else "no player id",
            )
            if status != 200 or not body:
                return None
            me.player_id = body["id"]
        others = [a for a in ACCOUNTS if a is not me and a.player_id]
        return (me, random.choice(others)) if others else None

    @task(2)
    def friends(self):
        pair = self._social_pair()
        if not pair:
            return
        me, other = pair
        call(self, "POST", "/players/me/friends", "/players/me/friends [add]", me,
             {"friend_id": other.player_id}, ok=(200, 201))
        call(
            self, "GET", "/players/me/friends", "/players/me/friends", me,
            check=lambda b: None if any(f["id"] == other.player_id for f in b["friends"])
            else "the new friend is missing",
        )

    @task(1)
    def friend_challenge(self):
        pair = self._social_pair()
        if not pair:
            return
        me, other = pair
        # The Social Service only accepts a challenge between friends (otherwise 400), and
        # the pair is chosen at random: make them friends first (200 or 201 if they already are).
        status, _ = call(self, "POST", "/players/me/friends", "/players/me/friends [add]", me,
                         {"friend_id": other.player_id}, ok=(200, 201))
        if status not in (200, 201):
            return
        path = f"/players/{other.player_id}/challenge"
        status, _ = call(self, "POST", path, "/players/[id]/challenge [post]", me, ok=(200, 201, 409))
        if status in (200, 201):
            call(self, "GET", path, "/players/[id]/challenge", me)

    # -- routes with a rate limit (paced) -----------------------------------------
    @task(2)
    def collection(self):
        if RESPECT_LIMITS and not COLLECTION_PACER.try_acquire():
            return
        acc = self.account
        call(
            self, "GET", "/collection", "/collection", acc,
            check=lambda b: None
            if b["count"] == len(b["collection"]) >= 3
            and {str(m["ownership_id"]) for m in b["collection"]} >= set(acc.team_ids)
            else "the collection lost a monster of the team",
        )

    @task(2)
    def monsters_catalog(self):
        if RESPECT_LIMITS and not MONSTERS_PACER.try_acquire():
            return
        status, body = call(
            self, "GET", "/monsters", "/monsters",
            check=lambda b: None if isinstance(b, list) and len(b) == 16 else "the catalogue does not have 16 monsters",
        )
        if status == 200 and isinstance(body, list):
            MONSTER_IMAGES[:] = [m["image_url"] for m in body if m.get("image_url")]

    @task(1)
    def login_again(self):
        if RESPECT_LIMITS and not LOGIN_PACER.try_acquire():
            return
        call(
            self, "POST", "/auth", "/auth", None,
            {"username": self.account.username, "password": PASSWORD},
            check=lambda b: None if b.get("token_type") == "Bearer" and b.get("access_token") else "no bearer token",
        )

    @task(1)
    def create_account(self):
        if RESPECT_LIMITS and not ACCOUNT_PACER.try_acquire():
            return
        call(
            self, "POST", "/account", "/account", None,
            {"username": f"new_user_{uuid.uuid4().hex[:8]}", "password": PASSWORD},
            ok=(201,),
        )

    # -- public routes without a limit ---------------------------------------------
    @task(3)
    def monster_details(self):
        monster_id = random.randint(1, 16)
        call(
            self, "GET", f"/monsters/{monster_id}", "/monsters/[id]",
            check=lambda b: None if b.get("id") == monster_id else "wrong monster",
        )

    @task(1)
    def monster_asset(self):
        if not MONSTER_IMAGES:
            return
        path = random.choice(MONSTER_IMAGES)
        with self.client.get(path, name="/assets/monsters/[file]", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
            elif not resp.headers.get("Content-Type", "").startswith("image/"):
                resp.failure(f"not an image: {resp.headers.get('Content-Type')}")
            elif not resp.content:
                resp.failure("empty image")
            else:
                resp.success()

    @task(1)
    def health(self):
        call(self, "GET", "/health", "/health", check=lambda b: None if b.get("status") == "ok" else "not ok")

    # -- invalid input: every one of these MUST be refused --------------------------
    @task(1)
    def invalid_requests(self):
        acc = self.account
        if not acc.team_ids:
            return
        with acc.journey:
            kind = random.choice(["team_size", "not_owned", "challenge_text", "challenge_unknown", "no_token"])
            if kind == "team_size":
                call(self, "PUT", "/team", "/team [invalid: two monsters]", acc,
                     {"monster_ids": acc.team_ids[:2]}, ok=(400,),
                     check=lambda b: None if b.get("error") == "team_size" else f"error is {b.get('error')}")
            elif kind == "not_owned":
                call(self, "PUT", "/team", "/team [invalid: not owned]", acc,
                     {"monster_ids": [acc.team_ids[0], acc.team_ids[1], "999999999"]}, ok=(400,),
                     check=lambda b: None if b.get("error") == "not_owned" else f"error is {b.get('error')}")
            elif kind == "challenge_text":
                call(self, "POST", "/encounters", "/encounters [invalid: text id]", acc,
                     {"challenge_id": "abc"}, ok=(400,),
                     check=lambda b: None if b.get("error") == "invalid_input" else f"error is {b.get('error')}")
            elif kind == "challenge_unknown":
                call(self, "POST", "/encounters", "/encounters [invalid: unknown id]", acc,
                     {"challenge_id": 9999}, ok=(404,),
                     check=lambda b: None if b.get("error") == "challenge_not_found" else f"error is {b.get('error')}")
            else:
                call(self, "GET", "/team", "/team [invalid: no token]", None, ok=(401,),
                     check=lambda b: None if b.get("error") == "unauthorized" else f"error is {b.get('error')}")


# --------------------------------------------------------------------------- the rate limit itself


class RateLimitProbe(HttpUser):
    """Checks that the per-IP limit on /monsters is enforced. Run it on its own."""

    host = HOST
    wait_time = constant(1)
    # Locust drops a class with weight 0 even when it is named on the command line, but it
    # keeps one with a fixed count. So the probe gets one user only when its name is on the
    # command line, and a normal run never starts it.
    weight = 0
    fixed_count = 1 if "RateLimitProbe" in sys.argv else 0

    def on_start(self):
        self.client.verify = CA_CERT

    def _report(self, name: str, error: str = None):
        self.environment.events.request.fire(
            request_type="CHECK",
            name=name,
            response_time=0,
            response_length=0,
            exception=AssertionError(error) if error else None,
            context={},
        )

    @task
    def burst_until_throttled(self):
        retry_after = 60.0
        first_429_at = None
        for i in range(CATALOG_LIMIT + 5):
            with self.client.get("/monsters", name="/monsters (burst)", catch_response=True) as resp:
                if resp.status_code == 429:
                    if first_429_at is None:
                        first_429_at = i + 1
                        retry_after = _retry_after(resp, 60.0)
                        body = _json(resp)
                        if not (isinstance(body, dict) and body.get("error") == "rate_limit_exceeded"):
                            self._report("429 body is rate_limit_exceeded", "unexpected 429 body")
                    resp.success()
                elif resp.status_code == 200:
                    resp.success()
                else:
                    resp.failure(f"HTTP {resp.status_code}")

        if first_429_at is None:
            self._report(
                "/monsters limit enforced",
                f"no 429 after {CATALOG_LIMIT + 5} requests in a row",
            )
        else:
            self._report("/monsters limit enforced")

        # wait for the window to reset, then confirm the route recovers
        gevent.sleep(retry_after + 1)
        with self.client.get("/monsters", name="/monsters (after reset)", catch_response=True) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"still HTTP {resp.status_code} after Retry-After")


# --------------------------------------------------------------------------- pass / fail of the run


@events.quitting.add_listener
def check_thresholds(environment, **_kwargs):
    """With --headless the exit code says whether the run was good (useful in CI)."""
    total = environment.stats.total
    if not total.num_requests:
        log.error("no request was made")
        environment.process_exit_code = 1
        return
    if total.fail_ratio > FAIL_RATIO:
        log.error("failure ratio %.2f%% is above FAIL_RATIO %.2f%%", total.fail_ratio * 100, FAIL_RATIO * 100)
        environment.process_exit_code = 1
    if P95_MS and total.get_response_time_percentile(0.95) > P95_MS:
        log.error("95th percentile %s ms is above P95_MS %s ms", total.get_response_time_percentile(0.95), P95_MS)
        environment.process_exit_code = 1