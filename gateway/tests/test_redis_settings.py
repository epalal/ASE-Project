import pytest

from app import create_app, rate_limit_storage_options


def test_password_and_ca_become_storage_options():
    options = rate_limit_storage_options(
        {"RATELIMIT_STORAGE_PASSWORD": "pw", "RATELIMIT_STORAGE_CA_CERT_PATH": "/certs/ca.pem"}
    )
    assert options == {
        "password": "pw",
        "ssl_ca_certs": "/certs/ca.pem",
        "ssl_cert_reqs": "required",  # the certificate must be signed by our CA
    }


def test_no_settings_no_options():
    assert rate_limit_storage_options({}) == {}


def test_a_plain_redis_url_stops_the_start_up():
    with pytest.raises(RuntimeError, match="rediss://"):
        create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "redis://rate-limit-store:6379/0"})


def test_memory_storage_is_still_allowed_for_tests():
    create_app({"TESTING": True, "RATELIMIT_STORAGE_URI": "memory://"})
