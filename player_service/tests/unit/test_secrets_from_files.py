"""Row 17: the database and Redis passwords are read from Docker secret files."""
import pytest

from app import _database_url, create_app, make_redis_client


def secret(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def test_the_redis_password_is_read_from_the_file_without_the_newline(tmp_path):
    env = {"REDIS_PASSWORD_FILE": secret(tmp_path, "redis", "from-file\n")}
    client = make_redis_client(env)
    assert client.connection_pool.connection_kwargs["password"] == "from-file"


def test_the_file_wins_over_the_variable(tmp_path):
    env = {"REDIS_PASSWORD_FILE": secret(tmp_path, "redis", "from-file"), "REDIS_PASSWORD": "from-env"}
    assert make_redis_client(env).connection_pool.connection_kwargs["password"] == "from-file"


def test_the_variable_still_works_without_a_file():
    assert make_redis_client({"REDIS_PASSWORD": "from-env"}).connection_pool.connection_kwargs["password"] == "from-env"


def test_the_database_password_is_added_to_the_url_from_the_file(tmp_path):
    env = {
        "DB_HOST_URL": "postgresql://player_app@player-db:5432/player_db?sslmode=verify-full",
        "DB_PASSWORD_FILE": secret(tmp_path, "db", "pa55-word\n"),
    }
    assert _database_url(env) == "postgresql://player_app:pa55-word@player-db:5432/player_db?sslmode=verify-full"


def test_a_password_with_special_characters_is_escaped_in_the_url(tmp_path):
    env = {
        "DB_HOST_URL": "postgresql://player_app@player-db:5432/player_db",
        "DB_PASSWORD_FILE": secret(tmp_path, "db", "p@ss/w:rd#1"),
    }
    url = _database_url(env)
    assert "p@ss/w:rd#1" not in url
    from sqlalchemy.engine import make_url
    assert make_url(url).password == "p@ss/w:rd#1"


def test_the_old_database_url_still_works():
    assert _database_url({"DATABASE_URL": "postgresql://u:p@h/d"}) == "postgresql://u:p@h/d"


def test_the_service_builds_its_database_url_from_the_secret_at_startup(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_HOST_URL", "postgresql://player_app@player-db:5432/player_db")
    monkeypatch.setenv("DB_PASSWORD_FILE", secret(tmp_path, "db", "pa55-word"))
    app = create_app()
    assert app.config["SQLALCHEMY_DATABASE_URI"] == "postgresql://player_app:pa55-word@player-db:5432/player_db"


def test_the_service_does_not_start_without_any_database_setting(monkeypatch):
    for name in ("DATABASE_URL", "DB_HOST_URL", "DB_PASSWORD_FILE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError):
        create_app()
