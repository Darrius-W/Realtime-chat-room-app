import os
import re
from urllib.parse import urlparse, unquote

# same patching as run.py, done first
import gevent.monkey
gevent.monkey.patch_all()

import bcrypt
import psycopg2
import pytest

# test settings, set before the app is imported (separate db and redis from the real ones)
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg2://chatuser:chatpass@127.0.0.1:5432/chatapp_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/1")

_db = urlparse(TEST_DATABASE_URL.replace("+psycopg2", "", 1))
DB_NAME = _db.path.lstrip("/")

# tests wipe the tables and flush redis, so refuse to run on real data
if not re.fullmatch(r"[A-Za-z0-9_]+_test", DB_NAME):
    pytest.exit(f"Refusing to run: the test database name must end in _test (got {DB_NAME!r}).", returncode=2)
if urlparse(TEST_REDIS_URL).path.lstrip("/") in ("", "0"):
    pytest.exit("Refusing to run: tests must use a Redis database other than 0, for example /1.", returncode=2)

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["REDIS_URL"] = TEST_REDIS_URL
os.environ["SOCKETIO_MESSAGE_QUEUE"] = ""      # keep socket events in-process
os.environ["SECRET_KEY"] = "test-secret-key"


# creates the test database on the first run
def _ensure_test_database():
    admin = psycopg2.connect(
        host=_db.hostname, port=_db.port or 5432, user=unquote(_db.username or ""),
        password=unquote(_db.password or ""), dbname="postgres"
    )
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DB_NAME,))
            if cur.fetchone() is None:
                cur.execute(f'CREATE DATABASE "{DB_NAME}"')
    finally:
        admin.close()

_ensure_test_database()

# imported after the settings above, so the app uses the test database and Redis
from run import app
from server.extensions import socketio, redis_client
from server.db import execute, run_migrations

PASSWORD = "secret123"


# bcrypt is slow on purpose, so use fewer rounds in tests
@pytest.fixture(scope="session", autouse=True)
def fast_bcrypt():
    real_gensalt = bcrypt.gensalt
    bcrypt.gensalt = lambda rounds=4, prefix=b"2b": real_gensalt(rounds=rounds, prefix=prefix)
    yield
    bcrypt.gensalt = real_gensalt


# rebuild the schema from the migration files once per run
@pytest.fixture(scope="session", autouse=True)
def fresh_schema():
    execute("DROP TABLE IF EXISTS users, messages, chats, group_members, schema_migrations CASCADE")
    run_migrations()


# empty the tables and redis before each test
@pytest.fixture(autouse=True)
def clean_state():
    execute("TRUNCATE users, messages, chats, group_members RESTART IDENTITY")
    redis_client.flushdb()
    yield


# makes an account and returns a test client logged in as them
@pytest.fixture
def register():
    def _register(name, password=PASSWORD):
        client = app.test_client()
        response = client.post("/newUser", json={"userName": name, "userPassword": password})
        assert response.status_code == 201, response.get_json()
        return client
    return _register


# same room name the server uses: private_ plus both names, lowercase and sorted
def private_room(a, b):
    return "private_" + "_".join(sorted([a.lower(), b.lower()]))


# one browser tab: a socket connection that remembers what the server sent
class Chatter:
    def __init__(self, name, http, sio, registry):
        self.name, self.http, self.sio, self._registry = name, http, sio, registry
        self._inbox = []
        registry.append(self)

    # same as the browser calling socket.emit(event, data)
    def send(self, event, data=None):
        self.sio.emit(event, *([] if data is None else [data]))

    # join your own room (that is how you get chat requests)
    def join_personal(self):
        self.send("join", {"room": self.name.lower()})

    # returns and removes everything received for this event
    def got(self, event):
        self._inbox.extend(self.sio.get_received())
        hits = [m["args"][0] for m in self._inbox if m["name"] == event]
        self._inbox = [m for m in self._inbox if m["name"] != event]
        return hits

    # forget everything received so far
    def drain(self):
        self.sio.get_received()
        self._inbox = []

    # another tab for the same user
    def new_tab(self, join=True):
        tab = Chatter(self.name, self.http, socketio.test_client(app, flask_test_client=self.http), self._registry)
        if join:
            tab.join_personal()
            tab.drain()
        return tab

    # disconnect, like closing the tab
    def close(self):
        if self.sio.is_connected():
            self.sio.disconnect()


# logged-in user with an open socket
@pytest.fixture
def chatter(register):
    registry = []

    def _chatter(name, join=True):
        http = register(name)
        person = Chatter(name, http, socketio.test_client(app, flask_test_client=http), registry)
        if join:
            person.join_personal()
            person.drain()
        return person

    yield _chatter
    # after the test, disconnect everyone
    for person in registry:
        person.close()


# two users start a chat and accept it, returns the room name
@pytest.fixture
def befriend():
    def _befriend(a, b):
        room = private_room(a.name, b.name)
        a.send("chat_request", {"to": b.name})
        b.send("chat_response", {"room": room, "accept": True})
        a.drain()
        b.drain()
        return room
    return _befriend