import secrets

BEATS = {
    "fire": "dark",
    "dark": "grass",
    "grass": "water",
    "water": "fire",
}


def extract_winner(team_1, team_2):
    """Return 1 or 2, chosen randomly with odds weighted by team strength."""
    def strength(team, opponent):
        members = team

        # Combine each monster's health and power into a base strength.
        base = sum(max(0, m["hp"]) * max(0, m["atk"]) for m in members)

        # Give a modest bonus for each favorable type matchup.
        favorable = sum(
            BEATS.get(str(m["monster"]["element"]).lower()) == str(other["monster"]["element"]).lower()
            for m in members
            for other in opponent
        )
        return base * (1 + 0.25 * favorable)

    s1 = strength(team_1, team_2)
    s2 = strength(team_2, team_1)

    if s1 == 0 and s2 == 0:
        return 1 if secrets.randbelow(2) == 0 else 2

    pick = secrets.SystemRandom().uniform(0, s1 + s2)
    return 1 if pick < s1 else 2
