import json
import os
from urllib.parse import quote

from flask import Flask, g, jsonify, request
import requests
from werkzeug.exceptions import HTTPException

from player_db import PlayerDatabase
from auth import require_player
import rules

app = Flask(__name__)
# DATABASE = "players.db"
DATABASE = os.environ.get("DATABASE_PATH", "/data/players.db")
ENCOUNTER_URL = "https://encounter-service:5003"
MONSTER_URL = "https://monster-service:5002"
REQUEST_TIMEOUT = 3
MAX_BODY_BYTES = 10_000
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES


class UpstreamServiceTimeout(Exception):
    """An internal service did not respond in time."""


class UpstreamServiceUnavailable(Exception):
    """An internal service could not be reached or returned an error."""


@app.errorhandler(HTTPException)
def handle_http_error(exc):
    return jsonify(error=exc.name.lower().replace(" ", "_"), message=exc.description), exc.code


@app.errorhandler(UpstreamServiceTimeout)
def handle_upstream_timeout(_exc):
    return jsonify(error="upstream_timeout", message="An internal service did not respond in time."), 504


@app.errorhandler(UpstreamServiceUnavailable)
def handle_upstream_unavailable(_exc):
    return jsonify(error="upstream_error", message="An internal service request failed."), 502


@app.errorhandler(Exception)
def handle_unexpected_error(_exc):
    return jsonify(error="server_error", message="An unexpected error occurred."), 500


@app.get("/health")
def health():
    return jsonify(status="ok", service="social_service"), 200


def _get_json(session, url, *, allow_400=False, **kwargs):
    try:
        response = session.get(url, timeout=REQUEST_TIMEOUT, **kwargs)
    except requests.Timeout as exc:
        raise UpstreamServiceTimeout() from exc
    except requests.RequestException as exc:
        raise UpstreamServiceUnavailable() from exc

    status_code = getattr(response, "status_code", 200)
    if status_code >= 400 and not (allow_400 and status_code == 400):
        raise UpstreamServiceUnavailable()

    try:
        payload = json.loads(response.content)
    except ValueError as exc:
        raise UpstreamServiceUnavailable() from exc
    if not isinstance(payload, dict):
        raise UpstreamServiceUnavailable()
    return payload


def _extract_team_data(team, collection):
    monster_ids = team.get("monster_ids")
    owned_list = collection.get("collection")
    if not isinstance(monster_ids, list) or not isinstance(owned_list, list):
        raise UpstreamServiceUnavailable()
    owned_by_id = {str(m.get("ownership_id")): m for m in owned_list if isinstance(m, dict)}
    return [owned_by_id[str(mid)] for mid in monster_ids if str(mid) in owned_by_id]


def get_db():
    if "db" not in g:
        g.db = PlayerDatabase(DATABASE)
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, (jsonify(error="Request body must be a JSON object."), 400)
    return data, None



@app.route("/players/me", methods=["GET", "PUT"])
@require_player
def player_route():
    db = get_db()

    if request.method == "GET":
        player = db.get_player(g.player_id)
        if player is None:
            db.set_player(
                player_id=g.player_id,
                name=g.username or g.player_id,
                avatar="1",
                faction="red",
            )
            player = db.get_player(g.player_id)
        return jsonify(player)

    data, error = json_object()
    if error:
        return error

    if "name" not in data:
        return jsonify(error="Missing required field: name."), 400
    if "avatar" not in data:
        return jsonify(error="Missing required field: avatar."), 400
    if type(data["name"]) != str or not 1 <= len(data["name"]) <= 24 or \
        not data["name"].isprintable() or any(ch.isspace() for ch in data["name"]):
        return jsonify(error="Invalid name."), 400
    if type(data["avatar"]) != str or len(data["avatar"]) > 2 or not data["avatar"].isdigit():
        return jsonify(error="Invalid avatar."), 400
    
    # Replacing the player's data
    db.set_player(
        player_id=g.player_id,
        name=data["name"],
        avatar=data["avatar"],
        faction="red",
    )
    return jsonify(db.get_player(g.player_id)), 200


@app.route("/players/me/friends", methods=["GET", "POST"])
@require_player
def friends_route():
    db = get_db()

    if db.get_player(g.player_id) is None:
        return jsonify(error="Player not found."), 404

    if request.method == "GET":
        return jsonify(friends=db.get_friends(g.player_id))

    data, error = json_object()
    if error:
        return error

    friend_id = data.get("friend_id")
    if (
        not isinstance(friend_id, str)
        or not 1 <= len(friend_id.strip()) <= 64
        or friend_id != friend_id.strip()
        or not friend_id.isprintable()
    ):
        return jsonify(error="Invalid friend_id."), 400

    try:
        added = db.add_friend(g.player_id, friend_id)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception as e:
        return jsonify(error="Could not add friendship; check that both players exist."), 400

    # POST creates a relationship; report whether it was newly created.
    if added:
        return jsonify(player_id=g.player_id, friend_id=friend_id), 201
    return jsonify(message="Friendship already exists."), 200


