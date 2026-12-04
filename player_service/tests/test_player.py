import json
import logging
import os
import uuid

import jwt
from sqlalchemy import URL, create_engine
from sqlalchemy.exc import OperationalError, ProgrammingError
from cryptography.hazmat.primitives.asymmetric import rsa

import datetime, pytest, requests
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes, serialization

from app import create_app
from db.db import User, db

@pytest.fixture(scope="session")
def rsa_key_pair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_pem, public_pem

@pytest.fixture
def database_uri():
    default_cert_path = os.environ.get("DB_SSLROOTCERT", "ca.pem")
    url = os.environ.get(
        "TEST_DATABASE_URL",
        f"postgresql+psycopg2://test_user:test_password@127.0.0.1:55432/player_test?sslmode=verify-full&sslrootcert={default_cert_path}",
    )
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP SCHEMA public CASCADE")
        connection.exec_driver_sql("CREATE SCHEMA public AUTHORIZATION CURRENT_USER")
    yield url
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP SCHEMA public CASCADE")
        connection.exec_driver_sql("CREATE SCHEMA public AUTHORIZATION CURRENT_USER")
    engine.dispose()

@pytest.fixture
def client(rsa_key_pair, database_uri):
    private_pem, _ = rsa_key_pair
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": database_uri,
            "JWT_PRIVATE_KEY": private_pem,
        }
    )
    with app.app_context():
        db.create_all()
    with app.test_client() as test_client:
        yield test_client

def test_health_endpoint(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.get_json() == {"status": "healthy"}

def test_account_creation_uses_uuid_and_prevents_duplicates(client):
    res = client.post("/account", json={"username": "tamer_alice", "password": "securepassword"})
    assert res.status_code == 201
    body = res.get_json()
    assert body["username"] == "tamer_alice"
    parsed = uuid.UUID(body["id"])
    assert str(parsed) == body["id"]

    dup = client.post("/account", json={"username": "tamer_alice", "password": "securepassword"})
    assert dup.status_code == 409
    assert dup.get_json()["error"] == "user_exists"

def test_deeply_nested_json(client):
    response = client.post("/account", data="[" * 9_999, content_type="application/json")
    assert response.status_code == 400

def test_auth_issues_valid_rs256_jwt(client, rsa_key_pair):
    _, public_pem = rsa_key_pair
    created = client.post("/account", json={"username": "tamer_bob", "password": "securepassword"}).get_json()

    res = client.post("/auth", json={"username": "tamer_bob", "password": "securepassword"})
    assert res.status_code == 200
    data = res.get_json()
    assert set(data) == {"access_token", "token_type", "expires_in"}
    assert data["token_type"] == "Bearer"
    assert data["expires_in"] == 900

    claims = jwt.decode(
        data["access_token"],
        public_pem,
        algorithms=["RS256"],
        issuer="player-service",
        audience="monster-tamers",
        options={"require": ["exp", "iat", "iss", "sub", "aud"]},
    )
    assert claims["sub"] == created["id"]
    assert claims["username"] == "tamer_bob"

def test_auth_rejects_wrong_credentials(client):
    client.post("/account", json={"username": "tamer_bob", "password": "securepassword"})
    res = client.post("/auth", json={"username": "tamer_bob", "password": "wrongpassword"})
    assert res.status_code == 401
    assert res.get_json()["error"] == "unauthorized"

def test_password_minimum_length(client):
    response = client.post("/account", json={"username": "user", "password": "12345"})
    assert response.status_code == 400 

@pytest.mark.parametrize(
    "raw_body",
    [
        '{"username": "u1", "password": NaN}',
        '{"username": "u1", "password": 1e999}',
        "not-json",
        "[]",
        '{"username": "bad user", "password": "securepassword"}',
        '{"username": "u1\\u0000", "password": "securepassword"}',
        '{"username": "u1\\n", "password": "securepassword"}',
        '{"username": "u1", "password": "abc"}',
        json.dumps({"username": "u1", "password": "p" * 73}),
        json.dumps({"username": "u1", "password": "abcdefgh\n"}),
        json.dumps({"username": "u" * 65, "password": "securepassword"}),
    ],
)
def test_hostile_and_invalid_inputs_are_refused(client, raw_body):
    res = client.post("/account", data=raw_body, content_type="application/json")
    assert res.status_code == 400
    assert res.get_json()["error"] == "invalid_input"

def test_oversized_body_returns_413_json(client):
    huge = '{"username": "' + "a" * 11_000 + '", "password": "securepassword"}'
    res = client.post("/account", data=huge, content_type="application/json")
    assert res.status_code == 413
    assert res.get_json()["error"] == "request_entity_too_large"

def test_errors_always_return_json(client):
    not_found = client.get("/missing")
    assert not_found.status_code == 404
    assert "error" in not_found.get_json()
    assert "message" in not_found.get_json()

    bad_method = client.delete("/auth")
    assert bad_method.status_code == 405
    assert bad_method.get_json()["error"] == "method_not_allowed"

def test_audit_log_never_leaks_passwords_or_tokens(client, caplog):
    caplog.set_level(logging.INFO, logger="audit")
    secret_pw = "MySuperSecretPw123"
    client.post("/account", json={"username": "audit_user", "password": secret_pw})
    auth_res = client.post("/auth", json={"username": "audit_user", "password": secret_pw})
    token = auth_res.get_json()["access_token"]

    assert secret_pw not in caplog.text
    assert token not in caplog.text
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "audit"]
    assert [(r["event"], r["user"], r["outcome"]) for r in records] == [
        ("request", "audit_user", "success"),
        ("login", "audit_user", "success"),
        ("request", "audit_user", "success"),
    ]

