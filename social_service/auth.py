from functools import wraps
import os

import jwt
from flask import g, jsonify, request
import logging

logging.getLogger().setLevel(logging.DEBUG)


with open(os.getenv("JWT_PUBLIC_KEY_PATH", "/certs/jwt_public.pem"), encoding="utf-8") as key_file:
    public_key = key_file.read()

def require_player(view):
    """The player's identity comes only from the login token (design rule 2).
    The token is signed by the Player Service; we check it with its public key."""

    @wraps(view)
    def guarded(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            # RFC 6750, section 3: say that this API expects a Bearer token.
            return jsonify(error="A valid login token is required."), 401
        try:
            claims = jwt.decode(
                header.removeprefix("Bearer "),
                public_key,
                algorithms=["RS256"],
                audience="monster-tamers",
                issuer="player-service",
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.InvalidTokenError as e:  # forged, expired, malformed, wrong audience/issuer, or missing a claim
            # RFC 6750, section 3.1: a token was sent, but it is not valid.
            return jsonify(error="A valid login token is required."), 401
        player_id = claims.get("sub")
        if (
            not isinstance(player_id, str)
            or not 0 < len(player_id.strip()) <= 64
            or not player_id.strip().isprintable()
        ):
            return jsonify(error="A valid login token is required."), 401
        g.player_id = player_id.strip()
        g.username = claims.get("username")
        return view(*args, **kwargs)

    return guarded
