import os
import re
from urllib.parse import urlparse, unquote

# Same patching run.py does, done first so nothing imports psycopg2 or sockets too early
import gevent.monkey
gevent.monkey.patch_all()

import psycopg2
import pytest

# ---------------------------------------------------------------------------
# Test settings. These must be set before the app is imported.
# The test database and Redis database are separate from your real ones.
# ---------------------------------------------------------------------------
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg2://chatuser:chatpass@127.0.0.1:5432/chatapp_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/1")

_db = urlparse(TEST_DATABASE_URL.replace("+psycopg2", "", 1))
DB_NAME = _db.path.lstrip("/")

# Safety checks: the tests empty every table and flush Redis, so never point them at real data
if not re.fullmatch(r"[A-Za-z0-9_]+_test", DB_NAME):
    pytest.exit(f"Refusing to run: the test database name must end in _test (got {DB_NAME!r}).", returncode=2)
if urlparse(TEST_REDIS_URL).path.lstrip("/") in ("", "0"):
    pytest.exit("Refusing to run: tests must use a Redis database other than 0, for example /1.", returncode=2)

os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["REDIS_URL"] = TEST_REDIS_URL
os.environ["SOCKETIO_MESSAGE_QUEUE"] = ""      # deliver socket events in-process
os.environ["SECRET_KEY"] = "test-secret-key"


# Creates the test database the first time the tests run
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

from run import app                                  # noqa: E402
from server.extensions import socketio, redis_client        # noqa: E402
from server.db import execute, init_schema                  # noqa: E402

PASSWORD = "secret123"


# Rebuilds the tables from schema.sql once per run, so the tests always see the current schema
@pytest.fixture(scope="session", autouse=True)
def fresh_schema():
    execute("DROP TABLE IF EXISTS users, messages, chats, group_members CASCADE")
    init_schema()


# Empties every table and Redis before each test, so tests never affect each other
@pytest.fixture(autouse=True)
def clean_state():
    execute("TRUNCATE users, messages, chats, group_members RESTART IDENTITY")
    redis_client.flushdb()
    yield


# Creates an account and returns a Flask test client that is logged in as that user
@pytest.fixture
def register():
    def _register(name, password=PASSWORD):
        client = app.test_client()
        response = client.post("/newUser", json={"userName": name, "userPassword": password})
        assert response.status_code == 201, response.get_json()
        return client
    return _register


def private_room(a, b):
    return "private_" + "_".join(sorted([a.lower(), b.lower()]))


# One browser tab: a logged-in socket connection that remembers what the server sent it
class Chatter:
    def __init__(self, name, http, sio, registry):
        self.name, self.http, self.sio, self._registry = name, http, sio, registry
        self._inbox = []
        registry.append(self)

    def send(self, event, data=None):
        self.sio.emit(event, *([] if data is None else [data]))

    # Joins this user's own personal room, which is how they receive chat requests
    def join_personal(self):
        self.send("join", {"room": self.name.lower()})

    # Returns (and removes) the payloads of every `event` received so far
    def got(self, event):
        self._inbox.extend(self.sio.get_received())
        hits = [m["args"][0] for m in self._inbox if m["name"] == event]
        self._inbox = [m for m in self._inbox if m["name"] != event]
        return hits

    # Throws away everything received so far
    def drain(self):
        self.sio.get_received()
        self._inbox = []

    # Opens another tab for the same logged-in user
    def new_tab(self, join=True):
        tab = Chatter(self.name, self.http, socketio.test_client(app, flask_test_client=self.http), self._registry)
        if join:
            tab.join_personal()
            tab.drain()
        return tab

    def close(self):
        if self.sio.is_connected():
            self.sio.disconnect()


# Makes a logged-in user with an open socket (and optionally in their personal room)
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
    for person in registry:
        person.close()


# Makes two users accept a private chat, and returns the room name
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
