from server.db import fetch_one
from run import app

PASSWORD = "secret123"


def test_signup_stores_a_hash_and_logs_the_user_in(register):
    client = register("Alice1")
    row = fetch_one("SELECT password FROM users WHERE name = %s", ("Alice1",))
    # what is stored is a hash, not the password
    assert row["password"] != PASSWORD
    assert row["password"].startswith("$2")          # bcrypt hashes begin with "$2"
    assert client.get("/me").get_json() == {"userName": "Alice1"}


def test_duplicate_names_are_rejected_in_any_casing(register):
    register("Alice1")
    # all three count as the same username
    for name in ("Alice1", "alice1", "ALICE1"):
        response = app.test_client().post("/newUser", json={"userName": name, "userPassword": PASSWORD})
        assert response.status_code == 409
    assert fetch_one("SELECT count(*) AS n FROM users")["n"] == 1


def test_signup_validation(register):
    client = app.test_client()
    # username under 6 characters
    assert client.post("/newUser", json={"userName": "short", "userPassword": PASSWORD}).status_code == 400
    # password under 6 characters
    assert client.post("/newUser", json={"userName": "Alice1", "userPassword": "123"}).status_code == 400
    # body that isn't JSON
    assert client.post("/newUser", data="not json").status_code == 400
    assert fetch_one("SELECT count(*) AS n FROM users")["n"] == 0


def test_sql_in_a_username_is_stored_as_plain_text(register):
    # looks like SQL, but it should just be saved as text
    nasty = "x'); DROP TABLE users;--"
    register(nasty)
    row = fetch_one("SELECT name FROM users")
    assert row["name"] == nasty


def test_login_ignores_case_and_keeps_the_original_spelling(register):
    register("Alice1")
    client = app.test_client()
    response = client.post("/LoginUser", json={"userName": "alice1", "userPassword": PASSWORD})
    assert response.status_code == 200
    assert client.get("/me").get_json() == {"userName": "Alice1"}


def test_wrong_password_and_unknown_user_get_the_same_answer(register):
    register("Alice1")
    client = app.test_client()
    wrong = client.post("/LoginUser", json={"userName": "Alice1", "userPassword": "wrongpass"})
    unknown = client.post("/LoginUser", json={"userName": "Nobody1", "userPassword": PASSWORD})
    # same status and message either way, so nobody can tell which usernames exist
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.get_json() == unknown.get_json()
    assert client.get("/me").status_code == 401


def test_me_requires_a_login():
    # a brand new client has no session cookie
    assert app.test_client().get("/me").status_code == 401


def test_logout_ends_the_session(register):
    client = register("Alice1")
    assert client.get("/me").status_code == 200
    assert client.post("/Logout").status_code == 200
    assert client.get("/me").status_code == 401