import hashlib
import json
import os
import time
import redis

from bcrypt import checkpw, gensalt, hashpw
from flask import Flask, current_app, g, jsonify, request
import jwt
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from audit import audit
from db.db import User, db

MAX_BODY_BYTES = 10_000
MAX_USERNAME_LENGTH = 64
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72 
TOKEN_TTL_SECONDS = 15 * 60
JWT_ISSUER = "player-service"
JWT_AUDIENCE = "monster-tamers"
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_TIME_SECONDS = 60
DUMMY_PASSWORD_HASH = hashpw(b"no-such-user", gensalt())

RESERVE_LOGIN_ATTEMPT_SCRIPT = """
local max_attempts = tonumber(ARGV[1])
local lockout = tonumber(ARGV[2])
local attempts = tonumber(redis.call('GET', KEYS[1]) or '0')
if attempts >= max_attempts then
    return {0, math.max(1, math.ceil(redis.call('PTTL', KEYS[1]) / 1000))}
end
attempts = redis.call('INCR', KEYS[1])
if attempts == max_attempts then
    redis.call('EXPIRE', KEYS[1], lockout)
elseif attempts == 1 then
    redis.call('EXPIRE', KEYS[1], lockout * 2)
end
return {attempts, 0}
"""

def _login_attempt_key(username: str) -> str:
    username_hash = hashlib.sha256(username.encode("utf-8")).hexdigest()
    return f"player-service:login-attempts:{username_hash}"

def _reserve_login_attempt(username: str) -> tuple[int, int]:
    attempt, wait_seconds = redis_client.eval(
        RESERVE_LOGIN_ATTEMPT_SCRIPT,
        1,
        _login_attempt_key(username),
        MAX_LOGIN_ATTEMPTS,
        LOCKOUT_TIME_SECONDS,
    )
    return int(attempt), int(wait_seconds)

def _clear_failed_logins(username: str) -> None:
    redis_client.delete(_login_attempt_key(username))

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

def _load_private_key(app_config) -> str | None:
    if app_config.get("JWT_PRIVATE_KEY"):
        return app_config["JWT_PRIVATE_KEY"]
    path = app_config.get("JWT_PRIVATE_KEY_PATH")
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as key_file:
            return key_file.read()
    return None

def _read_secret(path: str) -> str:
    """A Docker secret is a file in /run/secrets; a trailing newline is not part of it."""
    with open(path, "r", encoding="utf-8") as secret_file:
        return secret_file.read().rstrip("\r\n")

def _redis_password(env) -> str | None:
    if env.get("REDIS_PASSWORD_FILE"):
        return _read_secret(env["REDIS_PASSWORD_FILE"]) or None
    return env.get("REDIS_PASSWORD") or None

def _database_url(env) -> str | None:
    """DB_HOST_URL (no password) plus the password in DB_PASSWORD_FILE, so the password
    is not in the environment. DATABASE_URL, with the password inside, still works."""
    if env.get("DB_PASSWORD_FILE") and env.get("DB_HOST_URL"):
        url = make_url(env["DB_HOST_URL"]).set(password=_read_secret(env["DB_PASSWORD_FILE"]))
        return url.render_as_string(hide_password=False)
    return env.get("DATABASE_URL")

def make_redis_client(env=os.environ):
    """With REDIS_CA_CERT_PATH set (Compose does), the connection uses TLS and the
    certificate of player-redis must be signed by that CA and match the host name."""
    tls = {}
    ca_path = env.get("REDIS_CA_CERT_PATH")
    if ca_path:
        tls = {
            "ssl": True,
            "ssl_ca_certs": ca_path,
            "ssl_cert_reqs": "required",
            "ssl_check_hostname": True,
        }
    return redis.StrictRedis(
        host=env.get("REDIS_HOST", "localhost"),
        port=int(env.get("REDIS_PORT", 6379)),
        db=int(env.get("REDIS_DB", 0)),
        password=_redis_password(env),
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
        **tls,
    )

redis_client = make_redis_client()

