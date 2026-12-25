from redis.exceptions import RedisError

from server import health
from server.db import DBError
from server.extensions import redis_client
from run import app


# fake failures, like Redis or Postgres being down
def boom(*args, **kwargs):
    raise RedisError("redis down")


def db_boom(*args, **kwargs):
    raise DBError("database down")


def test_health_is_ok_when_everything_is_up():
    response = app.test_client().get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


def test_health_reports_redis_down(monkeypatch):
    # make the Redis ping fail
    monkeypatch.setattr(redis_client, "ping", boom)
    response = app.test_client().get("/health")
    assert response.status_code == 503
    assert response.get_json() == {"status": "unhealthy", "checks": {"postgres": "ok", "redis": "down"}}


def test_health_reports_postgres_down(monkeypatch):
    # make the Postgres query fail
    monkeypatch.setattr(health, "fetch_one", db_boom)
    response = app.test_client().get("/health")
    assert response.status_code == 503
    assert response.get_json() == {"status": "unhealthy", "checks": {"postgres": "down", "redis": "ok"}}


def test_health_does_not_need_a_login():
    # monitors can't log in, so this has to work without a session
    assert app.test_client().get("/health").status_code == 200