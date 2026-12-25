# Private chats need an accepted request. Rooms starting with group_ are open to anyone who joins.
from server import sockets
from server.db import execute, fetch_all, fetch_one

ROOM = "private_alice1_bobby1"


# ---- private ----
def test_message_is_saved_and_delivered_to_both(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    alice.send("message", {"room": ROOM, "currMsg": "  hello there  "})   # extra spaces get trimmed
    for person in (alice, bob):
        (msg,) = person.got("received_message")
        assert msg["message"] == "hello there"
        assert msg["sender"] == "Alice1" and msg["room"] == ROOM
        assert msg["id"] and msg["sentAt"]
    row = fetch_one("SELECT sender, body FROM messages")
    assert (row["sender"], row["body"]) == ("Alice1", "hello there")


def test_cannot_message_before_the_chat_is_accepted(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    alice.drain()
    alice.send("message", {"room": ROOM, "currMsg": "hi"})
    assert alice.got("chat_error")
    assert fetch_one("SELECT count(*) AS n FROM messages")["n"] == 0


def test_outsiders_cannot_message_a_private_chat(chatter, befriend):
    alice, bob, carol = chatter("Alice1"), chatter("Bobby1"), chatter("Carol1")
    befriend(alice, bob)
    carol.send("message", {"room": ROOM, "currMsg": "let me in"})
    assert carol.got("chat_error")
    assert fetch_one("SELECT count(*) AS n FROM messages")["n"] == 0
    assert alice.got("received_message") == [] and bob.got("received_message") == []


def test_empty_and_oversized_messages_are_ignored(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    alice.send("message", {"room": ROOM, "currMsg": "    "})   # blank
    alice.send("message", {"room": ROOM, "currMsg": "x" * (sockets.MAX_MESSAGE_LENGTH + 1)})   # over the length limit
    assert alice.got("received_message") == [] and alice.got("chat_error") == []
    assert fetch_one("SELECT count(*) AS n FROM messages")["n"] == 0


def test_unknown_rooms_are_ignored(chatter):
    alice = chatter("Alice1")
    alice.send("message", {"room": "alice1", "currMsg": "talking to myself"})
    assert alice.got("received_message") == []
    assert fetch_one("SELECT count(*) AS n FROM messages")["n"] == 0


# ---- history ----
def test_history_is_the_latest_50_oldest_first(chatter, befriend):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    befriend(alice, bob)
    # add 60 messages straight to the database
    execute(
        "INSERT INTO messages (room, sender, body) SELECT %s, 'Alice1', 'm' || g FROM generate_series(1, 60) g",
        (ROOM,),
    )
    bob.send("load_history", {"room": ROOM})
    (history,) = bob.got("chat_history")
    bodies = [m["message"] for m in history["messages"]]
    # only the newest 50 come back, oldest first (m11 to m60)
    assert len(bodies) == sockets.HISTORY_LIMIT == 50
    assert bodies[0] == "m11" and bodies[-1] == "m60"


def test_only_chat_members_can_read_history(chatter, befriend):
    alice, bob, carol = chatter("Alice1"), chatter("Bobby1"), chatter("Carol1")
    befriend(alice, bob)
    alice.send("message", {"room": ROOM, "currMsg": "private words"})
    carol.send("load_history", {"room": ROOM})
    assert carol.got("chat_history") == []


def test_no_history_for_a_pending_chat(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("chat_request", {"to": "Bobby1"})
    alice.send("load_history", {"room": ROOM})
    assert alice.got("chat_history") == []


# ---- groups ----
def test_group_messages_reach_members_only(chatter):
    alice, bob, carol = chatter("Alice1"), chatter("Bobby1"), chatter("Carol1")
    alice.send("join", {"room": "group_fun"})
    bob.send("join", {"room": "group_fun"})
    alice.drain(); bob.drain(); carol.drain()   # ignore the join messages
    alice.send("message", {"room": "group_fun", "currMsg": "hi all"})
    assert [m["message"] for m in bob.got("received_message")] == ["hi all"]
    assert carol.got("received_message") == []


def test_non_members_cannot_post_in_a_group(chatter):
    alice, carol = chatter("Alice1"), chatter("Carol1")
    alice.send("join", {"room": "group_fun"})
    # Carol never joined the group
    carol.send("message", {"room": "group_fun", "currMsg": "sneaking in"})
    assert "not in that group" in carol.got("chat_error")[0]["message"]


def test_joining_a_group_sends_its_history_and_remembers_membership(chatter):
    alice, bob = chatter("Alice1"), chatter("Bobby1")
    alice.send("join", {"room": "group_fun"})
    alice.send("message", {"room": "group_fun", "currMsg": "first!"})
    bob.send("join", {"room": "group_fun"})
    (history,) = bob.got("chat_history")
    assert [m["message"] for m in history["messages"]] == ["first!"]
    # usernames are saved in lowercase
    members = [r["username"] for r in fetch_all("SELECT username FROM group_members ORDER BY username")]
    assert members == ["alice1", "bobby1"]


def test_groups_come_back_in_the_sync_after_a_reconnect(chatter):
    alice = chatter("Alice1")
    alice.send("join", {"room": "group_fun"})
    # a new tab joins, like reopening the page
    tab = alice.new_tab(join=False)
    tab.join_personal()
    assert tab.got("sync_chats")[0]["groups"] == ["group_fun"]


def test_leaving_a_group_removes_membership(chatter):
    alice = chatter("Alice1")
    alice.send("join", {"room": "group_fun"})
    alice.send("leave", {"room": "group_fun"})
    assert fetch_one("SELECT count(*) AS n FROM group_members")["n"] == 0
    # after leaving she is no longer a member, so she cannot post
    alice.send("message", {"room": "group_fun", "currMsg": "still here?"})
    assert alice.got("chat_error")