def create_app(test_config=None):
    app = Flask(__name__)
    database_url = _database_url(os.environ)
    if test_config is None and not database_url:
        raise RuntimeError(
            "DATABASE_URL, or DB_HOST_URL with DB_PASSWORD_FILE, must be set before starting the Player Service"
        )

    app.config.from_mapping(
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=MAX_BODY_BYTES,
        JWT_PRIVATE_KEY=os.environ.get("JWT_PRIVATE_KEY", "").replace("\\n", "\n") or None,
        JWT_PRIVATE_KEY_PATH=os.environ.get("JWT_PRIVATE_KEY_PATH", "/certs/jwt_private.pem"),
        TOKEN_TTL_SECONDS=int(os.environ.get("TOKEN_TTL_SECONDS", TOKEN_TTL_SECONDS)),
    )
    if test_config:
        app.config.update(test_config)
    # The environment may shorten the token lifetime, never extend it.
    if not 1 <= app.config["TOKEN_TTL_SECONDS"] <= TOKEN_TTL_SECONDS:
        raise RuntimeError(f"TOKEN_TTL_SECONDS must be between 1 and {TOKEN_TTL_SECONDS}")

    db.init_app(app)

    @app.errorhandler(HTTPException)
    def handle_http_error(exc):
        return error(exc.name.lower().replace(" ", "_"), exc.description, exc.code)

    @app.errorhandler(Exception)
    def handle_unexpected_error(_exc):
        db.session.rollback()
        return error("server_error", "An unexpected error occurred", 500)

    @app.after_request
    def audit_request(response):
        if request.endpoint == "health":
            return response
        status = response.status_code
        outcome = (
            "success"
            if status < 400
            else "denied"
            if status in (401, 403, 429)
            else "failure"
        )
        audit(
            "request",
            outcome,
            user=g.get("audit_user", "-"),
            method=request.method,
            path=request.path,
            status=status,
            ip=request.remote_addr,
        )
        return response

    @app.post("/account")
    def account():
        try:
            body = _require_json_object()
            username, password = _validate_credentials(body)
        except ValueError as exc:
            return error("invalid_input", str(exc), 400)

        g.audit_user = username
        existing_user = User.query.filter_by(username=username).first()
        if existing_user:
            return error("user_exists", "Username already exists", 409)

        hashed_password = hashpw(password.encode("utf-8"), gensalt()).decode("utf-8")
        new_user = User(username=username, password_hashed=hashed_password)
        db.session.add(new_user)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return error("user_exists", "Username already exists", 409)

        return (
            jsonify(
                message="Account created successfully",
                username=new_user.username,
                id=new_user.id,
            ),
            201,
        )

    @app.post("/auth")
    def auth():
        try:
            body = _require_json_object()
            username, password = _validate_credentials(body)
        except ValueError as exc:
            audit("login", "failure", user="?", ip=request.remote_addr)
            return error("invalid_input", str(exc), 400)

        g.audit_user = username

        attempt, lockout_seconds = _reserve_login_attempt(username)
        if lockout_seconds > 0:
            audit("login", "denied", user=username, ip=request.remote_addr)
            return error(
                "too_many_attempts",
                f"Too many failed login attempts. Try again in {lockout_seconds} seconds.",
                429,
            )

        user = User.query.filter_by(username=username).first()
        stored_hash = (
            user.password_hashed.encode("utf-8") if user else DUMMY_PASSWORD_HASH
        )
        password_ok = checkpw(password.encode("utf-8"), stored_hash)
        if not user or not password_ok:
            audit("login", "denied", user=username, ip=request.remote_addr)
            if attempt >= MAX_LOGIN_ATTEMPTS:
                return error(
                    "too_many_attempts",
                    "Too many failed login attempts. Please wait 1 minute before retrying.",
                    429,
                )
            return error("unauthorized", "Invalid username or password", 401)

        _clear_failed_logins(username)

        private_key = _load_private_key(current_app.config)
        if not private_key:
            audit("login", "failure", user=username, ip=request.remote_addr)
            return error("server_error", "JWT signing keys not available", 500)

        now = int(time.time())
        payload = {
            "iss": JWT_ISSUER,
            "sub": str(user.id),
            "aud": JWT_AUDIENCE,
            "username": user.username,
            "iat": now,
            "exp": now + current_app.config["TOKEN_TTL_SECONDS"],
        }
        token = jwt.encode(
            payload,
            private_key,
            algorithm="RS256",
            headers={"alg": "RS256", "typ": "JWT"},
        )

        audit(
            "login", "success", user=username, user_id=user.id, ip=request.remote_addr
        )

        response_data = {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": current_app.config["TOKEN_TTL_SECONDS"],
        }

        return jsonify(response_data), 200, {
            "Cache-Control": "no-store",
            "Pragma": "no-cache"
        }

    @app.get("/health")
    def health():
        return jsonify(status="healthy"), 200

    return app

if __name__ == "__main__":
    create_app().run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=5001,
        ssl_context=("/certs/server.pem", "/certs/server.key"),
    )
