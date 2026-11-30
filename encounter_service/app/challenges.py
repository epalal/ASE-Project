"""Challenge list: GET /challenges (US-17)."""

from flask import Blueprint, current_app, jsonify
from sqlalchemy.exc import IntegrityError

from .auth import require_player
from .models import Challenge, db

challenges_bp = Blueprint("challenges", __name__)


def load_challenges():
    """The first time the challenges are needed, make one per monster of the
    Monster Service's catalogue (GET /monsters). A challenge keeps the species'
    catalogue ID, which never changes, so nothing here is copied by hand.
    If the catalogue cannot be read, MonsterServiceUnavailable goes up (502) and
    the next request tries again."""
    if Challenge.query.first() is not None:
        return
    for species in current_app.extensions["monster_client"].list_species():
        db.session.add(
            Challenge(
                id=species.id,
                name=f"Wild {species.name}",
                description=f"A wild {species.name} appears. Attack it, try to capture it or escape.",
                wild_species_id=species.id,
            )
        )
    try:
        db.session.commit()
    except IntegrityError:  # another request loaded them at the same moment
        db.session.rollback()


@challenges_bp.get("/challenges")
@require_player
def list_challenges():
    load_challenges()
    challenges = Challenge.query.order_by(Challenge.id).all()
    return jsonify(
        challenges=[
            {
                "id": c.id,
                "name": c.name,
                "description": c.description,
                "wild_species_id": c.wild_species_id,
            }
            for c in challenges
        ]
    )
