from server import sockets
from server.extensions import redis_client


def test_going_online_tells_a_friend_and_gives_a_snapshot(chatter, befriend):
    alice = chatter("Alice1")
    bob = chatter("Bobby1", join=False)
    befriend(alice, bob)
    bob.join_personal()
    assert alice.got("presence") == [{"statuses": {"bobby1": True}}]
    assert bob.got("presence") == [{"statuses": {"alice1": True}}]


def test_snapshot_shows_offline_friends_as_offline(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    bob.close()
    alice.drain()
    tab = alice.new_tab(join=False)
    tab.join_personal()
    assert tab.got("presence") == [{"statuses": {"bobby1": False}}]


def test_second_tab_is_silent_and_user_goes_offline_with_the_last_tab(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    second_tab = bob.new_tab()
    assert alice.got("presence") == []
    second_tab.close()
    assert alice.got("presence") == []                 # Bob still has one tab open
    bob.close()
    assert alice.got("presence") == [{"statuses": {"bobby1": False}}]
    assert not redis_client.exists("presence:bobby1")


def test_people_without_an_accepted_chat_are_not_told(chatter):
    alice = chatter("Alice1")
    carol = chatter("Carol1", join=False)
    alice.send("chat_request", {"to": "Carol1"})       # still pending
    alice.drain()
    carol.join_personal()
    assert alice.got("presence") == []
    assert carol.got("presence") == [{"statuses": {}}]


def test_accepting_shares_who_is_online_right_now(chatter):
    alice = chatter("Alice1")
    bob = chatter("Bobby1", join=False)                # connected, but not in his room yet
    alice.send("chat_request", {"to": "Bobby1"})
    alice.drain()
    bob.send("chat_response", {"room": "private_alice1_bobby1", "accept": True})
    assert alice.got("presence") == [{"statuses": {"bobby1": False}}]


def test_asking_back_also_shares_presence(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    alice.drain(); bob.drain()
    bob.send("chat_request", {"to": "Alice1"})
    assert alice.got("presence") and bob.got("presence")


def test_heartbeat_brings_a_timed_out_user_back_online(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    redis_client.delete("presence:bobby1")             # what happens when the timer runs out
    bob.send("heartbeat")
    assert alice.got("presence") == [{"statuses": {"bobby1": True}}]
    assert redis_client.exists("presence:bobby1")


def test_heartbeat_from_an_online_user_is_silent(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    bob.send("heartbeat")
    assert alice.got("presence") == []


def test_presence_has_an_expiry(chatter):
    chatter("Alice1")
    assert 0 < redis_client.ttl("presence:alice1") <= sockets.PRESENCE_TTL


def test_stale_presence_is_cleared_on_startup():
    redis_client.sadd("presence:ghost", "old-sid")
    redis_client.sadd("room_members:group_x", "keepme")
    sockets.clear_presence()
    assert not redis_client.exists("presence:ghost")
    assert redis_client.smembers("room_members:group_x") == {"keepme"}


def test_disconnect_still_works_if_the_database_is_down(chatter, befriend, monkeypatch):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)

    def boom(*args, **kwargs):
        raise sockets.DBError("database down")

    monkeypatch.setattr(sockets, "active_partners", boom)
    bob.close()                                         # must not raise
    assert not redis_client.exists("presence:bobby1")