def test_auth_missing_keys_returns_500(tmp_path, database_uri):
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": database_uri,
            "JWT_PRIVATE_KEY": None,
            "JWT_PRIVATE_KEY_PATH": str(tmp_path / "missing_private.pem"),
        }
    )
    with app.app_context():
        db.create_all()
    with app.test_client() as test_client:
        test_client.post("/account", json={"username": "nokey_user", "password": "securepassword"})
        res = test_client.post("/auth", json={"username": "nokey_user", "password": "securepassword"})

    assert res.status_code == 500
    assert res.get_json() == {"error": "server_error", "message": "JWT signing keys not available"}

def test_sql_injection(client):
    client.post("/account", json={"username": "tamer_bob", "password": "securepassword"})
    res = client.post("/auth", json={"username": "'OR'1'='1", "password": "securepassword"})
    assert res.status_code == 401
    assert res.get_json()["error"] == "unauthorized"

# --- Stack tests ---------------------------------------------------------------------
# They need the real player-db (TLS, pg_hba.conf, the player_app login that
# db/01-app-user.sh makes) and the running Player Service, so they run against
# compose.player.yaml: the Player component job in CI runs them with `pytest -m stack`.
# Anywhere else they are skipped (see conftest.py).


def stack_db_url(user, password, **query):
    """A connection to the stack's player-db, over TLS checked with our CA."""
    params = {"sslmode": "verify-full", "sslrootcert": os.environ["PLAYER_STACK_CA"]}
    params.update(query)
    return URL.create(
        "postgresql+psycopg2",
        username=user,
        password=password,
        host="localhost",  # the name in player-db's certificate
        port=int(os.environ.get("PLAYER_STACK_DB_PORT", "55432")),
        database="player_db",
        query=params,
    )


def admin_url(**query):
    return stack_db_url("player_admin", os.environ["PLAYER_DB_ADMIN_PASSWORD"], **query)


@pytest.fixture
def player_app_engine():
    """The Player Service's own login, the way the service uses it."""
    engine = create_engine(stack_db_url("player_app", os.environ["PLAYER_DB_PASSWORD"]))
    yield engine
    engine.dispose()


@pytest.fixture
def other_ca(tmp_path):
    key = rsa.generate_private_key(65537, 2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "other-ca")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    path = tmp_path / "other-ca.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path


@pytest.mark.stack
def test_database_least_privilege_grants():
    with create_engine(admin_url()).begin() as connection:
        rows = connection.exec_driver_sql(
            "SELECT privilege_type FROM information_schema.table_privileges "
            "WHERE table_name = 'users' AND grantee = 'player_app'"
        ).fetchall()
    assert {row[0] for row in rows} == {"SELECT", "INSERT"}


@pytest.mark.stack
def test_player_app_can_only_select_and_insert(player_app_engine):
    with player_app_engine.begin() as c:
        c.exec_driver_sql("SELECT 1 FROM users LIMIT 1")
    for sql in ["UPDATE users SET username='x'", "DELETE FROM users", "CREATE TABLE t(i int)"]:
        with pytest.raises(ProgrammingError), player_app_engine.begin() as c:
            c.exec_driver_sql(sql)


@pytest.mark.stack
def test_database_tls_enforcement_rejects_insecure_connection():
    """The client does not connect when it cannot check the database's certificate."""
    with pytest.raises(OperationalError):
        create_engine(admin_url(sslrootcert="non_existent_ca.pem")).connect()


@pytest.mark.stack
def test_db_certificate_from_another_ca_is_refused(other_ca):
    with pytest.raises(OperationalError, match="certificate verify failed"):
        create_engine(admin_url(sslrootcert=str(other_ca))).connect()


@pytest.mark.stack
def test_database_refuses_connections_without_tls():
    with pytest.raises(OperationalError, match="no pg_hba.conf entry"):
        create_engine(admin_url(sslmode="disable")).connect()


@pytest.mark.stack
def test_player_service_certificate_from_another_ca_is_refused(other_ca):
    url = os.environ.get("PLAYER_STACK_URL", "https://localhost:5001")
    with pytest.raises(requests.exceptions.SSLError):
        requests.get(f"{url}/health", verify=str(other_ca), timeout=5)


def test_password_is_stored_as_bcrypt(client):
    client.post("/account", json={"username": "ada", "password": "password-1"})
    with client.application.app_context():
        stored = User.query.filter_by(username="ada").one().password_hashed
    assert stored.startswith("$2b$12$") and "password-1" not in stored