import itertools
import os
import random
import time
import uuid

import gevent
import urllib3
from gevent.lock import Semaphore
from locust import HttpUser, between, constant, task

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HOST = os.environ.get("GATEWAY_HOST", "https://localhost:5005")
CA_CERT = os.environ.get("GATEWAY_CA_CERT") or False
POOL_SIZE = max(1, int(os.environ.get("ACCOUNT_POOL_SIZE", "5")))
RESPECT_LIMITS = os.environ.get("RESPECT_LIMITS", "1") != "0"

PASSWORD = "securepassword123"
RUN_ID = uuid.uuid4().hex[:8]

# Limits configured in app.py (per minute, per IP). Keep in sync if you change them.
AUTH_LIMIT = 20
CATALOG_LIMIT = 30
SAFETY = 0.85  # use at most 85% of each quota


class Pacer:
    """Spaces calls evenly so we never exceed `per_minute` (shared by all users)."""

    def __init__(self, per_minute: float):
        self.interval = 60.0 / per_minute
        self._next = 0.0
        self._lock = Semaphore()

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


class Account:
    def __init__(self, index: int):
        self.username = f"load_{RUN_ID}_{index}"
        self.registered = False
        self.token = None
        self.lock = Semaphore()


ACCOUNTS = [Account(i) for i in range(POOL_SIZE)]
_account_counter = itertools.count()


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
        try:
            acc.token = resp.json().get("access_token")
        except ValueError:
            acc.token = None


def ensure_ready(user, acc: Account) -> None:
    """Register (once) and log in (once) a pooled account."""
    with acc.lock:
        if not acc.registered:
            resp = _post_auth(
                user, ACCOUNT_PACER, "/account", "/account (setup)",
                {"username": acc.username, "password": PASSWORD},
                accept=(409,),  # already exists: fine
            )
            acc.registered = resp is not None and resp.status_code in (201, 409)
        if acc.registered and acc.token is None:
            _login(user, acc)


def refresh_token(user, acc: Account, rejected_token) -> None:
    with acc.lock:
        if acc.token == rejected_token:  # nobody refreshed it already
            acc.token = None
            _login(user, acc)


class GatewayUser(HttpUser):
    host = HOST
    wait_time = between(1, 3)

    def on_start(self):
        self.client.verify = CA_CERT
        self.account = ACCOUNTS[next(_account_counter) % POOL_SIZE]
        ensure_ready(self, self.account)

    # -- helpers ---------------------------------------------------------
    def _get(self, path: str, name: str, authed: bool = False, pacer: Pacer = None):
        if pacer is not None and RESPECT_LIMITS and not pacer.try_acquire():
            return  # quota used up: skip instead of earning a 429

        for attempt in (0, 1):
            token = None
            if authed:
                if self.account.token is None:
                    ensure_ready(self, self.account)
                token = self.account.token
            headers = {"Authorization": f"Bearer {token}"} if token else {}

            relogin = False
            with self.client.get(path, headers=headers, name=name, catch_response=True) as resp:
                if resp.status_code == 429:
                    _mark_throttled(resp, name)
                elif resp.status_code == 401 and authed and attempt == 0:
                    resp.failure("token rejected, logging in again")
                    relogin = True
                elif resp.status_code != 200:
                    resp.failure(f"HTTP {resp.status_code}")
                else:
                    try:
                        resp.json()
                        resp.success()
                    except ValueError:
                        resp.failure("response is not JSON")
            if not relogin:
                return
            refresh_token(self, self.account, token)

    # -- rate-limited routes (paced) -------------------------------------
    @task(3)
    def monsters_catalog(self):
        self._get("/monsters", "/monsters", pacer=MONSTERS_PACER)

    @task(2)
    def collection(self):
        self._get("/collection", "/collection", authed=True, pacer=COLLECTION_PACER)

    @task(1)
    def login_again(self):
        if RESPECT_LIMITS and not LOGIN_PACER.try_acquire():
            return
        with self.client.post(
            "/auth",
            json={"username": self.account.username, "password": PASSWORD},
            name="/auth",
            catch_response=True,
        ) as resp:
            if resp.status_code == 429:
                _mark_throttled(resp, "/auth")
            elif resp.status_code == 200:
                resp.success()

    @task(1)
    def create_account(self):
        if RESPECT_LIMITS and not ACCOUNT_PACER.try_acquire():
            return
        with self.client.post(
            "/account",
            json={"username": f"new_user_{uuid.uuid4().hex[:8]}", "password": PASSWORD},
            name="/account",
            catch_response=True,
        ) as resp:
            if resp.status_code == 429:
                _mark_throttled(resp, "/account")
            elif resp.status_code == 201:
                resp.success()

    # -- routes without a limit: this is where the load goes -------------
    @task(3)
    def team(self):
        self._get("/team", "/team", authed=True)

    @task(2)
    def challenges(self):
        self._get("/challenges", "/challenges", authed=True)

    @task(2)
    def encounter_history(self):
        self._get("/encounters", "/encounters", authed=True)

    @task(3)
    def monster_details(self):
        self._get(f"/monsters/{random.randint(1, 16)}", "/monsters/[id]")

    @task(1)
    def health(self):
        self._get("/health", "/health")


class RateLimitProbe(HttpUser):
    """Checks that the per-IP limit on /monsters is enforced. Run it on its own."""

    host = HOST
    wait_time = constant(1)
    weight = 0  # never spawned unless named on the command line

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
                        try:
                            body_ok = resp.json().get("error") == "rate_limit_exceeded"
                        except ValueError:
                            body_ok = False
                        if not body_ok:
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
