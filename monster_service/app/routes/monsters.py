import json
import math
import os
from flask import Blueprint, jsonify, request, g, send_from_directory, current_app
from sqlalchemy.exc import IntegrityError
from ..audit import audit
from ..models import AppliedReward, db, MonsterCatalog, PlayerMonster, player_id_lookup
from ..initial_monsters import STARTER_MONSTER_IDS
from ..auth import require_jwt, require_internal_secret

monsters_bp = Blueprint('monsters', __name__)

MAX_DB_INTEGER = 2**31 - 1
MAX_OWNED_IDS_BATCH = 100


def _error(code: str, message: str, status: int):
    return jsonify({"error": code, "message": message}), status


def _is_valid_id(value) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 64
        and value == value.strip()
        and value.isprintable()
    )


def _is_valid_int(value, minimum: int = 0, maximum: int = MAX_DB_INTEGER) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and minimum <= value <= maximum
    )


def _reject_json_constant(constant: str):
    raise ValueError(f"Unsupported JSON constant: {constant}")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("JSON float must be finite")
    return value


def _parse_json_object():
    raw = request.get_data(as_text=True)
    if not raw:
        return None
    try:
        data = json.loads(raw, parse_constant=_reject_json_constant, parse_float=_finite_float)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None

# US-06: Initialization of starter monsters for a player
def get_starter_monsters(player_id: str):
    player_lookup = player_id_lookup(player_id)
    owned = PlayerMonster.query.filter_by(player_lookup=player_lookup).all()
    if not owned:
        try:
            for m_id in STARTER_MONSTER_IDS:
                catalog_item = db.session.get(MonsterCatalog, m_id)
                if catalog_item:
                    pm = PlayerMonster(player_id=player_id, monster_id=m_id, atk=catalog_item.power, hp=catalog_item.hp)
                    db.session.add(pm)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
        owned = PlayerMonster.query.filter_by(player_lookup=player_lookup).all()
    return owned

# US-10: Full catalog of monsters
@monsters_bp.route('/monsters', methods=['GET'])
def get_catalog():
    monsters = MonsterCatalog.query.order_by(MonsterCatalog.id.asc()).all()
    return jsonify([m.to_dict() for m in monsters]), 200

# US-11: Details and image of a single monster
@monsters_bp.route('/monsters/<int:monster_id>', methods=['GET'])
def get_monster_detail(monster_id):
    if monster_id < 1 or monster_id > 16:
        return _error("monster_not_found", "ID not valid (must be between 1 and 16)", 404)
    monster = db.session.get(MonsterCatalog, monster_id)
    if not monster:
        return _error("monster_not_found", "Monster not found", 404)
    return jsonify(monster.to_dict()), 200

# US-11: Serve monster images from the static assets directory (safer implementation for accessing images)
@monsters_bp.route('/assets/monsters/<path:filename>', methods=['GET'])
def serve_monster_images(filename):
    """Serve monster images from the static assets directory."""
    images_dir = os.path.join(current_app.root_path, 'static', 'assets', 'monsters')
    return send_from_directory(images_dir, filename)

# US-06 & US-09: Get player's monster collection
@monsters_bp.route('/collection', methods=['GET'])
@require_jwt
def get_player_collection():
    player_id = g.player_id
    owned_monsters = get_starter_monsters(player_id)
    return jsonify({
        "player_id": player_id,
        "count": len(owned_monsters),
        "collection": [pm.to_dict() for pm in owned_monsters]
    }), 200

# C9: Return the player's collection to the Encounter service
@monsters_bp.route('/internal/players/<player_id>/monsters', methods=['GET'])
@require_internal_secret("ENCOUNTER_MONSTER_SECRET", "SOCIAL_MONSTER_SECRET")
def get_player_monsters(player_id):
    if not _is_valid_id(player_id):
        return _error("invalid_input", "player_id must be 1 to 64 printable characters", 400)
    owned_monsters = get_starter_monsters(player_id)
    return jsonify({
        "player_id": player_id,
        "count": len(owned_monsters),
        "collection": [monster.to_dict() for monster in owned_monsters],
    }), 200

