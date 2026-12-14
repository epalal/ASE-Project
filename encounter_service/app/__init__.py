import logging
import os
import secrets
from datetime import datetime, timezone

from cryptography.fernet import Fernet
from flask import Flask, jsonify

from .errors import register_error_handlers
from .models import db

DEFAULT_RETRY_SECONDS = 30.0  # how often the real service sends pending rewards again


class StartupError(RuntimeError):
    """The service cannot start because a setting is missing."""


def _settings_from_environment():
    """Read the settings Docker Compose passes in, and name every missing one."""
    env = os.environ
    public_key = env.get("JWT_PUBLIC_KEY", "").replace("\\n", "\n")
    if not public_key and env.get("JWT_PUBLIC_KEY_PATH"):
        with open(env["JWT_PUBLIC_KEY_PATH"], encoding="utf-8") as key_file:
            public_key = key_file.read()
    data_key = None
    if env.get("DATA_KEY_PATH"):
        with open(env["DATA_KEY_PATH"], encoding="utf-8") as key_file:
            data_key = key_file.read().strip()
    settings = {
        "DATA_KEY": data_key,
        "SQLALCHEMY_DATABASE_URI": env.get("DATABASE_URL"),
        "JWT_PUBLIC_KEY": public_key,
        "MONSTER_SERVICE_URL": env.get("MONSTER_SERVICE_URL"),
        "SOCIAL_ENCOUNTER_SECRET": env.get("SOCIAL_ENCOUNTER_SECRET"),
        "ENCOUNTER_MONSTER_SECRET": env.get("ENCOUNTER_MONSTER_SECRET"),
        "CA_CERT_PATH": env.get("CA_CERT_PATH"),
        # How often pending rewards are sent again; only the real service has it.
        "REWARD_RETRY_SECONDS": float(env.get("REWARD_RETRY_SECONDS") or DEFAULT_RETRY_SECONDS),
    }
    if env.get("JWT_ISSUER"):
        settings["JWT_ISSUER"] = env["JWT_ISSUER"]
    if env.get("JWT_AUDIENCE"):
        settings["JWT_AUDIENCE"] = env["JWT_AUDIENCE"]

    required = {
        "DATABASE_URL": "SQLALCHEMY_DATABASE_URI",
        "JWT_PUBLIC_KEY (or JWT_PUBLIC_KEY_PATH)": "JWT_PUBLIC_KEY",
        "MONSTER_SERVICE_URL": "MONSTER_SERVICE_URL",
        "SOCIAL_ENCOUNTER_SECRET": "SOCIAL_ENCOUNTER_SECRET",
        "ENCOUNTER_MONSTER_SECRET": "ENCOUNTER_MONSTER_SECRET",
        "DATA_KEY_PATH": "DATA_KEY",
    }
    missing = [name for name, key in required.items() if not settings[key]]
    if missing:
        raise StartupError("The Encounter Service cannot start. Missing settings: " + ", ".join(missing))
    if settings["SOCIAL_ENCOUNTER_SECRET"] == settings["ENCOUNTER_MONSTER_SECRET"]:
        raise StartupError("SOCIAL_ENCOUNTER_SECRET and ENCOUNTER_MONSTER_SECRET must be different")
    return settings


MAX_BODY_BYTES = 10_000


def create_app(test_config=None, monster_client=None, draw=None, clock=None):
    """Without `test_config`, the settings come from the environment.

    `draw` returns a random number in [0, 1). Production uses the operating
    system's secure generator, so nobody can predict a roll; tests pass a fixed die."""
    app = Flask(__name__)
    app.config.from_mapping(
        # Design rule 6: tokens are issued by the Player Service for this game.
        JWT_ISSUER="player-service",
        JWT_AUDIENCE="monster-tamers",
        # Lab 8: our biggest request is a few hundred bytes, so a bigger body is
        # refused with 413 before it is read.
        MAX_CONTENT_LENGTH=MAX_BODY_BYTES,
    )
    app.config.update(_settings_from_environment() if test_config is None else test_config)

    if monster_client is None:  # production: the real Monster Service over HTTPS
        from .http_monster_client import HttpMonsterClient

        monster_client = HttpMonsterClient(
            app.config["MONSTER_SERVICE_URL"],
            app.config["ENCOUNTER_MONSTER_SECRET"],
            ca_cert_path=app.config.get("CA_CERT_PATH"),
        )
    app.extensions["monster_client"] = monster_client
    app.extensions["draw"] = draw or secrets.SystemRandom().random
    # `clock` returns the current UTC time; tests pass one they can move forward.
    app.extensions["clock"] = clock or (lambda: datetime.now(timezone.utc))
    # Lab 8: the key that encrypts the stored encounter snapshots (models.EncryptedJSON).
    app.extensions["fernet"] = Fernet(app.config["DATA_KEY"])
    register_error_handlers(app)

    db.init_app(app)
    with app.app_context():
        db.create_all()  # the challenges come later, from the catalogue, when first needed
        if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
            db.engine.dispose()

    if "REWARD_RETRY_SECONDS" in app.config:  # only the real service: tests send rewards themselves
        from .reward_retry import RewardRetry

        app.logger.setLevel(logging.INFO)  # so "Reward retry: 1 delivered..." reaches docker compose logs
        app.extensions["reward_retry"] = RewardRetry(app, app.config["REWARD_RETRY_SECONDS"]).start()

    @app.get("/health")
    def health():
        return jsonify(status="ok", service="encounter_service")

    from .challenges import challenges_bp
    from .encounters import encounters_bp
    from .team import team_bp

    app.register_blueprint(team_bp)
    app.register_blueprint(challenges_bp)
    app.register_blueprint(encounters_bp)

    return app