@app.route(
    "/players/<string:player_2_id>/challenge",
    methods=["GET", "POST"],
)
@require_player
def challenge_route(player_2_id):
    db = get_db()
    session = requests.Session()
    session.verify = os.getenv("CA_PATH")

    if g.player_id == player_2_id:
        return jsonify(error="A player cannot challenge themselves."), 400

    if db.get_player(g.player_id) is None or db.get_player(player_2_id) is None:
        return jsonify(error="Both players must exist."), 404

    # Normalize the pair so /players/1/.../2 and /players/2/.../1
    # refer to the same challenge.
    first, second = sorted((g.player_id, player_2_id))

    # Get challenge status
    row = db.conn.execute("""
        SELECT challenge_id, player_1, player_2, host, winner,
                CASE WHEN winner IS NULL THEN 'pending'
                    ELSE 'completed'
                END AS status
        FROM Challenge
        WHERE MIN(player_1, player_2) = ?
            AND MAX(player_1, player_2) = ?
    """, (first, second)).fetchone()
    # print(dict(row))
    if request.method == "GET":
        if row is None:
            return jsonify(error="Challenge not found."), 404
        data = dict(row)
        if g.player_id not in [data["player_1"], data["player_2"]]:
            return jsonify(error="You're not a member of the challenge."), 401
        return jsonify(data)
    if request.method == "POST":
        friends = db.get_friends(g.player_id)
        players_are_friends = False
        for friend in friends:
            if friend["id"] == player_2_id:
                players_are_friends = True
        if not players_are_friends:
            return jsonify(error="Players are not friends."), 400
        if row is not None:
            data = dict(row)
            # print(data.get("winner"), data.get("host"), g.player_id)
            if not data.get("winner") and data.get("host") != g.player_id:
                # Both player are waiting: resolving the challenge
                team_1 = _get_json(
                    session,
                    ENCOUNTER_URL + "/internal/friend_team",
                    allow_400=True,
                    params={"friend_id": data["player_1"]},
                    headers={"X-Internal-Secret": os.getenv("SOCIAL_ENCOUNTER_SECRET")},
                )
                team_2 = _get_json(
                    session,
                    ENCOUNTER_URL + "/internal/friend_team",
                    allow_400=True,
                    params={"friend_id": data["player_2"]},
                    headers={"X-Internal-Secret": os.getenv("SOCIAL_ENCOUNTER_SECRET")},
                )
                if "monster_ids" not in team_1 or "monster_ids" not in team_2:
                    return jsonify(error="Setup a team first."), 400
                collection_1 = _get_json(
                    session,
                    MONSTER_URL + "/internal/players/" + quote(data["player_1"], safe="") + "/monsters",
                    headers={"X-Internal-Secret": os.getenv("SOCIAL_MONSTER_SECRET")},
                )
                collection_2 = _get_json(
                    session,
                    MONSTER_URL + "/internal/players/" + quote(data["player_2"], safe="") + "/monsters",
                    headers={"X-Internal-Secret": os.getenv("SOCIAL_MONSTER_SECRET")},
                )
                # print(team_1, team_2, collection_1, collection_2)

                team_1_data = _extract_team_data(team_1, collection_1)
                team_2_data = _extract_team_data(team_2, collection_2)

                winner = rules.extract_winner(team_1_data, team_2_data)
                winner = data["player_1"] if winner == 1 else data["player_2"]
                cursor = db.conn.execute("""
                    UPDATE Challenge
                    SET winner=?
                    WHERE challenge_id=? AND winner IS NULL
                """, (winner, data["challenge_id"]))
                db.conn.commit()
                if cursor.rowcount == 0:
                    return jsonify(error="Challenge has already been resolved."), 409
                data["status"] = "completed"
                data["winner"] = winner
                return jsonify(data), 200
        # Create a new challenge
        team = _get_json(
            session,
            ENCOUNTER_URL + "/internal/friend_team",
            allow_400=True,
            params={"friend_id": g.player_id},
            headers={"X-Internal-Secret": os.getenv("SOCIAL_ENCOUNTER_SECRET")},
        )
        if "monster_ids" not in team:
            return jsonify(error="Setup a team first."), 400
        try:
            cursor = db.conn.execute("""
                DELETE FROM Challenge
                WHERE player_1=? AND player_2=?
            """, (first, second))
            # db.conn.commit()
            cursor = db.conn.execute("""
                INSERT INTO Challenge (player_1, player_2, host)
                VALUES (?, ?, ?)
            """, (first, second, g.player_id))
            db.conn.commit()
        except Exception:
            db.conn.rollback()
            return jsonify(error="A challenge for this player pair already exists."), 409

        challenge = db.get_challenge_status(cursor.lastrowid)
        return jsonify(challenge), 201


if __name__ == "__main__":
    server_pem = os.getenv("SERVER_PEM", "/certs/server.pem")
    server_key = os.getenv("SERVER_KEY", "/certs/server.key")
    app.run(host=os.environ.get("HOST", "127.0.0.1"), ssl_context=(server_pem, server_key), port=5006)