# C10: Apply encounter rewards from the Encounter service
@monsters_bp.route('/internal/rewards', methods=['POST'])
@require_internal_secret("ENCOUNTER_MONSTER_SECRET")
def grant_reward():
    data = _parse_json_object()
    if data is None:
        return _error("invalid_input", "Request body must be a valid JSON object", 400)

    player_id = data.get("player_id")
    encounter_id = data.get("encounter_id")
    if not _is_valid_id(player_id) or not _is_valid_id(encounter_id):
        return _error(
            "invalid_input",
            "player_id and encounter_id must be 1 to 64 printable characters",
            400,
        )

    g.player_id = player_id

    if db.session.get(AppliedReward, encounter_id):
        audit("grant_reward", "idempotent", user=player_id, encounter_id=encounter_id)
        return jsonify({"message": "Reward for this encounter has already been granted"}), 200

    has_stats = "owned_monster_ids" in data
    has_capture = "captured_species_id" in data
    if has_stats == has_capture:
        audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reason="ambiguous_or_missing_reward")
        return _error("invalid_input", "Specify either a stats reward or a capture reward", 400)

    try:
        if has_stats:
            owned_ids = data["owned_monster_ids"]
            atk_bonus = data.get("atk_bonus", 0)
            hp_bonus = data.get("hp_bonus", 0)
            if (
                not isinstance(owned_ids, list)
                or not 1 <= len(owned_ids) <= MAX_OWNED_IDS_BATCH
                or any(not _is_valid_int(item, minimum=1) for item in owned_ids)
                or not _is_valid_int(atk_bonus, minimum=0)
                or not _is_valid_int(hp_bonus, minimum=0)
            ):
                audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reward_type="stats", reason="invalid_payload")
                return _error("invalid_input", "Invalid stats reward payload", 400)

            get_starter_monsters(player_id)
            owned_monsters = PlayerMonster.query.filter(
                PlayerMonster.player_lookup == player_id_lookup(player_id),
                PlayerMonster.id.in_(owned_ids),
            ).all()
            if len(owned_monsters) != len(set(owned_ids)):
                audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reward_type="stats", reason="not_found")
                return _error("not_found", "One or more owned_monster_ids do not belong to player_id", 404)
            for owned_monster in owned_monsters:
                owned_monster.atk = min(owned_monster.atk + atk_bonus, owned_monster.monster.power + 3)
                owned_monster.hp = min(owned_monster.hp + hp_bonus, owned_monster.monster.hp + 3)
            db.session.add(AppliedReward(encounter_id=encounter_id))
            db.session.commit()
            audit("grant_reward", "success", user=player_id, encounter_id=encounter_id, reward_type="stats")
            return jsonify({
                "message": "Monster stats updated successfully",
                "updated_monsters": [monster.to_dict() for monster in owned_monsters],
            }), 200

        captured_species_id = data["captured_species_id"]
        if not _is_valid_int(captured_species_id, minimum=1):
            audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reward_type="capture", reason="invalid_species_id")
            return _error("invalid_input", "captured_species_id must be a positive 32-bit integer", 400)
        catalog_monster = db.session.get(MonsterCatalog, captured_species_id)
        if not catalog_monster:
            audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reward_type="capture", reason="species_not_found")
            return _error("not_found", "captured_species_id does not exist in the catalog", 404)

        get_starter_monsters(player_id)
        if PlayerMonster.query.filter_by(
            player_lookup=player_id_lookup(player_id),
            monster_id=captured_species_id,
        ).first():
            audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reward_type="capture", reason="already_owned")
            return _error("already_owned", "Player already owns this species", 409)

        new_reward = PlayerMonster(
            player_id=player_id,
            monster_id=captured_species_id,
            atk=catalog_monster.power,
            hp=catalog_monster.hp,
        )
        db.session.add(new_reward)
        db.session.add(AppliedReward(encounter_id=encounter_id))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if db.session.get(AppliedReward, encounter_id):
            audit("grant_reward", "idempotent", user=player_id, encounter_id=encounter_id)
            return jsonify({"message": "Reward for this encounter has already been granted"}), 200
        audit("grant_reward", "failure", user=player_id, encounter_id=encounter_id, reason="conflict")
        return _error("conflict", "Conflict in reward assignment", 409)

    audit("grant_reward", "success", user=player_id, encounter_id=encounter_id, reward_type="capture")
    return jsonify({
        "message": "Monster reward granted successfully",
        "reward": new_reward.to_dict(),
    }), 201