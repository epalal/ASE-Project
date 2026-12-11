import random

BEATS = {
    "fire": "dark",
    "dark": "grass",
    "grass": "water",
    "water": "fire",
}


def extract_winner(team_1, team_2, monsters):
    """Return 1 or 2, chosen randomly with odds weighted by team strength."""
    by_id = {str(monster["id"]): monster for monster in monsters}

    def strength(team, opponent):
        members = [by_id[str(mid)] for mid in team["monster_ids"]]

        # Combine each monster's health and power into a base strength.
        base = sum(max(0, m["hp"]) * max(0, m["power"]) for m in members)

        # Give a modest bonus for each favorable type matchup.
        favorable = sum(
            BEATS.get(str(m["element"]).lower()) == str(other["element"]).lower()
            for m in members
            for other in [by_id[str(mid)] for mid in opponent["monster_ids"]]
        )
        return base * (1 + 0.25 * favorable)

    s1 = strength(team_1, team_2)
    s2 = strength(team_2, team_1)

    if s1 == 0 and s2 == 0:
        return random.choice((1, 2))

    return random.choices((1, 2), weights=(s1, s2), k=1)[0]
