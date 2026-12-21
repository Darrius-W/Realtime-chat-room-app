from redis.exceptions import RedisError

from server import ratelimit, routes, sockets
from server.db import fetch_one
from server.extensions import redis_client
from run import app

PASSWORD = "secret123"
ROOM = "private_alice1_bobby1"


def login(name, password, client=None):
    client = client or app.test_client()
    return client.post("/LoginUser", json={"userName": name, "userPassword": password})


def boom(*args, **kwargs):
    raise RedisError("redis down")


# ------------------------------------------------------------- the counter
def test_hit_allows_up_to_the_limit_then_blocks():
    results = [ratelimit.hit("rl:t", 3, 60)[0] for _ in range(5)]
    assert results == [True, True, True, False, False]
    assert 0 < redis_client.ttl("rl:t") <= 60


def test_a_counter_missing_its_timer_gets_one():
    redis_client.set("rl:t", 5)                         # left behind with no expiry
    ratelimit.hit("rl:t", 3, 60)
    assert 0 < redis_client.ttl("rl:t") <= 60


def test_the_count_starts_over_when_the_window_ends():
    for _ in range(4):
        ratelimit.hit("rl:t", 3, 60)
    redis_client.delete("rl:t")                         # what Redis does when the timer runs out
    assert ratelimit.hit("rl:t", 3, 60)[0] is True


def test_redis_down_lets_people_through(monkeypatch):
    monkeypatch.setattr(redis_client, "incr", boom)
    assert ratelimit.hit("rl:t", 1, 60) == (True, 0)
    monkeypatch.setattr(redis_client, "get", boom)
    assert ratelimit.is_blocked("rl:t", 1) is False


# ---------------------------------------------------------------- sockets
def test_message_flood_is_blocked_per_user(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    for i in range(sockets.MESSAGE_LIMIT):
        alice.send("message", {"room": ROOM, "currMsg": f"hi {i}"})
    assert alice.got("chat_error") == []
    alice.send("message", {"room": ROOM, "currMsg": "one too many"})
    assert "too fast" in alice.got("chat_error")[0]["message"]
    assert fetch_one("SELECT count(*) AS n FROM messages")["n"] == sockets.MESSAGE_LIMIT
    bob.send("message", {"room": ROOM, "currMsg": "my turn"})       # Bob has his own limit
    assert bob.got("chat_error") == []


def test_message_limit_resets_after_the_window(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    for i in range(sockets.MESSAGE_LIMIT + 1):
        alice.send("message", {"room": ROOM, "currMsg": "x"})
    alice.drain()
    redis_client.delete("rl:msg:alice1")
    alice.send("message", {"room": ROOM, "currMsg": "back again"})
    assert alice.got("chat_error") == []


def test_empty_messages_do_not_use_up_the_limit(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    for _ in range(30):
        alice.send("message", {"room": ROOM, "currMsg": "   "})
    assert not redis_client.exists("rl:msg:alice1")


def test_chat_request_spam_is_blocked(chatter):
    alice = chatter("Alice1")
    for i in range(sockets.CHAT_REQUEST_LIMIT):
        alice.send("chat_request", {"to": f"Nobody{i}"})
        assert "does not exist" in alice.got("chat_error")[0]["message"]
    alice.send("chat_request", {"to": "Nobody99"})
    assert "too many chat requests" in alice.got("chat_error")[0]["message"]


# ------------------------------------------------------------------ login
def test_five_wrong_passwords_lock_the_username(register):
    register("Alice1")
    client = app.test_client()
    for _ in range(routes.LOGIN_FAIL_LIMIT):
        assert login("Alice1", "wrongpass", client).status_code == 401
    response = login("Alice1", PASSWORD, client)         # even the right password is refused
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0
    assert "failed attempts" in response.get_json()["message"]


def test_lockout_is_per_username_and_ignores_case(register):
    register("Alice1")
    register("Bobby1")
    for _ in range(routes.LOGIN_FAIL_LIMIT):
        login("ALICE1", "wrongpass")
    assert login("alice1", PASSWORD).status_code == 429
    assert login("Bobby1", PASSWORD).status_code == 200


def test_a_successful_login_clears_the_failures(register):
    register("Alice1")
    for _ in range(routes.LOGIN_FAIL_LIMIT - 1):
        login("Alice1", "wrongpass")
    assert login("Alice1", PASSWORD).status_code == 200
    for _ in range(routes.LOGIN_FAIL_LIMIT - 1):
        assert login("Alice1", "wrongpass").status_code == 401


def test_login_attempts_are_capped_per_ip(register, monkeypatch):
    register("Alice1")
    monkeypatch.setattr(routes, "LOGIN_IP_LIMIT", 3)
    codes = [login("Alice1", PASSWORD).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_signups_are_capped_per_ip(monkeypatch):
    monkeypatch.setattr(routes, "SIGNUP_LIMIT", 2)
    client = app.test_client()
    codes = [
        client.post("/newUser", json={"userName": f"Person{i}", "userPassword": PASSWORD}).status_code
        for i in range(4)
    ]
    assert codes == [201, 201, 429, 429]
    assert fetch_one("SELECT count(*) AS n FROM users")["n"] == 2


def test_login_still_works_when_redis_is_down(register, monkeypatch):
    register("Alice1")
    for name in ("incr", "ttl", "expire", "get"):
        monkeypatch.setattr(redis_client, name, boom)
    assert login("Alice1", PASSWORD).status_code == 200
