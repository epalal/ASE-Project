"""Encounter Service stub, for the Social Service's tests.

It answers the call the Social Service makes to the Encounter Service:
  GET  /friend-team  (needs the internal secret)
"""

import os
import hmac
import time

from flask import Flask, jsonify, request


def create_stub(internal_secret=None, slow_seconds=None):
    app = Flask(__name__)
    secret = internal_secret or os.environ.get("SOCIAL_ENCOUNTER_SECRET", "stub-secret")
    delay = slow_seconds if slow_seconds is not None else float(os.environ.get("STUB_SLOW_SECONDS", "5"))
    calls = []

    @app.before_request
    def record_the_call():
        if not request.path.startswith("/__") and request.path != "/health":
            # The address exactly as it was sent, still encoded (for example %2F).
            raw_path = (request.environ.get("RAW_URI") or request.environ.get("REQUEST_URI") or request.path)
            calls.append(
                {"method": request.method, "path": raw_path.split("?")[0], "json": request.get_json(silent=True)}
            )

    @app.get("/health")
    def health():
        return jsonify(status="ok", service="encounter_stub")

    @app.get("/__calls")
    def received_calls():
        return jsonify(calls)

    @app.post("/__reset")
    def reset():
        calls.clear()
        return "", 204

    def chosen_failure(player_id):
        if player_id == "stub-500":
            return jsonify(error="stub_failure", message="The stub was asked to fail."), 500
        if player_id == "stub-slow":
            time.sleep(delay)
        return None

    @app.get("/internal/friend_team")
    def player_monsters():
        provided = request.headers.get("X-Internal-Secret", "").encode()
        if not provided or not hmac.compare_digest(provided, secret.encode()):
            return jsonify(error="forbidden", message="Wrong internal secret."), 403
        friend_id = request.args.get("friend_id")
        failure = chosen_failure(friend_id)
        if failure:
            return failure
        return jsonify(monster_ids=["1", "2", "3"])

    return app


app = create_stub()  # what `flask --app stub run` and gunicorn load
