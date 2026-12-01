"""Stub of the Player Service, based on app.py. For tests only.

Differences from app.py:
- users are kept in memory instead of PostgreSQL;
- failed logins are counted in memory instead of Redis (same limits);
- JWTs are signed with a throwaway key generated at startup;
- no audit log.
"""
import json
import math
import os
import threading
import time
import uuid

from bcrypt import checkpw, gensalt, hashpw
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask, current_app, jsonify, request
import jwt
from werkzeug.exceptions import HTTPException

MAX_BODY_BYTES = 10_000
MAX_USERNAME_LENGTH = 64
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72  # bcrypt silently truncates beyond 72 bytes
TOKEN_TTL_SECONDS = 15 * 60
JWT_ISSUER = "player-service"
JWT_AUDIENCE = "monster-tamers"
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_TIME_SECONDS = 60

class LoginAttempts:
    """In-memory copy of the Redis script in app.py."""

    def __init__(self, clock):
        self._clock = clock
        self._entries = {}  # username -> (attempts, expiry time)
        self._lock = threading.Lock()

    def reserve(self, username) -> tuple[int, int]:
        """Return (attempt number, 0) if allowed, (0, seconds to wait) if locked."""
        with self._lock:
            now = self._clock()
            count, expires_at = self._entries.get(username, (0, 0))
            if count and now >= expires_at:
                count = 0
            if count >= MAX_LOGIN_ATTEMPTS:
                return 0, max(1, math.ceil(expires_at - now))
            count += 1
            if count == MAX_LOGIN_ATTEMPTS:
                expires_at = now + LOCKOUT_TIME_SECONDS
            elif count == 1:
                expires_at = now + LOCKOUT_TIME_SECONDS * 2
            self._entries[username] = (count, expires_at)
            return count, 0

    def clear(self, username) -> None:
        with self._lock:
            self._entries.pop(username, None)

def error(code: str, message: str, status: int = 400):
    return jsonify(error=code, message=message), status

def _reject_json_constant(constant: str):
    raise ValueError(f"Unsupported JSON constant: {constant}")

def _require_json_object():
    raw = request.get_data(as_text=True)
    if not raw:
        raise ValueError("Request body must be a JSON object")
    try:
        body = json.loads(raw, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError) as exc:  # RecursionError: very deep nesting
        raise ValueError("Request body must be a valid JSON object") from exc
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")
    return body

def _validate_credentials(body: dict):
    username = body.get("username")
    password = body.get("password")

    if not isinstance(username, str) or not isinstance(password, str):
        raise ValueError("Username and password must be strings")
    if (
        not 1 <= len(username) <= MAX_USERNAME_LENGTH
        or username != username.strip()
        or not username.isprintable()
        or any(ch.isspace() for ch in username)
    ):
        raise ValueError(
            "Username must be 1 to 64 printable characters with no spaces or control characters"
        )
    if any("\ud800" <= ch <= "\udfff" for ch in password):
        raise ValueError("Password must be valid text")
    if (
        len(password) < MIN_PASSWORD_LENGTH
        or len(password.encode("utf-8")) > MAX_PASSWORD_BYTES
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in password)
    ):
        raise ValueError(
            f"Password must be {MIN_PASSWORD_LENGTH} characters to {MAX_PASSWORD_BYTES} bytes with no control characters"
        )
    return username, password

def _generate_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")

def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        MAX_CONTENT_LENGTH=MAX_BODY_BYTES,
        # Never read the real key: the stub creates its own.
        JWT_PRIVATE_KEY=_generate_private_key(),
        TOKEN_TTL_SECONDS=int(os.environ.get("TOKEN_TTL_SECONDS", TOKEN_TTL_SECONDS)),
        CLOCK=time.monotonic,  # tests can pass a fake clock to end a lockout
    )
    if test_config:
        app.config.update(test_config)
    if not 1 <= app.config["TOKEN_TTL_SECONDS"] <= TOKEN_TTL_SECONDS:
        raise RuntimeError(f"TOKEN_TTL_SECONDS must be between 1 and {TOKEN_TTL_SECONDS}")

    # username -> {"id", "username", "password_hashed"}; replaces the database
    users = {}
    users_lock = threading.Lock()
    login_attempts = LoginAttempts(app.config["CLOCK"])

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        return error(exc.name.lower().replace(" ", "_"), exc.description, exc.code)

    @app.errorhandler(Exception)
    def handle_unexpected_error(_exc):
        return error("server_error", "An unexpected error occurred", 500)

    @app.post("/account")
    def account():
        try:
            body = _require_json_object()
            username, password = _validate_credentials(body)
        except ValueError as exc:
            return error("invalid_input", str(exc), 400)

        if username in users:
            return error("user_exists", "Username already exists", 409)

        hashed_password = hashpw(password.encode("utf-8"), gensalt()).decode("utf-8")
        new_user = {
            "id": str(uuid.uuid4()),
            "username": username,
            "password_hashed": hashed_password,
        }
        # Same role as the unique constraint: only one concurrent request wins.
        with users_lock:
            if users.setdefault(username, new_user) is not new_user:
                return error("user_exists", "Username already exists", 409)

        return (
            jsonify(
                message="Account created successfully",
                username=new_user["username"],
                id=new_user["id"],
            ),
            201,
        )

    @app.post("/auth")
    def auth():
        try:
            body = _require_json_object()
            username, password = _validate_credentials(body)
        except ValueError as exc:
            return error("invalid_input", str(exc), 400)

        attempt, lockout_seconds = login_attempts.reserve(username)
        if lockout_seconds > 0:
            return error(
                "too_many_attempts",
                f"Too many failed login attempts. Try again in {lockout_seconds} seconds.",
                429,
            )

        user = users.get(username)
        if not user or not checkpw(
            password.encode("utf-8"), user["password_hashed"].encode("utf-8")
        ):
            if attempt >= MAX_LOGIN_ATTEMPTS:
                return error(
                    "too_many_attempts",
                    "Too many failed login attempts. Please wait 1 minute before retrying.",
                    429,
                )
            return error("unauthorized", "Invalid username or password", 401)

        login_attempts.clear(username)

        private_key = current_app.config["JWT_PRIVATE_KEY"]
        if not private_key:
            return error("server_error", "JWT signing keys not available", 500)

        now = int(time.time())
        payload = {
            "iss": JWT_ISSUER,
            "sub": user["id"],
            "aud": JWT_AUDIENCE,
            "username": user["username"],
            "iat": now,
            "exp": now + current_app.config["TOKEN_TTL_SECONDS"],
        }
        token = jwt.encode(
            payload,
            private_key,
            algorithm="RS256",
            headers={"alg": "RS256", "typ": "JWT"},
        )

        return (
            jsonify(
                message="Successful login",
                username=user["username"],
                id=user["id"],
                token=token,
            ),
            200,
        )

    @app.get("/health")
    def health():
        return jsonify(status="healthy"), 200

    return app

if __name__ == "__main__":
    create_app().run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=5010,
        ssl_context=("/certs/server.pem", "/certs/server.key"),
    )
