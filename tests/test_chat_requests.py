from server.db import execute, fetch_one
from server.extensions import socketio
from run import app


# "pending", "active", or None if there is no such chat
def chat_status(room):
    row = fetch_one("SELECT status FROM chats WHERE room = %s", (room,))
    return row["status"] if row else None


def test_anonymous_sockets_are_refused():
    # no login cookie, so the connection is rejected
    assert not socketio.test_client(app).is_connected()


def test_request_reaches_the_other_user(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "bobby1"})
    assert alice.got("chat_request_sent") == [{"room": "private_alice1_bobby1", "to": "Bobby1"}]
    assert bob.got("chat_request_received") == [{"room": "private_alice1_bobby1", "from": "Alice1"}]
    assert chat_status("private_alice1_bobby1") == "pending"


def test_request_to_an_unknown_user_is_an_error(chatter):
    alice = chatter("Alice1")
    alice.send("chat_request", {"to": "Nobody1"})
    assert "does not exist" in alice.got("chat_error")[0]["message"]


def test_request_to_yourself_is_an_error(chatter):
    alice = chatter("Alice1")
    alice.send("chat_request", {"to": "alice1"})
    assert "yourself" in alice.got("chat_error")[0]["message"]


def test_sending_the_same_request_twice_is_an_error(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    alice.send("chat_request", {"to": "Bobby1"})
    assert "already sent" in alice.got("chat_error")[0]["message"]


def test_accepting_activates_the_chat_for_both(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    bob.send("chat_response", {"room": "private_alice1_bobby1", "accept": True})
    expected = {"room": "private_alice1_bobby1", "users": ["Alice1", "Bobby1"]}
    assert alice.got("chat_accepted") == [expected]
    assert bob.got("chat_accepted") == [expected]
    assert chat_status("private_alice1_bobby1") == "active"


def test_declining_removes_the_request_for_both(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    bob.send("chat_response", {"room": "private_alice1_bobby1", "accept": False})
    assert alice.got("chat_declined") == [{"room": "private_alice1_bobby1", "by": "Bobby1"}]
    assert bob.got("chat_declined")
    assert chat_status("private_alice1_bobby1") is None


def test_the_requester_cannot_accept_their_own_request(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    # only the person who was asked can answer
    alice.send("chat_response", {"room": "private_alice1_bobby1", "accept": True})
    assert alice.got("chat_error")
    assert chat_status("private_alice1_bobby1") == "pending"


def test_a_third_person_cannot_answer_a_request(chatter):
    alice, bob, carol = chatter("Alice1"), chatter("Bobby1"), chatter("Carol1")
    alice.send("chat_request", {"to": "Bobby1"})
    carol.send("chat_response", {"room": "private_alice1_bobby1", "accept": True})
    assert carol.got("chat_error")
    assert chat_status("private_alice1_bobby1") == "pending"


def test_asking_back_counts_as_accepting(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    # Bob asks Alice back, so it counts as accepted
    bob.send("chat_request", {"to": "Alice1"})
    assert chat_status("private_alice1_bobby1") == "active"
    assert alice.got("chat_accepted") and bob.got("chat_accepted")


def test_expired_requests_are_removed_when_answered(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    # pretend the request is 8 days old
    execute("UPDATE chats SET created_at = now() - interval '8 days'")
    bob.send("chat_response", {"room": "private_alice1_bobby1", "accept": True})
    assert "no longer available" in bob.got("chat_error")[0]["message"]
    assert chat_status("private_alice1_bobby1") is None


def test_joining_syncs_pending_and_active_chats(chatter, befriend):
    alice, bob, carol = chatter("Alice1"), chatter("Bobby1"), chatter("Carol1")
    # Alice has Bob as a friend and a request from Carol
    befriend(alice, bob)
    carol.send("chat_request", {"to": "Alice1"})
    # a new tab joins, like reopening the page
    tab = alice.new_tab(join=False)
    tab.join_personal()
    sync = tab.got("sync_chats")[0]
    assert sync["active"] == [{"room": "private_alice1_bobby1", "partner": "Bobby1"}]
    assert sync["incoming"] == [{"room": "private_alice1_carol1", "partner": "Carol1"}]
    assert sync["outgoing"] == [] and sync["groups"] == []


def test_users_can_only_join_their_own_personal_room(chatter):
    alice, bob, carol = chatter("Alice1"), chatter("Bobby1"), chatter("Carol1")
    bob.send("join", {"room": "alice1"})                 # Bob tries to listen in on Alice
    carol.send("chat_request", {"to": "Alice1"})
    assert alice.got("chat_request_received")
    assert bob.got("chat_request_received") == []