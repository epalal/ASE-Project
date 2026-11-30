"""Challenge list (US-17), tested through the HTTP API."""

from cryptography.fernet import Fernet

from app import create_app

# The 16 monsters of the roster slide, with the IDs of Elena's catalogue.
ROSTER = {
    1: "Sproutpaw", 2: "Vineclaw", 3: "Bramblebane", 4: "Mossbear",
    5: "Drifin", 6: "Tideglider", 7: "Dolwhale", 8: "Frosthart",
    9: "Emberbun", 10: "Blazetiger", 11: "Cindrake", 12: "Ashwing",
    13: "Duskpaka", 14: "Colt", 15: "Budbug", 16: "Leaflark",
}  # fmt: skip


def test_a_player_sees_one_challenge_for_each_of_the_16_monsters(client, token_for):
    response = client.get("/challenges", headers=token_for("player-1"))

    challenges = response.get_json()["challenges"]
    assert response.status_code == 200
    assert {c["wild_species_id"]: c["name"] for c in challenges} == {
        species_id: f"Wild {name}" for species_id, name in ROSTER.items()
    }
    assert all(c["description"] for c in challenges)


def test_the_challenge_names_come_from_the_monster_catalogue(client, token_for, monster_service):
    monster_service.rename_species(12, "Cinderwing")  # Elena renamed Ashwing

    challenges = client.get("/challenges", headers=token_for("player-1")).get_json()["challenges"]

    ashwing_challenge = next(c for c in challenges if c["wild_species_id"] == 12)
    assert ashwing_challenge["id"] == 12
    assert ashwing_challenge["name"] == "Wild Cinderwing"


def test_if_the_monster_service_is_down_at_first_the_challenges_come_once_it_is_back(
    client, token_for, monster_service
):
    monster_service.go_down()
    first = client.get("/challenges", headers=token_for("player-1"))
    monster_service.come_back()
    second = client.get("/challenges", headers=token_for("player-1"))

    assert first.status_code == 502
    assert first.get_json()["error"] == "monster_service_unavailable"
    assert len(second.get_json()["challenges"]) == 16


def test_opening_an_encounter_before_anyone_listed_the_challenges_works(game):
    game.give_team("player-1", [1, 5, 9])

    response = game.open("player-1", 12)  # nobody asked for /challenges before

    assert response.status_code == 201
    assert response.get_json()["wild"]["name"] == "Ashwing"


def test_once_loaded_the_challenges_do_not_need_the_monster_service(client, token_for, monster_service):
    client.get("/challenges", headers=token_for("player-1"))
    monster_service.go_down()

    response = client.get("/challenges", headers=token_for("player-1"))

    assert response.status_code == 200
    assert len(response.get_json()["challenges"]) == 16


def test_restarting_the_service_does_not_load_the_challenges_twice(
    tmp_path, player_service_keys, monster_service, token_for
):
    _, public_pem = player_service_keys
    same_database = {
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'encounter.db'}",
        "JWT_PUBLIC_KEY": public_pem,
        "DATA_KEY": Fernet.generate_key(),
    }
    create_app(same_database, monster_client=monster_service)  # first start
    restarted = create_app(same_database, monster_client=monster_service)

    response = restarted.test_client().get("/challenges", headers=token_for("player-1"))

    assert len(response.get_json()["challenges"]) == 16


def test_the_challenge_list_needs_a_login_token(client):
    response = client.get("/challenges")

    assert response.status_code == 401
    assert response.get_json()["error"] == "unauthorized"
