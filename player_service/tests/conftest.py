"""Every test gets an empty, disposable Redis.

Start one before running pytest:
    docker run --rm -d -p 127.0.0.1:56380:6379 redis:7-alpine
The tests ERASE database 15 of that server.
"""
import os

import pytest
import redis

import app as player_app


def pytest_collection_modifyitems(config, items):
    """Stack tests (marked "stack") need the running compose.player.yaml stack and
    PLAYER_STACK_CA; without it they are skipped. CI runs them in the Player
    component job with `pytest -m stack`."""
    if os.environ.get("PLAYER_STACK_CA"):
        return
    skip = pytest.mark.skip(reason="needs the Player component stack: set PLAYER_STACK_CA")
    for item in items:
        if "stack" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def test_redis(monkeypatch, request):
    if request.node.get_closest_marker("stack"):
        yield None  # stack tests use the stack's own Redis, not this one
        return
    client = redis.StrictRedis(
        host="127.0.0.1",
        port=int(os.environ.get("TEST_REDIS_PORT", 56380)),
        db=15,
        decode_responses=True,
    )
    client.flushdb()
    monkeypatch.setattr(player_app, "redis_client", client)
    yield client
    client.flushdb()
